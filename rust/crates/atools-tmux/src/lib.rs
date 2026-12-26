//! Tmux pane parsing and Goose TUI readiness.

pub mod live_preview;
pub mod pane;
pub mod tmux_io;

/// Workspace core is linked so terminal-width helpers stay available to later waves.
pub use atools_core::crate_ready as core_ready;

pub use pane::{
    goose_initial_prompt_ready, goose_tui_idle_composer, GrokPaneAdapter, PaneEngine, PaneError,
};
pub use live_preview::{capture_session_live_text, live_preview_text, strip_tui_footer_chrome, tmux_socket_for_session};
pub use tmux_io::{inject_live_reply_for_engine, live_reply_route, LiveReplyRoute, TmuxIoError};
