#![cfg(test)]

use super::proc::cmdline_from_bytes;
use super::*;

#[test]
fn capture_and_inject_reject_empty_targets() {
    assert_eq!(capture_pane(""), "");
    assert!(!tmux_session_attached(""));
    assert!(!inject_live_reply("", "hello"));
    assert!(!inject_live_reply("sess", "  "));
    assert!(!inject_question_overlay("", "yes"));
    assert!(!inject_steer_reply("sess", ""));
    assert!(!session_alive_for_inject(""));
    assert!(list_active_tmux_sessions().is_empty() || tmux_available());
}

#[test]
fn cmdline_replaces_nuls_and_lowercases() {
    assert_eq!(cmdline_from_bytes(b"Agent\0Node\0"), "agent node ");
}

#[test]
fn exit_code_ignores_unsafe_session_names() {
    assert!(read_exit_code("").is_none());
    assert!(read_exit_code("../escape").is_none());
    assert!(read_exit_code("a/b").is_none());
}

#[test]
fn tmux_error_display() {
    assert_eq!(TmuxIoError::contract("timeout").to_string(), "timeout");
    assert_eq!(TmuxIoError::ambiguous("which").to_string(), "which");
}
