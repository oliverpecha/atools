//! HTTPS and HTTP upstream forwarding through `/usr/bin/curl`.
//!
//! Response bytes are copied to the client as curl emits them. Retryable
//! statuses are handled only before the first byte is committed downstream.

use std::collections::HashMap;
use std::io::Write;
use std::path::Path;
use std::sync::{Arc, Condvar, Mutex, OnceLock};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use serde_json::json;

use super::{log_event, next_backoff, parse_base, parse_retry_after, RETRYABLE_STATUSES};

mod curl;

use curl::{write_fixed, AttemptKind, AttemptOut};

pub(super) const CURL: &str = "/usr/bin/curl";
pub(super) const HOP: &[&str] = &[
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "date",
    "server",
];
pub(super) const ERR_CAP: usize = 1024 * 1024;

pub(super) struct ExchangeReq<'a> {
    pub method: &'a str,
    pub client_path: &'a str,
    pub upstream_url: &'a str,
    pub upstream_path: &'a str,
    pub provider: &'a str,
    pub model: &'a str,
    pub injected_effort: &'a str,
    pub headers: &'a [(String, String)],
    pub body: &'a [u8],
    pub timeout: f64,
    pub idle_timeout: f64,
    pub backoff: &'a [f64],
    pub max_concurrency: usize,
}

struct GateInner {
    max: usize,
    cur: Mutex<usize>,
    cv: Condvar,
}

fn gates() -> &'static Mutex<HashMap<String, Arc<GateInner>>> {
    static G: OnceLock<Mutex<HashMap<String, Arc<GateInner>>>> = OnceLock::new();
    G.get_or_init(|| Mutex::new(HashMap::new()))
}

pub(super) struct Permit {
    key: String,
}

impl Permit {
    pub(super) fn acquire(name: &str, max: usize) -> Self {
        let max = max.max(1);
        let key = format!("{name}:{max}");
        let gate = {
            let mut map = gates().lock().unwrap_or_else(|e| e.into_inner());
            map.entry(key.clone())
                .or_insert_with(|| {
                    Arc::new(GateInner { max, cur: Mutex::new(0), cv: Condvar::new() })
                })
                .clone()
        };
        let mut cur = gate.cur.lock().unwrap_or_else(|e| e.into_inner());
        while *cur >= gate.max {
            cur = gate.cv.wait(cur).unwrap_or_else(|e| e.into_inner());
        }
        *cur += 1;
        Self { key }
    }
}

impl Drop for Permit {
    fn drop(&mut self) {
        let map = gates().lock().unwrap_or_else(|e| e.into_inner());
        if let Some(gate) = map.get(&self.key).cloned() {
            drop(map);
            let mut cur = gate.cur.lock().unwrap_or_else(|e| e.into_inner());
            *cur = cur.saturating_sub(1);
            gate.cv.notify_one();
        }
    }
}

pub(super) fn origin_authority(base: &str) -> String {
    let (scheme, host, port, _) = parse_base(base);
    let default_port = if scheme == "https" { 443 } else { 80 };
    if port == default_port {
        host
    } else {
        format!("{host}:{port}")
    }
}

pub(super) fn upstream_request_url(base: &str, upstream_path: &str) -> String {
    let (scheme, _, _, _) = parse_base(base);
    let path = if upstream_path.is_empty() {
        "/".to_string()
    } else if upstream_path.starts_with('/') {
        upstream_path.to_string()
    } else {
        format!("/{upstream_path}")
    };
    format!("{scheme}://{}{path}", origin_authority(base))
}

pub(super) fn curl_command_args(
    url: &str,
    method: &str,
    headers: &[(String, String)],
    body_file: Option<&Path>,
    dump: &Path,
    connect_timeout: f64,
) -> Vec<String> {
    let timeout = if connect_timeout <= 0.0 { 1.0 } else { connect_timeout };
    let mut args = vec![
        "-sS".into(),
        "-N".into(),
        "--no-buffer".into(),
        "-g".into(),
        "--http1.1".into(),
        "--path-as-is".into(),
        "--connect-timeout".into(),
        format!("{timeout}"),
        "--dump-header".into(),
        dump.display().to_string(),
        "-X".into(),
        method.to_string(),
        "-H".into(),
        "User-Agent:".into(),
        "-H".into(),
        "Accept:".into(),
        "-H".into(),
        "Content-Type:".into(),
        "-H".into(),
        "Expect:".into(),
    ];
    for (k, v) in headers {
        args.push("-H".into());
        args.push(format!("{k}: {v}"));
    }
    if let Some(path) = body_file {
        args.push("--data-binary".into());
        args.push(format!("@{}", path.display()));
    }
    args.push(url.to_string());
    args
}

pub(super) fn reason_phrase(code: u16) -> &'static str {
    match code {
        200 => "OK",
        400 => "Bad Request",
        404 => "Not Found",
        429 => "Too Many Requests",
        500 => "Internal Server Error",
        502 => "Bad Gateway",
        503 => "Service Unavailable",
        504 => "Gateway Timeout",
        529 => "Site is overloaded",
        _ => "Status",
    }
}

pub(super) fn display_reason(code: u16, reason: &str) -> String {
    if reason.trim().is_empty() {
        reason_phrase(code).to_string()
    } else {
        reason.trim().to_string()
    }
}

pub(super) struct StatusDump {
    pub code: u16,
    pub reason: String,
    pub headers: Vec<(String, String)>,
}

pub(super) fn parse_dump_headers(raw: &str) -> Option<StatusDump> {
    let norm = raw.replace("\r\n", "\n");
    let block = norm.split("\n\n").map(str::trim).filter(|b| b.starts_with("HTTP/")).last()?;
    let mut lines = block.split('\n');
    let status = lines.next()?.trim();
    let mut parts = status.splitn(3, ' ');
    let ver = parts.next()?;
    if !ver.starts_with("HTTP/") {
        return None;
    }
    let code: u16 = parts.next()?.parse().ok()?;
    let reason = parts.next().unwrap_or("").trim().to_string();
    let mut headers = Vec::new();
    for line in lines {
        if let Some((k, v)) = line.split_once(':') {
            headers.push((k.trim().to_string(), v.trim().to_string()));
        }
    }
    Some(StatusDump { code, reason, headers })
}

pub(super) fn headers_complete(raw: &str) -> bool {
    raw.contains("\r\n\r\n") || raw.contains("\n\n")
}

fn header_value<'a>(headers: &'a [(String, String)], name: &str) -> &'a str {
    headers.iter().find(|(k, _)| k.eq_ignore_ascii_case(name)).map(|(_, v)| v.as_str()).unwrap_or("")
}

pub(super) fn request_id(headers: &[(String, String)]) -> String {
    for (k, v) in headers {
        if matches!(k.to_ascii_lowercase().as_str(), "x-request-id" | "nvcf-reqid" | "request-id") && !v.is_empty() {
            return v.clone();
        }
    }
    String::new()
}

fn round2(v: f64) -> f64 {
    (v * 100.0).round() / 100.0
}

fn jitter_factor() -> f64 {
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.subsec_nanos()).unwrap_or(0);
    0.85 + f64::from(nanos % 300) / 1000.0
}

fn sleep_secs(secs: f64) {
    if secs > 0.0 && secs.is_finite() {
        thread::sleep(Duration::from_secs_f64(secs));
    }
}

pub(super) fn fmt_secs(v: f64) -> String {
    if v.fract() == 0.0 {
        format!("{v:.0}")
    } else {
        format!("{v}")
    }
}


pub fn curl_scratch_modes(body: &[u8]) -> std::io::Result<(u32, u32)> {
    curl::private_curl_scratch_modes(body)
}

fn one_attempt(client: &mut dyn Write, req: &ExchangeReq<'_>, attempt: usize, ttfb_ms: &mut u128, started: Instant) -> AttemptOut {
    let timeout_secs = super::sanitize_upstream_timeout(req.timeout);
    let timeout = Duration::from_secs_f64(timeout_secs);
    let proc = match curl::spawn_curl(req.upstream_url, req.method, req.headers, req.body, timeout_secs) {
        Ok(proc) => proc,
        Err(err) => {
            return AttemptOut {
                kind: AttemptKind::Transport { message: format!("llm_proxy upstream error: curl: {err}\n") },
                status: -1,
                headers: Vec::new(),
                err_body: Vec::new(),
                request_id: String::new(),
            };
        }
    };
    let mut pending = Vec::new();
    if !curl::await_headers(&proc, &mut pending, timeout) {
        let message = curl::transport_message(&proc, "upstream headers missing");
        return AttemptOut {
            kind: AttemptKind::Transport { message },
            status: -1,
            headers: Vec::new(),
            err_body: Vec::new(),
            request_id: String::new(),
        };
    }
    let dump = curl::read_dump(&proc.dump);
    let Some(StatusDump { code, reason, headers }) = parse_dump_headers(&dump) else {
        let message = curl::transport_message(&proc, "upstream status unreadable");
        return AttemptOut {
            kind: AttemptKind::Transport { message },
            status: -1,
            headers: Vec::new(),
            err_body: Vec::new(),
            request_id: String::new(),
        };
    };
    let rid = request_id(&headers);
    if RETRYABLE_STATUSES.contains(&code) && attempt < req.backoff.len() {
        let mut err_body = pending;
        curl::drain_error(&proc, &mut err_body, timeout);
        return AttemptOut { kind: AttemptKind::Retry, status: i32::from(code), headers, err_body, request_id: rid };
    }
    *ttfb_ms = started.elapsed().as_millis();
    let is_sse = header_value(&headers, "content-type").to_ascii_lowercase().contains("text/event-stream");
    let idle_secs = super::sanitize_idle_timeout(req.idle_timeout);
    let idle = if idle_secs > 0.0 { Duration::from_secs_f64(idle_secs) } else { Duration::ZERO };
    let reason = display_reason(code, &reason);
    let chunked = match curl::write_head(client, code, &reason, &headers) {
        Ok(flag) => flag,
        Err(err) => {
            let mid = if curl::client_gone(&err) { String::new() } else { err.to_string() };
            return AttemptOut {
                kind: AttemptKind::Committed { midstream: mid },
                status: i32::from(code),
                headers,
                err_body: Vec::new(),
                request_id: rid,
            };
        }
    };
    let midstream = match curl::stream_rest(client, &proc, chunked, is_sse, idle, &pending) {
        Ok(msg) => msg,
        Err(msg) => msg,
    };
    AttemptOut {
        kind: AttemptKind::Committed { midstream },
        status: i32::from(code),
        headers,
        err_body: Vec::new(),
        request_id: rid,
    }
}

struct LogFields<'a> {
    attempts: usize,
    statuses: &'a [i32],
    backoff_total: f64,
    ttfb_ms: u128,
    total_ms: u128,
    final_status: i32,
    request_id: &'a str,
    midstream: &'a str,
    exhausted: bool,
}

fn emit_log(req: &ExchangeReq<'_>, fields: LogFields<'_>) {
    let LogFields { attempts, statuses, backoff_total, ttfb_ms, total_ms, final_status, request_id, midstream, exhausted } = fields;
    let mut rec = json!({
        "provider": req.provider,
        "method": req.method,
        "path": req.client_path,
        "upstream_path": req.upstream_path,
        "model": req.model,
        "injected_effort": req.injected_effort,
        "attempts": attempts,
        "statuses": statuses,
        "backoff_sec": round2(backoff_total),
        "ttfb_ms": ttfb_ms,
        "total_ms": total_ms,
        "final_status": final_status,
        "request_id": request_id,
        "midstream_error": midstream,
    });
    if exhausted {
        if let Some(obj) = rec.as_object_mut() {
            obj.insert("exhausted".into(), json!(true));
        }
    }
    log_event(&mut rec);
}

pub(super) fn exchange(client: &mut dyn Write, req: &ExchangeReq<'_>) {
    let _permit = Permit::acquire(req.provider, req.max_concurrency);
    let started = Instant::now();
    let mut statuses = Vec::new();
    let mut backoff_total = 0.0;
    let mut attempts = 0usize;
    let mut last_body = Vec::new();
    let mut last_headers: Vec<(String, String)> = Vec::new();
    let mut final_status = 0i32;
    let mut request_id = String::new();
    let mut ttfb_ms = 0u128;

    for attempt in 0..=req.backoff.len() {
        attempts = attempt + 1;
        let out = one_attempt(client, req, attempt, &mut ttfb_ms, started);
        if !out.request_id.is_empty() {
            request_id = out.request_id;
        }
        match out.kind {
            AttemptKind::Transport { message } => {
                statuses.push(-1);
                last_body = message.into_bytes();
                last_headers.clear();
                if let Some(wait) = next_backoff(attempt, None, req.backoff, backoff_total, jitter_factor()) {
                    backoff_total += wait;
                    sleep_secs(wait);
                    continue;
                }
                final_status = 502;
                break;
            }
            AttemptKind::Retry => {
                statuses.push(out.status);
                let ra = parse_retry_after(&out.headers);
                last_body = out.err_body;
                last_headers = out.headers;
                if let Some(wait) = next_backoff(attempt, ra, req.backoff, backoff_total, jitter_factor()) {
                    backoff_total += wait;
                    sleep_secs(wait);
                    continue;
                }
                final_status = out.status;
                break;
            }
            AttemptKind::Committed { midstream } => {
                statuses.push(out.status);
                final_status = out.status;
                let total = started.elapsed().as_millis();
                emit_log(req, LogFields { attempts, statuses: &statuses, backoff_total, ttfb_ms, total_ms: total, final_status, request_id: &request_id, midstream: &midstream, exhausted: false });
                return;
            }
        }
    }

    let status_out = if final_status > 0 {
        final_status
    } else {
        statuses.iter().rev().copied().find(|s| *s > 0).unwrap_or(502)
    };
    let ctype_owned = {
        let ctype = header_value(&last_headers, "content-type");
        if ctype.is_empty() { "application/json".to_string() } else { ctype.to_string() }
    };
    let reason = display_reason(u16::try_from(status_out).unwrap_or(502), "");
    let _ = write_fixed(client, u16::try_from(status_out).unwrap_or(502), &reason, &ctype_owned, &last_body);
    if ttfb_ms == 0 {
        ttfb_ms = started.elapsed().as_millis();
    }
    let total = started.elapsed().as_millis();
    emit_log(req, LogFields { attempts, statuses: &statuses, backoff_total, ttfb_ms, total_ms: total, final_status: status_out, request_id: &request_id, midstream: "", exhausted: true });
}


#[cfg(test)]
mod tests;
