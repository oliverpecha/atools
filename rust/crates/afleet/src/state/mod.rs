//! Fleet control-plane state: outbox dedup, user-prompt claims, and session flags.

mod activity;
mod flags;
mod outbox;
mod paths;
mod prompts;

use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use regex::Regex;

pub use activity::session_last_activity_ts;
pub use flags::{
    clear_session_killed, get_session_origin, is_session_killed, mark_session_killed,
    set_session_origin,
};
pub use outbox::{
    bubble_fingerprint, clear_outbox_cache, outbox_has, outbox_path, outbox_record, ready_outbox_id,
};
pub use paths::{
    is_valid_session_key, killed_path, origin_path, stamp_path, turn_stamp_path, user_stamp_path,
    user_turn_claim_path,
};
pub use prompts::{
    claim_user_prompt, launch_prompt_already_mirrored, prompts_match, release_user_prompt,
    remember_user_prompt, turn_already_notified, turn_fingerprint, user_prompt_hash,
    user_prompt_recorded,
};

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum StateError {
    Contract(String),
    Ambiguous(String),
}

pub fn session_meta_dir() -> PathBuf {
    if let Ok(env_dir) = std::env::var("ATOOLS_SESSION_DIR") {
        if !env_dir.is_empty() {
            return PathBuf::from(env_dir);
        }
    }
    let raw = std::env::var("ATOOLS_SESSIONS_ROOT").unwrap_or_default();
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        PathBuf::from("/var/log/atools/sessions")
    } else {
        PathBuf::from(trimmed)
    }
}

pub fn file_mtime(path: &Path) -> f64 {
    match std::fs::metadata(path) {
        Ok(meta) if meta.is_file() => meta
            .modified()
            .ok()
            .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
            .map(|d| d.as_secs_f64())
            .unwrap_or(0.0),
        _ => 0.0,
    }
}

pub(crate) fn ws_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\s+").expect("whitespace regex"))
}

pub(crate) fn normalize_ws(text: &str) -> String {
    ws_re().replace_all(text.trim(), " ").into_owned()
}
