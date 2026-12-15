//! Tmux pane parsing and Goose TUI readiness.

pub mod pane;
pub mod tmux_io;

/// Workspace core is linked so terminal-width helpers stay available to later waves.
pub use atools_core::crate_ready as core_ready;

pub use pane::{
    goose_initial_prompt_ready, goose_tui_idle_composer, GrokPaneAdapter, PaneEngine, PaneError,
};
pub use tmux_io::{inject_live_reply_for_engine, live_reply_route, LiveReplyRoute, TmuxIoError};
