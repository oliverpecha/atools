use std::path::{Component, Path, PathBuf};

use super::session_meta_dir;

/// Reject empty names, `.`, `..`, and any path separator so joins stay inside the meta dir.
pub fn is_valid_session_key(session: &str) -> bool {
    !session.is_empty()
        && session != "."
        && session != ".."
        && !session.contains('/')
        && !session.contains('\\')
        && !session.contains('\0')
        && !session.split('/').any(|seg| seg == "..")
}

fn in_meta(session_name: &str, suffix: &str, meta_dir: Option<&Path>) -> PathBuf {
    let dir = meta_dir.map(Path::to_path_buf).unwrap_or_else(session_meta_dir);
    if !is_valid_session_key(session_name) || suffix.chars().any(|c| c == '/' || c == '\\' || c == '\0') {
        return dir.join(".invalid-session-key");
    }
    let joined = dir.join(format!("{session_name}{suffix}"));
    if joined.components().any(|c| matches!(c, Component::ParentDir)) {
        return dir.join(".invalid-session-key");
    }
    joined
}

pub fn stamp_path(session_name: &str, meta_dir: Option<&Path>) -> PathBuf {
    if let Some(p) = crate::hooks::router_exit_path(session_name) {
        let notified = p.with_extension("notified");
        if notified.parent().is_some_and(|parent| parent.is_dir()) {
            return notified;
        }
    }
    in_meta(session_name, ".notified", meta_dir)
}

pub fn turn_stamp_path(session_name: &str, meta_dir: Option<&Path>) -> PathBuf {
    in_meta(session_name, ".turn_stamp", meta_dir)
}

pub fn origin_path(session_name: &str, meta_dir: Option<&Path>) -> PathBuf {
    in_meta(session_name, ".origin", meta_dir)
}

pub fn killed_path(session_name: &str, meta_dir: Option<&Path>) -> PathBuf {
    in_meta(session_name, ".killed", meta_dir)
}

pub fn user_stamp_path(session_name: &str, meta_dir: Option<&Path>) -> PathBuf {
    in_meta(session_name, ".user_stamp", meta_dir)
}

pub fn user_turn_claim_path(session_name: &str, user_text: &str, meta_dir: Option<&Path>) -> PathBuf {
    let hash = super::prompts::user_prompt_hash(user_text);
    in_meta(session_name, &format!(".user_turn.{hash}"), meta_dir)
}
