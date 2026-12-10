//! Sequential benchmark queue with resume, SHA checks, and reporting.

use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::thread;
use std::time::Duration;

use serde_json::Value;

use crate::adapters::get_adapter;
use crate::notify::notify_telegram_best_effort;
use crate::schema::{sha256_file, RunSpec, SuiteConfig};
use crate::util::{
    atomic_append, atomic_write_str, num_f, num_i, obj_pairs, println_out, py_json_dumps, py_json_dumps_pretty,
    py_splitlines, py_truthy, read_replace, utc_now,
};
use crate::validators::validate_result;

#[derive(Debug, Clone)]
pub enum RunnerError {
    Io(String),
    Contract(String),
}

impl std::fmt::Display for RunnerError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            RunnerError::Io(msg) | RunnerError::Contract(msg) => f.write_str(msg),
        }
    }
}

impl std::error::Error for RunnerError {}

pub struct BenchmarkRunner {
    pub suite: SuiteConfig,
    work_dir: PathBuf,
    out_dir: PathBuf,
    state_file: PathBuf,
    results_jsonl: PathBuf,
    meta_file: PathBuf,
    stop_file: PathBuf,
}

impl BenchmarkRunner {
    pub fn new(suite: SuiteConfig) -> Result<Self, RunnerError> {
        let work_dir = PathBuf::from(&suite.work_dir);
        let out_dir = PathBuf::from(&suite.output_dir);
        fs::create_dir_all(&work_dir).map_err(|e| RunnerError::Io(e.to_string()))?;
        fs::create_dir_all(&out_dir).map_err(|e| RunnerError::Io(e.to_string()))?;
        Ok(Self {
            state_file: work_dir.join("state.txt"),
            results_jsonl: work_dir.join("results.jsonl"),
            meta_file: work_dir.join("suite_meta.json"),
            stop_file: out_dir.join("BENCH_STOPPED.md"),
            work_dir,
            out_dir,
            suite,
        })
    }

    fn log(&self, msg: &str) {
        println_out(&format!("[{}] {msg}", utc_now()));
    }

    fn set_state(&self, pairs: &[(&str, String)]) -> Result<(), String> {
        let mut body = format!("UPDATED_UTC={}\n", utc_now());
        for (k, v) in pairs {
            body.push_str(&format!("{k}={v}\n"));
        }
        atomic_write_str(&self.state_file, &body).map_err(|e| e.to_string())
    }

    fn write_meta(&self) -> Result<(), String> {
        let payload = obj_pairs(vec![
            ("suite_id", Value::String(self.suite.suite_id.clone())),
            ("title", Value::String(self.suite.title.clone())),
            ("output_dir", Value::String(self.suite.output_dir.clone())),
            ("work_dir", Value::String(self.suite.work_dir.clone())),
            (
                "manifest_path",
                self.suite.manifest_path.clone().map(Value::String).unwrap_or(Value::Null),
            ),
            ("updated_utc", Value::String(utc_now())),
        ]);
        atomic_write_str(&self.meta_file, &format!("{}\n", py_json_dumps_pretty(&payload))).map_err(|e| e.to_string())
    }

    fn trigger_stop(&self, reason: &str, code: i32, model: &str, slug: &str) -> i32 {
        let body = format!(
            "# abench Systemic Hard Stop\n\n- Timestamp (UTC): {}\n- Suite: `{}`\n- Run: `{slug}` (`{model}`)\n- Code: {code}\n- Reason: {reason}\n",
            utc_now(),
            self.suite.suite_id
        );
        let _ = atomic_write_str(&self.stop_file, &body);
        let _ = self.set_state(&[
            ("STATE", "STOPPED_SYSTEMIC".into()),
            ("STAGE", "STOPPED_SYSTEMIC".into()),
            ("CODE", code.to_string()),
            ("REASON", reason.to_string()),
        ]);
        self.log(&format!("HARD STOP (code={code}): {reason}"));
        notify_telegram_best_effort(
            &format!("[abench] HARD STOP {} at {slug} (rc={code}): {reason}", self.suite.suite_id),
            &self.suite.suite_id,
        );
        1
    }

    pub fn verify_artifact(&self) -> Result<Option<String>, String> {
        verify_artifact_text(&self.suite)
    }

    fn write_report(&self, spec: &RunSpec, status: &str, meta: &[(String, String)], body: &str) -> Result<(), String> {
        let mut lines = vec![
            "# Bundle Audit / Benchmark Report".to_string(),
            String::new(),
            "## Metadata".to_string(),
            format!("- Suite: `{}`", self.suite.suite_id),
            format!("- Model: `{}`", spec.model),
            format!("- Adapter: `{}` (mode=`{}`)", spec.adapter, spec.mode),
        ];
        if !spec.thinking_note.is_empty() {
            lines.push(format!("- Thinking Setting: {}", spec.thinking_note));
        }
        for (k, v) in meta {
            lines.push(format!("- {k}: {v}"));
        }
        lines.push(format!("- Status Tag: {status}"));
        lines.push(String::new());
        lines.push(if status == "PASS" { "## Model Output".into() } else { "## Failure Snippet".into() });
        lines.push(String::new());
        lines.push(body.trim().to_string());
        lines.push(String::new());
        atomic_write_str(&self.out_dir.join(&spec.out_filename), &lines.join("\n")).map_err(|e| e.to_string())
    }

    fn append_jsonl(&self, record: &Value) -> Result<(), String> {
        atomic_append(&self.results_jsonl, &format!("{}\n", py_json_dumps(record))).map_err(|e| e.to_string())
    }

    pub fn run(&self, only_slugs: Option<&[String]>, force: bool) -> i32 {
        if let Err(err) = self.write_meta() {
            self.log(&format!("ERROR: {err}"));
            return 1;
        }
        if self.stop_file.exists() {
            let _ = fs::remove_file(&self.stop_file);
        }
        let artifact_text = match self.verify_artifact() {
            Ok(text) => text,
            Err(err) => return self.trigger_stop(&err, 41, "suite", "suite"),
        };
        let staged = match &artifact_text {
            Some(text) => format!("{}\n\n---\n\n{text}", self.suite.user_prompt),
            None => self.suite.user_prompt.clone(),
        };
        let filter = only_slugs.filter(|s| !s.is_empty()).map(|slugs| {
            let set: HashSet<&str> = slugs.iter().map(String::as_str).collect();
            set
        });
        let total = self.suite.runs.len();
        let mut ran_any = false;
        let mut consec_fails = 0i64;
        let mut pass_count = 0i64;
        let mut fail_count = 0i64;
        let mut skip_count = 0i64;
        self.log(&format!("=== abench START suite={} runs={total} ===", self.suite.suite_id));

        for (idx0, spec) in self.suite.runs.iter().enumerate() {
            let idx = idx0 + 1;
            if filter.as_ref().is_some_and(|set| !set.contains(spec.slug.as_str())) {
                continue;
            }
            let out_path = self.out_dir.join(&spec.out_filename);
            if let Some(status) = &spec.pre_filtered_status {
                let note = spec.pre_filtered_reason.clone().unwrap_or_else(|| "Pre-filtered endpoint.".into());
                if self
                    .write_report(spec, status, &[("Elapsed Time".into(), "0s".into()), ("Note".into(), note.clone())], &note)
                    .is_err()
                {
                    return 1;
                }
                let code = if !status.is_empty() && status.chars().all(|c| c.is_ascii_digit()) {
                    status.parse::<i64>().unwrap_or(404)
                } else {
                    404
                };
                let rec = obj_pairs(vec![
                    ("timestamp", Value::String(utc_now())),
                    ("slug", Value::String(spec.slug.clone())),
                    ("adapter", Value::String(spec.adapter.clone())),
                    ("model", Value::String(spec.model.clone())),
                    ("status", Value::String(status.clone())),
                    ("passed", Value::Bool(false)),
                    ("code", num_i(code)),
                    ("reason", Value::String(note.clone())),
                    ("elapsed_sec", num_f(0.0)),
                    ("content_bytes", num_i(0)),
                    ("out_file", Value::String(spec.out_filename.clone())),
                ]);
                let _ = self.append_jsonl(&rec);
                self.log(&format!("[{idx}/{total}] {status} (pre-filtered) {}", spec.slug));
                continue;
            }
            if !force && is_pass_report(&out_path) {
                self.log(&format!("[{idx}/{total}] SKIP (already PASS): {}", spec.out_filename));
                skip_count += 1;
                pass_count += 1;
                consec_fails = 0;
                let size = out_path.metadata().map(|m| m.len() as i64).unwrap_or(0);
                let rec = obj_pairs(vec![
                    ("timestamp", Value::String(utc_now())),
                    ("slug", Value::String(spec.slug.clone())),
                    ("adapter", Value::String(spec.adapter.clone())),
                    ("model", Value::String(spec.model.clone())),
                    ("status", Value::String("SKIP".into())),
                    ("passed", Value::Bool(true)),
                    ("code", num_i(0)),
                    ("reason", Value::String("already PASS".into())),
                    ("elapsed_sec", num_f(0.0)),
                    ("content_bytes", num_i(size)),
                    ("out_file", Value::String(spec.out_filename.clone())),
                ]);
                let _ = self.append_jsonl(&rec);
                continue;
            }
            if ran_any && self.suite.cooldown_sec > 0 {
                let _ = self.set_state(&[
                    ("STATE", "COOLDOWN".into()),
                    ("STAGE", "COOLDOWN".into()),
                    ("CURRENT", format!("[{idx}/{total}] {}", spec.model)),
                    ("COOLDOWN_SEC", self.suite.cooldown_sec.to_string()),
                    ("PASS", pass_count.to_string()),
                    ("FAIL", fail_count.to_string()),
                    ("SKIP", skip_count.to_string()),
                ]);
                self.log(&format!("Cooling down {}s for RPM hygiene...", self.suite.cooldown_sec));
                thread::sleep(Duration::from_secs(self.suite.cooldown_sec as u64));
            }
            ran_any = true;
            let Some(adapter) = get_adapter(&spec.adapter) else {
                return self.trigger_stop(&format!("Unknown adapter: {}", spec.adapter), 2, &spec.model, &spec.slug);
            };
            let _ = self.set_state(&[
                ("STATE", "RUNNING".into()),
                ("STAGE", "RUNNING".into()),
                ("CURRENT", format!("[{idx}/{total}] {}", spec.model)),
                ("ELAPSED", "0s".into()),
                ("REASONING_CHARS", "0".into()),
                ("CONTENT_CHARS", "0".into()),
                ("PASS", pass_count.to_string()),
                ("FAIL", fail_count.to_string()),
                ("SKIP", skip_count.to_string()),
            ]);
            self.log(&format!("[{idx}/{total}] START {} ({} / {})", spec.slug, spec.adapter, spec.model));
            let start_iso = utc_now();
            let runner_slug = spec.slug.clone();
            let model = spec.model.clone();
            let hb = |slug: &str, elapsed_s: i64, r_chars: i64, c_chars: i64| {
                self.log(&format!("[{slug}] STREAMING elapsed={elapsed_s}s reasoning_chars={r_chars} content_chars={c_chars}"));
                let _ = self.set_state(&[
                    ("STATE", "STREAMING".into()),
                    ("STAGE", "STREAMING".into()),
                    ("CURRENT", format!("[{idx}/{total}] {model}")),
                    ("ELAPSED", format!("{elapsed_s}s")),
                    ("REASONING_CHARS", r_chars.to_string()),
                    ("CONTENT_CHARS", c_chars.to_string()),
                    ("PASS", pass_count.to_string()),
                    ("FAIL", fail_count.to_string()),
                    ("SKIP", skip_count.to_string()),
                ]);
            };
            let res = adapter.run(&self.suite, spec, &staged, &self.work_dir, Some(&hb));
            let _ = runner_slug;
            let end_iso = utc_now();
            if let Err(err) = self.verify_artifact() {
                return self.trigger_stop(&err, 41, &spec.model, &spec.slug);
            }
            let allow = spec.params.get("allow_turn1_skill_recovery").is_some_and(py_truthy)
                || spec.params.get("strip_turn1_skill_recovery").is_some_and(py_truthy);
            let val = validate_result(&res, &self.suite.validators, allow);
            let pre404 = res.extra_meta.get("pre_filtered_404").is_some_and(py_truthy);
            let status_str = if val.passed {
                "PASS"
            } else if pre404 {
                "404"
            } else {
                "FAIL"
            };
            let rec = obj_pairs(vec![
                ("timestamp", Value::String(end_iso.clone())),
                ("slug", Value::String(spec.slug.clone())),
                ("adapter", Value::String(spec.adapter.clone())),
                ("model", Value::String(spec.model.clone())),
                ("status", Value::String(status_str.into())),
                ("passed", Value::Bool(val.passed)),
                ("code", num_i(val.code as i64)),
                ("reason", Value::String(val.reason.clone())),
                ("elapsed_sec", num_f(res.elapsed_sec)),
                (
                    "finish_reason",
                    res.finish_reason.clone().map(Value::String).unwrap_or(Value::Null),
                ),
                ("reasoning_chars", num_i(res.reasoning.chars().count() as i64)),
                ("content_bytes", num_i(val.cleaned_body.len() as i64)),
                ("usage", Value::Object(res.usage.clone())),
                ("extra_meta", Value::Object(res.extra_meta.clone())),
                ("out_file", Value::String(spec.out_filename.clone())),
            ]);
            let _ = self.append_jsonl(&rec);
            if val.systemic_stop {
                return self.trigger_stop(&val.reason, val.code, &spec.model, &spec.slug);
            }
            let mut meta = vec![
                ("Started".into(), start_iso),
                ("Finished".into(), end_iso),
                ("Elapsed Time".into(), format!("{}s", res.elapsed_sec as i64)),
                ("Exit Status".into(), val.code.to_string()),
                ("Finish Reason".into(), res.finish_reason.clone().filter(|s| !s.is_empty()).unwrap_or_else(|| "n/a".into())),
                ("Reasoning Chars".into(), res.reasoning.chars().count().to_string()),
                ("Output Bytes".into(), val.cleaned_body.len().to_string()),
                (
                    "Token Usage".into(),
                    if res.usage.is_empty() {
                        "n/a".into()
                    } else {
                        format!("`{}`", py_json_dumps(&Value::Object(res.usage.clone())))
                    },
                ),
            ];
            if !val.recovery_note.is_empty() && val.recovery_note != "NO" {
                meta.push(("Recovery".into(), val.recovery_note.clone()));
            }
            if let Some(Value::String(diff)) = res.extra_meta.get("git_diff_stat") {
                if !diff.is_empty() {
                    let last = py_splitlines(diff).last().copied().unwrap_or("").to_string();
                    meta.push(("Git Diff Stat".into(), format!("`{last}`")));
                }
            }
            if let Some(v) = res.extra_meta.get("tool_calls") {
                if !v.is_null() {
                    meta.push(("Tool Calls".into(), py_str_display(v)));
                }
            }
            if val.passed {
                pass_count += 1;
                consec_fails = 0;
                let _ = self.write_report(spec, "PASS", &meta, &val.cleaned_body);
                self.log(&format!(
                    "[{idx}/{total}] PASS {} ({}s, {} B)",
                    spec.slug,
                    res.elapsed_sec as i64,
                    val.cleaned_body.len()
                ));
            } else if pre404 {
                meta.push(("Note".into(), val.reason.clone()));
                let _ = self.write_report(spec, "404", &meta, &val.reason);
                self.log(&format!("[{idx}/{total}] 404 (pre-filtered) {}", spec.slug));
            } else {
                fail_count += 1;
                consec_fails += 1;
                let collapsed = val.reason.split_whitespace().collect::<Vec<_>>().join(" ");
                let collapsed: String = collapsed.chars().take(240).collect();
                meta.push(("Failure Reason".into(), collapsed));
                let raw = if !res.raw_output.is_empty() {
                    res.raw_output.as_str()
                } else {
                    res.error.as_deref().unwrap_or("")
                };
                let parts = py_splitlines(raw);
                let start = parts.len().saturating_sub(40);
                let snippet = parts[start..].join("\n");
                let _ = self.write_report(spec, "FAIL", &meta, &snippet);
                self.log(&format!(
                    "[{idx}/{total}] FAIL {} ({}s, rc={}): {}",
                    spec.slug,
                    res.elapsed_sec as i64,
                    val.code,
                    val.reason
                ));
                notify_telegram_best_effort(
                    &format!("[abench] FAIL {} (rc={}): {}", spec.slug, val.code, val.reason),
                    &self.suite.suite_id,
                );
                if consec_fails >= self.suite.max_consec_fails {
                    return self.trigger_stop(
                        &format!(
                            "{consec_fails} consecutive model failures (MAX_CONSEC_FAILS={})",
                            self.suite.max_consec_fails
                        ),
                        48,
                        &spec.model,
                        &spec.slug,
                    );
                }
            }
        }
        let _ = self.set_state(&[
            ("STATE", "COMPLETE".into()),
            ("STAGE", "COMPLETE".into()),
            ("PASS", pass_count.to_string()),
            ("FAIL", fail_count.to_string()),
            ("SKIP", skip_count.to_string()),
        ]);
        notify_telegram_best_effort(
            &format!(
                "[abench] COMPLETE {}: {pass_count} PASS ({skip_count} cached), {fail_count} FAIL",
                self.suite.suite_id
            ),
            &self.suite.suite_id,
        );
        self.log(&format!("=== abench COMPLETE: {pass_count} PASS ({skip_count} cached), {fail_count} FAIL ==="));
        0
    }
}

pub fn verify_artifact_text(suite: &SuiteConfig) -> Result<Option<String>, String> {
    let Some(art) = &suite.artifact else {
        return Ok(None);
    };
    let path = Path::new(&art.path);
    if !path.exists() {
        return Err(format!("Target artifact missing: {}", path.display()));
    }
    if let Some(expected) = &art.expected_sha256 {
        let got = sha256_file(path).map_err(|e| e.to_string())?;
        if &got != expected {
            return Err(format!("Artifact SHA-256 mismatch: got={got} expected={expected}"));
        }
    }
    if art.attach_mode == "inline" && path.is_file() {
        return fs::read_to_string(path).map(Some).map_err(|e| e.to_string());
    }
    Ok(None)
}

fn is_pass_report(path: &Path) -> bool {
    path.is_file() && read_replace(path).map(|t| t.contains("- Status Tag: PASS")).unwrap_or(false)
}

fn py_str_display(v: &Value) -> String {
    crate::util::py_str(v)
}
