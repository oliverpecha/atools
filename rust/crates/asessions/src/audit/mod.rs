//! Session audit loading and rendering.

use std::fmt;

mod lines;
pub mod loaders;
pub mod renderers;
pub mod tools;

pub use loaders::*;
pub use renderers::*;
pub use tools::{format_tool, truthy_line};

#[derive(Debug, Clone)]
pub enum AuditError {
    Contract(String),
    Ambiguous(String),
}

impl fmt::Display for AuditError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            AuditError::Contract(m) | AuditError::Ambiguous(m) => f.write_str(m),
        }
    }
}

impl std::error::Error for AuditError {}

#[derive(Clone, Debug)]
pub struct DialogueEntry {
    pub role: String,
    pub text: String,
    pub tool_name: String,
    pub tool_args: serde_json::Value,
}

#[derive(Clone, Debug)]
pub struct AuditMeta {
    pub model: String,
    pub title: String,
    pub duration: String,
    pub created_ms: Option<i64>,
    pub updated_ms: Option<i64>,
    pub created_utc: String,
    pub updated_utc: String,
    pub cwd: String,
    pub approval_mode: String,
}

#[derive(Clone, Debug)]
pub struct SessionAudit {
    pub meta: AuditMeta,
    pub full_id: String,
    pub label: String,
    pub total_db_messages: usize,
    pub dialogue: Vec<DialogueEntry>,
    pub user_turns: i64,
    pub agent_turns: i64,
    pub tool_calls: i64,
    pub dialogue_chars: i64,
    pub total_in: i64,
    pub cum_cached: i64,
    pub cum_fresh: i64,
    pub cum_out: i64,
    pub total_tokens: i64,
    pub cache_pct: f64,
    pub realized_cost: f64,
    pub uncached_cost: f64,
    pub blended: f64,
    pub plan_pct: f64,
}

pub fn is_harness_prompt(txt: &str) -> bool {
    let t = txt.trim().to_lowercase();
    [
        "briefly inform the user about the task result",
        "task complete. please summarize",
        "perform any follow-up actions (if needed)",
        "the background task has finished",
    ]
    .iter()
    .any(|sig| t.contains(sig))
}
