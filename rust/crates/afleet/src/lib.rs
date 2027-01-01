//! Fleet library: state, cards, timeouts, debrief, contracts, and transports.
//!
//! `transports::telegram` is the Bot API adapter. Commands, the watcher, and the daemon
//! plug into [`hooks`] and [`core::set_reconcile_port`].

/// Keeps the workspace `atools-tmux` dependency linked for later fleet waves.
pub use atools_tmux::core_ready as tmux_core_ready;

#[cfg(test)]
mod test_env;
#[cfg(test)]
mod uat_regression;

pub mod acp_hub;
pub mod atomic_file;
pub mod docs_cli;
pub mod cards;
pub mod core;
pub mod daemon;
pub mod debrief;
pub mod formatting;
pub mod hooks;
pub mod jsonutil;
pub mod notifiers;
pub mod notify;
pub mod sha256;
pub mod state;
pub mod stdio;
pub mod supervisor;
pub mod timeouts;
pub mod transports;

pub use core::{FleetCommand, FleetEvent};
pub use formatting::{chunk_text, excerpt, html_esc, markdown_to_telegram_html, split_utf16, utf16_len};
pub use notifiers::{bark_url, send_bark, send_push};
pub use state::session_meta_dir;
pub use timeouts::{load_fleet_timeouts, FleetTimeouts, DEFAULT_TIMEOUTS};
pub use transports::Transport;
