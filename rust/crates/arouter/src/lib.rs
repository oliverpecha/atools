//! Wave 3B (`arouter`) multi-engine agent router.

pub mod acp_launcher;
pub mod cli;
pub mod config;
pub mod config_defaults;
pub mod config_interactive;
pub mod discovery;
pub mod empty_turn_guard;
pub mod fleet;
mod goose_sqlite;
pub mod grok_cli;
pub mod hooks;
pub mod io_util;
pub mod llm_proxy;
pub mod menu;
pub mod model_resolver;
pub mod nim_retry_proxy;
pub mod notify;
pub mod process;
pub mod session_cost_report;
pub mod test_lock;

pub use acp_launcher::{AcpLaunchError, AcpLaunchRequest, AcpRunLauncher, AcpRunOutcome};
pub use config::{load_config, resolve_tier_model, ConfigError};
pub use model_resolver::ModelResolverError;
pub use process::ProcessError;
