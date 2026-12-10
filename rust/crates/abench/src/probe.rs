//! Fast preflight and optional lightweight ping probe.

use std::collections::HashSet;
use std::path::Path;

use serde_json::Value;

use crate::adapters::{get_adapter, is_known_nvidia_404};
use crate::schema::{sha256_file, RunSpec, SuiteConfig};
use crate::util::{num_i, py_int, py_str_repr};

pub const PING_PROMPT: &str = "Compute (17*23)+(41*19). Reply with ONLY the final integer.";
pub const PING_EXPECTED: &str = "1170";

pub fn run_probe(suite: &SuiteConfig, only_slugs: Option<&[String]>, live_ping: bool) -> (i32, Vec<String>) {
    let mut lines = Vec::new();
    let mut had_error = false;
    if let Some(art) = &suite.artifact {
        let ap = Path::new(&art.path);
        if !ap.exists() {
            lines.push(format!("[FAIL] artifact missing: {}", ap.display()));
            had_error = true;
        } else if let Some(expected) = &art.expected_sha256 {
            match sha256_file(ap) {
                Ok(got) if &got == expected => {
                    let name = ap.file_name().and_then(|s| s.to_str()).unwrap_or("");
                    lines.push(format!("[OK] artifact SHA verified: {name} ({}...)", &got[..got.len().min(12)]));
                }
                Ok(got) => {
                    lines.push(format!("[FAIL] artifact SHA mismatch: got={got} expected={expected}"));
                    had_error = true;
                }
                Err(err) => {
                    lines.push(format!("[FAIL] artifact SHA error: {err}"));
                    had_error = true;
                }
            }
        } else {
            lines.push(format!("[OK] artifact present: {}", ap.display()));
        }
    }

    let slug_filter = normalize_filter(only_slugs);
    if let Some(filter) = &slug_filter {
        let known: HashSet<&str> = suite.runs.iter().map(|r| r.slug.as_str()).collect();
        let mut unknown: Vec<&str> = filter.iter().map(String::as_str).filter(|s| !known.contains(s)).collect();
        unknown.sort();
        if !unknown.is_empty() {
            let mut avail: Vec<&str> = known.into_iter().collect();
            avail.sort();
            return (
                1,
                vec![format!(
                    "[FAIL] unknown --only slug(s): {} (available: {})",
                    unknown.join(", "),
                    avail.join(", ")
                )],
            );
        }
    }

    let probe_work = Path::new(&suite.work_dir).join("probe");
    if live_ping {
        if let Err(err) = std::fs::create_dir_all(&probe_work) {
            return (1, vec![format!("[FAIL] probe work dir: {err}")]);
        }
    }
    let mut probe_suite = suite.clone();
    probe_suite.system_prompt = "Answer concisely with zero tool calls.".into();
    probe_suite.user_prompt = PING_PROMPT.into();
    probe_suite.artifact = None;

    for spec in &suite.runs {
        if let Some(filter) = &slug_filter {
            if !filter.contains(&spec.slug) {
                continue;
            }
        }
        if spec.pre_filtered_status.is_some() || is_known_nvidia_404(&spec.model) {
            lines.push(format!(
                "[404] {} ({} / {}): known endpoint 404 (skipped)",
                spec.slug, spec.adapter, spec.model
            ));
            continue;
        }
        let Some(adapter) = get_adapter(&spec.adapter) else {
            lines.push(format!("[FAIL] {}: unknown adapter '{}'", spec.slug, spec.adapter));
            had_error = true;
            continue;
        };
        let (ok, msg) = adapter.preflight(spec);
        if !ok {
            lines.push(format!("[WARN] {} ({}): {msg}", spec.slug, spec.adapter));
            had_error = true;
            continue;
        }
        if !live_ping {
            lines.push(format!("[OK] {} ({} / {}): {msg}", spec.slug, spec.adapter, spec.model));
            continue;
        }
        let ping_spec = match ping_spec(spec) {
            Ok(spec) => spec,
            Err(err) => {
                lines.push(format!("[PING FAIL] {} ({} / {}): {err}", spec.slug, spec.adapter, spec.model));
                had_error = true;
                continue;
            }
        };
        let res = adapter.run(&probe_suite, &ping_spec, PING_PROMPT, &probe_work, None);
        let cleaned = res.content.replace(',', "");
        if res.ok && cleaned.contains(PING_EXPECTED) {
            lines.push(format!(
                "[PING OK] {} ({} / {}): {}s finish={} reasoning_chars={}",
                spec.slug,
                spec.adapter,
                spec.model,
                py_num(res.elapsed_sec),
                res.finish_reason.as_deref().filter(|s| !s.is_empty()).unwrap_or("n/a"),
                res.reasoning.chars().count()
            ));
        } else {
            had_error = true;
            let err_hint = res.error.clone().unwrap_or_else(|| {
                let got: String = res.content.trim().chars().take(80).collect();
                format!("expected '{PING_EXPECTED}', got {}", py_str_repr(&got))
            });
            lines.push(format!(
                "[PING FAIL] {} ({} / {}): rc={} {err_hint}",
                spec.slug, spec.adapter, spec.model, res.exit_code
            ));
        }
    }
    (if had_error { 1 } else { 0 }, lines)
}

fn normalize_filter(only: Option<&[String]>) -> Option<HashSet<String>> {
    let items = only?;
    if items.is_empty() {
        None
    } else {
        Some(items.iter().cloned().collect())
    }
}

fn ping_spec(spec: &RunSpec) -> Result<RunSpec, String> {
    let mut params = spec.params.clone();
    let max_tokens = match params.get("max_tokens") {
        None => 4096,
        Some(v) => py_int(v)?,
    };
    params.insert("max_tokens".into(), num_i(max_tokens.min(4096)));
    let sock = match params.get("sock_timeout_sec") {
        None => 120,
        Some(v) => py_int(v)?,
    };
    params.insert("sock_timeout_sec".into(), num_i(sock.min(120)));
    Ok(RunSpec {
        slug: format!("probe-{}", spec.slug),
        adapter: spec.adapter.clone(),
        model: spec.model.clone(),
        out_filename: format!("probe_{}.md", spec.slug),
        mode: spec.mode.clone(),
        thinking_note: String::new(),
        timeout_sec: spec.timeout_sec.min(120),
        params,
        pre_filtered_status: None,
        pre_filtered_reason: None,
        input_cost_per_1m: None,
        output_cost_per_1m: None,
    })
}

fn py_num(n: f64) -> String {
    if let Some(v) = serde_json::Number::from_f64(n) {
        Value::Number(v).to_string()
    } else {
        n.to_string()
    }
}
