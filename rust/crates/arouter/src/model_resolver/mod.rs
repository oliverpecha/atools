//! Model discovery, resolution, and thinking policy.

pub mod catalog;
pub mod discovery;
pub mod resolver;
pub mod seq;
pub mod thinking;

pub use discovery::{
    canonical_engine, discover_route_models, get_catalog_path, get_config_path, get_env_file_path, load_env_keys, load_or_refresh_catalog,
    load_route_priority, DEFAULT_CATALOG_TTL_SECONDS, DEFAULT_ROUTE_PRIORITY, NVIDIA_ENDPOINT_404_MODELS,
};
pub use resolver::{format_dispatch_model, main, parse_model_spec, resolve_model, thinking_shell_script, ModelResolverError};
pub use seq::{get_close_matches, ratio};
pub use thinking::{
    check_engine_thinking_wire, get_model_thinking_spec, get_reasoning_capability, nim_orchestrator_policy, resolve_reasoning_effort, resolve_thinking,
};
