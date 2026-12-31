// SPDX-License-Identifier: Apache-2.0
//! Unix `ctl.sock` / `tctl.sock` framing, Run ID checks, and HumanGate firewall.

use std::error::Error;
use std::fmt;
use std::fs;
use std::io::{self, BufRead, BufReader, Write};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::{json, Map, Value};

/// Compact Run IDs are `r_` plus 16 lowercase hex digits (18 chars).
pub const RUN_ID_LEN: usize = 18;
/// Stay under Linux `SUN_LEN` (108) with a conservative 100-byte cap.
pub const MAX_SOCK_PATH_BYTES: usize = 100;
pub const CTL_SOCK_NAME: &str = "ctl.sock";
pub const TCTL_SOCK_NAME: &str = "tctl.sock";

const CLIENT_IO_TIMEOUT: Duration = Duration::from_secs(5);

#[derive(Debug)]
pub enum SockError {
    Io(io::Error),
    Json(serde_json::Error),
    InvalidRunId,
    PathTooLong { len: usize },
    Protocol(&'static str),
}

impl fmt::Display for SockError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Io(e) => write!(f, "socket io: {e}"),
            Self::Json(e) => write!(f, "socket json: {e}"),
            Self::InvalidRunId => write!(f, "run id must match r_<16 lowercase hex>"),
            Self::PathTooLong { len } => {
                write!(f, "socket path length {len} is not < {MAX_SOCK_PATH_BYTES}")
            }
            Self::Protocol(m) => write!(f, "socket protocol: {m}"),
        }
    }
}

impl Error for SockError {}

impl From<io::Error> for SockError {
    fn from(value: io::Error) -> Self {
        Self::Io(value)
    }
}

impl From<serde_json::Error> for SockError {
    fn from(value: serde_json::Error) -> Self {
        Self::Json(value)
    }
}

pub fn check_run_id(id: &str) -> Result<(), SockError> {
    let bytes = id.as_bytes();
    let hex_ok = bytes.len() == RUN_ID_LEN
        && bytes.starts_with(b"r_")
        && bytes[2..]
            .iter()
            .all(|c| matches!(c, b'0'..=b'9' | b'a'..=b'f'));
    if hex_ok {
        Ok(())
    } else {
        Err(SockError::InvalidRunId)
    }
}

pub fn sock_path_len(path: &Path) -> usize {
    path.as_os_str().as_bytes().len()
}

pub fn check_sock_path(path: &Path) -> Result<(), SockError> {
    let len = sock_path_len(path);
    if len == 0 || len >= MAX_SOCK_PATH_BYTES {
        Err(SockError::PathTooLong { len })
    } else {
        Ok(())
    }
}

pub fn run_sock_path(run_dir: &Path, run_id: &str, name: &str) -> Result<PathBuf, SockError> {
    check_run_id(run_id)?;
    let path = run_dir.join(name);
    check_sock_path(&path)?;
    Ok(path)
}

pub fn bind_sock(path: &Path) -> Result<UnixListener, SockError> {
    check_sock_path(path)?;
    let _ = fs::remove_file(path);
    Ok(UnixListener::bind(path)?)
}

pub fn write_frame(writer: &mut impl Write, value: &Value) -> Result<(), SockError> {
    let mut buf = serde_json::to_vec(value)?;
    buf.push(b'\n');
    writer.write_all(&buf)?;
    writer.flush()?;
    Ok(())
}

pub fn read_frame(reader: &mut impl BufRead) -> Result<Value, SockError> {
    let mut line = String::new();
    let n = reader.read_line(&mut line)?;
    if n == 0 {
        return Err(SockError::Protocol("eof"));
    }
    Ok(serde_json::from_str(line.trim())?)
}

/// NDJSON client for a single Unix control socket.
pub struct SockClient {
    reader: BufReader<UnixStream>,
    writer: UnixStream,
}

impl SockClient {
    pub fn connect(path: &Path) -> Result<Self, SockError> {
        check_sock_path(path)?;
        let writer = UnixStream::connect(path)?;
        writer.set_read_timeout(Some(CLIENT_IO_TIMEOUT))?;
        writer.set_write_timeout(Some(CLIENT_IO_TIMEOUT))?;
        let reader = BufReader::new(writer.try_clone()?);
        Ok(Self { reader, writer })
    }

    pub fn call(&mut self, req: &Value) -> Result<Value, SockError> {
        write_frame(&mut self.writer, req)?;
        read_frame(&mut self.reader)
    }
}

/// Rewrite YOLO `allow_always` grants so HumanGate cannot persist a bypass.
pub fn strip_allow_always(value: &mut Value) -> usize {
    match value {
        Value::String(s) if s == "allow_always" => {
            *s = "allow_once".to_string();
            1
        }
        Value::Array(items) => items.iter_mut().map(strip_allow_always).sum(),
        Value::Object(map) => {
            let mut n = 0;
            if map.remove("allow_always").is_some() {
                n += 1;
            }
            for v in map.values_mut() {
                n += strip_allow_always(v);
            }
            n
        }
        _ => 0,
    }
}

pub fn contains_allow_always(value: &Value) -> bool {
    match value {
        Value::String(s) => s == "allow_always",
        Value::Array(items) => items.iter().any(contains_allow_always),
        Value::Object(map) => {
            map.contains_key("allow_always") || map.values().any(contains_allow_always)
        }
        _ => false,
    }
}

fn op_of(req: &Value) -> &str {
    req.get("op")
        .or_else(|| req.get("cmd"))
        .and_then(Value::as_str)
        .unwrap_or("")
}

fn permission_reply(mut payload: Value) -> Value {
    let stripped = strip_allow_always(&mut payload);
    if contains_allow_always(&payload) {
        json!({"ok": false, "error": "allow_always_forbidden"})
    } else {
        json!({
            "ok": true,
            "op": "permission_reply",
            "stripped": stripped > 0,
            "payload": payload
        })
    }
}

pub fn handle_ctl(req: Value) -> Value {
    match op_of(&req) {
        "ping" => json!({"ok": true, "op": "pong"}),
        "prompt" => json!({"ok": true, "op": "prompt"}),
        "cancel" => json!({"ok": true, "op": "cancel"}),
        "elicitation_reply" => json!({"ok": true, "op": "elicitation_reply"}),
        "permission_reply" => permission_reply(req),
        other => json!({"ok": false, "error": "unknown_op", "op": other}),
    }
}

#[derive(Debug, Clone)]
pub struct TctlStore {
    pub rev: u64,
    pub data: Value,
    pub view: Value,
}

impl Default for TctlStore {
    fn default() -> Self {
        Self {
            rev: 0,
            data: json!({}),
            view: json!({}),
        }
    }
}

fn merge_patch(target: &mut Value, patch: &Value) {
    match patch {
        Value::Object(pmap) => {
            if !target.is_object() {
                *target = Value::Object(Map::new());
            }
            if let Some(obj) = target.as_object_mut() {
                for (k, v) in pmap {
                    if v.is_null() {
                        obj.remove(k);
                    } else {
                        merge_patch(obj.entry(k.clone()).or_insert(Value::Null), v);
                    }
                }
            }
        }
        other => *target = other.clone(),
    }
}

pub fn handle_tctl(store: &mut TctlStore, req: Value) -> Value {
    match op_of(&req) {
        "ask" => json!({"ok": true, "op": "ask", "rev": store.rev, "data": store.data}),
        "view_publish" => {
            if let Some(view) = req.get("view") {
                store.view = view.clone();
            }
            json!({"ok": true, "op": "view_publish", "rev": store.rev, "view": store.view})
        }
        "state_patch" => {
            let Some(expect) = req.get("expect_rev").and_then(Value::as_u64) else {
                return json!({"ok": false, "error": "expect_rev_required", "rev": store.rev});
            };
            if expect != store.rev {
                return json!({"ok": false, "error": "conflict", "rev": store.rev});
            }
            if let Some(patch) = req.get("patch") {
                merge_patch(&mut store.data, patch);
            }
            store.rev = store.rev.saturating_add(1);
            json!({"ok": true, "op": "state_patch", "rev": store.rev, "data": store.data})
        }
        other => json!({"ok": false, "error": "unknown_op", "op": other}),
    }
}

fn serve_frames(
    stream: UnixStream,
    mut on_req: impl FnMut(Value) -> Value,
) -> Result<(), SockError> {
    stream.set_read_timeout(Some(CLIENT_IO_TIMEOUT))?;
    stream.set_write_timeout(Some(CLIENT_IO_TIMEOUT))?;
    let mut reader = BufReader::new(stream.try_clone()?);
    let mut writer = stream;
    loop {
        let mut line = String::new();
        match reader.read_line(&mut line) {
            Ok(0) => break,
            Ok(_) => {}
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e)
                if e.kind() == io::ErrorKind::TimedOut || e.kind() == io::ErrorKind::WouldBlock =>
            {
                break;
            }
            Err(e) => return Err(e.into()),
        }
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let resp = match serde_json::from_str::<Value>(trimmed) {
            Ok(req) => on_req(req),
            Err(_) => json!({"ok": false, "error": "invalid_json"}),
        };
        write_frame(&mut writer, &resp)?;
    }
    Ok(())
}

/// Accept one client on `ctl.sock` and serve NDJSON until disconnect.
pub fn serve_ctl_conn(listener: &UnixListener) -> Result<(), SockError> {
    let (stream, _) = listener.accept()?;
    serve_frames(stream, handle_ctl)
}

/// Accept one client on `tctl.sock` and serve NDJSON until disconnect.
pub fn serve_tctl_conn(listener: &UnixListener, store: &mut TctlStore) -> Result<(), SockError> {
    let (stream, _) = listener.accept()?;
    serve_frames(stream, |req| handle_tctl(store, req))
}
