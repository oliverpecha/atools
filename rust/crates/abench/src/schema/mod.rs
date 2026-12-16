//! Suite models and structural validation.

mod hash;
mod load;

use std::sync::OnceLock;

use regex::Regex;
use serde_json::{Map, Value};

pub use hash::{sha256_file, sha256_hex};
pub use load::load_manifest;


pub const VALID_MODES: &[&str] = &["agentic-readonly", "agentic-workspace", "single-shot"];
pub const VALID_ATTACH_MODES: &[&str] = &["inline", "path_ref", "workspace_copy"];

#[derive(Debug, Clone)]
pub enum SchemaError {
    Contract(String),
    Io(String),
}

impl std::fmt::Display for SchemaError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            SchemaError::Contract(msg) | SchemaError::Io(msg) => f.write_str(msg),
        }
    }
}

impl std::error::Error for SchemaError {}

#[derive(Debug, Clone)]
pub struct ArtifactSpec {
    pub path: String,
    pub expected_sha256: Option<String>,
    pub attach_mode: String,
}

#[derive(Debug, Clone)]
pub struct ValidatorConfig {
    pub min_bytes: i64,
    pub forbid_auto_compact: bool,
    pub forbid_tool_abort: bool,
    pub require_any_patterns: Vec<String>,
    pub require_all_patterns: Vec<String>,
    pub custom_python_hook: Option<String>,
    pub any_re: Vec<Regex>,
    pub all_re: Vec<Regex>,
    pub regex_errors: Vec<String>,
}

impl Default for ValidatorConfig {
    fn default() -> Self {
        Self {
            min_bytes: 500,
            forbid_auto_compact: true,
            forbid_tool_abort: true,
            require_any_patterns: Vec::new(),
            require_all_patterns: Vec::new(),
            custom_python_hook: None,
            any_re: Vec::new(),
            all_re: Vec::new(),
            regex_errors: Vec::new(),
        }
    }
}

#[derive(Debug, Clone)]
pub struct RunSpec {
    pub slug: String,
    pub adapter: String,
    pub model: String,
    pub out_filename: String,
    pub mode: String,
    pub thinking_note: String,
    pub timeout_sec: i64,
    pub params: Map<String, Value>,
    pub pre_filtered_status: Option<String>,
    pub pre_filtered_reason: Option<String>,
    pub input_cost_per_1m: Option<f64>,
    pub output_cost_per_1m: Option<f64>,
}

#[derive(Debug, Clone)]
pub struct SuiteConfig {
    pub suite_id: String,
    pub title: String,
    pub output_dir: String,
    pub work_dir: String,
    pub system_prompt: String,
    pub user_prompt: String,
    pub artifact: Option<ArtifactSpec>,
    pub cooldown_sec: i64,
    pub max_consec_fails: i64,
    pub validators: ValidatorConfig,
    pub runs: Vec<RunSpec>,
    pub manifest_path: Option<String>,
}

#[derive(Debug, Clone, Default)]
pub struct AdapterResult {
    pub ok: bool,
    pub exit_code: i32,
    pub elapsed_sec: f64,
    pub raw_output: String,
    pub content: String,
    pub reasoning: String,
    pub finish_reason: Option<String>,
    pub usage: Map<String, Value>,
    pub extra_meta: Map<String, Value>,
    pub error: Option<String>,
}

fn ident_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^[A-Za-z0-9._-]+$").expect("ident regex"))
}

fn sorted_list(items: &[&str]) -> String {
    let mut owned: Vec<String> = items.iter().map(|s| (*s).to_string()).collect();
    owned.sort();
    let quoted: Vec<String> = owned.iter().map(|s| format!("'{s}'")).collect();
    format!("[{}]", quoted.join(", "))
}

pub fn validate_suite_schema(suite: &SuiteConfig) -> Vec<String> {
    let mut errors = Vec::new();
    if suite.suite_id.is_empty() || !ident_re().is_match(&suite.suite_id) {
        errors.push(format!(
            "Invalid suite_id '{}': must match [A-Za-z0-9._-]+",
            suite.suite_id
        ));
    }
    if suite.output_dir.is_empty() {
        errors.push("Missing required field: output_dir".into());
    }
    if suite.user_prompt.trim().is_empty() {
        errors.push("Missing required field: user_prompt".into());
    }
    if suite.cooldown_sec < 0 {
        errors.push(format!("cooldown_sec must be >= 0 (got {})", suite.cooldown_sec));
    } else if suite.cooldown_sec > 86_400 {
        errors.push(format!(
            "cooldown_sec must be <= 86400 (got {})",
            suite.cooldown_sec
        ));
    }
    if suite.max_consec_fails < 1 {
        errors.push(format!(
            "max_consec_fails must be >= 1 (got {})",
            suite.max_consec_fails
        ));
    }
    if let Some(art) = &suite.artifact {
        if !VALID_ATTACH_MODES.contains(&art.attach_mode.as_str()) {
            errors.push(format!(
                "Invalid artifact.attach_mode '{}' (allowed: {})",
                art.attach_mode,
                sorted_list(VALID_ATTACH_MODES)
            ));
        }
    }
    errors.extend(suite.validators.regex_errors.iter().cloned());
    if let Some(hook) = &suite.validators.custom_python_hook {
        if !hook.contains(':') {
            errors.push(format!(
                "Invalid custom_python_hook '{hook}': expected 'module.path:callable' or '/path/to/file.py:callable'"
            ));
        }
    }
    if suite.runs.is_empty() {
        errors.push("Suite must define at least one run in 'runs'".into());
    }
    let mut seen = std::collections::BTreeSet::new();
    for (idx, run) in suite.runs.iter().enumerate() {
        let n = idx + 1;
        if run.slug.is_empty() || !ident_re().is_match(&run.slug) {
            errors.push(format!("Run #{n}: invalid slug '{}'", run.slug));
        } else if !seen.insert(run.slug.clone()) {
            errors.push(format!("Duplicate run slug: '{}'", run.slug));
        }
        if !VALID_MODES.contains(&run.mode.as_str()) {
            errors.push(format!(
                "Run '{}': invalid mode '{}' (allowed: {})",
                run.slug,
                run.mode,
                sorted_list(VALID_MODES)
            ));
        }
        if run.model.is_empty() {
            errors.push(format!("Run '{}': missing model", run.slug));
        }
        if run.out_filename.is_empty() {
            errors.push(format!("Run '{}': missing out_filename", run.slug));
        }
        if run.timeout_sec <= 0 {
            errors.push(format!("Run '{}': timeout_sec must be > 0", run.slug));
        } else if run.timeout_sec > 604_800 {
            errors.push(format!(
                "Run '{}': timeout_sec must be <= 604800 (got {})",
                run.slug, run.timeout_sec
            ));
        }
    }
    errors
}
