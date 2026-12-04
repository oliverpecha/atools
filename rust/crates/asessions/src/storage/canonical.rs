//! Canonical session metadata management, discovery, and spawn lifecycle.

use std::env;
use std::fs;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use atools_core::labels::label_depth_level;
use serde_json::{json, Map, Value};

use crate::storage::primitives::{
    atomic_write_json, atomic_write_text, epoch_to_utc_iso, generate_canonical_id,
    get_sessions_root, is_legacy_flat_test_mode, is_regular_non_symlink_file, is_valid_status,
    now_epoch_f64, parse_utc_to_epoch, resolve_canonical_dir, utc_now_iso, validate_identifier,
    validate_label, StorageError, SCHEMA_VERSION,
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

fn non_empty_str(val: Option<&Value>) -> Option<String> {
    match val {
        Some(Value::String(s)) if !s.is_empty() => Some(s.clone()),
        _ => None,
    }
}

fn non_empty_trimmed_str(val: Option<&Value>) -> Option<String> {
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

fn is_truthy_value(val: Option<&Value>) -> bool {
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
        non_empty_str(base.and_then(|b| b.get("engine"))).unwrap_or_else(|| "cursor".to_string())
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
        } else if matches!(eng_norm.as_str(), "cursor" | "claude" | "codex" | "agy") {
            "native".to_string()
        } else {
            String::new()
        }
    } else if matches!(eng_norm.as_str(), "cursor" | "claude" | "codex" | "agy") {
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

    Ok(meta)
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

pub fn record_canonical_exit(
    canonical_id: &str,
    exit_code: i64,
    status: Option<&str>,
    overwrite: bool,
    extra_updates: Option<Map<String, Value>>,
) -> Result<PathBuf, StorageError> {
    let sdir = resolve_canonical_dir(canonical_id, true)?;
    let exit_file = sdir.join("exit.code");
    if !overwrite && exit_file.is_file() {
        if let Ok(txt) = fs::read_to_string(&exit_file) {
            let trimmed = txt.trim();
            if !trimmed.is_empty() && trimmed.bytes().all(|b| b.is_ascii_digit()) {
                return Ok(exit_file);
            }
        }
    }

    atomic_write_text(&exit_file, &format!("{exit_code}\n"), 0o600)?;

    let mfile = sdir.join("meta.json");
    if is_regular_non_symlink_file(&mfile).is_some() {
        let mut meta = read_canonical_metadata_from_dir(&sdir, false)?;
        let norm_status = match status {
            Some(s) if is_valid_status(s) => s.to_string(),
            _ => status_from_exit_code(Some(exit_code), "running"),
        };
        let now_iso = utc_now_iso();
        meta.insert("exit_code".to_string(), json!(exit_code));
        meta.insert("status".to_string(), json!(norm_status));
        meta.insert("updated_at".to_string(), json!(now_iso));

        if let Some(updates) = extra_updates {
            for (k, v) in updates {
                if k == "artifacts" {
                    if let Some(new_arts) = v.as_object() {
                        let existing_arts = meta
                            .entry("artifacts".to_string())
                            .or_insert_with(|| Value::Object(Map::new()));
                        if let Some(obj) = existing_arts.as_object_mut() {
                            for (ak, av) in new_arts {
                                obj.insert(ak.clone(), av.clone());
                            }
                        } else {
                            *existing_arts = Value::Object(new_arts.clone());
                        }
                    }
                } else {
                    meta.insert(k, v);
                }
            }
        }

        let cid_str = non_empty_str(meta.get("id")).unwrap_or_else(|| canonical_id.to_string());
        let lbl_str = non_empty_str(meta.get("label"))
            .or_else(|| non_empty_str(meta.get("session")))
            .unwrap_or_else(|| canonical_id.to_string());
        let eng_str = non_empty_str(meta.get("engine")).unwrap_or_else(|| "cursor".to_string());
        let tier_str = non_empty_str(meta.get("tier")).unwrap_or_else(|| "auto".to_string());
        let model_str = non_empty_str(meta.get("model")).unwrap_or_else(|| "auto".to_string());
        let cwd_str = non_empty_str(meta.get("cwd")).unwrap_or_else(|| {
            env::current_dir()
                .map(|p| p.to_string_lossy().into_owned())
                .unwrap_or_else(|_| ".".to_string())
        });
        let parent_str = non_empty_str(meta.get("parent_id"));
        let esid_str = non_empty_str(meta.get("engine_session_id"));
        let created_str = non_empty_str(meta.get("created_at"));
        let updated_str = non_empty_str(meta.get("updated_at"));

        let built = build_canonical_metadata(BuildMetadataParams {
            canonical_id: &cid_str,
            label: &lbl_str,
            engine: &eng_str,
            tier: &tier_str,
            model: &model_str,
            cwd: &cwd_str,
            parent_id: parent_str.as_deref(),
            engine_session_id: esid_str.as_deref(),
            status: &norm_status,
            exit_code: Some(exit_code),
            created_at: created_str.as_deref(),
            updated_at: updated_str.as_deref(),
            existing: Some(&meta),
            extra: None,
        })?;
        atomic_write_json(&mfile, &Value::Object(built), 0o600)?;
    }

    Ok(exit_file)
}

pub fn list_canonical_sessions(include_invalid: bool) -> Result<Vec<Map<String, Value>>, StorageError> {
    if is_legacy_flat_test_mode() {
        return Ok(Vec::new());
    }
    let root = get_sessions_root()?;
    if !root.exists() {
        return Ok(Vec::new());
    }
    if let Ok(rmeta) = fs::symlink_metadata(&root) {
        if rmeta.file_type().is_symlink() {
            return Err(StorageError::Contract(format!(
                "Sessions root is a symlink: {}",
                root.display()
            )));
        }
    }
    let root_res = fs::canonicalize(&root).map_err(|e| {
        StorageError::Contract(format!(
            "Failed to canonicalize sessions root {}: {e}",
            root.display()
        ))
    })?;

    let mut entries: Vec<PathBuf> = fs::read_dir(&root)
        .map_err(|e| StorageError::Contract(format!("Failed to list {}: {e}", root.display())))?
        .filter_map(|res| res.ok().map(|e| e.path()))
        .collect();
    entries.sort();

    type SessionEntry = Option<(f64, Map<String, Value>)>;
    let mut items: Vec<(f64, Map<String, Value>)> = Vec::new();
    for entry in entries {
        let res: Result<SessionEntry, StorageError> = (|| {
            let st = fs::symlink_metadata(&entry).map_err(|e| {
                StorageError::Contract(format!("lstat failed for {}: {e}", entry.display()))
            })?;
            if st.file_type().is_symlink() || !st.is_dir() {
                return Ok(None);
            }
            let resolved = fs::canonicalize(&entry).map_err(|e| {
                StorageError::Contract(format!("canonicalize failed for {}: {e}", entry.display()))
            })?;
            if resolved.parent() != Some(root_res.as_path()) {
                return Ok(None);
            }
            let mfile = entry.join("meta.json");
            if is_regular_non_symlink_file(&mfile).is_none() {
                return Ok(None);
            }
            let mut meta = read_canonical_metadata_from_dir(&entry, false)?;
            meta.insert(
                "_canonical_dir".to_string(),
                json!(entry.to_string_lossy()),
            );

            let ec_file = entry.join("exit.code");
            if is_regular_non_symlink_file(&ec_file).is_some() {
                if let Ok(ec_txt) = fs::read_to_string(&ec_file) {
                    let trimmed = ec_txt.trim();
                    if !trimmed.is_empty() && trimmed.bytes().all(|b| b.is_ascii_digit()) {
                        if let Ok(ec_val) = trimmed.parse::<i64>() {
                            let cur_ec = meta.get("exit_code").and_then(|v| v.as_i64());
                            let cur_st = meta
                                .get("status")
                                .and_then(|v| v.as_str())
                                .unwrap_or("");
                            let needs_update =
                                cur_ec != Some(ec_val) || cur_st == "running" || cur_st == "finished";
                            let is_failed = cur_st == "failed";
                            if needs_update {
                                meta.insert("exit_code".to_string(), json!(ec_val));
                                if !is_failed {
                                    meta.insert(
                                        "status".to_string(),
                                        json!(status_from_exit_code(Some(ec_val), "running")),
                                    );
                                }
                            }
                        }
                    }
                }
            } else if meta.get("status").and_then(|v| v.as_str()) == Some("finished") {
                let r_ec = meta
                    .get("runner_exit")
                    .and_then(|v| v.as_i64())
                    .unwrap_or(0);
                meta.insert(
                    "status".to_string(),
                    json!(status_from_exit_code(Some(r_ec), "running")),
                );
            }

            let mtime = st
                .modified()
                .ok()
                .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                .map(|d| d.as_secs_f64())
                .unwrap_or_else(|| st.mtime() as f64);
            let ts = parse_utc_to_epoch(meta.get("updated_at"))
                .or_else(|| parse_utc_to_epoch(meta.get("created_at")))
                .or_else(|| parse_utc_to_epoch(meta.get("start_time")))
                .unwrap_or(mtime);
            Ok(Some((ts, meta)))
        })();

        match res {
            Ok(Some(pair)) => items.push(pair),
            Ok(None) => {}
            Err(e) => {
                if include_invalid {
                    return Err(e);
                }
            }
        }
    }

    items.sort_by(|a, b| b.0.total_cmp(&a.0));
    Ok(items.into_iter().map(|(_, m)| m).collect())
}

pub fn find_canonical_session(
    identifier: &str,
    name_only: bool,
    allow_latest_for_label: bool,
) -> Result<Option<Map<String, Value>>, StorageError> {
    let target = identifier.trim();
    if target.is_empty() {
        return Ok(None);
    }
    let sessions = list_canonical_sessions(false)?;
    if sessions.is_empty() {
        return Ok(None);
    }

    if !name_only {
        let exact_id: Vec<&Map<String, Value>> = sessions
            .iter()
            .filter(|s| s.get("id").and_then(|v| v.as_str()) == Some(target))
            .collect();
        if exact_id.len() == 1 {
            return Ok(Some(exact_id[0].clone()));
        }

        let exact_native: Vec<&Map<String, Value>> = sessions
            .iter()
            .filter(|s| {
                let esid = s.get("engine_session_id").and_then(|v| v.as_str()).unwrap_or("");
                let cid = s.get("id").and_then(|v| v.as_str()).unwrap_or("");
                let chat = s.get("chat_id").and_then(|v| v.as_str()).unwrap_or("");
                esid == target || (chat == target && target != cid)
            })
            .collect();
        if exact_native.len() == 1 {
            return Ok(Some(exact_native[0].clone()));
        }
        if exact_native.len() > 1 {
            if allow_latest_for_label {
                return Ok(Some(exact_native[0].clone()));
            }
            return Err(StorageError::Ambiguous(format!(
                "Ambiguous engine_session_id '{target}' matches {} canonical sessions",
                exact_native.len()
            )));
        }
    }

    let exact_label: Vec<&Map<String, Value>> = sessions
        .iter()
        .filter(|s| {
            let lbl = s.get("label").and_then(|v| v.as_str()).unwrap_or("");
            let sess = s.get("session").and_then(|v| v.as_str()).unwrap_or("");
            lbl == target || sess == target
        })
        .collect();
    if exact_label.len() == 1 {
        return Ok(Some(exact_label[0].clone()));
    }
    if exact_label.len() > 1 {
        if allow_latest_for_label {
            return Ok(Some(exact_label[0].clone()));
        }
        let sample: Vec<String> = exact_label
            .iter()
            .take(5)
            .map(|x| {
                x.get("id")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .chars()
                    .take(12)
                    .collect()
            })
            .collect();
        return Err(StorageError::Ambiguous(format!(
            "Ambiguous label '{target}' matches {} canonical sessions: {}",
            exact_label.len(),
            sample.join(", ")
        )));
    }

    if !name_only && target.len() >= 4 {
        let t_low = target.to_lowercase();
        let prefix_matches: Vec<&Map<String, Value>> = sessions
            .iter()
            .filter(|s| {
                let id_low = s
                    .get("id")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_lowercase();
                let esid_low = s
                    .get("engine_session_id")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_lowercase();
                id_low.starts_with(&t_low) || esid_low.starts_with(&t_low)
            })
            .collect();
        if prefix_matches.len() == 1 {
            return Ok(Some(prefix_matches[0].clone()));
        }
        if prefix_matches.len() > 1 {
            return Err(StorageError::Ambiguous(format!(
                "Ambiguous session prefix '{target}' matches {} sessions",
                prefix_matches.len()
            )));
        }
    }

    Ok(None)
}

#[allow(clippy::too_many_arguments)]
pub fn get_or_create_canonical_session_for_spawn(
    session_name: &str,
    tier: &str,
    model: &str,
    engine: &str,
    cwd: &str,
    keep_log: bool,
    extra: Option<Map<String, Value>>,
) -> Result<(String, PathBuf, Map<String, Value>), StorageError> {
    let mut extra = extra.unwrap_or_default();
    let explicit_from_extra = extra
        .remove("canonical_id")
        .and_then(|v| match v {
            Value::String(s) => Some(s),
            _ => None,
        })
        .unwrap_or_default();
    let explicit_cid = if !explicit_from_extra.trim().is_empty() {
        explicit_from_extra.trim().to_string()
    } else {
        env::var("ATOOLS_CANONICAL_ID")
            .unwrap_or_default()
            .trim()
            .to_string()
    };

    let mut existing_meta: Option<Map<String, Value>> = None;
    let cid: String;

    if !explicit_cid.is_empty() {
        let valid_cid = validate_identifier(&explicit_cid, "canonical_id")?;
        let sdir = resolve_canonical_dir(&valid_cid, true)?;
        if is_regular_non_symlink_file(&sdir.join("meta.json")).is_some() {
            let cand_meta = read_canonical_metadata_from_dir(&sdir, false)?;
            let cand_label = non_empty_trimmed_str(cand_meta.get("label"))
                .or_else(|| non_empty_trimmed_str(cand_meta.get("session")))
                .unwrap_or_default();
            let has_resumed_from = is_truthy_value(extra.get("resumed_from"));
            if !cand_label.is_empty()
                && !session_name.is_empty()
                && cand_label != session_name
                && !(keep_log || has_resumed_from)
            {
                if !extra.contains_key("parent_id") {
                    extra.insert("parent_id".to_string(), json!(valid_cid));
                }
                let existing_prev = find_canonical_session(session_name, false, false)?;
                if let Some(prev) = existing_prev {
                    let st = prev.get("status").and_then(|v| v.as_str()).unwrap_or("");
                    let ec_none = prev.get("exit_code").is_none_or(|v| v.is_null());
                    if st == "running" && ec_none {
                        cid = non_empty_str(prev.get("id"))
                            .unwrap_or_else(generate_canonical_id);
                        existing_meta = Some(prev);
                    } else {
                        cid = generate_canonical_id();
                    }
                } else {
                    cid = generate_canonical_id();
                }
            } else {
                cid = valid_cid;
                existing_meta = Some(cand_meta);
            }
        } else {
            cid = valid_cid;
        }
    } else if keep_log || is_truthy_value(extra.get("resumed_from")) {
        let resumed_target = non_empty_trimmed_str(extra.get("resumed_from"))
            .unwrap_or_else(|| session_name.trim().to_string());
        let found = match find_canonical_session(&resumed_target, false, false)? {
            Some(m) => Some(m),
            None => find_canonical_session(session_name, false, false)?,
        };
        if let Some(m) = found {
            cid = non_empty_str(m.get("id")).unwrap_or_else(generate_canonical_id);
            existing_meta = Some(m);
        } else {
            cid = generate_canonical_id();
        }
    } else {
        cid = generate_canonical_id();
    }

    let sdir = resolve_canonical_dir(&cid, true)?;
    let meta = build_canonical_metadata(BuildMetadataParams {
        canonical_id: &cid,
        label: session_name,
        engine,
        tier,
        model,
        cwd,
        parent_id: None,
        engine_session_id: None,
        status: "running",
        exit_code: None,
        created_at: None,
        updated_at: None,
        existing: existing_meta.as_ref(),
        extra: Some(extra),
    })?;
    write_canonical_metadata(&cid, &meta)?;
    Ok((cid, sdir, meta))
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
