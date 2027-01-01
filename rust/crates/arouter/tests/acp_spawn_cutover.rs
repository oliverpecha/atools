//! Headless AcpRunLauncher cutover: sentinel scrub, Goose mode env, acp-exec artifacts.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use arouter::acp_launcher::{AcpLaunchRequest, AcpRunLauncher};
use arouter::cli::ExecutionMode;
use arouter::test_lock::env_guard;
use tempfile::TempDir;

const RAW_OPENAI: &str = "sk-raw-openai-cutover";
const RAW_XAI: &str = "xai-raw-cutover";

fn write_mock(dir: &Path, dump: &Path) -> PathBuf {
    let path = dir.join("mock_acp.py");
    let src = format!(
        r#"#!/usr/bin/env python3
import json, sys
dump = {dump:?}
with open("/proc/self/environ", "rb") as fh:
    blob = fh.read()
with open(dump, "wb") as out:
    out.write(blob)
session_id = "sess_cutover"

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
        send({{"jsonrpc":"2.0","id":mid,"result":{{"protocolVersion":1,"agentCapabilities":{{}}}}}})
    elif method == "session/new":
        send({{"jsonrpc":"2.0","id":mid,"result":{{"sessionId": session_id}}}})
    elif method == "session/prompt":
        send({{"jsonrpc":"2.0","method":"session/update","params":{{"sessionId":session_id,"update":{{"sessionUpdate":"agent_message_chunk","content":{{"type":"text","text":"cutover-ok"}}}}}}}})
        send({{"jsonrpc":"2.0","id":mid,"result":{{"stopReason":"end_turn"}}}})
    elif method == "session/cancel":
        sys.exit(0)
"#
    );
    fs::write(&path, src).expect("write mock");
    path
}

fn parse_environ(blob: &[u8]) -> Vec<(String, String)> {
    blob.split(|b| *b == 0)
        .filter(|part| !part.is_empty())
        .filter_map(|part| {
            let text = String::from_utf8_lossy(part);
            text.split_once('=').map(|(k, v)| (k.to_string(), v.to_string()))
        })
        .collect()
}

fn env_map(pairs: &[(String, String)]) -> std::collections::HashMap<String, String> {
    pairs.iter().cloned().collect()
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

fn launch_mode(mode: ExecutionMode, mock: &Path) -> arouter::AcpRunOutcome {
    let mut req = AcpLaunchRequest::new(mode, "goose", "cutover prompt");
    req.engine_argv = vec!["python3".into(), mock.display().to_string()];
    req.provider = "openai".into();
    req.idle_timeout = Duration::from_secs(20);
    req.wall_timeout = Duration::from_secs(30);
    AcpRunLauncher::new(req).launch().expect("launch acp-exec")
}

fn assert_run_artifacts(outcome: &arouter::AcpRunOutcome, state: &Path) {
    assert!(outcome.run_id.starts_with("r_"), "{}", outcome.run_id);
    assert_eq!(outcome.run_id.len(), 18, "{}", outcome.run_id);
    assert!(outcome.run_id[2..].chars().all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase()));
    let expected = state.join("runs").join(&outcome.run_id);
    assert_eq!(outcome.run_dir, expected);
    assert!(outcome.run_dir.join("events.jsonl").is_file());
    assert!(outcome.run_dir.join("manifest.json").is_file());
    assert!(outcome.run_dir.join("exit.code").is_file());
    let events = fs::read_to_string(outcome.run_dir.join("events.jsonl")).expect("events");
    assert!(events.contains("cutover-ok"), "{events}");
    let exit_raw = fs::read_to_string(outcome.run_dir.join("exit.code")).expect("exit.code");
    assert_eq!(exit_raw.trim(), "0");
    assert_eq!(outcome.exit_code, 0);
    let manifest: serde_json::Value =
        serde_json::from_str(&fs::read_to_string(outcome.run_dir.join("manifest.json")).expect("manifest")).expect("json");
    assert_eq!(manifest["run_id"], outcome.run_id);
}

fn assert_child_env(dump: &Path, sentinel: &str) {
    let blob = fs::read(dump).expect("environ dump");
    let text = String::from_utf8_lossy(&blob);
    assert!(!text.contains(RAW_OPENAI), "raw OPENAI_API_KEY leaked");
    assert!(!text.contains(RAW_XAI), "raw XAI_API_KEY leaked");
    let map = env_map(&parse_environ(&blob));
    assert_eq!(map.get("ATOOLS_RUN_SENTINEL").map(String::as_str), Some(sentinel));
    assert!(sentinel.starts_with("r_sent_"), "{sentinel}");
    if let Some(v) = map.get("OPENAI_API_KEY") {
        assert_eq!(v, sentinel);
        assert_ne!(v, RAW_OPENAI);
    }
    if let Some(v) = map.get("XAI_API_KEY") {
        assert_eq!(v, sentinel);
        assert_ne!(v, RAW_XAI);
    }
    let port = std::env::var("LLM_PROXY_PORT").ok().and_then(|s| s.parse().ok()).unwrap_or(18432u16);
    let base = format!("http://127.0.0.1:{port}");
    assert_eq!(map.get("OPENAI_BASE_URL").map(String::as_str), Some(base.as_str()));
}

#[test]
fn acp_spawn_cutover_sentinel_goose_mode_and_artifacts() {
    let _g = env_guard();
    let before = tmux_pids();
    let tmp = TempDir::new().expect("tempdir");
    let state = tmp.path().join("state");
    fs::create_dir_all(&state).unwrap();
    std::env::set_var("ATOOLS_STATE_DIR", &state);
    std::env::set_var("OPENAI_API_KEY", RAW_OPENAI);
    std::env::set_var("XAI_API_KEY", RAW_XAI);
    std::env::remove_var("GOOSE_MODE");
    std::env::remove_var("GOOSE_DISABLE_SESSION_NAMING");

    let dump_one = tmp.path().join("environ.oneshot");
    let mock_one = write_mock(tmp.path(), &dump_one);
    let oneshot = launch_mode(ExecutionMode::Oneshot, &mock_one);
    assert_run_artifacts(&oneshot, &state);
    assert_child_env(&dump_one, &oneshot.sentinel);
    let one_map = env_map(&parse_environ(&fs::read(&dump_one).unwrap()));
    assert_eq!(one_map.get("GOOSE_DISABLE_SESSION_NAMING").map(String::as_str), Some("true"));

    let dump_batch = tmp.path().join("environ.batch");
    let mock_batch = write_mock(tmp.path(), &dump_batch);
    let batch = launch_mode(ExecutionMode::Batch, &mock_batch);
    assert_run_artifacts(&batch, &state);
    assert_child_env(&dump_batch, &batch.sentinel);
    let batch_map = env_map(&parse_environ(&fs::read(&dump_batch).unwrap()));
    assert_eq!(batch_map.get("GOOSE_MODE").map(String::as_str), Some("auto"));

    let launcher = AcpRunLauncher::new(AcpLaunchRequest::new(ExecutionMode::Batch, "goose", "x"));
    let sandbox = launcher.sandbox_engine_argv(&batch.run_id, &batch.sentinel).join(" ");
    assert!(sandbox.contains("TemporaryFileSystem=/var/lib/atools:ro"), "{sandbox}");
    assert!(sandbox.contains("systemd-run"), "{sandbox}");
    assert!(!sandbox.contains("tmux"), "{sandbox}");
    assert_eq!(launcher.resolved_engine_argv(), vec!["goose".to_string(), "acp".to_string()]);

    let after = tmux_pids();
    for pid in after {
        assert!(before.contains(&pid), "new tmux pid {pid}");
    }

    std::env::remove_var("ATOOLS_STATE_DIR");
    std::env::remove_var("OPENAI_API_KEY");
    std::env::remove_var("XAI_API_KEY");
}
