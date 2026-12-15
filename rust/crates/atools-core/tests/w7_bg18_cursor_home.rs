use std::ffi::OsStr;
use std::path::PathBuf;

use atools_core::config::cursor_home_from;
use atools_core::duration::{duration_to_seconds, parse_duration, MAX_DURATION_SECS};
use atools_core::get_cursor_home;

#[test]
fn bg18_anchors_compounds_and_rejects_signed_garbage() {
    assert_eq!(parse_duration("1.5h30m").ok().as_deref(), Some("7200s"));
    assert_eq!(parse_duration("1h30m").ok().as_deref(), Some("5400s"));
    assert_eq!(parse_duration("1h 15m").ok().as_deref(), Some("4500s"));
    assert_eq!(parse_duration("30s").ok().as_deref(), Some("30s"));
    assert_eq!(parse_duration("2.5m").ok().as_deref(), Some("2.5m"));
    assert!(parse_duration("-5m").is_err());
    assert!(parse_duration("-5").is_err());
    assert!(parse_duration("garbage").is_err());
    assert!(parse_duration("5mextra").is_err());
    assert_eq!(duration_to_seconds("0.4s"), Some(1));
    assert_eq!(duration_to_seconds("2.5m"), Some(150));
    assert_eq!(duration_to_seconds("400d"), Some(MAX_DURATION_SECS as i64));
    assert_eq!(duration_to_seconds("-5m"), None);
    assert_eq!(
        parse_duration("400d1s").ok().as_deref(),
        Some("31536000s")
    );
}

#[test]
fn d1_cursor_home_honors_override_then_isolated_home() {
    assert_eq!(
        cursor_home_from(Some(OsStr::new("/tmp/cursor-override")), Some(OsStr::new("/tmp/iso"))),
        PathBuf::from("/tmp/cursor-override")
    );
    assert_eq!(
        cursor_home_from(None, Some(OsStr::new("/tmp/iso"))),
        PathBuf::from("/tmp/iso/.cursor")
    );
    assert_eq!(
        cursor_home_from(Some(OsStr::new("")), Some(OsStr::new("/root"))),
        PathBuf::from("/root/.cursor")
    );
    assert_eq!(
        cursor_home_from(None, Some(OsStr::new("/root"))),
        PathBuf::from("/root/.cursor")
    );
    assert_eq!(
        cursor_home_from(None, None),
        PathBuf::from("/root/.cursor")
    );
    let resolved = get_cursor_home();
    assert!(!resolved.as_os_str().is_empty());
}
