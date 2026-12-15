//! Shared configuration constants and paths mirroring `src/core/config.py`.

use std::ffi::OsStr;
use std::path::PathBuf;

pub const TRANSCRIPTS_GLOB: &str = "/root/.cursor/projects/*/agent-transcripts/*/*.jsonl";
pub const CHATS_GLOB_BASE: &str = "/root/.cursor/chats/*";
pub const PROJECTS_TRANSCRIPTS_BASE: &str = "/root/.cursor/projects/*/agent-transcripts";

pub fn router_config_path() -> PathBuf {
    if let Some(p) = std::env::var_os("ATOOLS_CONFIG") {
        if !p.is_empty() {
            return PathBuf::from(p);
        }
    }
    if let Some(home) = std::env::var_os("HOME") {
        if !home.is_empty() {
            return PathBuf::from(home).join(".atools/arouter-config.json");
        }
    }
    PathBuf::from("~/.atools/arouter-config.json")
}

/// Cursor home from an explicit override and `HOME`.
/// `ATOOLS_CURSOR_HOME` wins. A non-`/root` `HOME` uses `$HOME/.cursor`.
pub fn cursor_home_from(override_home: Option<&OsStr>, home: Option<&OsStr>) -> PathBuf {
    if let Some(path) = override_home {
        if !path.is_empty() {
            return PathBuf::from(path);
        }
    }
    if let Some(home) = home {
        if !home.is_empty() && home != OsStr::new("/root") {
            return PathBuf::from(home).join(".cursor");
        }
    }
    PathBuf::from("/root/.cursor")
}

/// Resolve Cursor home. Honors `ATOOLS_CURSOR_HOME`, then an isolated `HOME`.
pub fn get_cursor_home() -> PathBuf {
    cursor_home_from(
        std::env::var_os("ATOOLS_CURSOR_HOME").as_deref(),
        std::env::var_os("HOME").as_deref(),
    )
}
