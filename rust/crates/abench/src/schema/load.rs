//! JSON and YAML manifest loading. YAML is converted with `/usr/bin/python3`.

use std::fs;
use std::path::{Component, Path, PathBuf};

use regex::RegexBuilder;
use serde_json::{Map, Value};

use super::{ArtifactSpec, RunSpec, SchemaError, SuiteConfig, ValidatorConfig};
use crate::util::{py_float, py_int, py_json_dumps, py_repr, py_str, py_str_repr, py_truthy, python_run};

const YAML_TO_JSON: &str = r#"
import json, sys
try:
    import yaml
except ImportError:
    sys.stderr.write("PyYAML is required to load .yaml suites (pip install pyyaml, or use .json manifests).\n")
    sys.exit(2)
try:
    data = yaml.safe_load(sys.stdin.read())
except Exception as exc:
    sys.stderr.write(str(exc))
    sys.exit(1)
json.dump(data, sys.stdout)
"#;

const RUN_KEYS: &[&str] = &[
    "adapter",
    "input_cost_per_1m",
    "mode",
    "model",
    "out_filename",
    "output_cost_per_1m",
    "params",
    "pre_filtered_reason",
    "pre_filtered_status",
    "slug",
    "thinking_note",
    "timeout_sec",
];

const ARTIFACT_KEYS: &[&str] = &["attach_mode", "expected_sha256", "path"];

pub fn load_manifest(path: &Path) -> Result<SuiteConfig, SchemaError> {
    let text = fs::read_to_string(path).map_err(|e| SchemaError::Io(format!("failed to read {path:?}: {e}")))?;
    let data = if path.extension().and_then(|e| e.to_str()).map(|e| e.eq_ignore_ascii_case("json")).unwrap_or(false)
    {
        serde_json::from_str(&text).map_err(|e| SchemaError::Contract(e.to_string()))?
    } else {
        yaml_value(&text)?
    };
    let obj = data.as_object().ok_or_else(|| {
        SchemaError::Contract(format!("Suite manifest must be a mapping: {}", path.display()))
    })?;
    for key in ["suite_id", "output_dir", "user_prompt"] {
        if !obj.contains_key(key) || obj.get(key).is_some_and(Value::is_null) {
            return Err(SchemaError::Contract(format!(
                "Suite manifest missing required key '{key}': {}",
                path.display()
            )));
        }
    }
    let suite_id = py_str(&obj["suite_id"]);
    let title = match obj.get("title") {
        Some(v) if py_truthy(v) => py_str(v),
        _ => suite_id.clone(),
    };
    let output_dir = py_str(&obj["output_dir"]);
    let work_dir = match obj.get("work_dir") {
        Some(v) if py_truthy(v) => py_str(v),
        _ => format!("/tmp/abench-{suite_id}"),
    };
    let system_prompt = match obj.get("system_prompt") {
        Some(v) if py_truthy(v) => py_str(v),
        _ => String::new(),
    };
    let user_prompt = py_str(&obj["user_prompt"]);
    let artifact = match obj.get("artifact") {
        Some(Value::Object(map)) => Some(artifact_from(map)?),
        _ => None,
    };
    let cooldown_sec = match obj.get("cooldown_sec") {
        None => 30,
        Some(v) => py_int(v).map_err(SchemaError::Contract)?,
    };
    let max_consec_fails = match obj.get("max_consec_fails") {
        None => 3,
        Some(v) => py_int(v).map_err(SchemaError::Contract)?,
    };
    let validators = validators_from(obj.get("validators"))?;
    let mut runs = Vec::new();
    match obj.get("runs") {
        None | Some(Value::Null) => {}
        Some(Value::Array(items)) => {
            for item in items {
                let Some(map) = item.as_object() else {
                    return Err(SchemaError::Contract(format!(
                        "Each entry in 'runs' must be a mapping: {}",
                        py_repr(item)
                    )));
                };
                runs.push(run_from(map)?);
            }
        }
        Some(other) => {
            return Err(SchemaError::Contract(format!(
                "'runs' object is not iterable: {}",
                py_json_dumps(other)
            )));
        }
    }
    Ok(SuiteConfig {
        suite_id,
        title,
        output_dir,
        work_dir,
        system_prompt,
        user_prompt,
        artifact,
        cooldown_sec,
        max_consec_fails,
        validators,
        runs,
        manifest_path: Some(abs_path(path).display().to_string()),
    })
}

fn yaml_value(text: &str) -> Result<Value, SchemaError> {
    let (status, stdout, stderr) = python_run(YAML_TO_JSON, text.as_bytes()).map_err(SchemaError::Io)?;
    if !status.success() {
        let err = stderr.trim();
        if err.is_empty() {
            return Err(SchemaError::Contract(
                "PyYAML is required to load .yaml suites (pip install pyyaml, or use .json manifests).".into(),
            ));
        }
        return Err(SchemaError::Contract(err.to_string()));
    }
    serde_json::from_str(stdout.trim()).map_err(|e| SchemaError::Contract(e.to_string()))
}

fn artifact_from(map: &Map<String, Value>) -> Result<ArtifactSpec, SchemaError> {
    reject_unknown(map, ARTIFACT_KEYS, "ArtifactSpec")?;
    let path = required_str(map, "path", "ArtifactSpec")?;
    let expected_sha256 = opt_str(map, "expected_sha256");
    let attach_mode = match map.get("attach_mode") {
        None | Some(Value::Null) => "inline".to_string(),
        Some(v) => py_str(v),
    };
    Ok(ArtifactSpec {
        path,
        expected_sha256,
        attach_mode,
    })
}

fn run_from(map: &Map<String, Value>) -> Result<RunSpec, SchemaError> {
    reject_unknown(map, RUN_KEYS, "RunSpec")?;
    let slug = required_str(map, "slug", "RunSpec")?;
    let adapter = required_str(map, "adapter", "RunSpec")?;
    let model = required_str(map, "model", "RunSpec")?;
    let out_filename = required_str(map, "out_filename", "RunSpec")?;
    let mode = match map.get("mode") {
        None | Some(Value::Null) => "single-shot".to_string(),
        Some(v) => py_str(v),
    };
    let thinking_note = match map.get("thinking_note") {
        None | Some(Value::Null) => String::new(),
        Some(v) => py_str(v),
    };
    let timeout_sec = match map.get("timeout_sec") {
        None | Some(Value::Null) => 10800,
        Some(v) => py_int(v).map_err(SchemaError::Contract)?,
    };
    let params = match map.get("params") {
        None | Some(Value::Null) => Map::new(),
        Some(Value::Object(obj)) => obj.clone(),
        Some(_) => {
            return Err(SchemaError::Contract(
                "RunSpec params must be a mapping".into(),
            ))
        }
    };
    let input_cost_per_1m = opt_f64(map, "input_cost_per_1m")?;
    let output_cost_per_1m = opt_f64(map, "output_cost_per_1m")?;
    Ok(RunSpec {
        slug,
        adapter,
        model,
        out_filename,
        mode,
        thinking_note,
        timeout_sec,
        params,
        pre_filtered_status: opt_str(map, "pre_filtered_status"),
        pre_filtered_reason: opt_str(map, "pre_filtered_reason"),
        input_cost_per_1m,
        output_cost_per_1m,
    })
}

fn validators_from(raw: Option<&Value>) -> Result<ValidatorConfig, SchemaError> {
    let mut data = match raw {
        None | Some(Value::Null) => Map::new(),
        Some(Value::Object(obj)) => obj.clone(),
        Some(_) => return Err(SchemaError::Contract("validators must be a mapping".into())),
    };
    let any_pats = pop_patterns(&mut data, "require_any_patterns", "require_any_regex")?;
    let all_pats = pop_patterns(&mut data, "require_all_patterns", "require_all_regex")?;
    let min_bytes = match data.get("min_bytes") {
        None => 500,
        Some(v) => py_int(v).map_err(SchemaError::Contract)?,
    };
    let forbid_auto_compact = match data.get("forbid_auto_compact") {
        None => true,
        Some(v) => py_truthy(v),
    };
    let forbid_tool_abort = match data.get("forbid_tool_abort") {
        None => true,
        Some(v) => py_truthy(v),
    };
    let custom_python_hook = match data.get("custom_python_hook") {
        None | Some(Value::Null) => None,
        Some(v) => {
            let s = py_str(v);
            if s.trim().is_empty() {
                None
            } else {
                Some(s)
            }
        }
    };
    let (any_re, mut regex_errors) = compile_all(&any_pats);
    let (all_re, more) = compile_all(&all_pats);
    regex_errors.extend(more);
    Ok(ValidatorConfig {
        min_bytes,
        forbid_auto_compact,
        forbid_tool_abort,
        require_any_patterns: any_pats,
        require_all_patterns: all_pats,
        custom_python_hook,
        any_re,
        all_re,
        regex_errors,
    })
}

fn pop_patterns(data: &mut Map<String, Value>, primary: &str, alias: &str) -> Result<Vec<String>, SchemaError> {
    let mut out = Vec::new();
    if let Some(v) = data.remove(primary) {
        extend_patterns(&mut out, &v)?;
    }
    if let Some(v) = data.remove(alias) {
        extend_patterns(&mut out, &v)?;
    }
    Ok(out)
}

fn extend_patterns(out: &mut Vec<String>, v: &Value) -> Result<(), SchemaError> {
    match v {
        Value::Null => Ok(()),
        Value::Array(items) => {
            out.extend(items.iter().map(py_str));
            Ok(())
        }
        Value::String(s) => {
            out.extend(s.chars().map(|c| c.to_string()));
            Ok(())
        }
        other => Err(SchemaError::Contract(format!(
            "validator patterns must be a list, got {}",
            py_json_dumps(other)
        ))),
    }
}

fn compile_all(pats: &[String]) -> (Vec<regex::Regex>, Vec<String>) {
    let mut ok = Vec::new();
    let mut errs = Vec::new();
    for pat in pats {
        match RegexBuilder::new(pat).case_insensitive(true).build() {
            Ok(re) => ok.push(re),
            Err(err) => errs.push(format!("Invalid validator regex {}: {err}", py_str_repr(pat))),
        }
    }
    (ok, errs)
}

fn reject_unknown(map: &Map<String, Value>, allowed: &[&str], ty: &str) -> Result<(), SchemaError> {
    for key in map.keys() {
        if !allowed.contains(&key.as_str()) {
            return Err(SchemaError::Contract(format!(
                "{ty}.__init__() got an unexpected keyword argument '{key}'"
            )));
        }
    }
    Ok(())
}

fn required_str(map: &Map<String, Value>, key: &str, ty: &str) -> Result<String, SchemaError> {
    match map.get(key) {
        None | Some(Value::Null) => Err(SchemaError::Contract(format!(
            "{ty}.__init__() missing 1 required positional argument: '{key}'"
        ))),
        Some(v) => Ok(py_str(v)),
    }
}

fn opt_str(map: &Map<String, Value>, key: &str) -> Option<String> {
    match map.get(key) {
        None | Some(Value::Null) => None,
        Some(v) => Some(py_str(v)),
    }
}

fn opt_f64(map: &Map<String, Value>, key: &str) -> Result<Option<f64>, SchemaError> {
    match map.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(v) => py_float(v).map(Some).map_err(SchemaError::Contract),
    }
}

fn abs_path(path: &Path) -> PathBuf {
    if let Ok(canon) = path.canonicalize() {
        return canon;
    }
    let abs = if path.is_absolute() {
        path.to_path_buf()
    } else {
        std::env::current_dir().unwrap_or_else(|_| PathBuf::from("/")).join(path)
    };
    let mut out = PathBuf::new();
    for comp in abs.components() {
        match comp {
            Component::CurDir => {}
            Component::ParentDir => {
                out.pop();
            }
            other => out.push(other.as_os_str()),
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn non_object_artifact_skips_without_panic() {
        let dir = tempfile::tempdir().expect("temp suite dir");
        let path = dir.path().join("suite.json");
        fs::write(
            &path,
            r#"{"suite_id":"s","output_dir":"/tmp/o","user_prompt":"hi","artifact":"not-a-map"}"#,
        )
        .expect("write suite");
        let suite = load_manifest(&path).expect("manifest loads");
        assert!(suite.artifact.is_none());
    }
}
