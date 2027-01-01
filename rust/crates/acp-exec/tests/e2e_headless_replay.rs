// SPDX-License-Identifier: Apache-2.0
//! Headless acp-exec replay: mock ACP child, steer/permission, cancel, manifest.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

use acp_exec::client::{CtlClient, RunPhase, RunReader};
use acp_exec::manifest::verify_manifest;
use serde_json::Value;
use tempfile::TempDir;

const RUN_ID: &str = "r_0123456789abcdef";

fn bin() -> &'static str {
    env!("CARGO_BIN_EXE_acp-exec")
}

fn write_mock(dir: &Path, hang: bool) -> PathBuf {
    let path = dir.join("mock_acp.py");
    let hang_flag = if hang { "True" } else { "False" };
    let src = format!(
        r#"#!/usr/bin/env python3
import json, sys
HANG = {hang_flag}
session_id = "sess_e2e"
prompts = 0
perm_ok = False

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

sys.stderr.write("E" * 70000)
sys.stderr.flush()

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    mid = msg.get("id")
    if method == "initialize":
        send({{"jsonrpc":"2.0","id":mid,"result":{{"protocolVersion":1,"agentCapabilities":{{}}}}}})
    elif method == "session/new":
        send({{"jsonrpc":"2.0","id":mid,"result":{{"sessionId": session_id}}}})
    elif method == "session/prompt":
        prompts += 1
        send({{"jsonrpc":"2.0","method":"session/update","params":{{"sessionId":session_id,"update":{{"sessionUpdate":"tool_call","toolCallId":"c1","title":"read"}}}}}})
        send({{"jsonrpc":"2.0","method":"session/update","params":{{"sessionId":session_id,"update":{{"sessionUpdate":"agent_message_chunk","content":{{"type":"text","text":"turn-%d" % prompts}}}}}}}})
        send({{"jsonrpc":"2.0","method":"session/update","_meta":{{"goose":{{"liveTranscript":True}}}},"params":{{"sessionId":session_id,"update":{{"sessionUpdate":"agent_message_chunk","content":{{"type":"text","text":"dup-live"}}}}}}}})
        if HANG:
            continue
        if prompts == 1:
            send({{"jsonrpc":"2.0","id":100,"method":"session/request_permission","params":{{"sessionId":session_id,"options":[{{"optionId":"allow_once","name":"Allow","kind":"allow_once"}}],"toolCall":{{"toolCallId":"c1","title":"read"}}}}}})
        else:
            send({{"jsonrpc":"2.0","method":"session/update","params":{{"sessionId":session_id,"update":{{"sessionUpdate":"usage_update","inputTokens":4,"outputTokens":2,"cost":{{"amount":0.02,"currency":"USD"}}}}}}}})
            send({{"jsonrpc":"2.0","id":mid,"result":{{"stopReason":"end_turn","usage":{{"inputTokens":4,"outputTokens":2}}}}}})
    elif method == "session/cancel":
        sys.exit(0)
    elif mid is not None and "result" in msg:
        perm_ok = True
        send({{"jsonrpc":"2.0","method":"session/update","params":{{"sessionId":session_id,"update":{{"sessionUpdate":"tool_call_update","status":"completed","toolCallId":"c1"}}}}}})
"#
    );
    fs::write(&path, src).expect("write mock");
    path
}

fn spawn_supervisor(run_dir: &Path, mock: &Path) -> Child {
    Command::new(bin())
        .args([
            "--run-dir",
            run_dir.to_str().expect("run dir utf8"),
            "--run-id",
            RUN_ID,
            "--mode",
            "oneshot",
            "--idle-timeout",
            "30",
            "--wall-timeout",
            "45",
            "--",
            "python3",
            mock.to_str().expect("mock utf8"),
        ])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn acp-exec")
}

fn wait_exit(child: &mut Child, timeout: Duration) -> std::process::ExitStatus {
    let start = Instant::now();
    loop {
        if let Some(status) = child.try_wait().expect("try_wait") {
            return status;
        }
        if start.elapsed() > timeout {
            let _ = child.kill();
            panic!("acp-exec timed out");
        }
        thread::sleep(Duration::from_millis(20));
    }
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

fn tmux_pids() -> Vec<u32> {
    let mut out = Vec::new();
    let Ok(entries) = fs::read_dir("/proc") else {
        return out;
    };
    for entry in entries.flatten() {
        let name = entry.file_name();
        let Some(pid) = name.to_str().and_then(|s| s.parse::<u32>().ok()) else {
            continue;
        };
        let comm = fs::read_to_string(entry.path().join("comm")).unwrap_or_default();
        if comm.trim() == "tmux" {
            out.push(pid);
        }
    }
    out
}

#[test]
fn e2e_steer_permission_stderr_manifest() {
    let before = tmux_pids();
    let tmp = TempDir::new().expect("tempdir");
    let run_dir = tmp.path().join(RUN_ID);
    fs::create_dir_all(&run_dir).expect("run dir");
    fs::write(run_dir.join("prompt.txt"), "start tools\n").expect("prompt");
    let mock = write_mock(tmp.path(), false);
    let mut child = spawn_supervisor(&run_dir, &mock);

    wait_event(&run_dir, "session/request_permission", Duration::from_secs(8));
    let mut ctl = CtlClient::connect_retry(&run_dir, Duration::from_secs(3)).expect("ctl");
    let pong = ctl.ping().expect("ping");
    assert_eq!(pong["op"], "pong");
    ctl.reply_permission("allow_once").expect("permission");
    wait_event(&run_dir, "tool_call_update", Duration::from_secs(5));
    ctl.send_steer("continue after tool").expect("steer");

    let status = wait_exit(&mut child, Duration::from_secs(12));
    drop(ctl);
    assert!(status.success(), "acp-exec status {status}");

    let events = fs::read_to_string(run_dir.join("events.jsonl")).expect("events");
    assert!(events.contains("turn-1"), "{events}");
    assert!(events.contains("turn-2"), "{events}");
    assert!(events.contains("tool_call"), "{events}");
    assert!(!events.contains("dup-live"), "goose liveTranscript leaked");
    assert!(run_dir.join("ledger.json").is_file());
    assert!(run_dir.join("exit.code").is_file());
    assert!(!run_dir.join("ctl.sock").exists());
    assert!(!run_dir.join("tctl.sock").exists());

    let manifest = verify_manifest(&run_dir).expect("manifest sha256");
    assert_eq!(manifest.run_id, RUN_ID);
    assert_eq!(manifest.exit_code, 0);
    assert_eq!(manifest.mode, "oneshot");
    let exit_raw = fs::read_to_string(run_dir.join("exit.code")).expect("exit.code");
    assert_eq!(exit_raw.trim(), "0");

    let mut reader = RunReader::open(&run_dir).expect("reader");
    let first = reader.tail().expect("tail");
    assert!(!first.is_empty());
    assert!(reader.tail().expect("second tail").is_empty());
    let st = reader.status().expect("status");
    assert_eq!(st.phase, RunPhase::Finished);
    assert_eq!(st.exit_code, Some(0));
    assert_eq!(st.manifest_ok, Some(true));
    let window = reader.live_window(8).expect("window");
    assert!(window.contains("Finished") || window.contains("run "), "{window}");
    assert!(window.contains("turn-2") || window.contains("end_turn"), "{window}");

    let after = tmux_pids();
    for pid in after {
        assert!(before.contains(&pid), "new tmux pid {pid}");
    }
}

#[test]
fn e2e_cancel_mid_run() {
    let tmp = TempDir::new().expect("tempdir");
    let run_dir = tmp.path().join(RUN_ID);
    fs::create_dir_all(&run_dir).expect("run dir");
    fs::write(run_dir.join("prompt.txt"), "hang please\n").expect("prompt");
    let mock = write_mock(tmp.path(), true);
    let mut child = spawn_supervisor(&run_dir, &mock);

    wait_event(&run_dir, "turn-1", Duration::from_secs(8));
    let mut ctl = CtlClient::connect_retry(&run_dir, Duration::from_secs(3)).expect("ctl");
    ctl.ping().expect("ping");
    ctl.cancel().expect("cancel");

    let _status = wait_exit(&mut child, Duration::from_secs(12));
    drop(ctl);
    assert!(run_dir.join("exit.code").is_file());
    assert!(run_dir.join("manifest.json").is_file());
    let manifest = verify_manifest(&run_dir).expect("manifest after cancel");
    assert_eq!(manifest.run_id, RUN_ID);
    let events = fs::read_to_string(run_dir.join("events.jsonl")).expect("events");
    assert!(events.contains("turn-1"), "{events}");
    let parsed: Vec<Value> = events
        .lines()
        .filter(|l| !l.is_empty())
        .map(|l| serde_json::from_str(l).expect("event json"))
        .collect();
    assert!(!parsed.is_empty());
    assert!(tmux_pids().iter().all(|pid| {
        fs::read_to_string(format!("/proc/{pid}/cmdline"))
            .unwrap_or_default()
            .contains("tmux")
    }));
}
