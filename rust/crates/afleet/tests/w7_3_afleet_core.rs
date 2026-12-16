//! W7-3a afleet core regressions. Reverting the production edits fails these checks.

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::os::unix::fs::PermissionsExt;
use std::path::{Component, Path};
use std::time::Duration;

use serde_json::Map;

fn mode(path: &Path) -> u32 {
    fs::metadata(path).expect("meta").permissions().mode() & 0o777
}

fn write_timers(dir: &Path, name: &str, body: &str) -> std::path::PathBuf {
    let path = dir.join(name);
    fs::write(&path, body).expect("timers");
    path
}

#[test]
fn w7_3a_afleet_core_regressions() {
    let root = tempfile::tempdir().expect("temp");
    let home = root.path().join("home");
    let sessions = root.path().join("sessions");
    let cursor = root.path().join("cursor");
    let bin = root.path().join("bin");
    let goose = root.path().join("no-goose.db");
    fs::create_dir_all(&home).unwrap();
    fs::create_dir_all(&sessions).unwrap();
    fs::create_dir_all(&cursor).unwrap();
    fs::create_dir_all(&bin).unwrap();

    let argv_out = root.path().join("argv.txt");
    let script = bin.join("arouter");
    fs::write(
        &script,
        "#!/bin/sh\nprintf '%s\\n' \"$@\" > \"$ATOOLS_ARGV_OUT\"\nexit 0\n",
    )
    .unwrap();
    let mut perms = fs::metadata(&script).unwrap().permissions();
    perms.set_mode(0o755);
    fs::set_permissions(&script, perms).unwrap();

    let cfg = root.path().join("router.json");
    fs::write(
        &cfg,
        r#"{"default_turns": 40, "modes": {"zero": {"label": "zero", "engine": "goose", "model": "m"}}}"#,
    )
    .unwrap();
    fs::write(sessions.join("alpha_live.json"), "{\"session\":\"alpha_live\",\"engine\":\"goose\",\"model\":\"gemini\"}\n").unwrap();
    fs::write(sessions.join("alpha_live.log"), "REAL LOG LINE\n").unwrap();
    fs::write(sessions.join("alpha_live.exit"), "137\n").unwrap();

    let saved = [
        "HOME",
        "PATH",
        "ATOOLS_SESSION_DIR",
        "ATOOLS_SESSIONS_ROOT",
        "ATOOLS_CURSOR_HOME",
        "ATOOLS_CONFIG",
        "ATOOLS_ROUTER_CONFIG",
        "GOOSE_SESSIONS_DB",
        "ATOOLS_NOTIFY_DISABLE",
        "ATOOLS_RUST_TEST",
        "ATOOLS_ARGV_OUT",
        "ATOOLS_TG_BOT_TOKEN",
        "ATOOLS_TG_CHAT_ID",
    ]
    .map(|k| (k, std::env::var_os(k)));
    std::env::set_var("HOME", &home);
    std::env::set_var("PATH", format!("{}:/usr/bin:/bin", bin.display()));
    std::env::set_var("ATOOLS_SESSION_DIR", &sessions);
    std::env::set_var("ATOOLS_SESSIONS_ROOT", &sessions);
    std::env::set_var("ATOOLS_CURSOR_HOME", &cursor);
    std::env::set_var("ATOOLS_CONFIG", &cfg);
    std::env::set_var("ATOOLS_ROUTER_CONFIG", &cfg);
    std::env::set_var("GOOSE_SESSIONS_DB", &goose);
    std::env::set_var("ATOOLS_NOTIFY_DISABLE", "1");
    std::env::set_var("ATOOLS_RUST_TEST", "1");
    std::env::set_var("ATOOLS_ARGV_OUT", &argv_out);
    std::env::remove_var("ATOOLS_TG_BOT_TOKEN");
    std::env::remove_var("ATOOLS_TG_CHAT_ID");

    let result = std::panic::catch_unwind(|| {
        assert_eq!(afleet::jsonutil::py_round(-0.5), 0);
        assert_eq!(afleet::jsonutil::py_round(0.5), 0);
        assert_eq!(afleet::jsonutil::py_round(1.5), 2);
        assert_eq!(afleet::jsonutil::py_round(-1.5), -2);
        assert_eq!(afleet::jsonutil::py_round(-2.5), -2);
        assert_eq!(afleet::core::watcher::thought_index_skip(-1), 0);
        assert_eq!(afleet::core::watcher::thought_index_skip(2), 2);

        let inf = afleet::timeouts::safe_duration_f64(f64::INFINITY);
        assert_eq!(inf, Duration::from_secs(0));
        let huge = afleet::timeouts::safe_duration_f64(1e30);
        assert!(huge <= Duration::from_secs(31_536_000));
        assert!(huge > Duration::from_secs(0));

        let bad = write_timers(root.path(), "inf.json", "{\"daemon\":{\"daemon_loop_sleep_s\":1e30}}\n");
        assert!(afleet::timeouts::validate_timers_file(Some(&bad)).is_err());
        let nan = write_timers(root.path(), "nan.json", "{\"daemon\":{\"daemon_loop_sleep_s\":\"NaN\"}}\n");
        assert!(afleet::timeouts::validate_timers_file(Some(&nan)).is_err());
        let poll = write_timers(root.path(), "poll.json", "{\"daemon\":{\"daemon_poll_timeout_s\":1e30}}\n");
        assert!(afleet::timeouts::validate_timers_file(Some(&poll)).is_err());
        let ttl = write_timers(root.path(), "ttl.json", "{\"ui\":{\"topic_ttl_hours\":-1}}\n");
        assert!(afleet::timeouts::validate_timers_file(Some(&ttl)).is_ok());

        afleet::state::clear_outbox_cache();
        assert!(!afleet::state::outbox_has("sbox", "ready:a:1:ff", Some(&sessions)));
        let ob = afleet::state::outbox_path("sbox", Some(&sessions));
        let mut fp = OpenOptions::new().create(true).append(true).open(&ob).unwrap();
        writeln!(fp, "ready:a:1:ff").unwrap();
        drop(fp);
        assert!(afleet::state::outbox_has("sbox", "ready:a:1:ff", Some(&sessions)));

        let mut sess = Map::new();
        afleet::core::commands::queue_followup(&mut sess, "hello", "sess1");
        assert_eq!(mode(&sessions.join("sess1.pending_followups")), 0o600);
        afleet::notify::record_awaiting_prompt_card("sess1", 42);
        assert_eq!(mode(&sessions.join("sess1.awaiting_prompt")), 0o600);
        let unit = afleet::supervisor::write_fleet_unit();
        assert_eq!(mode(&unit), 0o600);

        afleet::state::mark_session_killed("../trav_victim", Some(&sessions));
        assert!(!root.path().join("trav_victim.killed").exists());
        let killed = afleet::state::killed_path("../trav_victim", Some(&sessions));
        assert!(!killed.components().any(|c| matches!(c, Component::ParentDir)));
        assert!(killed.starts_with(&sessions));
        let _ = afleet::core::commands::handle_callback("kill:../trav_victim", None, None);
        assert!(!root.path().join("trav_victim.killed").exists());
        assert!(!sessions.join("../trav_victim.killed").exists());

        assert!(afleet::core::commands::spawn_resume_reply("abcd1234", "follow up", None));
        let recorded = fs::read_to_string(&argv_out).unwrap();
        assert_eq!(recorded, "resume\n--detach\nabcd1234\nfollow up\n");
        let followups = include_str!("../src/core/commands/followups.rs");
        assert!(followups.contains("inject_live_reply_for_engine"));
        assert!(!followups.contains("inject_live_reply("));

        let code = afleet::notify::notify_main(&[
            std::ffi::OsString::from("notify"),
            std::ffi::OsString::from("--announce-started"),
            std::ffi::OsString::from("alpha_live"),
            std::ffi::OsString::from("hi"),
        ]);
        assert_eq!(code, 0);
        assert_eq!(afleet::hooks::wired_hook_count(), 14);
        let meta = afleet::hooks::load_session_metadata("alpha_live").expect("flat meta");
        assert_eq!(meta.get("engine").and_then(|v| v.as_str()), Some("goose"));
        let log = afleet::hooks::router_log_path("alpha_live").expect("log path");
        assert_eq!(log, sessions.join("alpha_live.log"));
        assert_eq!(afleet::hooks::read_exit_code("alpha_live"), Some(137));
        let modes = afleet::hooks::load_modes_config().expect("modes");
        assert!(modes.get("zero").is_some());
        let router = afleet::hooks::load_router_config().expect("router");
        assert_eq!(router.get("default_turns").and_then(|v| v.as_i64()), Some(40));
        assert!(afleet::hooks::get_session_meta("alpha_live").is_some());
        assert!(afleet::hooks::get_session_turn_telemetry("alpha_live").is_some());
        afleet::daemon::register_fleet_hooks();
        assert_eq!(afleet::hooks::wired_hook_count(), 14);

        let _ = afleet::core::commands::handle_callback("log:w73probe:-", None, None);
        let log_dir = Path::new("/tmp/atools_logs");
        assert!(log_dir.is_dir());
        assert_eq!(mode(log_dir), 0o700);
        let _ = fs::remove_file(log_dir.join("w73probe.md"));
    });

    for (key, val) in saved {
        match val {
            Some(v) => std::env::set_var(key, v),
            None => std::env::remove_var(key),
        }
    }
    if let Err(err) = result {
        std::panic::resume_unwind(err);
    }
}
