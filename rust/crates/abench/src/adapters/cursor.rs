//! Headless Cursor Agent CLI adapter.

use std::fs::{self, File};
use std::io::Write;
use std::path::Path;
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

use serde_json::{Map, Value};

use super::base::{
    copy_workspace_src, finite_heartbeat_secs, workspace_source, Adapter, HeartbeatFn,
};
use crate::schema::{AdapterResult, RunSpec, SuiteConfig};
use crate::util::{
    capture_git_diff_stat, elapsed_secs, exit_code_py, kill_process_group, monotonic_elapsed,
    new_session, num_i, py_str, py_truthy, wait_child, which,
};

pub struct CursorCliAdapter;

impl Adapter for CursorCliAdapter {
    fn name(&self) -> &'static str {
        "cursor_cli"
    }

    fn preflight(&self, spec: &RunSpec) -> (bool, String) {
        match binary(spec) {
            Some(path) => (true, format!("cursor_cli={}", path.display())),
            None => (
                false,
                "Cursor CLI (`agent` / `cursor-agent`) not found on PATH".into(),
            ),
        }
    }

    fn run(
        &self,
        suite: &SuiteConfig,
        spec: &RunSpec,
        staged_prompt: &str,
        work_dir: &Path,
        heartbeat: Option<&HeartbeatFn<'_>>,
    ) -> AdapterResult {
        let Some(bin) = binary(spec) else {
            return AdapterResult {
                ok: false,
                exit_code: 127,
                error: Some("Cursor CLI binary not found".into()),
                ..AdapterResult::default()
            };
        };
        let run_dir = work_dir.join("runs").join(&spec.slug);
        if let Err(err) = fs::create_dir_all(&run_dir) {
            return err_res(1, 0.0, format!("run dir: {err}"), Map::new());
        }
        let ws_dir = match prepare_workspace(suite, spec, &run_dir) {
            Ok(p) => p,
            Err(err) => return err_res(1, 0.0, err, Map::new()),
        };
        let prompt_file = run_dir.join("prompt.txt");
        if let Err(err) =
            File::create(&prompt_file).and_then(|mut f| f.write_all(staged_prompt.as_bytes()))
        {
            return err_res(1, 0.0, format!("prompt: {err}"), Map::new());
        }
        let output_format = output_format(spec);
        let stdout_path = run_dir.join("raw_stdout.txt");
        let stderr_path = run_dir.join("raw_stderr.txt");
        let hb_interval = match finite_heartbeat_secs(spec.params.get("heartbeat_sec")) {
            Ok(v) => v,
            Err(err) => return err_res(1, 0.0, err, Map::new()),
        };
        let hb_step = match Duration::try_from_secs_f64(hb_interval.max(0.05)) {
            Ok(step) => step,
            Err(_) => {
                return err_res(
                    1,
                    0.0,
                    format!("heartbeat_sec must be a finite number > 0 (got {hb_interval})"),
                    Map::new(),
                )
            }
        };
        let t0 = Instant::now();
        let stop = Arc::new(AtomicBool::new(false));
        let stop_bg = Arc::clone(&stop);
        let mut timed_out = false;
        let mut rc = 1i32;
        let mut early: Option<AdapterResult> = None;
        thread::scope(|scope| {
            if heartbeat.is_some() {
                let path = stdout_path.clone();
                let slug = spec.slug.clone();
                scope.spawn(move || {
                    let step = hb_step;
                    while !stop_bg.load(Ordering::SeqCst) {
                        let slice = Duration::from_millis(100);
                        let mut waited = Duration::ZERO;
                        while waited < step && !stop_bg.load(Ordering::SeqCst) {
                            thread::sleep(slice);
                            waited += slice;
                        }
                        if stop_bg.load(Ordering::SeqCst) {
                            break;
                        }
                        if let Some(hb) = heartbeat {
                            let size = fs::metadata(&path).map(|m| m.len()).unwrap_or(0);
                            hb(&slug, elapsed_secs(t0), 0, size as i64);
                        }
                    }
                });
            }
            let input = match File::open(&prompt_file) {
                Ok(f) => f,
                Err(err) => {
                    early = Some(err_res(
                        1,
                        monotonic_elapsed(t0),
                        err.to_string(),
                        Map::new(),
                    ));
                    stop.store(true, Ordering::SeqCst);
                    return;
                }
            };
            let out_f = match File::create(&stdout_path) {
                Ok(f) => f,
                Err(err) => {
                    early = Some(err_res(
                        1,
                        monotonic_elapsed(t0),
                        err.to_string(),
                        Map::new(),
                    ));
                    stop.store(true, Ordering::SeqCst);
                    return;
                }
            };
            let err_f = match File::create(&stderr_path) {
                Ok(f) => f,
                Err(err) => {
                    early = Some(err_res(
                        1,
                        monotonic_elapsed(t0),
                        err.to_string(),
                        Map::new(),
                    ));
                    stop.store(true, Ordering::SeqCst);
                    return;
                }
            };
            let mut cmd = Command::new(&bin);
            cmd.args(build_command(spec, &output_format));
            new_session(&mut cmd);
            cmd.current_dir(&ws_dir)
                .stdin(Stdio::from(input))
                .stdout(Stdio::from(out_f))
                .stderr(Stdio::from(err_f));
            match cmd.spawn() {
                Err(err) => {
                    early = Some(err_res(
                        1,
                        monotonic_elapsed(t0),
                        err.to_string(),
                        Map::new(),
                    ))
                }
                Ok(mut child) => {
                    let timeout = Duration::from_secs(spec.timeout_sec.max(1) as u64);
                    match wait_child(&mut child, timeout) {
                        Ok(Some(status)) => rc = exit_code_py(status),
                        Ok(None) => {
                            timed_out = true;
                            kill_process_group(&mut child);
                            rc = 124;
                        }
                        Err(err) => {
                            early = Some(err_res(
                                1,
                                monotonic_elapsed(t0),
                                err.to_string(),
                                Map::new(),
                            ))
                        }
                    }
                }
            }
            stop.store(true, Ordering::SeqCst);
        });
        if let Some(res) = early {
            return res;
        }
        let elapsed = monotonic_elapsed(t0);
        let raw_out = fs::read(&stdout_path)
            .map(|b| String::from_utf8_lossy(&b).into_owned())
            .unwrap_or_default();
        let raw_err = fs::read(&stderr_path)
            .map(|b| String::from_utf8_lossy(&b).into_owned())
            .unwrap_or_default();
        if timed_out {
            let mut extra = Map::new();
            extra.insert("output_format".into(), Value::String(output_format));
            return AdapterResult {
                ok: false,
                exit_code: 124,
                elapsed_sec: elapsed,
                raw_output: raw_out,
                extra_meta: extra,
                error: Some(format!(
                    "Cursor CLI timed out after {}s (possible -p socket hang)",
                    spec.timeout_sec
                )),
                ..AdapterResult::default()
            };
        }
        if rc != 0 {
            let mut extra = Map::new();
            extra.insert("output_format".into(), Value::String(output_format));
            let hint: String = raw_err.trim().chars().take(300).collect();
            return AdapterResult {
                ok: false,
                exit_code: rc,
                elapsed_sec: elapsed,
                raw_output: format!("{raw_out}\n{raw_err}").trim().to_string(),
                extra_meta: extra,
                error: Some(format!("Cursor CLI exited rc={rc}: {hint}")),
                ..AdapterResult::default()
            };
        }
        let (content, mut extra, usage) = match output_format.as_str() {
            "json" => split_usage(parse_cursor_json(&raw_out)),
            "stream-json" => split_usage(parse_cursor_stream_json(&raw_out)),
            _ => {
                let mut extra = Map::new();
                extra.insert("output_format".into(), Value::String(output_format));
                (raw_out.clone(), extra, Map::new())
            }
        };
        let diff = capture_git_diff_stat(&ws_dir);
        if !diff.is_empty() {
            extra.insert("git_diff_stat".into(), Value::String(diff));
        }
        let is_err = extra.get("is_error").is_some_and(py_truthy);
        AdapterResult {
            ok: !is_err,
            exit_code: if is_err { 1 } else { 0 },
            elapsed_sec: elapsed,
            raw_output: raw_out,
            content,
            usage,
            extra_meta: extra,
            error: if is_err {
                Some("Cursor CLI reported is_error=true".into())
            } else {
                None
            },
            ..AdapterResult::default()
        }
    }
}

fn binary(spec: &RunSpec) -> Option<std::path::PathBuf> {
    let from_param = spec
        .params
        .get("binary")
        .filter(|v| py_truthy(v))
        .map(py_str);
    let preferred = if let Some(bin) = from_param {
        Some(bin)
    } else {
        std::env::var("CURSOR_AGENT_CMD")
            .ok()
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
    };
    if let Some(pref) = preferred {
        return which(&pref);
    }
    which("agent").or_else(|| which("cursor-agent"))
}

fn output_format(spec: &RunSpec) -> String {
    match spec.params.get("output_format") {
        Some(v) if py_truthy(v) => py_str(v),
        _ => "json".into(),
    }
}

fn build_command(spec: &RunSpec, output_format: &str) -> Vec<String> {
    let mut cmd = vec![
        "-p".into(),
        "--output-format".into(),
        output_format.to_string(),
    ];
    if !spec.model.is_empty() {
        cmd.extend(["--model".into(), spec.model.clone()]);
    }
    if output_format == "stream-json" {
        cmd.push("--stream-partial-output".into());
    }
    let mut cursor_mode = spec
        .params
        .get("cursor_mode")
        .filter(|v| py_truthy(v))
        .map(py_str);
    if cursor_mode.is_none() && spec.mode == "agentic-readonly" {
        cursor_mode = Some("ask".into());
    }
    if let Some(mode) = cursor_mode {
        cmd.extend(["--mode".into(), mode]);
    }
    let trust = match spec.params.get("trust") {
        None => true,
        Some(v) => py_truthy(v),
    };
    if trust {
        cmd.push("--trust".into());
    }
    cmd
}

fn prepare_workspace(
    suite: &SuiteConfig,
    spec: &RunSpec,
    run_dir: &Path,
) -> Result<std::path::PathBuf, String> {
    let isolate = match spec.params.get("isolate_workspace") {
        None => true,
        Some(v) => py_truthy(v),
    };
    if !isolate {
        if let Some(v) = spec.params.get("workspace") {
            if py_truthy(v) {
                return Ok(std::path::PathBuf::from(py_str(v)));
            }
        }
    }
    let ws = run_dir.join("workspace");
    if ws.exists() {
        fs::remove_dir_all(&ws).map_err(|e| e.to_string())?;
    }
    fs::create_dir_all(&ws).map_err(|e| e.to_string())?;
    if let Some(src) = workspace_source(suite, spec) {
        copy_workspace_src(&src, &ws)?;
    }
    Ok(ws)
}

pub fn parse_cursor_json(raw: &str) -> (String, Map<String, Value>) {
    let mut extra = Map::new();
    extra.insert("output_format".into(), Value::String("json".into()));
    let Ok(Value::Object(obj)) = serde_json::from_str::<Value>(raw) else {
        return (raw.to_string(), extra);
    };
    let content = obj
        .get("result")
        .filter(|v| py_truthy(v))
        .map(py_str)
        .unwrap_or_default();
    for key in ["duration_ms", "duration_api_ms", "session_id", "is_error"] {
        extra.insert(
            key.to_string(),
            obj.get(key).cloned().unwrap_or(Value::Null),
        );
    }
    let usage = normalize_cursor_usage(obj.get("usage").unwrap_or(&Value::Null));
    if !usage.is_empty() {
        extra.insert("usage".into(), Value::Object(usage));
    }
    (content, extra)
}

pub fn parse_cursor_stream_json(raw: &str) -> (String, Map<String, Value>) {
    let mut tool_calls = 0i64;
    let mut chunks = Vec::new();
    let mut final_result: Option<String> = None;
    let mut extra = Map::new();
    extra.insert("output_format".into(), Value::String("stream-json".into()));
    for ln in raw.lines() {
        let ln = ln.trim();
        if ln.is_empty() {
            continue;
        }
        let Ok(Value::Object(ev)) = serde_json::from_str::<Value>(ln) else {
            continue;
        };
        match ev.get("type").and_then(|v| v.as_str()) {
            Some("tool_call") if ev.get("subtype").and_then(|v| v.as_str()) == Some("started") => {
                tool_calls += 1
            }
            Some("result") => {
                if let Some(v) = ev.get("result").filter(|v| py_truthy(v)) {
                    final_result = Some(py_str(v));
                }
                for key in ["duration_ms", "duration_api_ms", "session_id", "is_error"] {
                    if ev.contains_key(key) {
                        extra.insert(key.to_string(), ev.get(key).cloned().unwrap_or(Value::Null));
                    }
                }
                let usage = normalize_cursor_usage(ev.get("usage").unwrap_or(&Value::Null));
                if !usage.is_empty() {
                    extra.insert("usage".into(), Value::Object(usage));
                }
            }
            Some("assistant") => {
                let msg = ev.get("message").cloned().unwrap_or(Value::Null);
                let blocks = msg
                    .get("content")
                    .and_then(|v| v.as_array())
                    .cloned()
                    .unwrap_or_default();
                for blk in blocks {
                    if blk.get("type").and_then(|v| v.as_str()) == Some("text") {
                        if let Some(text) = blk.get("text").filter(|v| py_truthy(v)) {
                            chunks.push(py_str(text));
                        }
                    }
                }
            }
            _ => {}
        }
    }
    extra.insert("tool_calls".into(), num_i(tool_calls));
    let content = final_result.unwrap_or_else(|| chunks.join(""));
    (content, extra)
}

fn split_usage(
    parsed: (String, Map<String, Value>),
) -> (String, Map<String, Value>, Map<String, Value>) {
    let (content, mut extra) = parsed;
    let usage = match extra.remove("usage") {
        Some(Value::Object(map)) => map,
        _ => Map::new(),
    };
    (content, extra, usage)
}

fn normalize_cursor_usage(raw: &Value) -> Map<String, Value> {
    let Some(obj) = raw.as_object() else {
        return Map::new();
    };
    let mut out = Map::new();
    if let Some(v) = obj.get("inputTokens").filter(|v| !v.is_null()) {
        if let Ok(i) = crate::util::py_int(v) {
            out.insert("prompt_tokens".into(), num_i(i));
        }
    }
    if let Some(v) = obj.get("outputTokens").filter(|v| !v.is_null()) {
        if let Ok(i) = crate::util::py_int(v) {
            out.insert("completion_tokens".into(), num_i(i));
        }
    }
    if out.contains_key("prompt_tokens") && out.contains_key("completion_tokens") {
        let total = out["prompt_tokens"].as_i64().unwrap_or(0)
            + out["completion_tokens"].as_i64().unwrap_or(0);
        out.insert("total_tokens".into(), num_i(total));
    }
    if let Some(v) = obj.get("reasoningTokens").filter(|v| !v.is_null()) {
        if let Ok(i) = crate::util::py_int(v) {
            let mut d = Map::new();
            d.insert("reasoning_tokens".into(), num_i(i));
            out.insert("completion_tokens_details".into(), Value::Object(d));
        }
    }
    if let Some(v) = obj.get("cacheReadTokens").filter(|v| !v.is_null()) {
        if let Ok(i) = crate::util::py_int(v) {
            let mut d = Map::new();
            d.insert("cached_tokens".into(), num_i(i));
            out.insert("prompt_tokens_details".into(), Value::Object(d));
        }
    }
    out
}

fn err_res(code: i32, elapsed: f64, err: String, extra: Map<String, Value>) -> AdapterResult {
    AdapterResult {
        ok: false,
        exit_code: code,
        elapsed_sec: elapsed,
        extra_meta: extra,
        error: Some(err),
        ..AdapterResult::default()
    }
}
