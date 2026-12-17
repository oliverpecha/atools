//! Wave 7-4 router parity: defaults, Grok thinking, resume rules, detach, notify.

use std::fs;

use arouter::cli::help::help_text;
use arouter::cli::run_from;
use arouter::grok_cli::{
    expand_grok_discovered_models, load_grok_telegram_rules, normalize_grok_model, rewrite_grok_model_for_thinking,
};
use arouter::model_resolver::thinking_shell_script;
use arouter::model_resolver::{check_engine_thinking_wire, get_model_thinking_spec, resolve_thinking};
use arouter::process::notify_emit_allowed;
use arouter::process::script::create_runner_script;
use arouter::process::spawn::runner_should_export_detached;
use arouter::process::{build_resume_dispatch, classify_resume_engine};
use arouter::process::store::save_session_metadata;
use arouter::test_lock::env_guard;
use serde_json::Value;

fn temp_dir(label: &str) -> std::path::PathBuf {
    let dir = std::env::temp_dir().join(format!("w7-4-{label}-{}", std::process::id()));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

#[test]
fn set_default_show_and_help_active_defaults() {
    let _g = env_guard();
    let dir = temp_dir("defaults");
    let cfg = dir.join("config.json");
    std::env::remove_var("ATOOLS_ROUTER_CONFIG");
    std::env::set_var("ATOOLS_CONFIG", &cfg);
    let rc = run_from(&[
        "arouter".into(),
        "--set-default".into(),
        "default_turns".into(),
        "50".into(),
    ]);
    assert_eq!(rc, 0);
    let saved: Value = serde_json::from_str(&fs::read_to_string(&cfg).unwrap()).unwrap();
    assert_eq!(saved["default_turns"], 50);
    let rc = run_from(&["arouter".into(), "--set-default=default_timeout=1h".into()]);
    assert_eq!(rc, 0);
    let saved: Value = serde_json::from_str(&fs::read_to_string(&cfg).unwrap()).unwrap();
    assert_eq!(saved["default_timeout"], "1h");
    let rc = run_from(&["arouter".into(), "config".into(), "set-default".into(), "engine".into(), "cursor".into()]);
    assert_eq!(rc, 0);
    let saved: Value = serde_json::from_str(&fs::read_to_string(&cfg).unwrap()).unwrap();
    assert_eq!(saved["default_engine"], "grok");
    assert_eq!(run_from(&["arouter".into(), "--set-default".into(), "nope".into(), "1".into()]), 2);
    assert_eq!(run_from(&["arouter".into(), "show".into()]), 0);
    assert_eq!(run_from(&["arouter".into(), "--show".into()]), 0);
    let help = help_text();
    assert!(help.contains("ACTIVE RUNTIME DEFAULTS:"), "{help}");
    assert!(help.contains("default_engine=grok"), "{help}");
    assert!(help.contains("default_turns=50"), "{help}");
    assert!(help.contains("default_timeout=1h"), "{help}");
    assert!(help.contains("--engine"), "{help}");
    assert!(help.contains("--set-default"), "{help}");
    assert!(help.contains("--get"), "{help}");
    assert!(help.contains("--set"), "{help}");
    assert!(help.contains("Short flags"), "{help}");
    assert!(!help.contains("CURSOR AGENT"), "{help}");
    std::env::remove_var("ATOOLS_CONFIG");
    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn grok_xhigh_dispatch_model_and_shell() {
    assert_eq!(normalize_grok_model("cursor-grok-4.6-medium"), "grok-4.7");
    assert_eq!(normalize_grok_model("grok-4.7-medium"), "grok-4.7-medium");
    let expanded = expand_grok_discovered_models(&["default".into(), "grok-4.7".into()]);
    for lvl in ["low", "medium", "high", "xhigh"] {
        assert!(expanded.iter().any(|m| m == &format!("grok-4.7-{lvl}")));
        assert!(expanded.iter().any(|m| m == &format!("grok-4.7-{lvl}-fast")));
    }
    assert_eq!(
        rewrite_grok_model_for_thinking("grok-4.7-xhigh-fast", "high"),
        "grok-4.7-high-fast"
    );
    let spec = get_model_thinking_spec("grok", "grok-4.7", None);
    assert_eq!(spec["vendor"], "x-ai");
    assert!(spec["levels"].as_array().unwrap().iter().any(|v| v == "xhigh"));
    let (ok, msg) = check_engine_thinking_wire("grok", "grok", "x-ai", "grok-4.7", &spec);
    assert!(ok);
    assert!(msg.is_empty());
    let res = resolve_thinking("grok", "grok-4.7", "balanced", Some("xhigh"), None, "grok");
    assert_eq!(res["thinking"], "xhigh");
    assert_eq!(res["wire_supported"], true);
    assert_eq!(res["fail_fast"], false);
    assert_eq!(res["env"]["ATOOLS_THINKING"], "xhigh");
    assert!(res["env"].get("GOOSE_THINKING_EFFORT").is_none());
    assert_eq!(res["dispatch_model"], "grok-4.7-xhigh");
    assert_eq!(res["override_tier"], "direct");
    let script = thinking_shell_script(&res);
    assert!(script.contains("MODEL="), "{script}");
    assert!(script.contains("grok-4.7-xhigh"), "{script}");
    assert!(script.contains("TARGET="), "{script}");
    assert!(script.contains("export ATOOLS_TIER="), "{script}");
    assert!(script.contains("direct"), "{script}");
    let implicit = resolve_thinking("grok", "grok-4.7", "balanced", Some(""), None, "grok");
    assert!(implicit.get("dispatch_model").is_none());
    assert!(implicit.get("override_tier").is_none());
}

#[test]
fn resume_rules_detached_export_and_silent_notify() {
    let _g = env_guard();
    let rules = load_grok_telegram_rules().expect("rules");
    assert!(rules.contains(".tg_attach"));
    let args = build_resume_dispatch("grok", "cursor-grok-4.6-medium", "uuid", "", "job", true, false);
    let rules_at = args.iter().position(|a| a == "--rules").expect("--rules");
    assert!(args[rules_at + 1].contains(".tg_attach"));
    assert!(args.windows(2).any(|w| w[0] == "--model" && w[1] == "grok-4.7"));
    assert!(classify_resume_engine("", "/home/u/.cursor/chats/abc", "native", None).is_err());
    assert_eq!(classify_resume_engine("", "/tmp/notes.md", "native", None).unwrap(), "grok");
    assert_eq!(
        classify_resume_engine("", "/home/u/.grok/sessions/abc", "native", None).unwrap(),
        "grok"
    );

    std::env::remove_var("ATOOLS_DETACHED");
    assert!(runner_should_export_detached(false));
    assert!(!runner_should_export_detached(true));
    std::env::set_var("ATOOLS_DETACHED", "1");
    assert!(runner_should_export_detached(true));
    let dir = temp_dir("detach");
    std::env::set_var("ATOOLS_SESSION_DIR", &dir);
    create_runner_script("job", "echo hi", &[], "30m", "3s", "direct", "grok-4.7", "grok", None, None).unwrap();
    let text = fs::read_to_string(dir.join("job.run.sh")).unwrap();
    assert!(text.contains("export ATOOLS_DETACHED=1"), "{text}");
    std::env::remove_var("ATOOLS_DETACHED");
    std::env::remove_var("ATOOLS_SESSION_DIR");

    let root = temp_dir("notify");
    std::env::set_var("ATOOLS_SESSIONS_ROOT", &root);
    std::env::remove_var("ATOOLS_SESSION_DIR");
    std::env::remove_var("ATOOLS_NOTIFY_DISABLE");
    std::env::set_var("ATOOLS_NOTIFY_POLICY", "silent");
    std::env::set_var("ATOOLS_GROUP_ID", "grp-1");
    std::env::set_var("ATOOLS_ROLE", "worker");
    assert!(!notify_emit_allowed());
    let path = save_session_metadata("quiet", "cheap", "grok-4.7", "grok", None).unwrap();
    let meta: Value = serde_json::from_str(&fs::read_to_string(&path).unwrap()).unwrap();
    assert_eq!(meta["notify_policy"], "silent");
    assert_eq!(meta["notify_disabled"], true);
    assert_eq!(meta["group_id"], "grp-1");
    assert_eq!(meta["role"], "worker");
    std::env::remove_var("ATOOLS_NOTIFY_POLICY");
    std::env::remove_var("ATOOLS_GROUP_ID");
    std::env::remove_var("ATOOLS_ROLE");
    std::env::remove_var("ATOOLS_SESSIONS_ROOT");
    let _ = fs::remove_dir_all(&dir);
    let _ = fs::remove_dir_all(&root);
}
