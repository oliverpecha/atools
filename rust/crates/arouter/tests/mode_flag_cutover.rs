//! `--mode` cutover and retired `--engine cursor` rejection.

use std::process::Command;

use arouter::cli::{consume_launch_flags, run_from, ExecutionMode};
use arouter::test_lock::env_guard;

fn argv(args: &[&str]) -> Vec<String> {
    args.iter().map(|s| (*s).to_string()).collect()
}

fn arouter_bin(args: &[&str]) -> std::process::Output {
    Command::new(env!("CARGO_BIN_EXE_arouter"))
        .args(args)
        .env("ATOOLS_NOTIFY_DISABLE", "1")
        .output()
        .expect("run arouter")
}

#[test]
fn parse_execution_mode_values() {
    assert_eq!(ExecutionMode::parse("oneshot"), Some(ExecutionMode::Oneshot));
    assert_eq!(ExecutionMode::parse("BATCH"), Some(ExecutionMode::Batch));
    assert_eq!(ExecutionMode::parse(" interactive "), Some(ExecutionMode::Interactive));
    assert_eq!(ExecutionMode::parse("one-shot"), None);
    assert_eq!(ExecutionMode::Oneshot.as_str(), "oneshot");
}

#[test]
fn mode_flags_are_accepted_with_help() {
    let _g = env_guard();
    std::env::remove_var("ATOOLS_SINGLE_SHOT");
    std::env::remove_var("ATOOLS_EXECUTION_MODE");
    for (flag, value, mode) in [
        ("--mode", "oneshot", "oneshot"),
        ("--mode", "batch", "batch"),
        ("--mode", "interactive", "interactive"),
    ] {
        assert_eq!(run_from(&argv(&["arouter", flag, value, "--help"])), 0, "{flag} {value}");
        assert_eq!(std::env::var("ATOOLS_EXECUTION_MODE").unwrap(), mode);
    }
    assert_eq!(run_from(&argv(&["arouter", "--mode=oneshot", "--help"])), 0);
    assert_eq!(std::env::var("ATOOLS_SINGLE_SHOT").unwrap(), "1");
    assert_eq!(run_from(&argv(&["arouter", "--mode=batch", "--help"])), 0);
    assert_eq!(std::env::var("ATOOLS_EXECUTION_MODE").unwrap(), "batch");
    assert!(std::env::var("ATOOLS_SINGLE_SHOT").is_err());
    assert_eq!(run_from(&argv(&["arouter", "--mode=interactive", "--help"])), 0);
    assert_eq!(std::env::var("ATOOLS_EXECUTION_MODE").unwrap(), "interactive");
    std::env::remove_var("ATOOLS_SINGLE_SHOT");
    std::env::remove_var("ATOOLS_EXECUTION_MODE");
}

#[test]
fn single_shot_remains_oneshot_alias() {
    let _g = env_guard();
    std::env::remove_var("ATOOLS_SINGLE_SHOT");
    std::env::remove_var("ATOOLS_EXECUTION_MODE");
    assert_eq!(run_from(&argv(&["arouter", "--single-shot", "--help"])), 0);
    assert_eq!(std::env::var("ATOOLS_SINGLE_SHOT").unwrap(), "1");
    assert_eq!(std::env::var("ATOOLS_EXECUTION_MODE").unwrap(), "oneshot");
    let leftover = consume_launch_flags(&argv(&["arouter", "--single-shot", "--help"]));
    assert_eq!(leftover, argv(&["arouter", "--help"]));
    std::env::remove_var("ATOOLS_SINGLE_SHOT");
    std::env::remove_var("ATOOLS_EXECUTION_MODE");
}

#[test]
fn invalid_mode_is_rejected() {
    let _g = env_guard();
    assert_eq!(run_from(&argv(&["arouter", "--mode", "nope", "--help"])), 2);
    assert_eq!(run_from(&argv(&["arouter", "--mode=slow", "--help"])), 2);
    assert_eq!(run_from(&argv(&["arouter", "--mode"])), 2);
    let out = arouter_bin(&["--mode", "nope", "--help"]);
    assert!(!out.status.success());
    let err = String::from_utf8_lossy(&out.stderr);
    assert!(err.contains("Invalid --mode"), "{err}");
}

#[test]
fn engine_cursor_is_rejected() {
    let _g = env_guard();
    assert_eq!(run_from(&argv(&["arouter", "--engine", "cursor", "--help"])), 2);
    assert_eq!(run_from(&argv(&["arouter", "--engine=cursor-agent", "--show"])), 2);
    assert_eq!(run_from(&argv(&["arouter", "--engine", "CURSOR", "--set", "cheap", "x"])), 2);
    let out = arouter_bin(&["--engine", "cursor", "--help"]);
    assert!(!out.status.success());
    let err = String::from_utf8_lossy(&out.stderr);
    assert!(err.contains("retired"), "{err}");
    assert!(err.to_ascii_lowercase().contains("cursor"), "{err}");
    let out = arouter_bin(&["--engine=cursor-agent", "--show"]);
    assert!(!out.status.success());
    let err = String::from_utf8_lossy(&out.stderr);
    assert!(err.contains("retired"), "{err}");
}

#[test]
fn help_short_flags_and_show() {
    let _g = env_guard();
    let code = run_from(&argv(&["arouter", "--help"]));
    assert_eq!(code, 0);
    assert_eq!(run_from(&argv(&["arouter", "-h"])), 2);
    assert_eq!(run_from(&argv(&["arouter", "-s"])), 2);
    assert_eq!(run_from(&argv(&["arouter", "logs", "-f"])), 2);
    assert_eq!(run_from(&argv(&["arouter", "kill"])), 1);
    assert_eq!(run_from(&argv(&["arouter", "resume", "-d"])), 2);
    let dir = std::env::temp_dir().join(format!("cli-show-{}", std::process::id()));
    let _ = std::fs::create_dir_all(&dir);
    std::env::set_var("ATOOLS_CONFIG", dir.join("missing.json"));
    assert_eq!(run_from(&argv(&["arouter", "--get", "cheap"])), 0);
    assert_eq!(run_from(&argv(&["arouter", "--show", "nope"])), 1);
    assert_eq!(run_from(&argv(&["arouter", "--bogus"])), 2);
    assert_eq!(run_from(&argv(&["arouter", "not-a-command"])), 2);
    assert_eq!(run_from(&argv(&["arouter", "config", "resolve", "auto", "goose"])), 2);
    assert_eq!(run_from(&argv(&["arouter", "config", "defaults"])), 0);
    assert_eq!(run_from(&argv(&["arouter", "config", "resolve", "cheap", "goose"])), 0);
    std::env::remove_var("ATOOLS_CONFIG");
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn rejects_non_utf8_args() {
    use std::ffi::OsString;
    use std::os::unix::ffi::OsStringExt;
    let bad = OsString::from_vec(vec![0x61, 0xff]);
    let parsed = arouter::cli::parse_os_args([OsString::from("arouter"), bad]);
    assert!(parsed.is_empty());
    assert_eq!(run_from(&parsed), 2);
}
