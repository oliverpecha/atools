//! Canonical session exit recording, listing, and lookup.

use std::env;
use std::fs;
use std::os::unix::fs::MetadataExt;
use std::path::PathBuf;
use std::time::UNIX_EPOCH;

use serde_json::{json, Map, Value};

use super::init::{
    build_canonical_metadata, non_empty_str, read_canonical_metadata_from_dir,
    status_from_exit_code, BuildMetadataParams,
};
use crate::storage::primitives::{
    atomic_write_json, atomic_write_text, get_sessions_root, is_legacy_flat_test_mode,
    is_regular_non_symlink_file, is_valid_status, parse_utc_to_epoch, resolve_canonical_dir,
    utc_now_iso, StorageError,
};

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
        write_legacy_exit(&lbl_str, exit_code);
    } else {
        write_legacy_exit(canonical_id, exit_code);
    }

    Ok(exit_file)
}

fn write_legacy_exit(label: &str, exit_code: i64) {
    if !is_legacy_flat_test_mode() {
        return;
    }
    let Ok(dir) = env::var("ATOOLS_SESSION_DIR") else {
        return;
    };
    let dir = dir.trim();
    if dir.is_empty() || label.is_empty() || label.contains('/') || label.contains('\\') {
        return;
    }
    let path = PathBuf::from(dir).join(format!("{label}.exit"));
    let _ = atomic_write_text(&path, &format!("{exit_code}\n"), 0o600);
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
