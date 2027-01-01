//! Cursor-resumable ACP event hub: spool tail, MobileHttpTransport, ctl, alerts.

use std::collections::HashMap;
use std::fs::{self, File};
use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread::{self, JoinHandle};
use std::time::Duration;

use acp_exec::events::EventRecord;
use acp_exec::{CtlClient, CtlError, RunReader};
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};

use crate::atomic_file::atomic_write_text;
use crate::formatting::excerpt;
use crate::transports::mobile_http::MobileHttpTransport;

const LEDGER_NAME: &str = "_afleet_cursors.json";

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RunCursor { pub run_id: String, pub last_seq: u64, pub byte_offset: u64 }

#[derive(Debug, Clone, PartialEq)]
pub struct HubFrame { pub run_id: String, pub seq: u64, pub kind: String, pub payload: Value }

#[derive(Debug, Clone, PartialEq)]
pub struct AlertRecord { pub run_id: String, pub seq: u64, pub kind: String, pub bark: Value, pub telegram: Value }

#[derive(Debug)]
pub enum HubError { Io(io::Error), Ctl(CtlError), Contract(String) }

impl From<io::Error> for HubError { fn from(value: io::Error) -> Self { Self::Io(value) } }
impl From<CtlError> for HubError { fn from(value: CtlError) -> Self { Self::Ctl(value) } }

struct MobileFront {
    addr: SocketAddr,
    stop: Arc<AtomicBool>,
    _thread: JoinHandle<()>,
}

/// Tails `events.jsonl`, publishes frames via [`MobileHttpTransport`], and routes
/// inbound mobile steers/gate replies through [`CtlClient`].
pub struct AcpEventHub {
    state_dir: PathBuf,
    cursors: HashMap<String, RunCursor>,
    frames: Vec<HubFrame>,
    alerts: Vec<AlertRecord>,
    published: Vec<HubFrame>,
    mobile: Option<MobileHttpTransport>,
    front: Option<MobileFront>,
}

impl Drop for AcpEventHub {
    fn drop(&mut self) {
        if let Some(front) = self.front.as_ref() {
            front.stop.store(true, Ordering::SeqCst);
            let _ = TcpStream::connect_timeout(&front.addr, Duration::from_millis(200));
        }
        if let Some(mobile) = self.mobile.as_ref() {
            mobile.shutdown();
        }
    }
}

impl AcpEventHub {
    pub fn open_at(state_dir: impl AsRef<Path>) -> io::Result<Self> {
        let state_dir = state_dir.as_ref().to_path_buf();
        fs::create_dir_all(state_dir.join("runs"))?;
        Ok(Self {
            cursors: load_cursors(&state_dir)?,
            state_dir,
            frames: Vec::new(),
            alerts: Vec::new(),
            published: Vec::new(),
            mobile: None,
            front: None,
        })
    }

    pub fn frames(&self) -> &[HubFrame] { &self.frames }
    pub fn alerts(&self) -> &[AlertRecord] { &self.alerts }
    pub fn published_frames(&self) -> &[HubFrame] { &self.published }
    pub fn cursor(&self, run_id: &str) -> Option<&RunCursor> { self.cursors.get(run_id) }
    pub fn mobile_addr(&self) -> Option<SocketAddr> { self.front.as_ref().map(|f| f.addr) }

    /// Bind [`MobileHttpTransport`] and a front door that publishes SSE and
    /// routes inbound `/v1/actions` through [`CtlClient`].
    pub fn bind_mobile_loopback(&mut self, port: u16) -> io::Result<SocketAddr> {
        if let Some(addr) = self.mobile_addr() {
            return Ok(addr);
        }
        let mobile = MobileHttpTransport::bind_loopback(0)?;
        let backend = mobile.local_addr();
        let _ = mobile.spawn();
        let listener = TcpListener::bind(SocketAddr::from(([127, 0, 0, 1], port)))?;
        let addr = listener.local_addr()?;
        listener.set_nonblocking(true)?;
        let stop = Arc::new(AtomicBool::new(false));
        let stop_t = Arc::clone(&stop);
        let state_dir = self.state_dir.clone();
        let thread = thread::spawn(move || front_loop(listener, backend, state_dir, stop_t));
        self.mobile = Some(mobile);
        self.front = Some(MobileFront { addr, stop, _thread: thread });
        Ok(addr)
    }

    pub fn poll(&mut self) -> io::Result<Vec<HubFrame>> {
        let mut out = Vec::new();
        for run_id in list_run_ids(&self.state_dir)? {
            out.extend(self.poll_run(&run_id)?);
        }
        Ok(out)
    }

    pub fn poll_run(&mut self, run_id: &str) -> io::Result<Vec<HubFrame>> {
        let run_dir = self.state_dir.join("runs").join(run_id);
        if !run_dir.is_dir() {
            return Ok(Vec::new());
        }
        let mut reader = RunReader::open(&run_dir)?;
        let last_seq = self.cursors.get(run_id).map(|c| c.last_seq).unwrap_or(0);
        let mut committed = Vec::new();
        for rec in reader.tail()? {
            if rec.seq > last_seq {
                committed.push(self.commit_record(run_id, rec)?);
            }
        }
        Ok(committed)
    }

    pub fn route_mobile_action(&self, body: &Value) -> Result<Value, HubError> {
        route_mobile_action(&self.state_dir, body)
    }

    fn commit_record(&mut self, run_id: &str, rec: EventRecord) -> io::Result<HubFrame> {
        let frame = HubFrame {
            run_id: run_id.to_string(),
            seq: rec.seq,
            kind: rec.kind.clone(),
            payload: rec.payload.clone(),
        };
        if let Some(kind) = alert_kind(&rec) {
            self.emit_alert(run_id, &rec, kind);
        }
        let events = self.state_dir.join("runs").join(run_id).join("events.jsonl");
        self.cursors.insert(run_id.to_string(), RunCursor { run_id: run_id.to_string(), last_seq: rec.seq, byte_offset: offset_after_seq(&events, rec.seq)? });
        persist_cursors(&self.state_dir, &self.cursors)?;
        if self.mobile.is_some() {
            self.published.push(frame.clone());
        }
        self.frames.push(frame.clone());
        Ok(frame)
    }

    fn emit_alert(&mut self, run_id: &str, rec: &EventRecord, kind: &str) {
        let title = format!("afleet {kind}");
        let body = format!("run {run_id} {kind} seq={}", rec.seq);
        let mut extra = Map::new();
        extra.insert("group".into(), json!("afleet"));
        extra.insert("subtitle".into(), json!(run_id));
        let bark = build_bark_payload(&title, &body, Some(&extra));
        let telegram = telegram_summary_payload(run_id, kind, rec.seq, &rec.payload);
        let _ = crate::notify::send_bark(&title, &body, Some(&extra));
        self.alerts.push(AlertRecord { run_id: run_id.to_string(), seq: rec.seq, kind: kind.to_string(), bark, telegram });
    }
}

pub fn ledger_path(state_dir: &Path) -> PathBuf {
    state_dir.join("runs").join(LEDGER_NAME)
}

pub fn build_bark_payload(title: &str, message: &str, extra: Option<&Map<String, Value>>) -> Value {
    let extra_map = extra.cloned().unwrap_or_default();
    let mut payload = Map::new();
    payload.insert("title".into(), json!(title));
    payload.insert("body".into(), json!(excerpt(message, 600)));
    payload.insert("group".into(), extra_map.get("group").cloned().unwrap_or_else(|| json!("arouter")));
    payload.insert("isArchive".into(), extra_map.get("isArchive").cloned().unwrap_or_else(|| json!(1)));
    if let Some(subtitle) = extra_map.get("subtitle") {
        if !crate::jsonutil::py_falsy(subtitle) {
            payload.insert("subtitle".into(), json!(crate::jsonutil::py_str(subtitle)));
        }
    }
    Value::Object(payload)
}

pub fn telegram_summary_payload(run_id: &str, kind: &str, seq: u64, payload: &Value) -> Value {
    let mut body = Map::new();
    body.insert("text".into(), json!(format!("afleet {kind} {run_id} seq={seq}")));
    if let Some(url) = artifact_open_url(payload) {
        body.insert(
            "reply_markup".into(),
            json!({"inline_keyboard": [[{"text": "[Open Artifact]", "web_app": {"url": url}}]]}),
        );
    }
    Value::Object(body)
}

pub fn route_mobile_action(state_dir: &Path, body: &Value) -> Result<Value, HubError> {
    let obj = body.as_object().ok_or_else(|| HubError::Contract("action must be an object".into()))?;
    let kind = ["action", "kind", "type", "op"]
        .iter()
        .find_map(|k| obj.get(*k).and_then(Value::as_str))
        .unwrap_or("");
    let rid = obj
        .get("rid")
        .or_else(|| obj.get("run_id"))
        .and_then(Value::as_str)
        .ok_or_else(|| HubError::Contract("missing rid".into()))?;
    if !safe_id(rid) {
        return Err(HubError::Contract("invalid run id".into()));
    }
    let mut ctl = CtlClient::connect(state_dir.join("runs").join(rid))?;
    match kind {
        "steer" | "prompt" => Ok(ctl.send_steer(obj.get("text").and_then(Value::as_str).unwrap_or(""))?),
        "permission_reply" => {
            let option = obj.get("optionId").or_else(|| obj.get("decision")).and_then(Value::as_str).unwrap_or("allow_once");
            Ok(ctl.reply_permission(option)?)
        }
        "elicitation_reply" => {
            Ok(ctl.reply_elicitation(obj.get("value").cloned().unwrap_or_else(|| json!({"action": "cancel"})))?)
        }
        "cancel" => Ok(ctl.cancel()?),
        "ping" => Ok(ctl.ping()?),
        other => Err(HubError::Contract(format!("unknown action {other}"))),
    }
}

fn front_loop(listener: TcpListener, backend: SocketAddr, state_dir: PathBuf, stop: Arc<AtomicBool>) {
    while !stop.load(Ordering::SeqCst) {
        match listener.accept() {
            Ok((stream, peer)) if peer.ip().is_loopback() => {
                let state_dir = state_dir.clone();
                thread::spawn(move || handle_front(stream, backend, &state_dir));
            }
            Ok(_) => {}
            Err(err) if err.kind() == io::ErrorKind::WouldBlock => thread::sleep(Duration::from_millis(20)),
            Err(err) if err.kind() == io::ErrorKind::Interrupted => {}
            Err(_) => break,
        }
    }
}

fn handle_front(mut client: TcpStream, backend: SocketAddr, state_dir: &Path) {
    let _ = client.set_read_timeout(Some(Duration::from_secs(8)));
    let Ok((head, body, raw)) = read_http(&mut client) else {
        let _ = write_json(&mut client, 400, &json!({"error": "bad request"}));
        return;
    };
    let mut parts = head.lines().next().unwrap_or("").split_whitespace();
    let method = parts.next().unwrap_or("");
    let path = parts.next().unwrap_or("/").split('?').next().unwrap_or("/");
    if method == "POST" && path == "/v1/actions" {
        if !backend_authed(backend, &head) {
            let _ = write_json(&mut client, 401, &json!({"error": "unauthorized"}));
            return;
        }
        let Ok(payload) = serde_json::from_slice::<Value>(&body) else {
            let _ = write_json(&mut client, 400, &json!({"error": "invalid json"}));
            return;
        };
        match route_mobile_action(state_dir, &payload) {
            Ok(resp) => { let _ = write_json(&mut client, 200, &json!({"ok": true, "ctl": resp})); }
            Err(HubError::Contract(msg)) => { let _ = write_json(&mut client, 400, &json!({"error": msg})); }
            Err(_) => { let _ = write_json(&mut client, 502, &json!({"error": "ctl.sock unavailable"})); }
        }
        return;
    }
    if let Ok(mut upstream) = TcpStream::connect_timeout(&backend, Duration::from_secs(2)) {
        let _ = client.set_read_timeout(None);
        let _ = upstream.write_all(&raw);
        let _ = io::copy(&mut upstream, &mut client);
    }
}

fn backend_authed(backend: SocketAddr, head: &str) -> bool {
    let mut req = String::from("GET /v1/sessions HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n");
    for line in head.lines().skip(1) {
        let lower = line.to_ascii_lowercase();
        if lower.starts_with("cookie:") || lower.starts_with("authorization:") {
            req.push_str(line);
            req.push_str("\r\n");
        }
    }
    req.push_str("\r\n");
    let Ok(mut stream) = TcpStream::connect_timeout(&backend, Duration::from_secs(2)) else {
        return false;
    };
    let _ = stream.write_all(req.as_bytes());
    let mut buf = Vec::new();
    let _ = stream.read_to_end(&mut buf);
    String::from_utf8_lossy(&buf).starts_with("HTTP/1.1 200")
}

fn read_http(stream: &mut TcpStream) -> io::Result<(String, Vec<u8>, Vec<u8>)> {
    let mut reader = BufReader::new(stream.try_clone()?);
    let mut raw = Vec::new();
    loop {
        let mut line = Vec::new();
        if reader.read_until(b'\n', &mut line)? == 0 {
            break;
        }
        raw.extend_from_slice(&line);
        if raw.ends_with(b"\r\n\r\n") || raw.ends_with(b"\n\n") || raw.len() > 16 * 1024 {
            break;
        }
    }
    let head = String::from_utf8_lossy(&raw).into_owned();
    let len = head.lines().find_map(|l| {
        l.split_once(':').and_then(|(k, v)| k.eq_ignore_ascii_case("content-length").then(|| v.trim().parse().ok()).flatten())
    }).unwrap_or(0);
    let mut body = vec![0u8; len];
    if len > 0 {
        reader.read_exact(&mut body)?;
        raw.extend_from_slice(&body);
    }
    Ok((head, body, raw))
}

fn write_json(stream: &mut TcpStream, status: u16, value: &Value) -> io::Result<()> {
    let body = serde_json::to_vec(value).unwrap_or_else(|_| b"{}".to_vec());
    write!(stream, "HTTP/1.1 {status} OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", body.len())?;
    stream.write_all(&body)
}

fn alert_kind(rec: &EventRecord) -> Option<&'static str> {
    let method = rec.payload.get("method").and_then(Value::as_str).unwrap_or("");
    let kind = rec.kind.as_str();
    if matches!(kind, "permission_request" | "session/request_permission") || method == "session/request_permission" {
        return Some("permission_request");
    }
    if matches!(kind, "elicitation" | "elicitation/create") || method == "elicitation/create" {
        return Some("elicitation");
    }
    if kind == "artifact_ready" {
        return Some("artifact_ready");
    }
    if matches!(kind, "exit.code" | "exit") && exit_code_of(&rec.payload) != 0 {
        return Some("exit.code");
    }
    None
}

fn exit_code_of(payload: &Value) -> i32 {
    payload.get("code").or_else(|| payload.get("exit_code")).or_else(|| payload.get("exit.code")).and_then(Value::as_i64).unwrap_or(0) as i32
}

fn artifact_open_url(payload: &Value) -> Option<String> {
    let base = std::env::var("ATOOLS_MOBILE_PUBLIC_URL").ok()?;
    let base = base.trim().trim_end_matches('/');
    if base.is_empty() {
        return None;
    }
    let aid = payload.get("artifact_id").or_else(|| payload.get("aid")).or_else(|| payload.pointer("/params/artifact_id")).and_then(Value::as_str);
    Some(match aid {
        Some(id) if safe_id(id) => format!("{base}/artifacts/{id}/"),
        _ => format!("{base}/app"),
    })
}

fn safe_id(id: &str) -> bool {
    !id.is_empty() && id.len() <= 128 && id != "." && id != ".." && id.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'))
}

fn list_run_ids(state_dir: &Path) -> io::Result<Vec<String>> {
    let mut ids = Vec::new();
    let runs = state_dir.join("runs");
    if !runs.is_dir() {
        return Ok(ids);
    }
    for entry in fs::read_dir(runs)? {
        let entry = entry?;
        let name = entry.file_name().to_string_lossy().into_owned();
        if entry.path().is_dir() && !name.starts_with('_') && !name.starts_with('.') && safe_id(&name) {
            ids.push(name);
        }
    }
    ids.sort();
    Ok(ids)
}

fn load_cursors(state_dir: &Path) -> io::Result<HashMap<String, RunCursor>> {
    let path = ledger_path(state_dir);
    if !path.is_file() {
        return Ok(HashMap::new());
    }
    let text = fs::read_to_string(&path)?;
    let value: Value = serde_json::from_str(&text).unwrap_or(Value::Null);
    let mut out = HashMap::new();
    if let Some(map) = value.as_object() {
        for item in map.values() {
            if let Ok(cur) = serde_json::from_value::<RunCursor>(item.clone()) {
                out.insert(cur.run_id.clone(), cur);
            }
        }
    }
    Ok(out)
}

fn persist_cursors(state_dir: &Path, cursors: &HashMap<String, RunCursor>) -> io::Result<()> {
    let mut map = Map::new();
    let mut keys: Vec<&String> = cursors.keys().collect();
    keys.sort();
    for key in keys {
        if let Some(cur) = cursors.get(key) {
            map.insert(key.clone(), json!({"run_id": cur.run_id, "last_seq": cur.last_seq, "byte_offset": cur.byte_offset}));
        }
    }
    atomic_write_text(&ledger_path(state_dir), &format!("{}\n", serde_json::to_string_pretty(&Value::Object(map)).map_err(io::Error::other)?))
}

fn offset_after_seq(path: &Path, last_seq: u64) -> io::Result<u64> {
    if last_seq == 0 || !path.is_file() {
        return Ok(0);
    }
    let mut reader = BufReader::new(File::open(path)?);
    let mut offset = 0u64;
    let mut buf = Vec::new();
    loop {
        buf.clear();
        let n = reader.read_until(b'\n', &mut buf)?;
        if n == 0 || buf.last() != Some(&b'\n') {
            break;
        }
        offset = offset.saturating_add(n as u64);
        if serde_json::from_slice::<EventRecord>(&buf[..buf.len() - 1]).map(|r| r.seq >= last_seq).unwrap_or(false) {
            return Ok(offset);
        }
    }
    Ok(offset)
}
