//! End-to-end acp-exec Run spool listing, live tail, integrity, and CtlClient control.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, MutexGuard};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use acp_exec::protocol::ExecMode;
use acp_exec::{run_supervisor, SupervisorConfig, SupervisorError};
use astore::acp_runs::{
    cancel_acp_run, inspect_acp_run, list_acp_runs, live_acp_tail, ping_acp_run, steer_acp_run,
    verify_acp_run, AcpRunState,
};
use serde_json::json;
use tempfile::TempDir;

const RUN_ID: &str = "r_0123456789abcdef";

static ENV_LOCK: Mutex<()> = Mutex::new(());

fn env_guard() -> MutexGuard<'static, ()> {
    ENV_LOCK.lock().unwrap_or_else(|err| err.into_inner())
}

struct EnvRestore {
    key: &'static str,
    prev: Option<String>,
}

impl EnvRestore {
    fn set(key: &'static str, value: &Path) -> Self {
        let prev = std::env::var(key).ok();
        std::env::set_var(key, value);
        Self { key, prev }
    }
}

impl Drop for EnvRestore {
    fn drop(&mut self) {
        match &self.prev {
            Some(v) => std::env::set_var(self.key, v),
            None => std::env::remove_var(self.key),
        }
    }
}

fn write_mock(dir: &Path) -> PathBuf {
    let path = dir.join("mock_acp.py");
    let src = r#"#!/usr/bin/env python3
import json, sys
session_id = "sess_e2e"
prompts = 0

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    mid = msg.get("id")
    if method == "initialize":
        send({"jsonrpc":"2.0","id":mid,"result":{"protocolVersion":1,"agentCapabilities":{}}})
    elif method == "session/new":
        send({"jsonrpc":"2.0","id":mid,"result":{"sessionId": session_id}})
    elif method == "session/prompt":
        prompts += 1
        send({"jsonrpc":"2.0","method":"session/update","params":{"sessionId":session_id,"update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"turn-%d" % prompts}}}})
        send({"jsonrpc":"2.0","method":"session/update","params":{"sessionId":session_id,"update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"assistant reasoning\n╭──╮\n│ Type a message │\n╰──╯\nCtrl+C interrupt"}}}})
    elif method == "session/cancel":
        sys.exit(0)
"#;
    fs::write(&path, src).expect("write mock");
    path
}

fn wait_event(run_dir: &Path, needle: &str, timeout: Duration) {
    let start = Instant::now();
    loop {
        if let Ok(text) = fs::read_to_string(run_dir.join("events.jsonl")) {
            if text.contains(needle) {
                return;
            }
        }
        if start.elapsed() > timeout {
            let dump = fs::read_to_string(run_dir.join("events.jsonl")).unwrap_or_default();
            panic!("timeout waiting for {needle}: {dump}");
        }
        thread::sleep(Duration::from_millis(20));
    }
}

fn wait_file(path: &Path, timeout: Duration) {
    let start = Instant::now();
    while !path.is_file() {
        if start.elapsed() > timeout {
            panic!("timeout waiting for {}", path.display());
        }
        thread::sleep(Duration::from_millis(20));
    }
}

struct SupervisorGuard {
    handle: Option<JoinHandle<Result<i32, SupervisorError>>>,
    run_dir: PathBuf,
}

impl Drop for SupervisorGuard {
    fn drop(&mut self) {
        if !self.run_dir.join("exit.code").is_file() {
            let _ = cancel_acp_run(RUN_ID);
        }
        if let Some(handle) = self.handle.take() {
            let _ = handle.join();
        }
    }
}

fn spawn_run(run_dir: PathBuf, mock: PathBuf) -> SupervisorGuard {
    let cfg = SupervisorConfig {
        run_dir: run_dir.clone(),
        run_id: RUN_ID.to_string(),
        mode: ExecMode::Oneshot,
        idle_timeout: Duration::from_secs(30),
        wall_timeout: Duration::from_secs(45),
        engine_cmd: vec!["python3".into(), mock.to_string_lossy().into_owned()],
    };
    SupervisorGuard {
        handle: Some(thread::spawn(move || run_supervisor(cfg))),
        run_dir,
    }
}

#[test]
fn acp_run_reader_lists_tails_audits_and_controls() {
    let _g = env_guard();
    let tmp = TempDir::new().expect("tempdir");
    let state = tmp.path().join("state");
    fs::create_dir_all(state.join("runs")).expect("runs");
    fs::create_dir_all(state.join("sessions").join("sess-parent")).expect("session");
    fs::create_dir_all(state.join("tasks").join("task-parent")).expect("task");
    fs::create_dir_all(state.join("artifacts").join("art-parent")).expect("artifact");
    let _restore = EnvRestore::set("ATOOLS_STATE_DIR", &state);

    fs::write(
        state.join("sessions").join("sess-parent").join("meta.json"),
        json!({"id":"sess-parent","run_id": RUN_ID, "task_id":"task-parent","artifact_id":"art-parent"}).to_string(),
    )
    .unwrap();
    fs::write(
        state.join("tasks").join("task-parent").join("meta.json"),
        json!({"id":"task-parent","run_id": RUN_ID, "session_id":"sess-parent"}).to_string(),
    )
    .unwrap();
    fs::write(
        state.join("artifacts").join("art-parent").join("meta.json"),
        json!({"id":"art-parent","run_id": RUN_ID}).to_string(),
    )
    .unwrap();

    let run_dir = state.join("runs").join(RUN_ID);
    fs::create_dir_all(&run_dir).expect("run dir");
    fs::write(run_dir.join("prompt.txt"), "start tools\n").expect("prompt");
    fs::write(
        run_dir.join("meta.json"),
        json!({
            "session_id": "sess-parent",
            "task_id": "task-parent",
            "artifact_id": "art-parent"
        })
        .to_string(),
    )
    .unwrap();

    let mock = write_mock(tmp.path());
    let mut guard = spawn_run(run_dir.clone(), mock);
    wait_event(&run_dir, "turn-1", Duration::from_secs(8));

    let listed = list_acp_runs().expect("list");
    assert_eq!(listed.len(), 1, "{listed:?}");
    assert_eq!(listed[0].run_id, RUN_ID);
    assert_eq!(listed[0].state, AcpRunState::Running);
    assert_eq!(listed[0].parents.session_id.as_deref(), Some("sess-parent"));
    assert_eq!(listed[0].parents.task_id.as_deref(), Some("task-parent"));
    assert_eq!(listed[0].parents.artifact_id.as_deref(), Some("art-parent"));

    let tail = live_acp_tail(RUN_ID, 12).expect("live tail");
    assert!(tail.contains("turn-1"), "{tail}");
    assert!(tail.contains("assistant reasoning"), "{tail}");
    assert!(!tail.to_lowercase().contains("type a message"), "{tail}");
    assert!(!tail.to_lowercase().contains("ctrl+c"), "{tail}");

    let pong = ping_acp_run(RUN_ID).expect("ping");
    assert_eq!(pong["op"], "pong");
    let steered = steer_acp_run(RUN_ID, "continue after tool").expect("steer");
    assert_eq!(steered["ok"], true);
    wait_event(&run_dir, "turn-2", Duration::from_secs(5));

    let live_after = inspect_acp_run(RUN_ID).expect("inspect live");
    assert_eq!(live_after.state, AcpRunState::Running);

    cancel_acp_run(RUN_ID).expect("cancel");
    wait_file(&run_dir.join("manifest.json"), Duration::from_secs(8));
    wait_file(&run_dir.join("exit.code"), Duration::from_secs(8));
    if let Some(handle) = guard.handle.take() {
        let _ = handle.join();
    }

    let manifest = verify_acp_run(RUN_ID).expect("integrity");
    assert_eq!(manifest.run_id, RUN_ID);
    let finished = inspect_acp_run(RUN_ID).expect("inspect finished");
    assert_eq!(finished.state, AcpRunState::Cancelled);
    assert_eq!(finished.manifest_ok, Some(true));
    let listed_done = list_acp_runs().expect("list done");
    assert_eq!(listed_done[0].state, AcpRunState::Cancelled);

    let events_path = run_dir.join("events.jsonl");
    let mut tampered = fs::read(&events_path).expect("events");
    tampered.extend_from_slice(b" \n");
    fs::write(&events_path, tampered).expect("tamper");
    assert!(verify_acp_run(RUN_ID).is_err(), "tampered events must fail SHA-256");
}
