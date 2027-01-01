// SPDX-License-Identifier: Apache-2.0
//! Four-thread headless ACP supervisor: stdin, stdout spool, stderr ring, ctl/watchdog.

use std::fmt;
use std::fs;
use std::io::{self, BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{self, RecvTimeoutError, Sender};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use serde_json::{json, Value};

use crate::client::{fallback_sock, serve_run_sockets};
use crate::events::{now_ms, EventSpoolWriter};
use crate::ledger::Ledger;
use crate::manifest::{sha256_hex, write_exit_code, write_manifest, RunManifest};
use crate::protocol::{
    encode_ndjson_line, parse_inbound_line, ExecMode, InboundFrame, OutboundFrame, PromptParams,
    RpcId, SessionNewParams,
};
use crate::sock::{check_run_id, run_sock_path, CTL_SOCK_NAME, TCTL_SOCK_NAME};
use crate::stderr_ring::StderrRing;
use crate::watchdog::Watchdog;

const EMPTY_TURN_LIMIT: u32 = 8;
const POLL: Duration = Duration::from_millis(15);

#[derive(Debug, Clone)]
pub struct SupervisorConfig {
    pub run_dir: PathBuf,
    pub run_id: String,
    pub mode: ExecMode,
    pub idle_timeout: Duration,
    pub wall_timeout: Duration,
    pub engine_cmd: Vec<String>,
}

#[derive(Debug)]
pub enum SupervisorError {
    Io(io::Error),
    Msg(String),
}

impl fmt::Display for SupervisorError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Io(e) => write!(f, "{e}"),
            Self::Msg(m) => write!(f, "{m}"),
        }
    }
}
impl std::error::Error for SupervisorError {}
impl From<io::Error> for SupervisorError {
    fn from(value: io::Error) -> Self {
        Self::Io(value)
    }
}
impl From<crate::protocol::ProtocolError> for SupervisorError {
    fn from(value: crate::protocol::ProtocolError) -> Self {
        Self::Msg(value.to_string())
    }
}

pub(crate) struct Shared {
    pub(crate) session_id: Mutex<Option<String>>,
    pub(crate) pending_perm: Mutex<Option<RpcId>>,
    pub(crate) pending_elicit: Mutex<Option<RpcId>>,
    next_id: AtomicU64,
    stdin_tx: Mutex<Option<Sender<OutboundFrame>>>,
    pub(crate) prompt_done: AtomicBool,
    pub(crate) cancelled: AtomicBool,
    pub(crate) stop: AtomicBool,
    pub(crate) kill: AtomicBool,
    ledger: Mutex<Ledger>,
    pub(crate) watchdog: Mutex<Watchdog>,
    pub(crate) events: Mutex<EventSpoolWriter>,
    saw_agent_text: AtomicBool,
}

impl Shared {
    pub(crate) fn send_stdin(&self, frame: OutboundFrame) -> Result<(), SupervisorError> {
        let guard = lock(&self.stdin_tx);
        let Some(tx) = guard.as_ref() else {
            return Err(SupervisorError::Msg("stdin closed".into()));
        };
        tx.send(frame)
            .map_err(|_| SupervisorError::Msg("stdin writer gone".into()))
    }
    fn alloc_id(&self) -> u64 {
        self.next_id.fetch_add(1, Ordering::SeqCst)
    }
}

pub(crate) fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

pub fn run_supervisor(cfg: SupervisorConfig) -> Result<i32, SupervisorError> {
    check_run_id(&cfg.run_id).map_err(|e| SupervisorError::Msg(e.to_string()))?;
    if cfg.engine_cmd.is_empty() {
        return Err(SupervisorError::Msg("engine command required".into()));
    }
    fs::create_dir_all(&cfg.run_dir)?;
    let started_at_ms = now_ms();
    let spool = EventSpoolWriter::create(cfg.run_dir.join("events.jsonl"))?;
    let (stdin_tx, stdin_rx) = mpsc::channel::<OutboundFrame>();
    let (resp_tx, resp_rx) = mpsc::channel::<InboundFrame>();
    let shared = Arc::new(Shared {
        session_id: Mutex::new(None),
        pending_perm: Mutex::new(None),
        pending_elicit: Mutex::new(None),
        next_id: AtomicU64::new(1),
        stdin_tx: Mutex::new(Some(stdin_tx)),
        prompt_done: AtomicBool::new(false),
        cancelled: AtomicBool::new(false),
        stop: AtomicBool::new(false),
        kill: AtomicBool::new(false),
        ledger: Mutex::new(Ledger::new()),
        watchdog: Mutex::new(Watchdog::new(
            cfg.wall_timeout,
            cfg.idle_timeout,
            EMPTY_TURN_LIMIT,
        )),
        events: Mutex::new(spool),
        saw_agent_text: AtomicBool::new(false),
    });

    let mut child = Command::new(&cfg.engine_cmd[0])
        .args(&cfg.engine_cmd[1..])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .current_dir(&cfg.run_dir)
        .spawn()?;
    let stdin = child
        .stdin
        .take()
        .ok_or_else(|| SupervisorError::Msg("child stdin missing".into()))?;
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| SupervisorError::Msg("child stdout missing".into()))?;
    let stderr = child
        .stderr
        .take()
        .ok_or_else(|| SupervisorError::Msg("child stderr missing".into()))?;

    let mut stderr_ring = StderrRing::spawn(stderr);
    let stdout_shared = Arc::clone(&shared);
    let stdout_join = thread::spawn(move || drain_stdout(stdout, stdout_shared, resp_tx));
    let stdin_join = thread::spawn(move || write_stdin(stdin, stdin_rx));
    let ctl_shared = Arc::clone(&shared);
    let ctl_dir = cfg.run_dir.clone();
    let ctl_id = cfg.run_id.clone();
    let ctl_join = thread::spawn(move || {
        serve_run_sockets(&ctl_dir, &ctl_id, &ctl_shared);
    });

    let handshake = handshake(&cfg, &shared, &resp_rx);
    if handshake.is_err() {
        shared.kill.store(true, Ordering::SeqCst);
    }
    let mut child_code = wait_run(&cfg, &shared, &mut child, handshake.is_ok());
    shared.stop.store(true, Ordering::SeqCst);
    *lock(&shared.stdin_tx) = None;
    let _ = stdin_join.join();
    if child.try_wait()?.is_none() {
        let _ = child.kill();
        let _ = child.wait();
    }
    let _ = stdout_join.join();
    let _ = ctl_join.join();
    stderr_ring.join();
    let _ = stderr_ring.snapshot();
    if handshake.is_err() && child_code == 0 {
        child_code = 1;
    }
    finalize(&cfg, &shared, started_at_ms, child_code)?;
    handshake?;
    Ok(child_code)
}

fn write_stdin(mut stdin: std::process::ChildStdin, rx: mpsc::Receiver<OutboundFrame>) {
    while let Ok(frame) = rx.recv() {
        let Ok(line) = encode_ndjson_line(&frame) else {
            continue;
        };
        if stdin.write_all(line.as_bytes()).is_err() || stdin.flush().is_err() {
            break;
        }
    }
}

fn drain_stdout(
    stdout: std::process::ChildStdout,
    shared: Arc<Shared>,
    resp_tx: Sender<InboundFrame>,
) {
    let mut reader = BufReader::new(stdout);
    let mut buf = Vec::new();
    loop {
        buf.clear();
        match reader.read_until(b'\n', &mut buf) {
            Ok(0) => break,
            Ok(_) => {}
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(_) => break,
        }
        let ended = buf.last() == Some(&b'\n');
        if ended {
            buf.pop();
            if buf.last() == Some(&b'\r') {
                buf.pop();
            }
        }
        if buf.iter().all(u8::is_ascii_whitespace) {
            if !ended {
                break;
            }
            continue;
        }
        let line = String::from_utf8_lossy(&buf).into_owned();
        match parse_inbound_line(&line) {
            Ok(None) => lock(&shared.watchdog).note_progress(),
            Ok(Some(frame)) => ingest_frame(&shared, &resp_tx, frame),
            Err(_) => {
                let kind = if ended { "parse_error" } else { "TruncatedTail" };
                let _ = lock(&shared.events).append_now(kind, json!({"raw": line}));
                if !ended {
                    break;
                }
            }
        }
        if !ended {
            break;
        }
    }
}

fn ingest_frame(shared: &Shared, resp_tx: &Sender<InboundFrame>, frame: InboundFrame) {
    let kind = frame
        .method
        .clone()
        .unwrap_or_else(|| "response".to_string());
    if let Ok(payload) = serde_json::to_value(&frame) {
        let _ = lock(&shared.events).append_now(&kind, payload);
    }
    lock(&shared.ledger).observe_inbound(&frame);
    lock(&shared.watchdog).note_progress();
    if frame
        .params
        .as_ref()
        .and_then(|p| p.pointer("/update/content/text"))
        .and_then(Value::as_str)
        .is_some_and(|t| !t.is_empty())
    {
        shared.saw_agent_text.store(true, Ordering::SeqCst);
    }
    if frame.permission_request().is_some() {
        *lock(&shared.pending_perm) = frame.id.clone();
    }
    if frame.elicitation_request().is_some() {
        *lock(&shared.pending_elicit) = frame.id.clone();
    }
    if let Some(sid) = frame
        .result
        .as_ref()
        .and_then(|r| r.get("sessionId"))
        .and_then(Value::as_str)
    {
        *lock(&shared.session_id) = Some(sid.to_string());
    }
    if frame.stop_reason() == Some("end_turn") {
        let empty = !shared.saw_agent_text.swap(false, Ordering::SeqCst);
        lock(&shared.watchdog).note_turn(empty);
        shared.prompt_done.store(true, Ordering::SeqCst);
    }
    if frame.id.is_some() && frame.method.is_none() {
        let _ = resp_tx.send(frame);
    }
}

fn handshake(
    cfg: &SupervisorConfig,
    shared: &Shared,
    resp_rx: &mpsc::Receiver<InboundFrame>,
) -> Result<(), SupervisorError> {
    let init_id = shared.alloc_id();
    shared.send_stdin(OutboundFrame::request(
        init_id,
        "initialize",
        json!({
            "protocolVersion": 1,
            "clientCapabilities": {"fs": {"readTextFile": false, "writeTextFile": false}, "terminal": false},
            "clientInfo": {"name": "acp-exec", "version": "0.1.0"}
        }),
    ))?;
    wait_id(resp_rx, init_id)?;
    let new_id = shared.alloc_id();
    let cwd = fs::canonicalize(&cfg.run_dir).unwrap_or_else(|_| cfg.run_dir.clone());
    let params = SessionNewParams {
        cwd: cwd.to_string_lossy().into_owned(),
        mcp_servers: vec![],
    };
    shared.send_stdin(OutboundFrame::session_new(new_id, &params)?)?;
    let new_resp = wait_id(resp_rx, new_id)?;
    if let Some(sid) = new_resp
        .result
        .as_ref()
        .and_then(|r| r.get("sessionId"))
        .and_then(Value::as_str)
    {
        *lock(&shared.session_id) = Some(sid.to_string());
    }
    send_prompt(shared, &load_prompt(&cfg.run_dir))
}

fn wait_id(
    resp_rx: &mpsc::Receiver<InboundFrame>,
    id: u64,
) -> Result<InboundFrame, SupervisorError> {
    let deadline = Instant::now() + Duration::from_secs(15);
    loop {
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err(SupervisorError::Msg(format!("timeout waiting for id {id}")));
        }
        match resp_rx.recv_timeout(left) {
            Ok(frame) if frame.id == Some(RpcId::Num(id)) && frame.error.is_none() => {
                return Ok(frame);
            }
            Ok(frame) if frame.id == Some(RpcId::Num(id)) => {
                return Err(SupervisorError::Msg(format!("rpc error for id {id}")));
            }
            Ok(_) => continue,
            Err(RecvTimeoutError::Timeout) => {
                return Err(SupervisorError::Msg(format!("timeout waiting for id {id}")));
            }
            Err(RecvTimeoutError::Disconnected) => {
                return Err(SupervisorError::Msg(
                    "stdout closed during handshake".into(),
                ));
            }
        }
    }
}

fn load_prompt(run_dir: &Path) -> String {
    fs::read_to_string(run_dir.join("prompt.txt")).unwrap_or_else(|_| "run".into())
}

pub(crate) fn send_prompt(shared: &Shared, text: &str) -> Result<(), SupervisorError> {
    let session_id = lock(&shared.session_id)
        .clone()
        .ok_or_else(|| SupervisorError::Msg("session id missing".into()))?;
    let id = shared.alloc_id();
    shared.prompt_done.store(false, Ordering::SeqCst);
    let params = PromptParams {
        session_id,
        prompt: vec![json!({"type": "text", "text": text})],
    };
    shared.send_stdin(OutboundFrame::prompt(id, &params)?)
}

fn wait_run(cfg: &SupervisorConfig, shared: &Shared, child: &mut Child, handshake_ok: bool) -> i32 {
    let mut done_at: Option<Instant> = None;
    loop {
        if shared.kill.load(Ordering::SeqCst) {
            let _ = child.kill();
        }
        match child.try_wait() {
            Ok(Some(status)) => return status.code().unwrap_or(1),
            Ok(None) => {}
            Err(_) => return 1,
        }
        if handshake_ok {
            if shared.cancelled.load(Ordering::SeqCst) {
                thread::sleep(Duration::from_millis(80));
                if child.try_wait().ok().flatten().is_none() {
                    let _ = child.kill();
                }
            } else if shared.prompt_done.load(Ordering::SeqCst)
                && cfg.mode != ExecMode::Interactive
                && done_at.is_none()
            {
                done_at = Some(Instant::now());
            }
        }
        if done_at.is_some_and(|t| t.elapsed() > Duration::from_millis(250)) {
            *lock(&shared.stdin_tx) = None;
        }
        if done_at.is_some_and(|t| t.elapsed() > Duration::from_secs(2)) {
            let _ = child.kill();
        }
        thread::sleep(POLL);
    }
}

fn cleanup_socks(cfg: &SupervisorConfig) {
    for name in [CTL_SOCK_NAME, TCTL_SOCK_NAME] {
        let _ = fs::remove_file(cfg.run_dir.join(name));
        if let Ok(path) = run_sock_path(&cfg.run_dir, &cfg.run_id, name) {
            let _ = fs::remove_file(path);
        }
        let _ = fs::remove_file(fallback_sock(&cfg.run_id, name));
    }
}

fn finalize(
    cfg: &SupervisorConfig,
    shared: &Shared,
    started_at_ms: u64,
    exit_code: i32,
) -> Result<(), SupervisorError> {
    lock(&shared.ledger)
        .clone()
        .write_atomic(cfg.run_dir.join("ledger.json"))?;
    let events = fs::read(cfg.run_dir.join("events.jsonl")).unwrap_or_default();
    let engine = Path::new(&cfg.engine_cmd[0])
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("engine")
        .to_string();
    write_manifest(
        &cfg.run_dir,
        &RunManifest {
            run_id: cfg.run_id.clone(),
            engine,
            model: std::env::var("ACP_MODEL").unwrap_or_else(|_| "unknown".into()),
            mode: cfg.mode.as_str().to_string(),
            events_sha256: sha256_hex(&events),
            events_bytes: events.len() as u64,
            total_seq: lock(&shared.events).total_seq(),
            exit_code,
            started_at_ms,
            finished_at_ms: now_ms(),
        },
    )?;
    write_exit_code(&cfg.run_dir, exit_code)?;
    cleanup_socks(cfg);
    Ok(())
}
