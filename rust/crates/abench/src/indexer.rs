//! Batch index and machine-readable summary for abench suites.

use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use regex::Regex;
use serde_json::{Map, Value};

use crate::schema::{RunSpec, SuiteConfig};
use crate::util::{
    atomic_write_str, num_f, num_i, obj_pairs, py_int, py_json_dumps, py_splitlines, py_str, py_truthy,
    read_replace, round_digits, utc_now, utc_stamp,
};

fn meta_line_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^- ([^:]+):\s*(.+?)\s*$").expect("meta line regex"))
}

pub fn parse_report_metadata(report_path: &Path) -> Map<String, Value> {
    let mut meta = Map::new();
    let Ok(text) = read_replace(report_path) else {
        return meta;
    };
    let mut in_meta = false;
    for raw in py_splitlines(&text) {
        let line = raw.trim();
        if line == "## Metadata" {
            in_meta = true;
            continue;
        }
        if in_meta && line.starts_with("## ") {
            break;
        }
        if in_meta {
            if let Some(caps) = meta_line_re().captures(line) {
                let key = caps.get(1).map(|m| m.as_str().trim()).unwrap_or("");
                let val = caps.get(2).map(|m| m.as_str().trim()).unwrap_or("");
                if !key.is_empty() {
                    meta.insert(key.to_string(), Value::String(val.to_string()));
                }
            }
        }
    }
    meta
}

fn parse_usage_field(raw: &str) -> Map<String, Value> {
    let s = raw.trim().trim_matches('`');
    if s.is_empty() || s.eq_ignore_ascii_case("n/a") {
        return Map::new();
    }
    match serde_json::from_str::<Value>(s) {
        Ok(Value::Object(map)) => map,
        _ => Map::new(),
    }
}

fn reasoning_tokens(usage: &Map<String, Value>) -> Option<i64> {
    let Some(Value::Object(details)) = usage.get("completion_tokens_details") else {
        return None;
    };
    let raw = details.get("reasoning_tokens")?;
    if raw.is_null() {
        return None;
    }
    py_int(raw).ok()
}

fn estimate_cost(spec: &RunSpec, usage: &Map<String, Value>) -> Option<f64> {
    if spec.input_cost_per_1m.is_none() && spec.output_cost_per_1m.is_none() {
        return None;
    }
    let prompt = usage.get("prompt_tokens");
    let comp = usage.get("completion_tokens");
    let prompt_missing = prompt.map(Value::is_null).unwrap_or(true);
    let comp_missing = comp.map(Value::is_null).unwrap_or(true);
    if prompt_missing && comp_missing {
        return None;
    }
    let in_rate = spec.input_cost_per_1m.unwrap_or(0.0);
    let out_rate = spec.output_cost_per_1m.unwrap_or(0.0);
    let pt = prompt.filter(|v| !v.is_null()).and_then(|v| py_int(v).ok()).unwrap_or(0);
    let ct = comp.filter(|v| !v.is_null()).and_then(|v| py_int(v).ok()).unwrap_or(0);
    let cost = (pt as f64 / 1_000_000.0) * in_rate + (ct as f64 / 1_000_000.0) * out_rate;
    Some(round_digits(cost, 4))
}

fn load_latest_jsonl(path: &Path) -> Map<String, Value> {
    let mut latest = Map::new();
    let Ok(text) = read_replace(path) else {
        return latest;
    };
    for raw in py_splitlines(&text) {
        let raw = raw.trim();
        if raw.is_empty() {
            continue;
        }
        let Ok(Value::Object(rec)) = serde_json::from_str::<Value>(raw) else {
            continue;
        };
        if let Some(slug) = rec.get("slug").and_then(|v| v.as_str()) {
            latest.insert(slug.to_string(), Value::Object(rec));
        }
    }
    latest
}

fn digit_int(v: &Value) -> i64 {
    if let Ok(n) = py_int(v) {
        if n >= 0 {
            return n;
        }
    }
    let s = match v {
        Value::String(s) => s.clone(),
        other => py_str(other),
    };
    if !s.is_empty() && s.chars().all(|c| c.is_ascii_digit()) {
        s.parse().unwrap_or(0)
    } else {
        0
    }
}

fn elapsed_from(meta: &Map<String, Value>, jrec: &Value) -> String {
    if let Some(Value::String(s)) = meta.get("Elapsed Time") {
        if !s.is_empty() {
            return s.clone();
        }
    }
    let Some(raw) = jrec.get("elapsed_sec") else {
        return "n/a".into();
    };
    if raw.is_null() {
        return "n/a".into();
    }
    match py_int(raw) {
        Ok(n) => format!("{n}s"),
        Err(_) => "n/a".into(),
    }
}

pub fn build_suite_index(
    suite: &SuiteConfig,
    out_md_path: Option<&Path>,
    write_jsonl_path: Option<&Path>,
) -> Result<(String, Vec<Value>, Option<PathBuf>), String> {
    let out_dir = Path::new(&suite.output_dir);
    let jsonl_map = load_latest_jsonl(&Path::new(&suite.work_dir).join("results.jsonl"));
    let mut rows = Vec::new();
    let mut pass_n = 0i64;
    let mut fail_n = 0i64;
    let mut pre_n = 0i64;
    let mut missing_n = 0i64;

    for spec in &suite.runs {
        let report_path = out_dir.join(&spec.out_filename);
        let meta = parse_report_metadata(&report_path);
        let empty = Value::Object(Map::new());
        let jrec = jsonl_map.get(&spec.slug).unwrap_or(&empty);
        let mut status = match meta.get("Status Tag") {
            Some(Value::String(s)) if !s.is_empty() => s.clone(),
            _ => match jrec.get("passed") {
                Some(Value::Bool(true)) => "PASS".into(),
                Some(Value::Bool(false)) => "FAIL".into(),
                _ => "MISSING".into(),
            },
        };
        if status == "PASS" {
            pass_n += 1;
        } else if status == "404" || spec.pre_filtered_status.is_some() {
            if status == "MISSING" {
                status = spec.pre_filtered_status.clone().unwrap_or_else(|| "404".into());
            }
            pre_n += 1;
        } else if status == "MISSING" {
            missing_n += 1;
        } else {
            fail_n += 1;
        }
        let elapsed = elapsed_from(&meta, jrec);
        let parsed_usage = parse_usage_field(meta.get("Token Usage").and_then(|v| v.as_str()).unwrap_or(""));
        let usage = if !parsed_usage.is_empty() {
            parsed_usage
        } else if let Some(Value::Object(obj)) = jrec.get("usage") {
            obj.clone()
        } else {
            Map::new()
        };
        let prompt_tokens = usage.get("prompt_tokens").cloned().unwrap_or(Value::Null);
        let completion_tokens = usage.get("completion_tokens").cloned().unwrap_or(Value::Null);
        let reasoning = reasoning_tokens(&usage).map(num_i).unwrap_or(Value::Null);
        let cost = estimate_cost(spec, &usage).map(num_f).unwrap_or(Value::Null);
        let out_src = match meta.get("Output Bytes") {
            Some(Value::String(s)) if !s.is_empty() => Value::String(s.clone()),
            _ => jrec.get("content_bytes").cloned().unwrap_or(Value::from(0)),
        };
        let reason = first_text(&[
            meta.get("Failure Reason"),
            jrec.get("reason"),
            meta.get("Note"),
        ]);
        rows.push(obj_pairs(vec![
            ("slug", Value::String(spec.slug.clone())),
            ("adapter", Value::String(spec.adapter.clone())),
            ("model", Value::String(spec.model.clone())),
            ("mode", Value::String(spec.mode.clone())),
            ("status", Value::String(status)),
            ("elapsed", Value::String(elapsed)),
            ("output_bytes", num_i(digit_int(&out_src))),
            ("prompt_tokens", prompt_tokens),
            ("completion_tokens", completion_tokens),
            ("reasoning_tokens", reasoning),
            ("cost_usd", cost),
            ("reason", Value::String(reason)),
            ("out_file", Value::String(spec.out_filename.clone())),
            ("report_exists", Value::Bool(report_path.is_file())),
        ]));
    }

    let mut lines = vec![
        format!("# {} — Batch Index", suite.title),
        String::new(),
        format!("- Suite ID: `{}`", suite.suite_id),
        format!("- Generated (UTC): {}", utc_now()),
        format!("- Summary: {pass_n} PASS, {fail_n} FAIL, {pre_n} pre-filtered/404, {missing_n} missing"),
    ];
    if let Some(art) = &suite.artifact {
        let sha = art
            .expected_sha256
            .as_ref()
            .map(|s| format!(" (expected SHA-256: `{s}`)"))
            .unwrap_or_default();
        lines.push(format!("- Target Artifact: `{}`{sha}", art.path));
    }
    lines.extend([
        String::new(),
        "## Run Results".into(),
        String::new(),
        "| # | Slug | Adapter | Model | Status | Elapsed | Output B | Report File |".into(),
        "| :-: | :--- | :--- | :--- | :--- | :---: | :---: | :--- |".into(),
    ]);
    for (i, row) in rows.iter().enumerate() {
        let status = row.get("status").and_then(|v| v.as_str()).unwrap_or("");
        let reason = row.get("reason").and_then(|v| v.as_str()).unwrap_or("");
        let status_disp = if status == "FAIL" && !reason.is_empty() {
            let clean = reason.split_whitespace().collect::<Vec<_>>().join(" ").replace('|', "/");
            let clean: String = clean.chars().take(80).collect();
            format!("FAIL ({clean})")
        } else {
            status.to_string()
        };
        lines.push(format!(
            "| {} | `{}` | `{}` | `{}` | {status_disp} | {} | {} | `{}` |",
            i + 1,
            row.get("slug").and_then(|v| v.as_str()).unwrap_or(""),
            row.get("adapter").and_then(|v| v.as_str()).unwrap_or(""),
            row.get("model").and_then(|v| v.as_str()).unwrap_or(""),
            row.get("elapsed").and_then(|v| v.as_str()).unwrap_or(""),
            row.get("output_bytes").map(py_str).unwrap_or_else(|| "0".into()),
            row.get("out_file").and_then(|v| v.as_str()).unwrap_or(""),
        ));
    }
    lines.extend([
        String::new(),
        "## Token & Cost Summary".into(),
        String::new(),
        "| Slug | Prompt Tokens | Completion Tokens | Reasoning Tokens | Est. Cost (USD) |".into(),
        "| :--- | :---: | :---: | :---: | :---: |".into(),
    ]);
    for row in &rows {
        let cost = match row.get("cost_usd") {
            Some(Value::Number(n)) => format!("${:.4}", n.as_f64().unwrap_or(0.0)),
            _ => "n/a".into(),
        };
        lines.push(format!(
            "| `{}` | {} | {} | {} | {cost} |",
            row.get("slug").and_then(|v| v.as_str()).unwrap_or(""),
            tok(row.get("prompt_tokens")),
            tok(row.get("completion_tokens")),
            tok(row.get("reasoning_tokens")),
        ));
    }
    lines.push(String::new());
    let md_text = lines.join("\n");
    let mut written = None;
    if let Some(path) = out_md_path {
        atomic_write_str(path, &md_text).map_err(|e| e.to_string())?;
        written = Some(path.to_path_buf());
    }
    if let Some(path) = write_jsonl_path {
        let mut body = String::new();
        for row in &rows {
            body.push_str(&py_json_dumps(row));
            body.push('\n');
        }
        atomic_write_str(path, &body).map_err(|e| e.to_string())?;
    }
    Ok((md_text, rows, written))
}

fn first_text(cands: &[Option<&Value>]) -> String {
    for v in cands.iter().flatten() {
        if py_truthy(v) {
            return py_str(v);
        }
    }
    String::new()
}

fn tok(v: Option<&Value>) -> String {
    match v {
        None | Some(Value::Null) => "n/a".into(),
        Some(other) => py_str(other),
    }
}

pub fn default_index_path(suite: &SuiteConfig) -> PathBuf {
    Path::new(&suite.output_dir).join(format!("{}_{}_index.md", utc_stamp(), suite.suite_id))
}
