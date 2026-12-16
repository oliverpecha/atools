//! Centralized hot-reloading timeout/TTL config for fleet sessions and transports.

mod error;
mod load;
mod model;
mod parse;

pub use error::TimersConfigError;
pub use load::{
    format_commented_timers_json, get_timeout, load_fleet_timeouts, set_timers_config_path,
    set_timers_error_reporter, timers_config_path, validate_timers_file, write_default_timers_file,
};
pub use model::{FleetTimeouts, DEFAULT_TIMEOUTS};
pub use parse::{safe_duration_f64, strip_json_comments};
