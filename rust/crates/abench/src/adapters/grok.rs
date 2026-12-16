//! Headless Grok CLI 2.0 adapter (`grok --prompt-file --output-format json|stream-json`).

mod bin;
mod parse;

use std::fs::{self, File};
use std::io::Write;
use std::path::{Path, PathBuf};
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
    new_session, py_str, py_truthy, wait_child,
};

pub use bin::{normalize_grok_model, normalize_grok_reasoning_effort, resolve_grok_binary};
pub use parse::{parse_grok_json, parse_grok_stream_json};

use bin::{check_grok_auth, load_effective_grok_env, preferred_binary};

pub struct GrokCliAdapter;

impl Adapter for GrokCliAdapter {
    fn name(&self) -> &'static str {
        "grok_cli"
    }

    fn preflight(&self, spec: &RunSpec) -> (bool, String) {
        let preferred = preferred_binary(spec_binary(spec).as_deref());
        match resolve_grok_binary(preferred.as_deref()) {
            Ok(path) => match check_grok_auth(&path) {
                Ok(msg) => (true, format!("grok_cli={path} ({msg})")),
                Err(err) => (false, err),
            },
            Err(err) => (false, err),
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
        let preferred = preferred_binary(spec_binary(spec).as_deref());
        let binary = match resolve_grok_binary(preferred.as_deref()) {
            Ok(path) => path,
            Err(err) => {
                return AdapterResult {
                    ok: false,
                    exit_code: 127,
                    error: Some(err),
                    ..AdapterResult::default()
                };
            }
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
        if let Err(err) = File::create(&prompt_file).and_then(|mut f| f.write_all(staged_prompt.as_bytes()))
        {
            return err_res(1, 0.0, format!("prompt: {err}"), Map::new());
        }
        let output_format = output_format(spec);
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
        let stdout_path = run_dir.join("raw_stdout.txt");
        let stderr_path = run_dir.join("raw_stderr.txt");
        let cmd = build_grok_command(&binary, spec, Some(&prompt_file));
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
                    while !stop_bg.load(Ordering::SeqCst) {
                        let slice = Duration::from_millis(100);
                        let mut waited = Duration::ZERO;
                        while waited < hb_step && !stop_bg.load(Ordering::SeqCst) {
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
            let out_f = match File::create(&stdout_path) {
                Ok(f) => f,
                Err(err) => {
                    early = Some(err_res(1, monotonic_elapsed(t0), err.to_string(), Map::new()));
                    stop.store(true, Ordering::SeqCst);
                    return;
                }
            };
            let err_f = match File::create(&stderr_path) {
                Ok(f) => f,
                Err(err) => {
                    early = Some(err_res(1, monotonic_elapsed(t0), err.to_string(), Map::new()));
                    stop.store(true, Ordering::SeqCst);
                    return;
                }
            };
            let mut command = Command::new(&binary);
            if let Some(args) = cmd.get(1..) {
                command.args(args);
            }
            apply_env(&mut command);
            new_session(&mut command);
            command
                .current_dir(&ws_dir)
                .stdin(Stdio::null())
                .stdout(Stdio::from(out_f))
                .stderr(Stdio::from(err_f));
            match command.spawn() {
                Err(err) => {
                    early = Some(err_res(1, monotonic_elapsed(t0), err.to_string(), Map::new()))
                }
                Ok(mut child) => {
                    let secs = u64::try_from(spec.timeout_sec).unwrap_or(1).max(1);
                    match wait_child(&mut child, Duration::from_secs(secs)) {
                        Ok(Some(status)) => rc = exit_code_py(status),
                        Ok(None) => {
                            timed_out = true;
                            kill_process_group(&mut child);
                            rc = 124;
                        }
                        Err(err) => {
                            kill_process_group(&mut child);
                            early = Some(err_res(
                                1,
                                monotonic_elapsed(t0),
                                err.to_string(),
                                Map::new(),
                            ));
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
                error: Some(format!("Grok CLI timed out after {}s", spec.timeout_sec)),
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
                error: Some(format!("Grok CLI exited rc={rc}: {hint}")),
                ..AdapterResult::default()
            };
        }
        let (content, mut extra, usage) = match output_format.as_str() {
            "json" => split_usage(parse_grok_json(&raw_out)),
            "stream-json" => split_usage(parse_grok_stream_json(&raw_out)),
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
                Some("Grok CLI reported is_error=true".into())
            } else {
                None
            },
            ..AdapterResult::default()
        }
    }
}

pub fn build_grok_command(binary: &str, spec: &RunSpec, prompt_file: Option<&Path>) -> Vec<String> {
    let output_format = output_format(spec);
    let mut cmd = vec![binary.to_string(), "--no-auto-update".into()];
    if let Some(pf) = prompt_file {
        let resolved = fs::canonicalize(pf).unwrap_or_else(|_| pf.to_path_buf());
        cmd.push("--prompt-file".into());
        cmd.push(resolved.display().to_string());
    } else {
        cmd.push("-p".into());
    }
    cmd.extend(["--output-format".into(), output_format.clone()]);
    if !spec.model.is_empty() {
        cmd.extend(["--model".into(), normalize_grok_model(&spec.model)]);
    }
    let from_param = spec
        .params
        .get("reasoning_effort")
        .filter(|v| !v.is_null())
        .map(py_str);
    let from_env = std::env::var("ATOOLS_THINKING").ok();
    let effort_src = from_param.or(from_env);
    if let Some(effort) = normalize_grok_reasoning_effort(effort_src.as_deref()) {
        cmd.extend(["--reasoning-effort".into(), effort]);
    }
    if output_format == "stream-json"
        && spec
            .params
            .get("include_partial_messages")
            .is_some_and(py_truthy)
    {
        cmd.push("--include-partial-messages".into());
    }
    if spec.mode == "agentic-readonly" {
        cmd.extend([
            "--permission-mode".into(),
            "plan".into(),
            "--sandbox".into(),
            "enabled".into(),
        ]);
    } else if let Some(perm) = spec.params.get("permission_mode").filter(|v| py_truthy(v)) {
        cmd.extend(["--permission-mode".into(), py_str(perm)]);
    } else if spec.params.get("always_approve").is_some_and(py_truthy)
        || spec.params.get("trust") == Some(&Value::Bool(true))
    {
        cmd.push("--always-approve".into());
    } else {
        cmd.extend(["--permission-mode".into(), "auto".into()]);
    }
    if spec.mode != "agentic-readonly" {
        if let Some(sandbox) = spec.params.get("sandbox").filter(|v| py_truthy(v)) {
            cmd.extend(["--sandbox".into(), py_str(sandbox)]);
        }
    }
    cmd
}

fn spec_binary(spec: &RunSpec) -> Option<String> {
    spec.params.get("binary").filter(|v| py_truthy(v)).map(py_str)
}

fn output_format(spec: &RunSpec) -> String {
    match spec.params.get("output_format") {
        Some(v) if py_truthy(v) => py_str(v),
        _ => "json".into(),
    }
}

fn apply_env(cmd: &mut Command) {
    let pairs = load_effective_grok_env();
    cmd.env_clear();
    for (k, v) in pairs {
        cmd.env(k, v);
    }
}

fn prepare_workspace(
    suite: &SuiteConfig,
    spec: &RunSpec,
    run_dir: &Path,
) -> Result<PathBuf, String> {
    let isolate = match spec.params.get("isolate_workspace") {
        None => true,
        Some(v) => py_truthy(v),
    };
    if !isolate {
        if let Some(v) = spec.params.get("workspace").filter(|v| py_truthy(v)) {
            return Ok(PathBuf::from(py_str(v)));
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
