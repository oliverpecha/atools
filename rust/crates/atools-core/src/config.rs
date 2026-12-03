//! Shared configuration constants and paths mirroring `src/core/config.py`.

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
