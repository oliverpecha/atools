#![cfg(test)]

use std::env;
use std::fs::File;
use std::io::Write;

use super::*;

#[test]
fn stream_helpers_cover_banner_pause_and_followup() {
    let banner = format_finished_banner("job", Some("abc"), Some("done"));
    assert!(banner.contains("Session job / abc finished."));
    assert!(banner.contains("FINAL RESULT"));
    assert!(banner.contains("  done"));
    assert!(format_finished_banner("job", None, None).contains("Session job finished."));
    assert_eq!(pause_action(b'k'), PauseAction::Kill);
    assert_eq!(pause_action(0x03), PauseAction::KillManual);
    assert_eq!(pause_action(b'r'), PauseAction::Resume);
    assert_eq!(pause_action(b'\n'), PauseAction::Leave);
    assert_eq!(tmux_hex_args(b"a\n"), vec!["61".to_string(), "0d".to_string()]);
    assert_eq!(live_tmux_commands("s").len(), 4);
    assert!(live_tmux_commands("s")[0].contains(&"mouse".to_string()));
    assert_eq!(stream_rule_width(false, Some(20)), 77);
    assert_eq!(stream_rule_width(true, Some(40)), 39);
    assert_eq!(stream_rule_width(true, None), 40);
    assert!(stream_header("s", "t", "m", "30m", 10).contains("tier: t"));
    let cleaned = sanitize_stream_chunk("hi\x1b[?1004h");
    assert!(cleaned.contains("hi"));
    assert!(!cleaned.contains("[?1004"));
    assert!(!wants_tmux_attach(Some(false), false));
    assert!(!wants_tmux_attach(Some(false), true));
    assert!(wants_tmux_attach(Some(true), true));
    assert!(!wants_tmux_attach(None, true));
    assert!(wants_tmux_attach(None, false));
    let pane = "The answer is 42.\n\n→ Add a follow-up\n";
    assert!(followup_prompt_ready(pane, "cursor"));
    assert!(!wait_for_followup_prompt("missing-followup-session", 0.0, None));
    let mut ticks = 0;
    let mut stop = || {
        ticks += 1;
        true
    };
    assert!(!wait_for_followup_prompt("missing-followup-session", 30.0, Some(&mut stop)));
    assert_eq!(ticks, 1);
    prepare_live_tmux("");
}

#[test]
fn stream_session_reads_log_and_exit_code() {
    let _guard = crate::test_lock::env_guard();
    let prev_dir = env::var_os("ATOOLS_SESSION_DIR");
    let prev_non = env::var_os("ATOOLS_STREAM_NONINTERACTIVE");
    let dir = tempfile::tempdir().unwrap();
    env::set_var("ATOOLS_SESSION_DIR", dir.path());
    env::set_var("ATOOLS_STREAM_NONINTERACTIVE", "1");
    let name = format!("wave5-stream-{}", std::process::id());
    let log = dir.path().join(format!("{name}.log"));
    let mut file = File::create(&log).unwrap();
    writeln!(file, "hello live").unwrap();
    writeln!(file, "[TIMEOUT]").unwrap();
    std::fs::write(dir.path().join(format!("{name}.exit")), "4\n").unwrap();
    std::fs::write(dir.path().join(format!("{name}.json")), "{\"tier\":\"fast\",\"model\":\"m\",\"watchdog\":\"1m\"}").unwrap();
    let code = stream_session(&name, "", "3s", false, false);
    assert_eq!(code, 4);
    let missing = stream_session("wave5-no-such-log", "", "3s", false, false);
    assert_eq!(missing, 1);
    match prev_dir {
        Some(v) => env::set_var("ATOOLS_SESSION_DIR", v),
        None => env::remove_var("ATOOLS_SESSION_DIR"),
    }
    match prev_non {
        Some(v) => env::set_var("ATOOLS_STREAM_NONINTERACTIVE", v),
        None => env::remove_var("ATOOLS_STREAM_NONINTERACTIVE"),
    }
}
