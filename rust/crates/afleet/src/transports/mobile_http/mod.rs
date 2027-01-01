//! Blocking loopback HTTP/1.1 mobile transport: cookie auth, SSE, CAS actions, CSP.

mod actions;
mod auth;
mod sse;
mod static_csp;

use std::collections::HashMap;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpListener, TcpStream};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread::{self, JoinHandle};
use std::time::Duration;

use serde_json::{json, Value};

use static_csp::apply_csp;

const MAX_HEADER: usize = 16 * 1024;
const MAX_BODY: usize = 1024 * 1024;
const DEFAULT_PORT: u16 = 8787;

#[derive(Clone, Debug)]
pub(crate) struct Request {
    pub method: String,
    pub path: String,
    pub query: HashMap<String, String>,
    pub headers: HashMap<String, String>,
    pub body: Vec<u8>,
}

#[derive(Clone, Debug)]
pub(crate) struct Response {
    pub status: u16,
    pub reason: &'static str,
    pub headers: Vec<(String, String)>,
    pub body: Vec<u8>,
}

impl Response {
    pub(crate) fn new(status: u16, content_type: &str, body: Vec<u8>) -> Self {
        Self {
            status,
            reason: reason_phrase(status),
            headers: vec![("Content-Type".into(), content_type.into())],
            body,
        }
    }
}

pub(crate) struct Inner {
    listener: TcpListener,
    addr: SocketAddr,
    stop: AtomicBool,
}

/// Sync `TcpListener` server for the mobile workspace API.
pub struct MobileHttpTransport {
    inner: Arc<Inner>,
}

impl MobileHttpTransport {
    /// Bind `127.0.0.1:8787`, or `ATOOLS_MOBILE_PORT` when set.
    pub fn bind_default() -> std::io::Result<Self> {
        let port = std::env::var("ATOOLS_MOBILE_PORT")
            .ok()
            .and_then(|s| s.parse().ok())
            .unwrap_or(DEFAULT_PORT);
        Self::bind_loopback(port)
    }

    /// Bind loopback on `port` (`0` selects an ephemeral port).
    pub fn bind_loopback(port: u16) -> std::io::Result<Self> {
        Self::bind(SocketAddr::from((Ipv4Addr::LOCALHOST, port)), false)
    }

    /// Bind `addr`. Non-loopback addresses are rejected unless `allow_non_loopback`.
    pub fn bind(addr: SocketAddr, allow_non_loopback: bool) -> std::io::Result<Self> {
        if !addr.ip().is_loopback() && !allow_non_loopback && !non_loopback_override() {
            return Err(std::io::Error::new(
                std::io::ErrorKind::PermissionDenied,
                "mobile HTTP binds loopback only",
            ));
        }
        let listener = TcpListener::bind(addr)?;
        let local = listener.local_addr()?;
        Ok(Self {
            inner: Arc::new(Inner {
                listener,
                addr: local,
                stop: AtomicBool::new(false),
            }),
        })
    }

    pub fn local_addr(&self) -> SocketAddr {
        self.inner.addr
    }

    pub fn serve(&self) -> std::io::Result<()> {
        serve_loop(Arc::clone(&self.inner))
    }

    pub fn spawn(&self) -> JoinHandle<std::io::Result<()>> {
        let inner = Arc::clone(&self.inner);
        thread::spawn(move || serve_loop(inner))
    }

    pub fn shutdown(&self) {
        self.inner.stop.store(true, Ordering::SeqCst);
        let _ = TcpStream::connect_timeout(&self.inner.addr, Duration::from_millis(200));
    }
}

fn non_loopback_override() -> bool {
    matches!(
        std::env::var("ATOOLS_MOBILE_ALLOW_NONLOOPBACK").ok().as_deref(),
        Some("1" | "true" | "yes")
    )
}

pub(crate) fn state_dir() -> PathBuf {
    std::env::var_os("ATOOLS_STATE_DIR")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/var/lib/atools"))
}

pub(crate) fn safe_id(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 128
        && id != "."
        && id != ".."
        && id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'))
}

pub(crate) fn header<'a>(headers: &'a HashMap<String, String>, name: &str) -> Option<&'a str> {
    headers.get(&name.to_ascii_lowercase()).map(String::as_str)
}

pub(crate) fn json_ok(value: &Value) -> Response {
    let body = serde_json::to_vec(value).unwrap_or_else(|_| b"{}".to_vec());
    Response::new(200, "application/json", body)
}

pub(crate) fn json_error(status: u16, message: &str) -> Response {
    let body = serde_json::to_vec(&json!({"error": message})).unwrap_or_else(|_| b"{}".to_vec());
    Response::new(status, "application/json", body)
}

pub(crate) fn percent_decode(input: &str) -> String {
    let bytes = input.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            if let (Some(h), Some(l)) = (from_hex(bytes[i + 1]), from_hex(bytes[i + 2])) {
                out.push((h << 4) | l);
                i += 3;
                continue;
            }
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn from_hex(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

fn reason_phrase(status: u16) -> &'static str {
    match status {
        200 => "OK",
        400 => "Bad Request",
        401 => "Unauthorized",
        403 => "Forbidden",
        404 => "Not Found",
        409 => "Conflict",
        413 => "Payload Too Large",
        500 => "Internal Server Error",
        502 => "Bad Gateway",
        _ => "OK",
    }
}

fn serve_loop(inner: Arc<Inner>) -> std::io::Result<()> {
    inner.listener.set_nonblocking(true)?;
    while !inner.stop.load(Ordering::SeqCst) {
        match inner.listener.accept() {
            Ok((stream, peer)) => {
                if !peer.ip().is_loopback() {
                    continue;
                }
                let _ = stream.set_nonblocking(false);
                let conn = Arc::clone(&inner);
                thread::spawn(move || handle_client(&conn, stream));
            }
            Err(err) if err.kind() == std::io::ErrorKind::WouldBlock => {
                thread::sleep(Duration::from_millis(25));
            }
            Err(err) if err.kind() == std::io::ErrorKind::Interrupted => {}
            Err(err) => return Err(err),
        }
    }
    Ok(())
}

fn handle_client(inner: &Inner, mut stream: TcpStream) {
    let _ = stream.set_read_timeout(Some(Duration::from_secs(8)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(8)));
    let req = match read_request(&mut stream) {
        Ok(req) => req,
        Err(_) => {
            let _ = write_response(&mut stream, &json_error(400, "bad request"));
            return;
        }
    };
    if req.method == "GET" {
        if let Some(rid) = stream_rid(&req.path) {
            if let Some(deny) = auth::require_auth(&req) {
                let mut deny = deny;
                apply_csp(&mut deny);
                let _ = write_response(&mut stream, &deny);
                return;
            }
            let _ = stream.set_read_timeout(None);
            let _ = stream.set_write_timeout(None);
            sse::handle_stream(inner, &mut stream, &req, rid);
            return;
        }
    }
    let mut resp = route(&req);
    apply_csp(&mut resp);
    let _ = write_response(&mut stream, &resp);
}

fn stream_rid(path: &str) -> Option<&str> {
    let rest = path.strip_prefix("/v1/runs/")?;
    let rid = rest.strip_suffix("/stream")?;
    if rid.is_empty() || rid.contains('/') {
        None
    } else {
        Some(rid)
    }
}

fn route(req: &Request) -> Response {
    let path = req.path.as_str();
    if req.method == "POST" && path == "/v1/auth/cookie" {
        return auth::handle_cookie_exchange(req);
    }
    if path.starts_with("/v1/") || path.starts_with("/artifacts/") {
        if let Some(deny) = auth::require_auth(req) {
            return deny;
        }
    }
    match (req.method.as_str(), path) {
        ("GET", "/v1/sessions") => actions::handle_sessions(),
        ("POST", "/v1/actions") => actions::handle_actions(req),
        ("GET", p) if p.starts_with("/v1/artifacts/") && p.ends_with("/state") => {
            let aid = p
                .trim_start_matches("/v1/artifacts/")
                .trim_end_matches("/state")
                .trim_end_matches('/');
            actions::handle_artifact_state(aid)
        }
        ("GET", "/") | ("GET", "/app") => static_csp::handle_shell(req),
        ("GET", p) if p.starts_with("/app/") => static_csp::handle_shell(req),
        ("GET", p) if p.starts_with("/artifacts/") => static_csp::handle_artifact_static(p),
        _ => json_error(404, "not found"),
    }
}

fn read_request(stream: &mut TcpStream) -> std::io::Result<Request> {
    let mut reader = BufReader::new(stream.try_clone()?);
    let mut header_bytes = Vec::new();
    loop {
        let mut line = Vec::new();
        let n = reader.read_until(b'\n', &mut line)?;
        if n == 0 {
            break;
        }
        header_bytes.extend_from_slice(&line);
        if header_bytes.len() > MAX_HEADER {
            return Err(std::io::Error::new(
                std::io::ErrorKind::InvalidData,
                "headers too large",
            ));
        }
        if header_bytes.ends_with(b"\r\n\r\n") || header_bytes.ends_with(b"\n\n") {
            break;
        }
    }
    let header_text = String::from_utf8_lossy(&header_bytes);
    let mut lines = header_text.split('\n');
    let request_line = lines.next().unwrap_or("").trim_end_matches('\r');
    let mut parts = request_line.split_whitespace();
    let method = parts.next().unwrap_or("").to_string();
    let target = parts.next().unwrap_or("/").to_string();
    let (raw_path, raw_query) = match target.split_once('?') {
        Some((p, q)) => (p, q),
        None => (target.as_str(), ""),
    };
    let path = percent_decode(raw_path);
    if path.contains('\0') {
        return Err(std::io::Error::new(std::io::ErrorKind::InvalidData, "bad path"));
    }
    let mut headers = HashMap::new();
    for line in lines {
        let line = line.trim_end_matches('\r');
        if line.is_empty() {
            break;
        }
        if let Some((k, v)) = line.split_once(':') {
            headers.insert(k.trim().to_ascii_lowercase(), v.trim().to_string());
        }
    }
    let len = header(&headers, "content-length")
        .and_then(|s| s.parse::<usize>().ok())
        .unwrap_or(0);
    if len > MAX_BODY {
        return Err(std::io::Error::new(
            std::io::ErrorKind::InvalidData,
            "body too large",
        ));
    }
    let mut body = vec![0u8; len];
    if len > 0 {
        reader.read_exact(&mut body)?;
    }
    Ok(Request {
        method,
        path,
        query: parse_query(raw_query),
        headers,
        body,
    })
}

fn parse_query(raw: &str) -> HashMap<String, String> {
    let mut out = HashMap::new();
    if raw.is_empty() {
        return out;
    }
    for pair in raw.split('&') {
        let (k, v) = pair.split_once('=').unwrap_or((pair, ""));
        out.insert(percent_decode(k), percent_decode(v));
    }
    out
}

pub(crate) fn write_response(stream: &mut TcpStream, resp: &Response) -> std::io::Result<()> {
    let mut head = format!("HTTP/1.1 {} {}\r\n", resp.status, resp.reason);
    let mut saw_len = false;
    let mut saw_conn = false;
    for (k, v) in &resp.headers {
        if k.eq_ignore_ascii_case("Content-Length") {
            saw_len = true;
        }
        if k.eq_ignore_ascii_case("Connection") {
            saw_conn = true;
        }
        head.push_str(k);
        head.push_str(": ");
        head.push_str(v);
        head.push_str("\r\n");
    }
    if !saw_len {
        head.push_str(&format!("Content-Length: {}\r\n", resp.body.len()));
    }
    if !saw_conn {
        head.push_str("Connection: close\r\n");
    }
    head.push_str("\r\n");
    stream.write_all(head.as_bytes())?;
    stream.write_all(&resp.body)?;
    stream.flush()
}
