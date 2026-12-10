//! Session debrief and max-turns pause cards.

mod excerpts;
mod format;
mod git;
mod pause;

use std::path::Path;

use crate::hooks;
use crate::jsonutil::{py_str_or_empty, read_json_map};
use crate::state::session_meta_dir;

pub use excerpts::session_user_and_ready_excerpts;
pub use format::format_session_debrief;
pub use pause::format_max_turns_pause_card;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DebriefError {
    Contract(String),
    Ambiguous(String),
}

pub fn session_cwd(session_name: &str) -> String {
    if let Some(meta) = hooks::load_session_metadata(session_name).and_then(|v| v.as_object().cloned()) {
        let cwd = py_str_or_empty(meta.get("cwd"));
        let cwd = cwd.trim();
        if !cwd.is_empty() && Path::new(cwd).is_dir() {
            return cwd.to_string();
        }
    }
    let meta = session_meta_dir().join(format!("{session_name}.json"));
    if let Some(data) = read_json_map(&meta) {
        let cwd = py_str_or_empty(data.get("cwd"));
        let cwd = cwd.trim();
        if !cwd.is_empty() && Path::new(cwd).is_dir() {
            return cwd.to_string();
        }
    }
    std::env::current_dir()
        .map(|p| p.display().to_string())
        .unwrap_or_else(|_| ".".to_string())
}
