//! Canonical session metadata construction and validation.

use std::env;
use std::fs;
use std::path::{Path, PathBuf};

use atools_core::labels::label_depth_level;
use serde_json::{json, Map, Value};

use crate::storage::primitives::{
    atomic_write_json, epoch_to_utc_iso, get_sessions_root, is_valid_status, now_epoch_f64,
    parse_utc_to_epoch, resolve_canonical_dir, utc_now_iso, validate_identifier, validate_label,
    StorageError,
    SCHEMA_VERSION,
};

pub fn execution_class_for_label(
    label: &str,
    _engine: &str,
    _parent_id: Option<&str>,
) -> String {
    if let Some(level) = label_depth_level(label) {
        if level >= 2 {
            return "L2".to_string();
        }
    }
    "L1".to_string()
}

pub fn status_from_exit_code(exit_code: Option<i64>, current_status: &str) -> String {
    let Some(code) = exit_code else {
        return if is_valid_status(current_status) {
            current_status.to_string()
        } else {
            "running".to_string()
        };
    };
    match code {
        0 => "completed".to_string(),
        124 | 137 => "timed_out".to_string(),
        129 | 130 | 143 => "interrupted".to_string(),
        _ => "failed".to_string(),
    }
}

pub(super) fn non_empty_str(val: Option<&Value>) -> Option<String> {
    match val {
        Some(Value::String(s)) if !s.is_empty() => Some(s.clone()),
        _ => None,
    }
}

pub(super) fn non_empty_trimmed_str(val: Option<&Value>) -> Option<String> {
    match val {
        Some(Value::String(s)) => {
            let t = s.trim();
            if t.is_empty() {
                None
            } else {
                Some(t.to_string())
            }
        }
        _ => None,
    }
}

pub(super) fn is_truthy_value(val: Option<&Value>) -> bool {
    match val {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64().is_some_and(|f| f != 0.0),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
    }
}

#[derive(Default)]
pub struct BuildMetadataParams<'a> {
    pub canonical_id: &'a str,
    pub label: &'a str,
    pub engine: &'a str,
    pub tier: &'a str,
    pub model: &'a str,
    pub cwd: &'a str,
    pub parent_id: Option<&'a str>,
    pub engine_session_id: Option<&'a str>,
    pub status: &'a str,
    pub exit_code: Option<i64>,
    pub created_at: Option<&'a str>,
    pub updated_at: Option<&'a str>,
    pub existing: Option<&'a Map<String, Value>>,
    pub extra: Option<Map<String, Value>>,
}

pub fn build_canonical_metadata(params: BuildMetadataParams<'_>) -> Result<Map<String, Value>, StorageError> {
    let cid = validate_identifier(params.canonical_id, "canonical_id")?;
    let raw_lbl = if params.label.is_empty() {
        cid.as_str()
    } else {
        params.label
    };
    let lbl = validate_label(raw_lbl)?;
    let base = params.existing;
    let mut extra = params.extra.unwrap_or_default();

    let now_iso = utc_now_iso();
    let c_iso = if let Some(c) = params.created_at.filter(|s| !s.is_empty()) {
        c.to_string()
    } else if let Some(c) = non_empty_str(base.and_then(|b| b.get("created_at"))) {
        c
    } else if let Some(st_val) = base.and_then(|b| b.get("start_time")).filter(|v| is_truthy_value(Some(v))) {
        epoch_to_utc_iso(Some(st_val))
    } else {
        now_iso.clone()
    };

    let u_iso = match params.updated_at.filter(|s| !s.is_empty()) {
        Some(u) => u.to_string(),
        None => now_iso,
    };

    let start_epoch = parse_utc_to_epoch(base.and_then(|b| b.get("start_time")))
        .or_else(|| parse_utc_to_epoch(Some(&Value::String(c_iso.clone()))))
        .unwrap_or_else(now_epoch_f64);

    let eff_parent = params
        .parent_id
        .filter(|s| !s.is_empty())
        .map(|s| s.to_string())
        .or_else(|| non_empty_str(extra.get("parent_id")))
        .or_else(|| non_empty_str(base.and_then(|b| b.get("parent_id"))));

    let extra_exec = extra
        .remove("execution_class")
        .and_then(|v| match v {
            Value::String(s) if !s.is_empty() => Some(s),
            _ => None,
        });
    let exec_class = extra_exec
        .or_else(|| non_empty_str(base.and_then(|b| b.get("execution_class"))))
        .unwrap_or_else(|| execution_class_for_label(&lbl, params.engine, eff_parent.as_deref()));

    let eng_raw = if !params.engine.is_empty() {
        params.engine.to_string()
    } else {
        non_empty_str(base.and_then(|b| b.get("engine"))).unwrap_or_else(|| "grok".to_string())
    };
    let eng_norm = eng_raw.trim().to_lowercase();

    let extra_esid_present = is_truthy_value(extra.get("engine_session_id"));
    let mut native_id = params
        .engine_session_id
        .filter(|s| !s.is_empty())
        .map(|s| s.to_string())
        .or_else(|| non_empty_str(extra.get("engine_session_id")))
        .or_else(|| non_empty_str(extra.get("chat_id")))
        .or_else(|| non_empty_str(base.and_then(|b| b.get("engine_session_id"))))
        .or_else(|| non_empty_str(base.and_then(|b| b.get("chat_id"))));

    if native_id.as_deref() == Some(cid.as_str()) && !extra_esid_present {
        native_id = None;
    }

    let status_in = if params.status.is_empty() {
        "running"
    } else {
        params.status
    };
    let mut final_exit = params
        .exit_code
        .or_else(|| base.and_then(|b| b.get("exit_code")).and_then(|v| v.as_i64()));
    if status_in == "running" {
        final_exit = None;
    }
    let norm_status = if is_valid_status(status_in) && status_in != "running" {
        status_in.to_string()
    } else {
        status_from_exit_code(final_exit, status_in)
    };

    let sdir = get_sessions_root()?.join(&cid);
    let mut artifacts = match base.and_then(|b| b.get("artifacts")).and_then(|v| v.as_object()) {
        Some(obj) => obj.clone(),
        None => Map::new(),
    };
    let tx_state = non_empty_str(artifacts.get("transcript_state"))
        .unwrap_or_else(|| "pending".to_string());
    let tx_source = artifacts
        .get("transcript_source")
        .filter(|v| is_truthy_value(Some(v)))
        .cloned()
        .unwrap_or(Value::Null);

    artifacts.insert("execution_class".to_string(), json!(exec_class));
    artifacts.insert(
        "meta_json".to_string(),
        json!(sdir.join("meta.json").to_string_lossy()),
    );
    artifacts.insert(
        "console_log".to_string(),
        json!(sdir.join("console.log").to_string_lossy()),
    );
    artifacts.insert(
        "exit_code_file".to_string(),
        json!(sdir.join("exit.code").to_string_lossy()),
    );
    artifacts.insert(
        "transcript_jsonl".to_string(),
        json!(sdir.join("transcript.jsonl").to_string_lossy()),
    );
    artifacts.insert("transcript_state".to_string(), json!(tx_state));
    artifacts.insert("transcript_source".to_string(), tx_source);

    if exec_class == "L2" {
        artifacts.insert(
            "authoritative_log".to_string(),
            json!(sdir.join("authoritative.log").to_string_lossy()),
        );
        artifacts.insert(
            "digest_txt".to_string(),
            json!(sdir.join("digest.txt").to_string_lossy()),
        );
        let pod_root = env::var("ATOOLS_PODS_ROOT")
            .ok()
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| "/var/lib/atools/pods".to_string());
        let pod_db = format!("{pod_root}/{lbl}/home/.local/share/goose/sessions/sessions.db");
        if !artifacts.contains_key("pod_db") {
            artifacts.insert("pod_db".to_string(), json!(pod_db));
        }
    }

    if let Some(Value::Object(extra_arts)) = extra.remove("artifacts") {
        for (k, v) in extra_arts {
            artifacts.insert(k, v);
        }
    }

    let eff_model = if !params.model.is_empty() {
        params.model.to_string()
    } else {
        non_empty_str(base.and_then(|b| b.get("model"))).unwrap_or_default()
    };

    let provider = if let Some(p) = non_empty_trimmed_str(extra.get("provider"))
        .or_else(|| non_empty_trimmed_str(base.and_then(|b| b.get("provider"))))
    {
        p
    } else if let Some((prefix, _)) = eff_model.split_once(':') {
        let p = prefix.trim().to_lowercase();
        if matches!(
            p.as_str(),
            "nvidia" | "google" | "openrouter" | "anthropic" | "openai" | "native"
        ) {
            p
        } else if matches!(eng_norm.as_str(), "grok" | "cursor" | "claude" | "codex" | "agy") {
            "native".to_string()
        } else {
            String::new()
        }
    } else if matches!(eng_norm.as_str(), "grok" | "cursor" | "claude" | "codex" | "agy") {
        "native".to_string()
    } else {
        String::new()
    };

    let name_val = non_empty_str(extra.get("name"))
        .or_else(|| non_empty_str(base.and_then(|b| b.get("name"))))
        .unwrap_or_else(|| lbl.clone());

    let parent_val = match params.parent_id {
        Some(p) => json!(p),
        None => base
            .and_then(|b| b.get("parent_id"))
            .cloned()
            .unwrap_or(Value::Null),
    };

    let tier_val = if !params.tier.is_empty() {
        params.tier.to_string()
    } else {
        non_empty_str(base.and_then(|b| b.get("tier"))).unwrap_or_else(|| "auto".to_string())
    };
    let model_val = if !params.model.is_empty() {
        params.model.to_string()
    } else {
        non_empty_str(base.and_then(|b| b.get("model"))).unwrap_or_else(|| "auto".to_string())
    };
    let cwd_val = if !params.cwd.is_empty() {
        params.cwd.to_string()
    } else {
        non_empty_str(base.and_then(|b| b.get("cwd"))).unwrap_or_else(|| {
            env::current_dir()
                .map(|p| p.to_string_lossy().into_owned())
                .unwrap_or_else(|_| ".".to_string())
        })
    };

    let mut meta = Map::new();
    meta.insert("schema_version".to_string(), json!(SCHEMA_VERSION));
    meta.insert("id".to_string(), json!(cid));
    meta.insert("label".to_string(), json!(lbl));
    meta.insert("session".to_string(), json!(lbl));
    meta.insert("name".to_string(), json!(name_val));
    meta.insert("parent_id".to_string(), parent_val);
    meta.insert("engine".to_string(), json!(eng_norm));
    meta.insert("provider".to_string(), json!(provider));
    meta.insert(
        "engine_session_id".to_string(),
        match &native_id {
            Some(nid) => json!(nid),
            None => Value::Null,
        },
    );
    meta.insert(
        "chat_id".to_string(),
        json!(native_id.as_deref().unwrap_or("")),
    );
    meta.insert(
        "session_id".to_string(),
        json!(native_id.as_deref().unwrap_or(&cid)),
    );
    meta.insert("execution_class".to_string(), json!(exec_class));
    meta.insert("tier".to_string(), json!(tier_val));
    meta.insert("model".to_string(), json!(model_val));
    meta.insert("status".to_string(), json!(norm_status));
    meta.insert("created_at".to_string(), json!(c_iso));
    meta.insert("updated_at".to_string(), json!(u_iso));
    meta.insert("start_time".to_string(), json!(start_epoch));
    meta.insert("cwd".to_string(), json!(cwd_val));
    meta.insert(
        "exit_code".to_string(),
        match final_exit {
            Some(ec) => json!(ec),
            None => Value::Null,
        },
    );
    meta.insert(
        "log_file".to_string(),
        json!(sdir.join("console.log").to_string_lossy()),
    );
    meta.insert("artifacts".to_string(), Value::Object(artifacts));

    if let Some(b) = base {
        for (k, v) in b {
            if !meta.contains_key(k) {
                meta.insert(k.clone(), v.clone());
            }
        }
    }
    for (k, v) in extra {
        if k != "id" && k != "schema_version" {
            meta.insert(k, v);
        }
    }

    if let Some(esid) = meta.get("engine_session_id").filter(|v| is_truthy_value(Some(v))).cloned() {
        meta.insert("chat_id".to_string(), esid.clone());
        meta.insert("session_id".to_string(), esid);
    }

    persist_canonical_role(&mut meta);

    Ok(meta)
}

fn persist_canonical_role(meta: &mut Map<String, Value>) {
    let stored = non_empty_trimmed_str(meta.get("role"));
    if let Some(role) = stored {
        meta.insert("role".to_string(), json!(role));
        return;
    }
    meta.remove("role");
    if let Ok(role) = env::var("ATOOLS_ROLE") {
        let role = role.trim();
        if !role.is_empty() {
            meta.insert("role".to_string(), json!(role));
        }
    }
}

pub fn validate_metadata_dict(
    data: &Value,
    strict: bool,
    expected_dir_name: Option<&str>,
) -> Result<Map<String, Value>, StorageError> {
    let obj = data.as_object().ok_or_else(|| {
        StorageError::Contract("Metadata payload is not a JSON object".to_string())
    })?;
    let cid = non_empty_trimmed_str(obj.get("id")).ok_or_else(|| {
        StorageError::Contract("Metadata missing required 'id'".to_string())
    })?;
    validate_identifier(&cid, "id")?;
    if let Some(exp) = expected_dir_name {
        if cid != exp {
            return Err(StorageError::Contract(format!(
                "Canonical directory name '{exp}' does not match meta.json id '{cid}'"
            )));
        }
    }
    if strict {
        const REQUIRED: &[&str] = &[
            "schema_version",
            "id",
            "label",
            "parent_id",
            "engine",
            "engine_session_id",
            "tier",
            "model",
            "status",
            "created_at",
            "updated_at",
            "cwd",
            "exit_code",
            "artifacts",
        ];
        let missing: Vec<&str> = REQUIRED
            .iter()
            .copied()
            .filter(|k| !obj.contains_key(*k))
            .collect();
        if !missing.is_empty() {
            return Err(StorageError::Contract(format!(
                "Metadata missing required keys: {missing:?}"
            )));
        }
        let st = obj
            .get("status")
            .and_then(|v| v.as_str())
            .unwrap_or_default();
        if !is_valid_status(st) {
            return Err(StorageError::Contract(format!(
                "Invalid metadata status: {st:?}"
            )));
        }
    }
    Ok(obj.clone())
}

pub fn read_canonical_metadata_from_dir(
    sdir: &Path,
    strict: bool,
) -> Result<Map<String, Value>, StorageError> {
    if let Ok(st) = fs::symlink_metadata(sdir) {
        if st.file_type().is_symlink() {
            return Err(StorageError::Contract(format!(
                "Symlink session directory rejected: {}",
                sdir.display()
            )));
        }
    }
    let mfile = sdir.join("meta.json");
    if let Ok(mst) = fs::symlink_metadata(&mfile) {
        if mst.file_type().is_symlink() {
            return Err(StorageError::Contract(format!(
                "Symlink meta.json rejected: {}",
                mfile.display()
            )));
        }
        if !mst.is_file() {
            return Err(StorageError::Contract(format!(
                "meta.json not found in {}",
                sdir.display()
            )));
        }
    } else {
        return Err(StorageError::Contract(format!(
            "meta.json not found in {}",
            sdir.display()
        )));
    }

    let raw_str = fs::read_to_string(&mfile).map_err(|e| {
        StorageError::Contract(format!("Corrupt meta.json in {}: {e}", sdir.display()))
    })?;
    let parsed: Value = serde_json::from_str(&raw_str).map_err(|e| {
        StorageError::Contract(format!("Corrupt meta.json in {}: {e}", sdir.display()))
    })?;
    let expected = sdir.file_name().and_then(|s| s.to_str());
    validate_metadata_dict(&parsed, strict, expected)
}

pub fn read_canonical_metadata(
    canonical_id: &str,
    strict: bool,
) -> Result<Map<String, Value>, StorageError> {
    let sdir = resolve_canonical_dir(canonical_id, false)?;
    read_canonical_metadata_from_dir(&sdir, strict)
}

pub fn write_canonical_metadata(
    canonical_id: &str,
    meta: &Map<String, Value>,
) -> Result<PathBuf, StorageError> {
    let sdir = resolve_canonical_dir(canonical_id, true)?;
    let val = Value::Object(meta.clone());
    let expected = sdir.file_name().and_then(|s| s.to_str());
    validate_metadata_dict(&val, true, expected)?;
    let mfile = sdir.join("meta.json");
    atomic_write_json(&mfile, &val, 0o600)?;
    Ok(mfile)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_execution_class_and_status() {
        assert_eq!(execution_class_for_label("worker-1", "goose", None), "L1");
        assert_eq!(execution_class_for_label("worker-L2", "goose", None), "L2");
        assert_eq!(execution_class_for_label("worker-L3", "goose", Some("p")), "L2");

        assert_eq!(status_from_exit_code(None, "running"), "running");
        assert_eq!(status_from_exit_code(Some(0), "running"), "completed");
        assert_eq!(status_from_exit_code(Some(124), "running"), "timed_out");
        assert_eq!(status_from_exit_code(Some(137), "running"), "timed_out");
        assert_eq!(status_from_exit_code(Some(129), "running"), "interrupted");
        assert_eq!(status_from_exit_code(Some(130), "running"), "interrupted");
        assert_eq!(status_from_exit_code(Some(143), "running"), "interrupted");
        assert_eq!(status_from_exit_code(Some(78), "running"), "failed");
    }

    #[test]
    fn test_build_canonical_metadata_keys_and_provider() {
        let cid = "0123456789abcdef0123456789abcdef";
        let meta = build_canonical_metadata(BuildMetadataParams {
            canonical_id: cid,
            label: "task-L2",
            engine: "Goose",
            tier: "med",
            model: "nvidia:moonshotai/kimi-k3.1-pro",
            cwd: "/tmp/work",
            ..Default::default()
        })
        .unwrap();

        assert_eq!(meta["schema_version"], json!(1));
        assert_eq!(meta["id"], json!(cid));
        assert_eq!(meta["label"], json!("task-L2"));
        assert_eq!(meta["engine"], json!("goose"));
        assert_eq!(meta["provider"], json!("nvidia"));
        assert_eq!(meta["execution_class"], json!("L2"));
        assert_eq!(meta["status"], json!("running"));
        assert_eq!(meta["exit_code"], Value::Null);
        assert!(meta["artifacts"]["authoritative_log"].is_string());
        assert!(meta["artifacts"]["pod_db"].is_string());
        validate_metadata_dict(&Value::Object(meta), true, Some(cid)).unwrap();
    }
}
