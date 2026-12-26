//! Shared chrome-stripped live preview used by the asessions explorer.

use std::path::Path;

pub fn strip_tui_footer_chrome(text: &str) -> String {
    atools_tmux::strip_tui_footer_chrome(text)
}

pub fn live_preview_text(session: &str, log_file: Option<&Path>) -> String {
    atools_tmux::live_preview_text(session, log_file, None, 10, 2400)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn asessions_live_preview_strips_footer_chrome() {
        let pane = "assistant reasoning\n╭──╮\n│ Type a message │\n╰──╯\nCtrl+C interrupt\n";
        let cleaned = strip_tui_footer_chrome(pane);
        assert!(cleaned.contains("assistant reasoning"));
        assert!(!cleaned.to_lowercase().contains("type a message"));
    }
}
