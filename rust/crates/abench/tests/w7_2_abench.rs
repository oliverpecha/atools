//! Wave 7-2 abench regressions: Grok CLI adapter, goose isolation, BG-07/17/21/41/42.

use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde_json::{json, Map, Value};

use abench::adapters::{
    build_grok_command, finite_heartbeat_secs, goose_wait_timeout, normalize_grok_model,
    normalize_grok_reasoning_effort, parse_grok_json, parse_grok_stream_json, plan_goose_launch,
    resolve_grok_binary, GooseLaunchOpts, GrokCliAdapter,
};
use abench::cli::{ppid_from_proc_stat, status_label};
use abench::{
    build_suite_index, get_adapter, load_manifest, validate_result, validate_suite_schema, Adapter,
    AdapterResult, ValidatorConfig,
};

fn scratch() -> PathBuf {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let dir = std::env::temp_dir().join(format!("w7-abench-{nanos}-{}", std::process::id()));
    fs::create_dir_all(&dir).unwrap();
    dir
}

fn write(path: &Path, body: &str) {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).unwrap();
    }
    fs::write(path, body).unwrap();
}

fn run_spec(mode: &str, model: &str, params: Map<String, Value>) -> abench::schema::RunSpec {
    abench::schema::RunSpec {
        slug: "r1".into(),
        adapter: "grok_cli".into(),
        model: model.into(),
        out_filename: "r1.md".into(),
        mode: mode.into(),
        thinking_note: String::new(),
        timeout_sec: 30,
        params,
        pre_filtered_status: None,
        pre_filtered_reason: None,
        input_cost_per_1m: None,
        output_cost_per_1m: None,
    }
}

fn suite_at(dir: &Path) -> abench::schema::SuiteConfig {
    abench::schema::SuiteConfig {
        suite_id: "w7".into(),
        title: "w7".into(),
        output_dir: dir.join("out").display().to_string(),
        work_dir: dir.join("work").display().to_string(),
        system_prompt: String::new(),
        user_prompt: "ping".into(),
        artifact: None,
        cooldown_sec: 0,
        max_consec_fails: 3,
        validators: ValidatorConfig::default(),
        runs: Vec::new(),
        manifest_path: None,
    }
}

#[test]
fn grok_cli_is_registered_and_builds_readonly_command() {
    let adapter = get_adapter("grok_cli").unwrap();
    assert_eq!(adapter.name(), "grok_cli");
    assert_eq!(normalize_grok_model("AUTO"), "default");
    assert_eq!(normalize_grok_model("cursor-grok-4.6-medium"), "grok-4.7");
    assert_eq!(
        normalize_grok_reasoning_effort(Some("HIGH")).as_deref(),
        Some("high")
    );
    assert!(normalize_grok_reasoning_effort(Some("nope")).is_none());
    let err = resolve_grok_binary(Some("/no/such/grok-bin")).unwrap_err();
    assert!(err.contains("not found"), "{err}");

    let dir = scratch();
    let prompt = dir.join("prompt.txt");
    write(&prompt, "hello");
    let mut params = Map::new();
    params.insert("output_format".into(), json!("json"));
    params.insert("reasoning_effort".into(), json!("high"));
    let spec = run_spec("agentic-readonly", "cursor-grok-4.6-medium", params);
    let cmd = build_grok_command("/opt/grok", &spec, Some(&prompt));
    assert_eq!(cmd[0], "/opt/grok");
    assert!(cmd.iter().any(|a| a == "--no-auto-update"));
    assert!(cmd.iter().any(|a| a == "--prompt-file"));
    let pf = cmd.iter().position(|a| a == "--prompt-file").unwrap();
    assert!(cmd[pf + 1].ends_with("prompt.txt"));
    assert!(cmd.windows(2).any(|w| w == ["--output-format", "json"]));
    assert!(cmd.windows(2).any(|w| w == ["--model", "grok-4.7"]));
    assert!(cmd.windows(2).any(|w| w == ["--reasoning-effort", "high"]));
    assert!(cmd.windows(2).any(|w| w == ["--permission-mode", "plan"]));
    assert!(cmd.windows(2).any(|w| w == ["--sandbox", "enabled"]));
    assert!(!cmd.iter().any(|a| a == "--always-approve"));

    let mut stream = Map::new();
    stream.insert("output_format".into(), json!("stream-json"));
    stream.insert("include_partial_messages".into(), json!(true));
    stream.insert("permission_mode".into(), json!("bypass"));
    let spec = run_spec("agentic-workspace", "grok-4.7", stream);
    let cmd = build_grok_command("grok", &spec, None);
    assert!(cmd.iter().any(|a| a == "-p"));
    assert!(cmd.iter().any(|a| a == "--include-partial-messages"));
    assert!(cmd.windows(2).any(|w| w == ["--permission-mode", "bypass"]));
    assert!(!cmd.windows(2).any(|w| w == ["--sandbox", "enabled"]));

    let mut trust = Map::new();
    trust.insert("trust".into(), json!(true));
    let spec = run_spec("single-shot", "", trust);
    let cmd = build_grok_command("grok", &spec, None);
    assert!(cmd.iter().any(|a| a == "--always-approve"));
    assert!(!cmd.iter().any(|a| a == "--model"));
    let _ = fs::remove_dir_all(dir);
}

#[test]
fn grok_json_and_stream_usage_and_live_prompt_file() {
    let (content, extra) = parse_grok_json(
        r#"{"text":"fallback","result":"pong","model":"grok-4.7","sessionId":"abc","is_error":false,"usage":{"inputTokens":3,"output_tokens":4,"reasoning_tokens":1,"cacheReadTokens":2}}"#,
    );
    assert_eq!(content, "pong");
    assert_eq!(extra.get("session_id").and_then(|v| v.as_str()), Some("abc"));
    assert_eq!(
        extra.get("resolved_model_label").and_then(|v| v.as_str()),
        Some("grok-4.7")
    );
    let usage = extra.get("usage").and_then(|v| v.as_object()).unwrap();
    assert_eq!(usage.get("prompt_tokens").and_then(|v| v.as_i64()), Some(3));
    assert_eq!(usage.get("completion_tokens").and_then(|v| v.as_i64()), Some(4));
    assert_eq!(usage.get("total_tokens").and_then(|v| v.as_i64()), Some(7));
    assert_eq!(
        usage
            .get("completion_tokens_details")
            .and_then(|v| v.get("reasoning_tokens"))
            .and_then(|v| v.as_i64()),
        Some(1)
    );

    let raw = "\
{\"type\":\"system\",\"subtype\":\"init\",\"model\":\"grok-4.7\",\"session_id\":\"s1\"}\n\
{\"type\":\"tool_call\",\"subtype\":\"started\"}\n\
not-json\n\
{\"type\":\"assistant\",\"message\":{\"content\":[{\"type\":\"text\",\"text\":\"hi\"}]}}\n\
{\"type\":\"result\",\"result\":\"final\",\"duration_ms\":5,\"usage\":{\"input_tokens\":8,\"outputTokens\":9}}\n";
    let (content, extra) = parse_grok_stream_json(raw);
    assert_eq!(content, "final");
    assert_eq!(extra.get("tool_calls").and_then(|v| v.as_i64()), Some(1));
    assert_eq!(extra.get("model").and_then(|v| v.as_str()), Some("grok-4.7"));
    assert_eq!(extra.get("session_id").and_then(|v| v.as_str()), Some("s1"));
    let usage = extra.get("usage").and_then(|v| v.as_object()).unwrap();
    assert_eq!(usage.get("total_tokens").and_then(|v| v.as_i64()), Some(17));

    let (joined, _) = parse_grok_stream_json(
        "{\"type\":\"assistant\",\"message\":{\"content\":[{\"type\":\"text\",\"text\":\"aa\"},{\"type\":\"text\",\"text\":\"bb\"}]}}\n",
    );
    assert_eq!(joined, "aabb");

    let dir = scratch();
    let args_path = dir.join("args.txt");
    let script = dir.join("grok-fake");
    write(
        &script,
        &format!(
            "#!/bin/sh\nprintf '%s\\n' \"$@\" > '{}'\nprintf '%s\\n' '{{\"result\":\"pong\",\"model\":\"grok-4.7\",\"is_error\":false}}'\n",
            args_path.display()
        ),
    );
    let mut perms = fs::metadata(&script).unwrap().permissions();
    perms.set_mode(0o755);
    fs::set_permissions(&script, perms).unwrap();
    let mut params = Map::new();
    params.insert("binary".into(), json!(script.display().to_string()));
    params.insert("reasoning_effort".into(), json!("low"));
    params.insert("output_format".into(), json!("json"));
    let spec = run_spec("agentic-readonly", "auto", params);
    let work = dir.join("work");
    fs::create_dir_all(&work).unwrap();
    let suite = suite_at(&dir);
    let res = GrokCliAdapter.run(&suite, &spec, "prompt body", &work, None);
    assert!(res.ok, "{:?}", res.error);
    assert_eq!(res.content, "pong");
    assert_eq!(res.exit_code, 0);
    let args = fs::read_to_string(&args_path).unwrap();
    assert!(args.contains("--prompt-file"), "{args}");
    assert!(args.contains("--permission-mode"), "{args}");
    assert!(args.contains("plan"), "{args}");
    assert!(args.contains("--sandbox"), "{args}");
    assert!(args.contains("enabled"), "{args}");
    assert!(args.contains("--reasoning-effort"), "{args}");
    assert!(args.contains("low"), "{args}");
    assert!(args.contains("--model"), "{args}");
    assert!(args.contains("default"), "{args}");
    let prompt = work.join("runs/r1/prompt.txt");
    assert_eq!(fs::read_to_string(&prompt).unwrap(), "prompt body");
    assert!(work.join("runs/r1/workspace").is_dir());
    let _ = fs::remove_dir_all(dir);
}

#[test]
fn goose_hide_paths_systemd_scope_and_timeout_budget() {
    let base = vec!["arouter".into(), "--engine".into(), "goose".into()];
    let (argv, scope) = plan_goose_launch(
        &base,
        "slug/x",
        "010203",
        99,
        &["/sec ret".into(), "  ".into()],
        GooseLaunchOpts {
            unshare_available: true,
            systemd_available: true,
            test_mode: false,
        },
    );
    assert_eq!(argv[0], "systemd-run");
    assert!(argv.iter().any(|a| a == "--scope"));
    assert!(argv.iter().any(|a| a == "--property=KillMode=control-group"));
    assert!(argv.iter().any(|a| a == "--mount"));
    let script = argv.iter().find(|a| a.contains("exec \"$@\"")).unwrap();
    assert!(script.contains("mount -t tmpfs -o size=1M,ro tmpfs"));
    assert!(script.contains("mount --bind /dev/null"));
    assert!(script.contains("'/sec ret'"), "{script}");
    assert!(!script.contains("''"), "{script}");
    assert_eq!(scope.as_deref(), Some("abench-slug_x-010203-99"));

    let (argv, scope) = plan_goose_launch(
        &base,
        "s",
        "t",
        1,
        &["/x".into()],
        GooseLaunchOpts {
            unshare_available: true,
            systemd_available: false,
            test_mode: false,
        },
    );
    assert_eq!(argv[0], "unshare");
    assert!(scope.is_none());

    let (argv, scope) = plan_goose_launch(
        &base,
        "s",
        "t",
        1,
        &["/x".into()],
        GooseLaunchOpts {
            unshare_available: true,
            systemd_available: true,
            test_mode: true,
        },
    );
    assert_eq!(argv, base);
    assert!(scope.is_none());

    assert_eq!(
        goose_wait_timeout(10, Duration::from_secs(0)),
        Duration::from_secs(70)
    );
    assert_eq!(
        goose_wait_timeout(10, Duration::from_secs(100)),
        Duration::from_secs(1)
    );
    assert_eq!(
        goose_wait_timeout(i64::MAX, Duration::ZERO),
        Duration::from_secs((i64::MAX as u64).saturating_add(60))
    );
    assert_eq!(
        goose_wait_timeout(-5, Duration::ZERO),
        Duration::from_secs(60).max(Duration::from_secs(1))
    );
}

#[test]
fn bg07_proc_stat_slice_does_not_panic() {
    assert_eq!(ppid_from_proc_stat("12 (bash) R 34 1"), Some(34));
    assert_eq!(ppid_from_proc_stat("1 (name)"), None);
    assert_eq!(ppid_from_proc_stat("no-paren"), None);
    assert_eq!(ppid_from_proc_stat("9 (comm)) S"), None);
}

#[test]
fn bg17_schema_rejects_unbounded_timeout_and_cooldown() {
    let dir = scratch();
    let path = dir.join("suite.json");
    write(
        &path,
        r#"{"suite_id":"h1_ovf","output_dir":"/tmp/out","work_dir":"/tmp/work","user_prompt":"ping","cooldown_sec":0,"runs":[{"slug":"r1","adapter":"arouter_goose","model":"m","out_filename":"r1.md","mode":"single-shot","timeout_sec":30}]}"#,
    );
    let mut suite = load_manifest(&path).unwrap();
    suite.runs[0].timeout_sec = i64::MAX;
    let errs = validate_suite_schema(&suite);
    assert!(
        errs.iter().any(|e| e.contains("604800")),
        "{errs:?}"
    );
    suite.runs[0].timeout_sec = 604_801;
    assert!(validate_suite_schema(&suite)
        .iter()
        .any(|e| e.contains("604800")));
    suite.runs[0].timeout_sec = 604_800;
    suite.cooldown_sec = 86_401;
    assert!(validate_suite_schema(&suite)
        .iter()
        .any(|e| e.contains("86400")));
    suite.cooldown_sec = 86_400;
    assert!(validate_suite_schema(&suite).is_empty());
    let _ = fs::remove_dir_all(dir);
}

#[test]
fn bg21_float_content_bytes_survive_index() {
    let dir = scratch();
    let path = dir.join("suite.json");
    let out = dir.join("out");
    let work = dir.join("work");
    fs::create_dir_all(&out).unwrap();
    fs::create_dir_all(&work).unwrap();
    write(
        &path,
        &format!(
            r#"{{"suite_id":"h1_idx","output_dir":"{}","work_dir":"{}","user_prompt":"hi","runs":[{{"slug":"r1","adapter":"arouter_goose","model":"m","out_filename":"r1.md","mode":"single-shot"}}]}}"#,
            out.display(),
            work.display()
        ),
    );
    write(
        &work.join("results.jsonl"),
        "{\"slug\":\"r1\",\"passed\":true,\"elapsed_sec\":2.9,\"content_bytes\":1536.0}\n{\"slug\":\"r1\",\"passed\":true,\"elapsed_sec\":1,\"content_bytes\":-4}\n",
    );
    let suite = load_manifest(&path).unwrap();
    let (md, rows, _) = build_suite_index(&suite, None, None).unwrap();
    assert!(md.contains("| 0 |"), "{md}");
    assert_eq!(
        rows.last()
            .and_then(|r| r.get("output_bytes"))
            .and_then(|v| v.as_i64()),
        Some(0)
    );
    write(
        &work.join("results.jsonl"),
        "{\"slug\":\"r1\",\"passed\":true,\"elapsed_sec\":2.9,\"content_bytes\":1536.0}\n",
    );
    let (md, rows, _) = build_suite_index(&suite, None, None).unwrap();
    assert!(md.contains("| 1536 |"), "{md}");
    assert_eq!(
        rows[0]
            .get("output_bytes")
            .and_then(|v| v.as_i64()),
        Some(1536)
    );
    let _ = fs::remove_dir_all(dir);
}

#[test]
fn bg41_hook_imports_bench_and_ignores_print() {
    let dir = scratch();
    let hook = dir.join("hook.py");
    write(
        &hook,
        "class ValidationOutcome:\n    def __init__(self, passed, systemic_stop, code, reason, cleaned_body):\n        self.passed = passed\n        self.systemic_stop = systemic_stop\n        self.code = code\n        self.reason = reason\n        self.cleaned_body = cleaned_body\ndef check(res, body, cfg):\n    print('hook trace')\n    return ValidationOutcome(True, False, 0, 'HOOK_OK', body)\n",
    );
    let cfg = ValidatorConfig {
        min_bytes: 4,
        forbid_auto_compact: false,
        forbid_tool_abort: false,
        custom_python_hook: Some(format!("{}:check", hook.display())),
        ..ValidatorConfig::default()
    };
    let res = AdapterResult {
        ok: true,
        exit_code: 0,
        content: "HELLO FROM HOOK\n".into(),
        raw_output: "HELLO FROM HOOK\n".into(),
        ..AdapterResult::default()
    };
    let out = validate_result(&res, &cfg, false);
    assert!(out.passed, "{} {}", out.code, out.reason);
    assert_eq!(out.reason, "HOOK_OK");
    assert_eq!(out.code, 0);
    let _ = fs::remove_dir_all(dir);
}

#[test]
fn bg42_empty_hook_blank_status_and_infinite_heartbeat() {
    let dir = scratch();
    let path = dir.join("suite.json");
    write(
        &path,
        r#"{"suite_id":"emptyhook","output_dir":"/tmp/out","work_dir":"/tmp/work","user_prompt":"ping","cooldown_sec":0,"validators":{"custom_python_hook":""},"runs":[{"slug":"r1","adapter":"grok_cli","model":"m","out_filename":"r1.md","timeout_sec":30}]}"#,
    );
    let suite = load_manifest(&path).unwrap();
    assert!(suite.validators.custom_python_hook.is_none());
    assert!(validate_suite_schema(&suite).is_empty(), "{:?}", validate_suite_schema(&suite));

    let blank = json!({"status":"","passed":false,"reason":"boom"});
    assert_eq!(status_label(&blank), "FAIL");
    let named = json!({"status":"SKIP","passed":false});
    assert_eq!(status_label(&named), "SKIP");

    assert!(finite_heartbeat_secs(Some(&json!("Infinity"))).is_err());
    assert!(finite_heartbeat_secs(Some(&json!(0))).is_err());
    assert_eq!(finite_heartbeat_secs(None).unwrap(), 30.0);

    let script = dir.join("grok-fake");
    write(&script, "#!/bin/sh\nprintf '%s\\n' '{\"result\":\"ok\"}'\n");
    let mut perms = fs::metadata(&script).unwrap().permissions();
    perms.set_mode(0o755);
    fs::set_permissions(&script, perms).unwrap();
    let work = dir.join("work");
    fs::create_dir_all(&work).unwrap();
    let suite = suite_at(&dir);
    let hb = |_slug: &str, _a: i64, _b: i64, _c: i64| {};
    let res = GrokCliAdapter.run(&suite, &grok_heartbeat_spec(&script), "p", &work, Some(&hb));
    assert!(!res.ok);
    let err = res.error.unwrap_or_default();
    assert!(err.contains("heartbeat_sec"), "{err}");
    let _ = fs::remove_dir_all(dir);
}

fn grok_heartbeat_spec(script: &Path) -> abench::schema::RunSpec {
    let mut params = Map::new();
    params.insert("binary".into(), json!(script.display().to_string()));
    params.insert("heartbeat_sec".into(), json!("Infinity"));
    run_spec("single-shot", "m", params)
}
