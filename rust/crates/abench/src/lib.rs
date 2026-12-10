//! abench: extensible multi-engine LLM and agent benchmarking harness.
//!
//! Port of `src/bench` (schema, validators, indexer, probe, notify, runner, adapters, CLI).

pub mod adapters;
pub mod cli;
pub mod indexer;
pub mod notify;
pub mod probe;
pub mod runner;
pub mod schema;
pub mod validators;

mod util;

pub const VERSION: &str = "0.2.0";

#[doc(hidden)]
pub use atools_core::crate_ready as _core_ready;

pub use adapters::{
    adapter_names, get_adapter, get_nvidia_404_models, is_known_nvidia_404, load_secret_from_env_or_dotenv,
    register_adapter, Adapter,
};
pub use indexer::{build_suite_index, default_index_path, parse_report_metadata};
pub use notify::notify_telegram_best_effort;
pub use probe::run_probe;
pub use runner::{verify_artifact_text, BenchmarkRunner, RunnerError};
pub use schema::{
    load_manifest, sha256_file, sha256_hex, validate_suite_schema, AdapterResult, ArtifactSpec, RunSpec, SchemaError,
    SuiteConfig, ValidatorConfig,
};
pub use validators::{strip_ansi, validate_result, ValidationOutcome, ValidatorError};
