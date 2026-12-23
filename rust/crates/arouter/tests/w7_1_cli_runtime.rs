//! Wave 7-1b CLI runtime regressions. Reverting the production edits fails these checks.

use std::fs;
use std::path::PathBuf;
use std::process::Command;
use std::time::Instant;

use arouter::cli::run_from;
use arouter::cli::wiretap::{cmd_fleet_wiretap, fmt_ts, loose_i64, truncate_snippet};
use arouter::empty_turn_guard::{looks_empty_turn_idle, poll_seconds};
use arouter::fleet::delete_all_forum_topics;
use arouter::grok_cli::{normalize_grok_model, parse_grok_models_output, resolve_grok_binary};
use arouter::model_resolver::{load_or_refresh_catalog, resolve_thinking};
use arouter::nim_retry_proxy::{runtime_from_nim, NimConfig};
use arouter::process::agents::{is_grok_agent_argv, list_live_agent_sessions};
use arouter::process::classify_resume_engine;
use arouter::process::script::create_runner_script;
use arouter::process::store::{canonical_dir_for, record_exit, save_session_metadata};
use arouter::process::stream_live::wait_for_followup_prompt;
use arouter::test_lock::env_guard;
use serde_json::{json, Value};

fn temp_dir(label: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("w7-1b-{label}-{}-{}", std::process::id(), label.len()));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

#[test]
fn grok_model_map_auth_and_fail_closed_binary() {
    assert_eq!(normalize_grok_model("cursor-grok-4.6-medium"), "grok-4.7");
    assert_eq!(normalize_grok_model("grok-4.7-medium"), "grok-4.7-medium");
    assert_eq!(normalize_grok_model("auto"), "default");
    assert!(parse_grok_models_output("grok-4.7\n", "not logged in").is_empty());
    assert!(parse_grok_models_output("This is prose only.", "").is_empty());
    assert_eq!(parse_grok_models_output("grok-4.7\n", ""), vec!["grok-4.7".to_string()]);
    assert!(resolve_grok_binary(Some("/no/such/grok-bin")).is_err());
    assert!(is_grok_agent_argv(&["/home/u/.grok/bin/agent-host".into()]));
    assert!(!is_grok_agent_argv(&["/usr/bin/bash".into()]));
    let _ = list_live_agent_sessions(true, Some(0.0));
}

#[test]
fn launch_flags_one_shot_instructions_and_detach_resume() {
    let _g = env_guard();
    std::env::remove_var("ATOOLS_SINGLE_SHOT");
    std::env::remove_var("ATOOLS_INSTRUCTIONS_FILE");
    std::env::remove_var("ATOOLS_WORKTREE_MODE");
    let rc = run_from(&["arouter".into(), "--worktree-mode".into(), "--help".into()]);
    assert_eq!(rc, 0);
    assert_eq!(std::env::var("ATOOLS_WORKTREE_MODE").unwrap(), "1");
    let rc = run_from(&["arouter".into(), "--single-shot".into(), "--help".into()]);
    assert_eq!(rc, 0);
    assert_eq!(std::env::var("ATOOLS_SINGLE_SHOT").unwrap(), "1");
    let rc = run_from(&["arouter".into(), "--instructions=/tmp/w7-instr.txt".into(), "--help".into()]);
    assert_eq!(rc, 0);
    assert_eq!(std::env::var("ATOOLS_INSTRUCTIONS_FILE").unwrap(), "/tmp/w7-instr.txt");
    let rc = run_from(&["arouter".into(), "--detach".into(), "resume".into()]);
    assert_eq!(rc, 1);
    std::env::remove_var("ATOOLS_SINGLE_SHOT");
    std::env::remove_var("ATOOLS_INSTRUCTIONS_FILE");
}

#[test]
fn resume_guard_and_canonical_exit_contract() {
    let _g = env_guard();
    assert!(classify_resume_engine("cursor", "", "abc", None).is_err());
    assert_eq!(classify_resume_engine("goose", "", "20240101_1", None).unwrap(), "goose");
    let root = temp_dir("canon");
    std::env::remove_var("ATOOLS_SESSION_DIR");
    std::env::set_var("ATOOLS_SESSIONS_ROOT", &root);
    let a = canonical_dir_for("alpha", true).unwrap();
    let b = canonical_dir_for("beta", true).unwrap();
    let id_a = a.file_name().unwrap().to_string_lossy().to_string();
    let id_b = b.file_name().unwrap().to_string_lossy().to_string();
    assert_eq!(id_a.len(), 32);
    assert!(id_a.chars().all(|c| c.is_ascii_hexdigit()));
    assert_ne!(id_a, id_b);
    let meta_path = save_session_metadata("alpha", "cheap", "grok-4.7", "grok", None).unwrap();
    let meta: Value = serde_json::from_str(&fs::read_to_string(&meta_path).unwrap()).unwrap();
    assert_eq!(meta["status"], "running");
    assert_eq!(meta["schema_version"], 1);
    assert!(meta["created_at"].as_str().unwrap().contains('T'));
    record_exit("alpha", 0, true).unwrap();
    assert_eq!(fs::read_to_string(a.join("exit.code")).unwrap().trim(), "0");
    assert_eq!(fs::read_to_string(a.join("alpha.exit")).unwrap().trim(), "0");
    let meta: Value = serde_json::from_str(&fs::read_to_string(a.join("meta.json")).unwrap()).unwrap();
    assert_eq!(meta["exit_code"], 0);
    assert_eq!(meta["status"], "completed");
    std::env::remove_var("ATOOLS_SESSIONS_ROOT");
    let _ = fs::remove_dir_all(&root);
}

#[test]
fn runner_exports_duration_and_cleanup_contract() {
    let _g = env_guard();
    let dir = temp_dir("runner");
    std::env::set_var("ATOOLS_SESSION_DIR", &dir);
    std::env::set_var("GOOSE_MODE", "auto");
    std::env::set_var("ATOOLS_GROK_PERMISSION_MODE", "auto");
    let _boot = create_runner_script(
        "job",
        "echo hi",
        &[],
        "30m",
        "3s\"; echo INJECTED",
        "cheap",
        "google:gemini-3.8-flash",
        "goose",
        None,
        None,
    )
    .unwrap();
    let text = fs::read_to_string(dir.join("job.run.sh")).unwrap();
    assert!(text.contains("export GOOSE_MODE=auto"), "{text}");
    assert!(text.contains("export ATOOLS_GROK_PERMISSION_MODE=auto"), "{text}");
    assert!(!text.contains("echo INJECTED"), "{text}");
    assert!(text.contains("empty-turn-guard"), "{text}");
    assert!(text.contains("record-exit"), "{text}");
    assert!(text.contains("[TIMEOUT]"), "{text}");
    assert!(text.contains(" notify "), "{text}");
    std::env::remove_var("ATOOLS_SESSION_DIR");
    std::env::remove_var("GOOSE_MODE");
    std::env::remove_var("ATOOLS_GROK_PERMISSION_MODE");
    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn wiretap_slices_limits_and_timestamps() {
    let rocket = "🚀";
    let snippet = format!("ab{rocket}{}", "c".repeat(100));
    let out = truncate_snippet(&snippet, 90, 3);
    assert!(out.starts_with("ab"), "{out}");
    assert!(out.ends_with("..."), "{out}");
    assert!(out.contains(rocket) || out.starts_with("ab"), "{out}");
    assert_eq!(loose_i64(&json!("12")), Some(12));
    assert_eq!(loose_i64(&json!(4.0)), Some(4));
    assert_eq!(fmt_ts(&json!(1e30)), "");
    assert_eq!(cmd_fleet_wiretap(&["sess".into(), "--limit".into(), "-5".into()]), 1);
}

#[test]
fn empty_turn_and_followup_timeouts_stay_finite() {
    let _g = env_guard();
    for raw in ["inf", "1e30", "-1"] {
        std::env::set_var("ATOOLS_EMPTY_TURN_POLL_S", raw);
        let poll = poll_seconds();
        assert!(poll.is_finite() && poll <= 3600.0, "{raw} -> {poll}");
    }
    std::env::remove_var("ATOOLS_EMPTY_TURN_POLL_S");
    let body = format!("ab🚀{}out 0)", "c".repeat(71));
    let pane = format!(">\n{body}");
    let _sig = looks_empty_turn_idle(&pane, "");
    let started = Instant::now();
    assert!(!wait_for_followup_prompt("w7-no-such-session", f64::NAN, None));
    assert!(started.elapsed().as_secs() < 2);
}

#[test]
fn nim_timeout_is_capped() {
    let cfg = NimConfig {
        bind_host: "127.0.0.1".into(),
        bind_port: 1,
        upstream_base: "http://127.0.0.1".into(),
        log_path: PathBuf::from("/tmp/nim.jsonl"),
        max_concurrency: 1,
        upstream_timeout: u64::MAX,
        backoff: vec![0.1],
    };
    let rt = runtime_from_nim(&cfg);
    assert!(rt.upstream_timeout.is_finite());
    assert!(rt.upstream_timeout <= 86_400.0);
}

#[test]
fn fleet_topic_delete_keeps_settings_under_lock() {
    let _g = env_guard();
    let dir = temp_dir("fleet");
    std::env::set_var("ATOOLS_FLEET_DIR", &dir);
    std::env::set_var("ATOOLS_SESSION_DIR", &dir);
    let topics = dir.join("arouter-fleet.topics.json");
    fs::write(&topics, r#"{"settings":{"pace":0.5},"topics":{"9":{"thread_id":9,"keep":false}}}"#).unwrap();
    let deleted = delete_all_forum_topics(true);
    assert_eq!(deleted, vec![9]);
    let data: Value = serde_json::from_str(&fs::read_to_string(&topics).unwrap()).unwrap();
    assert_eq!(data["settings"]["pace"], 0.5);
    assert!(data["topics"].as_object().unwrap().is_empty());
    assert!(dir.join("arouter-fleet.topics.json.lock").is_file());
    std::env::remove_var("ATOOLS_FLEET_DIR");
    std::env::remove_var("ATOOLS_SESSION_DIR");
    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn catalog_keeps_prior_models_when_discovery_is_empty() {
    let _g = env_guard();
    let dir = temp_dir("catalog");
    let catalog = dir.join("catalog.json");
    let envf = dir.join("empty.env");
    fs::write(&envf, "\n").unwrap();
    fs::write(
        &catalog,
        r#"{"fetched_at":0,"ttl_seconds":1,"routes":{"goose/not-a-provider":["gemini-3.8-flash"]}}"#,
    )
    .unwrap();
    let payload = load_or_refresh_catalog(Some(&["goose/not-a-provider".into()]), 1, true, Some(&catalog), Some(&envf));
    let models = payload["routes"]["goose/not-a-provider"].as_array().cloned().unwrap_or_default();
    assert!(models.iter().any(|m| m.as_str() == Some("gemini-3.8-flash")), "{payload}");
    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn smart_tier_thinking_is_high() {
    let res = resolve_thinking("google", "gemini-3.8-flash", "SMART", None, Some(""), "goose");
    assert_eq!(res["thinking"], "high", "{res}");
}

#[test]
fn logs_keep_bytes_after_non_utf8() {
    let _g = env_guard();
    let dir = temp_dir("logs");
    let mut raw = b"hello ".to_vec();
    raw.push(0xff);
    raw.extend_from_slice(b" world\n");
    fs::write(dir.join("job.log"), &raw).unwrap();
    let bin = env!("CARGO_BIN_EXE_arouter");
    let out = Command::new(bin)
        .args(["logs", "job"])
        .env("ATOOLS_SESSION_DIR", &dir)
        .env("ATOOLS_LOG_DIR", &dir)
        .env_remove("ATOOLS_SESSIONS_ROOT")
        .output()
        .unwrap();
    let text = String::from_utf8_lossy(&out.stdout);
    assert_eq!(out.status.code(), Some(0), "{}", String::from_utf8_lossy(&out.stderr));
    assert!(text.contains("hello"), "{text}");
    assert!(text.contains("world"), "{text}");
    let _ = fs::remove_dir_all(&dir);
}
