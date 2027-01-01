// SPDX-License-Identifier: Apache-2.0
//! Synchronous RunReader and CtlClient APIs for arouter, astore, and afleet.

use std::fmt;
use std::io::{self, Read};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::{Path, PathBuf};
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

use serde_json::{json, Value};

use crate::events::{EventCursorReader, EventRecord};
use crate::manifest::{read_exit_code, verify_manifest, ManifestError, RunManifest};
use crate::protocol::{OutboundFrame, RpcId};
use crate::sock::{
    bind_sock, check_run_id, contains_allow_always, handle_tctl, run_sock_path, strip_allow_always,
    write_frame, SockClient, SockError, TctlStore, CTL_SOCK_NAME, TCTL_SOCK_NAME,
};
use crate::supervisor::{lock, send_prompt, Shared, SupervisorError};

#[derive(Debug)]
pub enum CtlError {
    Sock(SockError),
    Rejected(String),
}

impl fmt::Display for CtlError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Sock(e) => write!(f, "{e}"),
            Self::Rejected(m) => write!(f, "ctl rejected: {m}"),
        }
    }
}

impl std::error::Error for CtlError {}

impl From<SockError> for CtlError {
    fn from(value: SockError) -> Self {
        Self::Sock(value)
    }
}

pub(crate) fn fallback_sock(run_id: &str, name: &str) -> PathBuf {
    PathBuf::from("/tmp").join(format!("acp-exec-{run_id}-{name}"))
}

pub(crate) fn resolve_run_sock(run_dir: &Path, run_id: &str, name: &str) -> PathBuf {
    run_sock_path(run_dir, run_id, name).unwrap_or_else(|_| fallback_sock(run_id, name))
}

fn connect_ctl(run_dir: &Path) -> Result<SockClient, SockError> {
    match SockClient::connect(&run_dir.join(CTL_SOCK_NAME)) {
        Ok(client) => Ok(client),
        Err(err) => run_dir
            .file_name()
            .and_then(|s| s.to_str())
            .filter(|id| check_run_id(id).is_ok())
            .and_then(|id| SockClient::connect(&fallback_sock(id, CTL_SOCK_NAME)).ok())
            .ok_or(err),
    }
}

/// NDJSON client for a live run's `ctl.sock`.
pub struct CtlClient {
    inner: SockClient,
}

impl CtlClient {
    pub fn connect(run_dir: impl AsRef<Path>) -> Result<Self, CtlError> {
        Ok(Self {
            inner: connect_ctl(run_dir.as_ref())?,
        })
    }

    pub fn connect_retry(run_dir: impl AsRef<Path>, timeout: Duration) -> Result<Self, CtlError> {
        let dir = run_dir.as_ref();
        let deadline = Instant::now() + timeout;
        loop {
            match Self::connect(dir) {
                Ok(client) => return Ok(client),
                Err(err) => {
                    if Instant::now() >= deadline {
                        return Err(err);
                    }
                    thread::sleep(Duration::from_millis(20));
                }
            }
        }
    }

    fn call(&mut self, req: Value) -> Result<Value, CtlError> {
        let resp = self.inner.call(&req)?;
        if resp.get("ok").and_then(Value::as_bool) == Some(true) {
            Ok(resp)
        } else {
            let err = resp
                .get("error")
                .and_then(Value::as_str)
                .unwrap_or("ctl_failed");
            Err(CtlError::Rejected(err.to_string()))
        }
    }

    pub fn ping(&mut self) -> Result<Value, CtlError> {
        self.call(json!({"op": "ping"}))
    }

    pub fn send_steer(&mut self, text: &str) -> Result<Value, CtlError> {
        self.call(json!({"op": "steer", "text": text}))
    }

    pub fn reply_permission(&mut self, option_id: &str) -> Result<Value, CtlError> {
        self.call(json!({
            "op": "permission_reply",
            "optionId": option_id,
            "decision": option_id
        }))
    }

    pub fn reply_elicitation(&mut self, value: Value) -> Result<Value, CtlError> {
        self.call(json!({"op": "elicitation_reply", "value": value}))
    }

    pub fn cancel(&mut self) -> Result<Value, CtlError> {
        self.call(json!({"op": "cancel"}))
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RunPhase {
    Running,
    Finished,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RunStatus {
    pub run_id: String,
    pub phase: RunPhase,
    pub exit_code: Option<i32>,
    pub total_seq: u64,
    pub manifest_ok: Option<bool>,
}

/// Cursor over `events.jsonl` plus `exit.code` / `manifest.json` inspection.
pub struct RunReader {
    dir: PathBuf,
    cursor: Option<EventCursorReader>,
    last_seq: u64,
}

impl RunReader {
    pub fn open(run_dir: impl AsRef<Path>) -> io::Result<Self> {
        let dir = run_dir.as_ref().to_path_buf();
        if !dir.is_dir() {
            return Err(io::Error::new(io::ErrorKind::NotFound, "run dir missing"));
        }
        let mut reader = Self { dir, cursor: None, last_seq: 0 };
        reader.ensure_cursor()?;
        Ok(reader)
    }

    fn events_path(&self) -> PathBuf {
        self.dir.join("events.jsonl")
    }

    fn ensure_cursor(&mut self) -> io::Result<()> {
        if self.cursor.is_none() && self.events_path().is_file() {
            self.cursor = Some(EventCursorReader::open(self.events_path())?);
        }
        Ok(())
    }

    pub fn tail(&mut self) -> io::Result<Vec<EventRecord>> {
        self.ensure_cursor()?;
        let Some(cursor) = self.cursor.as_mut() else {
            return Ok(Vec::new());
        };
        let recs = cursor.tail()?;
        if let Some(last) = recs.last() {
            self.last_seq = last.seq;
        }
        Ok(recs)
    }

    pub fn seq_cursor(&self) -> u64 {
        self.cursor
            .as_ref()
            .map(EventCursorReader::seq_cursor)
            .unwrap_or(self.last_seq)
    }

    pub fn exit_code(&self) -> Result<Option<i32>, ManifestError> {
        if !self.dir.join("exit.code").is_file() {
            return Ok(None);
        }
        Ok(Some(read_exit_code(&self.dir)?))
    }

    pub fn manifest(&self) -> Result<RunManifest, ManifestError> {
        verify_manifest(&self.dir)
    }

    pub fn status(&mut self) -> io::Result<RunStatus> {
        let _ = self.tail()?;
        let exit_code = self.exit_code().ok().flatten();
        let phase = if exit_code.is_some() {
            RunPhase::Finished
        } else {
            RunPhase::Running
        };
        let (run_id, manifest_ok) = match self.manifest() {
            Ok(m) => (m.run_id, Some(true)),
            Err(_) if self.dir.join("manifest.json").is_file() => {
                (dir_run_id(&self.dir), Some(false))
            }
            Err(_) => (dir_run_id(&self.dir), None),
        };
        Ok(RunStatus {
            run_id,
            phase,
            exit_code,
            total_seq: self.seq_cursor(),
            manifest_ok,
        })
    }

    pub fn live_window(&mut self, max_lines: usize) -> io::Result<String> {
        let status = self.status()?;
        let events = read_all_events(&self.events_path())?;
        let start = events.len().saturating_sub(max_lines.max(1));
        let mut out = format!(
            "run {} {:?} seq={} exit={}\n",
            status.run_id,
            status.phase,
            status.total_seq,
            status
                .exit_code
                .map(|c| c.to_string())
                .unwrap_or_else(|| "-".into())
        );
        for rec in &events[start..] {
            out.push_str(&render_event(rec));
            out.push('\n');
        }
        Ok(out)
    }
}

fn dir_run_id(dir: &Path) -> String {
    dir.file_name().and_then(|s| s.to_str()).unwrap_or("unknown").to_string()
}

fn read_all_events(path: &Path) -> io::Result<Vec<EventRecord>> {
    if !path.is_file() {
        return Ok(Vec::new());
    }
    let mut cursor = EventCursorReader::open(path)?;
    cursor.tail()
}

fn render_event(rec: &EventRecord) -> String {
    let text = event_text(&rec.payload);
    if text.is_empty() {
        format!("[{}] {}", rec.seq, rec.kind)
    } else {
        format!("[{}] {} {}", rec.seq, rec.kind, text)
    }
}

fn event_text(payload: &Value) -> String {
    if let Some(text) = payload
        .pointer("/params/update/content/text")
        .and_then(Value::as_str)
    {
        return text.to_string();
    }
    if let Some(reason) = payload.pointer("/result/stopReason").and_then(Value::as_str) {
        return reason.to_string();
    }
    if let Some(method) = payload.get("method").and_then(Value::as_str) {
        return method.to_string();
    }
    String::new()
}

struct LiveConn {
    stream: UnixStream,
    buf: Vec<u8>,
}

pub(crate) fn serve_run_sockets(run_dir: &Path, run_id: &str, shared: &Arc<Shared>) {
    let ctl_path = resolve_run_sock(run_dir, run_id, CTL_SOCK_NAME);
    let tctl_path = resolve_run_sock(run_dir, run_id, TCTL_SOCK_NAME);
    let Ok(ctl) = bind_sock(&ctl_path) else {
        return;
    };
    let Ok(tctl) = bind_sock(&tctl_path) else {
        return;
    };
    let _ = ctl.set_nonblocking(true);
    let _ = tctl.set_nonblocking(true);
    let mut store = TctlStore::default();
    let mut ctl_conns = Vec::new();
    let mut tctl_conns = Vec::new();
    while !shared.stop.load(Ordering::SeqCst) {
        if let Some(reason) = lock(&shared.watchdog).poll() {
            let _ = lock(&shared.events).append_now("watchdog", json!({"reason": reason.as_str()}));
            shared.kill.store(true, Ordering::SeqCst);
            shared.stop.store(true, Ordering::SeqCst);
            break;
        }
        accept_conns(&ctl, &mut ctl_conns);
        accept_conns(&tctl, &mut tctl_conns);
        poll_conns(&mut ctl_conns, |req| handle_live_ctl(shared, req));
        poll_conns(&mut tctl_conns, |req| handle_tctl(&mut store, req));
        thread::sleep(Duration::from_millis(15));
    }
}

fn accept_conns(listener: &UnixListener, conns: &mut Vec<LiveConn>) {
    loop {
        match listener.accept() {
            Ok((stream, _)) => {
                let _ = stream.set_nonblocking(true);
                conns.push(LiveConn { stream, buf: Vec::new() });
            }
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => break,
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(_) => break,
        }
    }
}

fn poll_conns(conns: &mut Vec<LiveConn>, mut on_req: impl FnMut(Value) -> Value) {
    conns.retain_mut(|conn| poll_conn(conn, &mut on_req));
}

fn poll_conn(conn: &mut LiveConn, on_req: &mut impl FnMut(Value) -> Value) -> bool {
    let mut tmp = [0u8; 4096];
    loop {
        match conn.stream.read(&mut tmp) {
            Ok(0) => return false,
            Ok(n) => conn.buf.extend_from_slice(&tmp[..n]),
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => break,
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(_) => return false,
        }
    }
    while let Some(pos) = conn.buf.iter().position(|&b| b == b'\n') {
        let line: Vec<u8> = conn.buf.drain(..=pos).collect();
        let text = String::from_utf8_lossy(&line);
        let trimmed = text.trim();
        if trimmed.is_empty() {
            continue;
        }
        let resp = match serde_json::from_str::<Value>(trimmed) {
            Ok(req) => on_req(req),
            Err(_) => json!({"ok": false, "error": "invalid_json"}),
        };
        if !write_resp(&mut conn.stream, &resp) {
            return false;
        }
    }
    true
}

fn write_resp(stream: &mut UnixStream, resp: &Value) -> bool {
    for _ in 0..40 {
        match write_frame(stream, resp) {
            Ok(()) => return true,
            Err(SockError::Io(e)) if e.kind() == io::ErrorKind::WouldBlock => {
                thread::sleep(Duration::from_millis(2));
            }
            Err(_) => return false,
        }
    }
    false
}

fn handle_live_ctl(shared: &Shared, mut req: Value) -> Value {
    let op = req
        .get("op")
        .or_else(|| req.get("cmd"))
        .or_else(|| req.get("action"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    match op.as_str() {
        "ping" => json!({"ok": true, "op": "pong"}),
        "prompt" | "steer" => {
            let text = req.get("text").and_then(Value::as_str).unwrap_or("");
            match send_prompt(shared, text) {
                Ok(()) => json!({"ok": true, "op": op}),
                Err(err) => json!({"ok": false, "error": err.to_string()}),
            }
        }
        "cancel" => {
            if let Some(session_id) = lock(&shared.session_id).clone() {
                let _ = shared.send_stdin(OutboundFrame {
                    jsonrpc: "2.0".into(),
                    id: None,
                    method: Some("session/cancel".into()),
                    params: Some(json!({"sessionId": session_id})),
                    result: None,
                    error: None,
                });
            }
            shared.cancelled.store(true, Ordering::SeqCst);
            json!({"ok": true, "op": "cancel"})
        }
        "permission_reply" => {
            let stripped = strip_allow_always(&mut req);
            if contains_allow_always(&req) {
                return json!({"ok": false, "error": "allow_always_forbidden"});
            }
            match reply_pending(shared, &shared.pending_perm, permission_result(&req)) {
                Ok(()) => json!({"ok": true, "op": "permission_reply", "stripped": stripped > 0}),
                Err(err) => json!({"ok": false, "error": err.to_string()}),
            }
        }
        "elicitation_reply" => {
            let value = req
                .get("value")
                .cloned()
                .unwrap_or(json!({"action": "cancel"}));
            let result = if value.get("action").is_some() {
                value
            } else {
                json!({"action": "accept", "content": value})
            };
            match reply_pending(shared, &shared.pending_elicit, result) {
                Ok(()) => json!({"ok": true, "op": "elicitation_reply"}),
                Err(err) => json!({"ok": false, "error": err.to_string()}),
            }
        }
        other => json!({"ok": false, "error": "unknown_op", "op": other}),
    }
}

fn permission_result(req: &Value) -> Value {
    if let Some(outcome) = req.get("outcome") {
        return json!({"outcome": outcome});
    }
    if let Some(payload) = req.get("payload") {
        if payload.get("outcome").is_some() {
            return payload.clone();
        }
    }
    let option = req
        .get("optionId")
        .or_else(|| req.get("decision"))
        .and_then(Value::as_str)
        .unwrap_or("allow_once");
    json!({"outcome": {"outcome": "selected", "optionId": option}})
}

fn reply_pending(
    shared: &Shared,
    slot: &std::sync::Mutex<Option<RpcId>>,
    result: Value,
) -> Result<(), SupervisorError> {
    let id = lock(slot)
        .take()
        .ok_or_else(|| SupervisorError::Msg("no pending request".into()))?;
    shared.send_stdin(OutboundFrame {
        jsonrpc: "2.0".into(),
        id: Some(id),
        method: None,
        params: None,
        result: Some(result),
        error: None,
    })
}
