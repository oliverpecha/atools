//! Spawn-time get-or-create for canonical sessions.

use std::env;
use std::path::PathBuf;

use serde_json::{json, Map, Value};

use super::init::{
    build_canonical_metadata, is_truthy_value, non_empty_str, non_empty_trimmed_str,
    read_canonical_metadata_from_dir, write_canonical_metadata, BuildMetadataParams,
};
use super::lifecycle::find_canonical_session;
use crate::storage::primitives::{
    generate_canonical_id, is_regular_non_symlink_file, resolve_canonical_dir, validate_identifier,
    StorageError,
};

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
