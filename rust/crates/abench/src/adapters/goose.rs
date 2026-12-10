//! `arouter --engine goose` adapter.

use std::fs::{self, File};
use std::io::Write;
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

use serde_json::{Map, Value};

use super::base::{
    copy_workspace_src, is_known_nvidia_404, nvidia_404_result, workspace_source, Adapter,
    HeartbeatFn,
};
use crate::schema::{AdapterResult, RunSpec, SuiteConfig};
use crate::util::{
    capture_git_diff_stat, elapsed_secs, exit_code_py, kill_process_group, monotonic_elapsed,
    new_session, py_str, utc_hms, wait_child, which,
};
use std::path::Path;

pub struct ArouterGooseAdapter;

impl Adapter for ArouterGooseAdapter {
    fn name(&self) -> &'static str {
        "arouter_goose"
    }

    fn preflight(&self, spec: &RunSpec) -> (bool, String) {
        if is_known_nvidia_404(&spec.model) {
            return (
                true,
                format!(
                    "known NVIDIA NIM 404 (will emit clean 404 stub): {}",
                    spec.model
                ),
            );
        }
        if which("arouter").is_none() {
            return (false, "arouter binary not found on PATH".into());
        }
        (true, "arouter found".into())
    }

    fn run(
        &self,
        suite: &SuiteConfig,
        spec: &RunSpec,
        staged_prompt: &str,
        work_dir: &Path,
        heartbeat: Option<&HeartbeatFn<'_>>,
    ) -> AdapterResult {
        if is_known_nvidia_404(&spec.model) {
            return nvidia_404_result(&spec.model, Some(&spec.mode));
        }
        let run_dir = work_dir.join("runs").join(&spec.slug);
        if let Err(err) = fs::create_dir_all(&run_dir) {
            return fail(1, 0.0, format!("run dir: {err}"), Map::new());
        }
        let ws_dir = match prepare_workspace(suite, spec, &run_dir) {
            Ok(p) => p,
            Err(err) => return fail(1, 0.0, err, Map::new()),
        };
        let effective = staged_prompt.replace("{{WORKSPACE}}", &ws_dir.display().to_string());
        let instr = run_dir.join("instructions.txt");
        if let Err(err) =
            fs::File::create(&instr).and_then(|mut f| f.write_all(effective.as_bytes()))
        {
            return fail(1, 0.0, format!("instructions: {err}"), Map::new());
        }
        let label = format!("abench-{}-{}", spec.slug, utc_hms());
        let raw_out = run_dir.join("raw_output.txt");
        let t0 = Instant::now();
        let stop = Arc::new(AtomicBool::new(false));
        let stop_bg = Arc::clone(&stop);
        let mut timed_out = false;
        let mut rc = 1i32;
        let mut early: Option<AdapterResult> = None;
        thread::scope(|scope| {
            if heartbeat.is_some() {
                let raw_hb = raw_out.clone();
                let slug = spec.slug.clone();
                scope.spawn(move || {
                    while !stop_bg.load(Ordering::SeqCst) {
                        let mut waited = 0u64;
                        while waited < 30_000 && !stop_bg.load(Ordering::SeqCst) {
                            thread::sleep(Duration::from_millis(100));
                            waited += 100;
                        }
                        if stop_bg.load(Ordering::SeqCst) {
                            break;
                        }
                        if let Some(hb) = heartbeat {
                            let size = fs::metadata(&raw_hb).map(|m| m.len()).unwrap_or(0);
                            hb(&slug, elapsed_secs(t0), 0, size as i64);
                        }
                    }
                });
            }
            let out_file = match File::create(&raw_out) {
                Ok(f) => f,
                Err(err) => {
                    early = Some(fail(
                        1,
                        monotonic_elapsed(t0),
                        format!("raw output: {err}"),
                        meta(&label, spec, &ws_dir),
                    ));
                    stop.store(true, Ordering::SeqCst);
                    return;
                }
            };
            let err_file = match out_file.try_clone() {
                Ok(f) => f,
                Err(err) => {
                    early = Some(fail(
                        1,
                        monotonic_elapsed(t0),
                        format!("raw output: {err}"),
                        meta(&label, spec, &ws_dir),
                    ));
                    stop.store(true, Ordering::SeqCst);
                    return;
                }
            };
            let mut cmd = Command::new("arouter");
            cmd.args(build_command(spec, &instr, &label));
            apply_env(&mut cmd, spec);
            new_session(&mut cmd);
            cmd.current_dir(&ws_dir)
                .stdout(Stdio::from(out_file))
                .stderr(Stdio::from(err_file));
            match cmd.spawn() {
                Err(err) if err.kind() == std::io::ErrorKind::NotFound => {
                    early = Some(AdapterResult {
                        ok: false,
                        exit_code: 127,
                        elapsed_sec: monotonic_elapsed(t0),
                        extra_meta: meta(&label, spec, &ws_dir),
                        error: Some("arouter binary not found on PATH".into()),
                        ..AdapterResult::default()
                    });
                }
                Err(err) => {
                    early = Some(fail(
                        1,
                        monotonic_elapsed(t0),
                        err.to_string(),
                        meta(&label, spec, &ws_dir),
                    ));
                }
                Ok(mut child) => {
                    let deadline = t0 + Duration::from_secs(spec.timeout_sec.max(0) as u64 + 60);
                    let remain = deadline.saturating_duration_since(Instant::now());
                    let timeout = if remain < Duration::from_secs(1) {
                        Duration::from_secs(1)
                    } else {
                        remain
                    };
                    match wait_child(&mut child, timeout) {
                        Ok(Some(status)) => rc = exit_code_py(status),
                        Ok(None) => {
                            timed_out = true;
                            kill_process_group(&mut child);
                            rc = 124;
                        }
                        Err(err) => {
                            early = Some(fail(
                                1,
                                monotonic_elapsed(t0),
                                err.to_string(),
                                meta(&label, spec, &ws_dir),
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
        let raw = fs::read(&raw_out)
            .map(|b| String::from_utf8_lossy(&b).into_owned())
            .unwrap_or_default();
        let mut extra = meta(&label, spec, &ws_dir);
        if spec.mode != "single-shot" {
            let diff = capture_git_diff_stat(&ws_dir);
            if !diff.is_empty() {
                extra.insert("git_diff_stat".into(), Value::String(diff));
            }
        }
        if timed_out {
            return AdapterResult {
                ok: false,
                exit_code: 124,
                elapsed_sec: elapsed,
                raw_output: raw,
                extra_meta: extra,
                error: Some(format!(
                    "arouter goose timed out after {}s",
                    spec.timeout_sec
                )),
                ..AdapterResult::default()
            };
        }
        AdapterResult {
            ok: rc == 0,
            exit_code: rc,
            elapsed_sec: elapsed,
            raw_output: raw.clone(),
            content: raw,
            extra_meta: extra,
            error: if rc == 0 {
                None
            } else {
                Some(format!("arouter exited with rc={rc}"))
            },
            ..AdapterResult::default()
        }
    }
}

fn build_command(spec: &RunSpec, instr: &Path, label: &str) -> Vec<String> {
    let mut cmd = vec![
        "--engine".into(),
        "goose".into(),
        "--model".into(),
        spec.model.clone(),
        "--timeout".into(),
        format!("{}s", spec.timeout_sec),
        "--label".into(),
        label.to_string(),
    ];
    if let Some(v) = spec.params.get("thinking") {
        if crate::util::py_truthy(v) {
            cmd.extend(["--thinking".into(), py_str(v)]);
        }
    }
    if spec.mode == "single-shot" {
        cmd.push("--single-shot".into());
    } else if spec.params.contains_key("max_turns") {
        cmd.extend(["--turns".into(), py_str(&spec.params["max_turns"])]);
    }
    cmd.extend(["--instructions".into(), instr.display().to_string()]);
    cmd
}

fn apply_env(cmd: &mut Command, spec: &RunSpec) {
    if spec.params.contains_key("max_turns") && spec.mode == "single-shot" {
        cmd.env(
            "ATOOLS_SINGLE_SHOT_MAX_TURNS",
            py_str(&spec.params["max_turns"]),
        );
    }
    if spec.params.contains_key("max_tokens") {
        cmd.env("GOOSE_MAX_TOKENS", py_str(&spec.params["max_tokens"]));
    }
    if let Some(Value::Object(map)) = spec.params.get("env") {
        for (k, v) in map {
            cmd.env(k, py_str(v));
        }
    }
}

fn prepare_workspace(
    suite: &SuiteConfig,
    spec: &RunSpec,
    run_dir: &Path,
) -> Result<std::path::PathBuf, String> {
    if spec.mode == "single-shot" {
        let cwd = match spec.params.get("cwd") {
            Some(v) if crate::util::py_truthy(v) => std::path::PathBuf::from(py_str(v)),
            _ => run_dir.to_path_buf(),
        };
        return Ok(cwd);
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

fn meta(label: &str, spec: &RunSpec, ws: &Path) -> Map<String, Value> {
    let mut extra = Map::new();
    extra.insert("label".into(), Value::String(label.to_string()));
    extra.insert("mode".into(), Value::String(spec.mode.clone()));
    extra.insert(
        "workspace_dir".into(),
        Value::String(ws.display().to_string()),
    );
    extra
}

fn fail(code: i32, elapsed: f64, err: String, extra: Map<String, Value>) -> AdapterResult {
    AdapterResult {
        ok: false,
        exit_code: code,
        elapsed_sec: elapsed,
        extra_meta: extra,
        error: Some(err),
        ..AdapterResult::default()
    }
}
