//! Output sanitization, error classification, and per-run validation.

use std::sync::OnceLock;

use regex::Regex;
use serde_json::Value;

use crate::schema::{AdapterResult, ValidatorConfig};
use crate::util::{num_i, obj_pairs, py_json_dumps, py_list_strings, py_splitlines, python_run};

const AROUTER_INFO_PREFIX: &str = "\u{2139}\u{fe0f}  [arouter]";
const LOAD_SKILL_MARKER: &str = "\u{25b8} load_skill";

#[derive(Debug, Clone)]
pub struct ValidationOutcome {
    pub passed: bool,
    pub systemic_stop: bool,
    pub code: i32,
    pub reason: String,
    pub cleaned_body: String,
    pub recovery_note: String,
}

impl ValidationOutcome {
    fn fail(code: i32, reason: impl Into<String>, cleaned_body: impl Into<String>, recovery_note: &str) -> Self {
        Self {
            passed: false,
            systemic_stop: false,
            code,
            reason: reason.into(),
            cleaned_body: cleaned_body.into(),
            recovery_note: recovery_note.to_string(),
        }
    }
}

#[derive(Debug, Clone)]
pub enum ValidatorError {
    Hook(String),
    Regex(String),
}

impl std::fmt::Display for ValidatorError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            ValidatorError::Hook(msg) | ValidatorError::Regex(msg) => f.write_str(msg),
        }
    }
}

impl std::error::Error for ValidatorError {}

fn ansi_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new("\u{1b}\\[[0-9;?]*[A-Za-z]").expect("ansi regex"))
}

fn default_marker_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        regex::RegexBuilder::new("VERDICT|NOT READY|READY")
            .case_insensitive(true)
            .build()
            .expect("marker regex")
    })
}

pub fn strip_ansi(text: &str) -> String {
    ansi_re().replace_all(text, "").into_owned()
}

pub fn validate_result(res: &AdapterResult, cfg: &ValidatorConfig, allow_turn1_skill_recovery: bool) -> ValidationOutcome {
    let clean_raw = strip_ansi(if res.raw_output.is_empty() { &res.content } else { &res.raw_output });
    let err_text = strip_ansi(res.error.as_deref().unwrap_or(""));
    let combined_low = format!("{clean_raw}\n{err_text}").to_lowercase();

    if cfg.forbid_auto_compact
        && (combined_low.contains("exceeded auto-compact threshold") || combined_low.contains("compacting the conversation"))
    {
        return ValidationOutcome {
            passed: false,
            systemic_stop: true,
            code: 42,
            reason: "Unexpected auto-compaction triggered".into(),
            cleaned_body: String::new(),
            recovery_note: "NO".into(),
        };
    }

    if combined_low.contains("context length exceeded") || combined_low.contains("maximum context length") {
        return ValidationOutcome::fail(
            46,
            "CONTEXT_OVERFLOW: Context length exceeded (tokenizer overflow)",
            "",
            "NO",
        );
    }

    if !res.ok {
        let http_status = res.extra_meta.get("http_status").and_then(|v| v.as_i64());
        let pre = res.extra_meta.get("pre_filtered_404").is_some_and(crate::util::py_truthy);
        let is_404 = res.exit_code == 404 || http_status == Some(404) || combined_low.contains("http 404") || pre;
        let code = if is_404 { 404 } else if res.exit_code == 0 { 1 } else { res.exit_code };
        let reason = res
            .error
            .clone()
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| format!("Adapter failed (rc={code})"));
        return ValidationOutcome::fail(code, reason, "", "NO");
    }

    let body_source = if res.content.is_empty() { clean_raw } else { strip_ansi(&res.content) };
    let mut lines: Vec<String> = py_splitlines(&body_source)
        .into_iter()
        .filter(|ln| {
            let stripped = ln.trim_start();
            !stripped.starts_with(AROUTER_INFO_PREFIX) && !stripped.starts_with("[arouter]")
        })
        .map(str::to_string)
        .collect();

    if combined_low.contains("maximum number of actions i can do without user input") {
        return ValidationOutcome::fail(44, "Model invoked tool/load_skill and hit max-turns limit", "", "NO");
    }

    let joined = lines.join("\n");
    let joined_low = joined.to_lowercase();
    let mut recovery_note = "NO".to_string();
    let has_skill = joined.contains(LOAD_SKILL_MARKER) || joined_low.contains("# loaded skill:");
    if has_skill && cfg.forbid_tool_abort {
        if !allow_turn1_skill_recovery {
            return ValidationOutcome::fail(44, "Model invoked load_skill in zero-tool run", "", "NO");
        }
        if let Some(err) = cfg.regex_errors.first() {
            return ValidationOutcome::fail(45, err.clone(), "", "NO");
        }
        let mut skill_end = 0usize;
        for (idx, ln) in lines.iter().enumerate() {
            let low = ln.to_lowercase();
            if ln.contains(LOAD_SKILL_MARKER) || low.contains("skill '") || low.contains("# loaded skill:") {
                skill_end = skill_end.max(idx + 1);
            }
        }
        let mut audit_start: Option<usize> = None;
        for idx in skill_end..lines.len() {
            if marker_hit(cfg, &lines[idx]) {
                if idx > skill_end && headerish(lines[idx - 1].trim_start()) {
                    audit_start = Some(skill_end.max(idx - 1));
                } else {
                    audit_start = Some(idx);
                }
                break;
            }
        }
        let Some(start) = audit_start else {
            return ValidationOutcome::fail(
                44,
                "Model invoked load_skill and emitted no recoverable Turn-2 response",
                "",
                "NO",
            );
        };
        lines = lines[start..].to_vec();
        recovery_note = "YES (Turn-1 load_skill stripped)".into();
    }

    let mut body = lines.join("\n");
    body = body.trim().to_string();
    if !body.is_empty() {
        body.push('\n');
    }
    let body_bytes = body.len();
    if res.finish_reason.as_deref() == Some("length") || (body_bytes as i64) < cfg.min_bytes {
        let exhausted = res.finish_reason.as_deref() == Some("length") || combined_low.contains("output-token limit");
        let finish = res.finish_reason.as_deref().filter(|s| !s.is_empty()).unwrap_or("n/a");
        let msg = if exhausted {
            format!("Output-token limit exhausted ({body_bytes} B visible, finish_reason={finish})")
        } else {
            format!("Captured output under {} bytes ({body_bytes} B)", cfg.min_bytes)
        };
        return ValidationOutcome::fail(43, msg, body, &recovery_note);
    }

    if let Some(err) = cfg.regex_errors.first() {
        return ValidationOutcome::fail(45, err.clone(), body, &recovery_note);
    }
    if !cfg.require_any_patterns.is_empty() && !cfg.any_re.iter().any(|re| re.is_match(&body)) {
        return ValidationOutcome::fail(
            45,
            format!(
                "Output missing required marker (any of {})",
                py_list_strings(&cfg.require_any_patterns)
            ),
            body,
            &recovery_note,
        );
    }
    for (pat, re) in cfg.require_all_patterns.iter().zip(cfg.all_re.iter()) {
        if !re.is_match(&body) {
            return ValidationOutcome::fail(
                45,
                format!("Output missing required marker: {pat}"),
                body,
                &recovery_note,
            );
        }
    }

    if let Some(hook) = &cfg.custom_python_hook {
        match run_hook(hook, res, &body, cfg) {
            Ok(HookRet::Outcome(out)) => return out,
            Ok(HookRet::Reject(msg)) => return ValidationOutcome::fail(47, msg, body, &recovery_note),
            Ok(HookRet::Pass) => {}
            Err(err) => {
                return ValidationOutcome::fail(
                    47,
                    format!("Custom validator hook error ({hook}): {err}"),
                    body,
                    &recovery_note,
                );
            }
        }
    }

    ValidationOutcome {
        passed: true,
        systemic_stop: false,
        code: 0,
        reason: "OK".into(),
        cleaned_body: body,
        recovery_note,
    }
}

fn headerish(s: &str) -> bool {
    s.starts_with('#') || s.starts_with("**")
}

fn marker_hit(cfg: &ValidatorConfig, line: &str) -> bool {
    if cfg.require_any_patterns.is_empty() {
        default_marker_re().is_match(line)
    } else {
        cfg.any_re.iter().any(|re| re.is_match(line))
    }
}

enum HookRet {
    Pass,
    Reject(String),
    Outcome(ValidationOutcome),
}

fn run_hook(hook: &str, res: &AdapterResult, body: &str, cfg: &ValidatorConfig) -> Result<HookRet, String> {
    let payload = obj_pairs(vec![
        ("hook", Value::String(hook.to_string())),
        ("body", Value::String(body.to_string())),
        ("res", res_value(res)),
        ("cfg", cfg_value(cfg)),
    ]);
    let (status, stdout, stderr) = python_run(HOOK_SCRIPT, py_json_dumps(&payload).as_bytes())?;
    if !status.success() {
        let err = stderr.trim();
        return Err(if err.is_empty() { "custom hook failed".into() } else { err.to_string() });
    }
    let parsed: Value = serde_json::from_str(stdout.trim()).map_err(|e| e.to_string())?;
    let kind = parsed.get("kind").and_then(|v| v.as_str()).unwrap_or("");
    match kind {
        "outcome" => Ok(HookRet::Outcome(ValidationOutcome {
            passed: parsed.get("passed").and_then(|v| v.as_bool()).unwrap_or(false),
            systemic_stop: parsed.get("systemic_stop").and_then(|v| v.as_bool()).unwrap_or(false),
            code: parsed.get("code").and_then(|v| v.as_i64()).unwrap_or(47) as i32,
            reason: parsed.get("reason").and_then(|v| v.as_str()).unwrap_or("").to_string(),
            cleaned_body: parsed.get("cleaned_body").and_then(|v| v.as_str()).unwrap_or("").to_string(),
            recovery_note: parsed
                .get("recovery_note")
                .and_then(|v| v.as_str())
                .unwrap_or("NO")
                .to_string(),
        })),
        "tuple" => {
            let ok = parsed.get("ok").and_then(|v| v.as_bool()).unwrap_or(false);
            if ok {
                Ok(HookRet::Pass)
            } else {
                let msg = parsed.get("msg").and_then(|v| v.as_str()).unwrap_or("");
                let msg = if msg.is_empty() {
                    "Custom validator hook rejected output".into()
                } else {
                    msg.to_string()
                };
                Ok(HookRet::Reject(msg))
            }
        }
        _ => {
            let ok = parsed.get("ok").and_then(|v| v.as_bool()).unwrap_or(false);
            if ok {
                Ok(HookRet::Pass)
            } else {
                Ok(HookRet::Reject(format!("Custom validator hook rejected output ({hook})")))
            }
        }
    }
}

fn res_value(res: &AdapterResult) -> Value {
    obj_pairs(vec![
        ("ok", Value::Bool(res.ok)),
        ("exit_code", num_i(res.exit_code as i64)),
        ("elapsed_sec", crate::util::num_f(res.elapsed_sec)),
        ("raw_output", Value::String(res.raw_output.clone())),
        ("content", Value::String(res.content.clone())),
        ("reasoning", Value::String(res.reasoning.clone())),
        (
            "finish_reason",
            res.finish_reason.clone().map(Value::String).unwrap_or(Value::Null),
        ),
        ("usage", Value::Object(res.usage.clone())),
        ("extra_meta", Value::Object(res.extra_meta.clone())),
        ("error", res.error.clone().map(Value::String).unwrap_or(Value::Null)),
    ])
}

fn cfg_value(cfg: &ValidatorConfig) -> Value {
    let mut any = Vec::new();
    for p in &cfg.require_any_patterns {
        any.push(Value::String(p.clone()));
    }
    let mut all = Vec::new();
    for p in &cfg.require_all_patterns {
        all.push(Value::String(p.clone()));
    }
    obj_pairs(vec![
        ("min_bytes", num_i(cfg.min_bytes)),
        ("forbid_auto_compact", Value::Bool(cfg.forbid_auto_compact)),
        ("forbid_tool_abort", Value::Bool(cfg.forbid_tool_abort)),
        ("require_any_patterns", Value::Array(any)),
        ("require_all_patterns", Value::Array(all)),
        (
            "custom_python_hook",
            cfg.custom_python_hook.clone().map(Value::String).unwrap_or(Value::Null),
        ),
    ])
}

const HOOK_SCRIPT: &str = r#"
import importlib, importlib.util, json, sys
from pathlib import Path
payload = json.load(sys.stdin)
hook = payload["hook"]
body = payload["body"]

class Obj:
    def __init__(self, d):
        for k, v in d.items():
            setattr(self, k, v)

orig_stdout = sys.stdout
sys.stdout = sys.stderr
try:
    target, func_name = hook.rsplit(":", 1)
    target = target.strip()
    func_name = func_name.strip()
    p = Path(target)
    if target.endswith(".py") or p.is_file():
        spec = importlib.util.spec_from_file_location("abench_custom_hook", str(p))
        if spec is None or spec.loader is None:
            raise RuntimeError("Cannot load custom hook module from %s" % p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    else:
        mod = importlib.import_module(target)
    fn = getattr(mod, func_name, None)
    if not callable(fn):
        raise RuntimeError("Custom hook '%s' is not callable" % hook)
    ret = fn(Obj(payload["res"]), body, Obj(payload["cfg"]))
    ValidationOutcome = None
    try:
        from bench.validators import ValidationOutcome as _VO
        ValidationOutcome = _VO
    except Exception:
        pass
    name = ret.__class__.__name__
    if (ValidationOutcome is not None and isinstance(ret, ValidationOutcome)) or name == "ValidationOutcome":
        out = {
            "kind": "outcome",
            "passed": bool(ret.passed),
            "systemic_stop": bool(getattr(ret, "systemic_stop", False)),
            "code": int(ret.code),
            "reason": str(ret.reason),
            "cleaned_body": str(getattr(ret, "cleaned_body", "")),
            "recovery_note": str(getattr(ret, "recovery_note", "NO")),
        }
    elif isinstance(ret, tuple) and len(ret) == 2:
        out = {"kind": "tuple", "ok": bool(ret[0]), "msg": str(ret[1])}
    else:
        out = {"kind": "bool", "ok": bool(ret)}
    sys.stdout = orig_stdout
    json.dump(out, orig_stdout)
    orig_stdout.flush()
except Exception as exc:
    sys.stderr.write(str(exc))
    sys.exit(1)
"#;

