//! `arouter` command dispatch. Arguments come from `args_os`.

mod audit_cmd;
pub mod help;
mod spawn_cmd;
mod tiers;
pub mod wiretap;

pub use tiers::{print_active_tiers, set_active_tier};

use std::env;
use std::ffi::OsString;
use std::io::{self, BufRead};

use atools_core::docs::print_tool_doc;
use atools_core::duration::parse_duration;

use crate::config::configure_interactive_from;
use crate::fleet::{cmd_fleet, register_fleet_hooks};
use crate::io_util::writeln_stderr;
use crate::menu::display_interactive_menu;
use crate::notify::cmd_notify;
use crate::process::{attach_session, kill_session, print_sessions, resume_tracked_session, tail_logs, RESUME_WATCHDOG_DEFAULT};

fn collect_utf8_args(args: impl IntoIterator<Item = OsString>) -> Result<Vec<String>, i32> {
    let mut out = Vec::new();
    for arg in args {
        match arg.into_string() {
            Ok(text) => out.push(text),
            Err(_) => {
                let _ = writeln_stderr("🚨 [ERROR] Argument is not valid UTF-8.");
                return Err(2);
            }
        }
    }
    Ok(out)
}

pub fn reject_short_flag(flag: &str, long_flag: &str) -> i32 {
    let _ = writeln_stderr(&format!("🚨 [ERROR] Short flag '{flag}' is not supported. Use {long_flag} instead of {flag}."));
    2
}

fn docs_root() -> std::path::PathBuf {
    if let Some(p) = env::var_os("ATOOLS_DOCS_ROOT") {
        if !p.is_empty() {
            return std::path::PathBuf::from(p);
        }
    }
    env::current_dir().unwrap_or_else(|_| std::path::PathBuf::from("."))
}

fn wire_optional_fleet_hooks() {
    if env::var("ATOOLS_NOTIFY_DISABLE").ok().as_deref() == Some("1") {
        return;
    }
    register_fleet_hooks();
}

pub fn cmd_resume(args: &[String]) -> i32 {
    wire_optional_fleet_hooks();
    let mut detach = false;
    let mut watchdog = RESUME_WATCHDOG_DEFAULT.to_string();
    let mut name_only = false;
    let mut engine = None;
    let mut positionals = Vec::new();
    let mut follow_flag: Option<String> = None;
    let mut i = 0;
    while i < args.len() {
        let a = args[i].as_str();
        if a == "-d" {
            return reject_short_flag("-d", "--detach");
        }
        if a == "-e" || a.starts_with("-e=") {
            return reject_short_flag("-e", "--engine");
        }
        if a == "-t" || a.starts_with("-t=") {
            return reject_short_flag("-t", "--timeout");
        }
        if a == "-l" || a.starts_with("-l=") {
            return reject_short_flag("-l", "--label");
        }
        if a == "-n" || a.starts_with("-n=") {
            return reject_short_flag("-n", "--name (or --label)");
        }
        if a == "--detach" {
            detach = true;
            i += 1;
            continue;
        }
        if a == "--followup" {
            let Some(val) = args.get(i + 1) else {
                let _ = writeln_stderr("Usage: arouter resume <id|label> [--detach] [--followup text]");
                return 1;
            };
            follow_flag = Some(val.clone());
            i += 2;
            continue;
        }
        if let Some(val) = a.strip_prefix("--followup=") {
            follow_flag = Some(val.to_string());
            i += 1;
            continue;
        }
        if a == "--engine" {
            let Some(val) = args.get(i + 1) else {
                let _ = writeln_stderr("Usage: arouter resume <id|label> [--detach] [--timeout dur] [--engine engine]");
                return 1;
            };
            engine = Some(val.clone());
            i += 2;
            continue;
        }
        if let Some(val) = a.strip_prefix("--engine=") {
            engine = Some(val.to_string());
            i += 1;
            continue;
        }
        if a == "--timeout" {
            let Some(val) = args.get(i + 1) else {
                let _ = writeln_stderr("Usage: arouter resume <id|label> [--detach] [--timeout dur]");
                return 1;
            };
            match parse_duration(val) {
                Ok(parsed) => watchdog = parsed,
                Err(err) => {
                    let _ = writeln_stderr(&err);
                    return 1;
                }
            }
            i += 2;
            continue;
        }
        if let Some(val) = a.strip_prefix("--timeout=") {
            match parse_duration(val) {
                Ok(parsed) => watchdog = parsed,
                Err(err) => {
                    let _ = writeln_stderr(&err);
                    return 1;
                }
            }
            i += 1;
            continue;
        }
        if a == "--label" || a == "--name" {
            let Some(val) = args.get(i + 1) else {
                let _ = writeln_stderr("Usage: arouter resume --label <label> [--detach] [--timeout dur]");
                return 1;
            };
            name_only = true;
            positionals.push(val.clone());
            i += 2;
            continue;
        }
        if let Some(val) = a.strip_prefix("--label=").or_else(|| a.strip_prefix("--name=")) {
            name_only = true;
            positionals.push(val.to_string());
            i += 1;
            continue;
        }
        if a.starts_with('-') {
            let _ = writeln_stderr("Usage: arouter resume <id|label> [--detach] [--timeout dur]");
            return 1;
        }
        positionals.push(a.to_string());
        i += 1;
    }
    if positionals.is_empty() {
        let _ = writeln_stderr("Usage: arouter resume <id|label> [--detach] [--timeout dur]");
        return 1;
    }
    let mut follow = positionals[1..].join(" ");
    if follow.trim().is_empty() {
        if let Some(flagged) = follow_flag {
            follow = flagged;
        }
    }
    resume_tracked_session(&positionals[0], &follow, &watchdog, detach, name_only, engine.as_deref())
}

fn command_index(argv: &[String]) -> (usize, Option<&str>) {
    if argv.len() >= 4 && argv[1] == "--engine" {
        let next = argv[3].as_str();
        let folded = next.to_ascii_lowercase();
        if matches!(folded.as_str(), "--show" | "show" | "--set" | "--get") {
            return (3, Some(argv[2].as_str()));
        }
    }
    if argv.len() >= 3 {
        if let Some(eng) = argv[1].strip_prefix("--engine=") {
            let folded = argv[2].to_ascii_lowercase();
            if matches!(folded.as_str(), "--show" | "show" | "--set" | "--get") {
                return (2, Some(eng));
            }
        }
    }
    (1, None)
}

fn append_env_path(key: &str, value: &str) {
    let mut cur = env::var(key).unwrap_or_default();
    if !cur.is_empty() && !cur.ends_with('\n') {
        cur.push('\n');
    }
    cur.push_str(value);
    env::set_var(key, cur);
}

fn consume_sandbox_flag(argv: &[String], i: &mut usize, tok: &str) -> Option<i32> {
    let (flag, inline) = match tok.split_once('=') {
        Some((k, v)) if matches!(k, "--sandbox-deny" | "--sandbox-ro" | "--sandbox-rw" | "--profile-home") => (k, Some(v)),
        _ => (tok, None),
    };
    let env_key = match flag {
        "--sandbox-deny" => "ATOOLS_SANDBOX_DENY",
        "--sandbox-ro" => "ATOOLS_SANDBOX_RO",
        "--sandbox-rw" => "ATOOLS_SANDBOX_RW",
        "--profile-home" => "ATOOLS_PROFILE_HOME",
        _ => return None,
    };
    let value = if let Some(v) = inline {
        *i += 1;
        v.to_string()
    } else {
        let Some(v) = argv.get(*i + 1) else {
            let _ = writeln_stderr(&format!("🚨 [ERROR] Missing value for {flag}."));
            return Some(2);
        };
        *i += 2;
        v.clone()
    };
    if flag == "--profile-home" {
        env::set_var(env_key, value);
    } else {
        append_env_path(env_key, &value);
    }
    Some(0)
}

pub fn consume_launch_flags(argv: &[String]) -> Vec<String> {
    if argv.is_empty() {
        return Vec::new();
    }
    let mut out = vec![argv[0].clone()];
    let mut i = 1;
    let keep_sandbox_flags = argv.iter().any(|a| a == "sandbox-argv");
    while i < argv.len() {
        let tok = argv[i].as_str();
        if tok == "--worktree-mode" {
            env::set_var("ATOOLS_WORKTREE_MODE", "1");
            i += 1;
            continue;
        }
        if !keep_sandbox_flags {
            if let Some(code) = consume_sandbox_flag(argv, &mut i, tok) {
                if code != 0 {
                    return vec![argv[0].clone(), tok.to_string()];
                }
                continue;
            }
        }
        if tok == "--one-shot" || tok == "--single-shot" {
            env::set_var("ATOOLS_SINGLE_SHOT", "1");
            i += 1;
            continue;
        }
        if tok == "--instructions" {
            if let Some(val) = argv.get(i + 1) {
                env::set_var("ATOOLS_INSTRUCTIONS_FILE", val);
                i += 2;
                continue;
            }
            let _ = writeln_stderr("🚨 [ERROR] Missing value for --instructions.");
            return vec![argv[0].clone(), "--instructions".into()];
        }
        if let Some(val) = tok.strip_prefix("--instructions=") {
            env::set_var("ATOOLS_INSTRUCTIONS_FILE", val);
            i += 1;
            continue;
        }
        out.push(tok.to_string());
        i += 1;
    }
    if out.len() >= 3 && out[1] == "--detach" && out[2].eq_ignore_ascii_case("resume") {
        let mut rewritten = vec![out[0].clone(), "resume".into(), "--detach".into()];
        rewritten.extend(out.into_iter().skip(3));
        return rewritten;
    }
    out
}

pub fn run_from(argv: &[String]) -> i32 {
    let owned = consume_launch_flags(argv);
    let argv = owned.as_slice();
    // `parse_os_args` yields an empty list when any OsString is not UTF-8.
    // That must not fall through to the interactive menu.
    if argv.is_empty() {
        let _ = writeln_stderr("🚨 [ERROR] Argument is not valid UTF-8.");
        return 2;
    }
    if argv.len() > 1 {
        let (idx, lead_engine) = command_index(argv);
        let Some(raw) = argv.get(idx).map(|s| s.as_str()) else {
            let _ = writeln_stderr("🚨 [ERROR] Unrecognized argument '--engine'.");
            return 2;
        };
        let arg = raw.to_ascii_lowercase();
        let tail = &argv[idx + 1..];
        if raw == "-h" {
            return reject_short_flag("-h", "--help");
        }
        if raw == "-s" {
            return reject_short_flag("-s", "--show");
        }
        if arg == "--help" || arg == "help" {
            return help::print_help();
        }
        if arg == "--guide" || arg == "guide" {
            return print_tool_doc(&docs_root(), "arouter", "guide");
        }
        if arg == "--readme" || arg == "readme" {
            return print_tool_doc(&docs_root(), "arouter", "readme");
        }
        if arg == "ps" || arg == "list" {
            return print_sessions();
        }
        if arg == "attach" {
            return cmd_attach(&argv[2..]);
        }
        if arg == "logs" {
            return cmd_logs(&argv[2..]);
        }
        if arg == "kill" {
            let session = argv.get(2).map(|s| s.as_str()).unwrap_or("");
            if session.is_empty() {
                let _ = writeln_stderr("Usage: arouter kill <session>");
                return 1;
            }
            return kill_session(session, true);
        }
        if arg == "resume" {
            return cmd_resume(&argv[2..]);
        }
        if arg == "notify" {
            if argv.get(2).map(|s| s.as_str()) == Some("test") || argv.len() == 2 {
                return cmd_notify(&argv[2..]);
            }
            if argv.len() >= 4 {
                return crate::notify::notify_session_exit(&argv[2], &argv[3]);
            }
            return cmd_notify(&argv[2..]);
        }
        if arg == "fleet" {
            return cmd_fleet(&argv[2..]);
        }
        if arg == "config" || arg == "--config" {
            return cmd_config(tail);
        }
        if arg == "--show" || arg == "show" {
            return tiers::cmd_show(tail, lead_engine);
        }
        if arg == "--set" {
            return tiers::cmd_set(tail, lead_engine);
        }
        if arg == "--get" {
            return tiers::cmd_get(tail, lead_engine);
        }
        if let Some(code) = crate::config_defaults::try_dispatch_set_default(raw, tail) {
            return code;
        }
        if arg == "record-exit" {
            return cmd_record_exit(tail);
        }
        if arg == "spawn-detached" {
            return spawn_cmd::cmd_spawn_detached(tail);
        }
        if arg == "sandbox-argv" {
            return crate::process::sandbox::cmd_sandbox_argv(tail);
        }
        if arg == "write-session-meta" {
            return audit_cmd::cmd_write_session_meta(tail);
        }
        if arg == "cost" || arg == "session-cost" {
            return crate::session_cost_report::run(tail);
        }
        if arg == "model-resolver" {
            return crate::model_resolver::main(tail);
        }
        if arg == "llm-proxy" {
            return crate::llm_proxy::server::main();
        }
        if arg == "nim-proxy" {
            return crate::nim_retry_proxy::main();
        }
        if arg == "empty-turn-guard" {
            return crate::empty_turn_guard::main(&argv[1..]);
        }
        let _ = writeln_stderr(&format!("🚨 [ERROR] Unrecognized argument '{raw}'."));
        return 2;
    }
    wire_optional_fleet_hooks();
    display_interactive_menu()
}

fn cmd_record_exit(args: &[String]) -> i32 {
    let mut session = String::new();
    let mut code = None;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--session" | "--canonical-id" => {
                if let Some(val) = args.get(i + 1) {
                    session = val.clone();
                    i += 2;
                    continue;
                }
                return 2;
            }
            "--exit-code" => {
                if let Some(val) = args.get(i + 1) {
                    code = val.parse::<i32>().ok();
                    i += 2;
                    continue;
                }
                return 2;
            }
            other if !other.starts_with('-') && session.is_empty() => {
                session = other.to_string();
            }
            other if !other.starts_with('-') && code.is_none() => {
                code = other.parse::<i32>().ok();
            }
            _ => {}
        }
        i += 1;
    }
    let Some(code) = code else {
        return 2;
    };
    if session.is_empty() {
        return 2;
    }
    if crate::process::record_exit(&session, code, true).is_err() {
        return 1;
    }
    0
}

fn cmd_attach(args: &[String]) -> i32 {
    for a in args {
        if a == "-S" {
            return reject_short_flag("-S", "--stream");
        }
        if a == "-t" {
            return reject_short_flag("-t", "--tmux");
        }
    }
    let mut force_tmux = None;
    if args.iter().any(|a| a == "--stream") {
        force_tmux = Some(false);
    }
    if args.iter().any(|a| a == "--tmux") {
        force_tmux = Some(true);
    }
    let targets: Vec<&str> = args.iter().filter(|a| !a.starts_with('-')).map(|s| s.as_str()).collect();
    let Some(session) = targets.first() else {
        let _ = writeln_stderr("Usage: arouter attach <session> [--stream] [--tmux]");
        return 1;
    };
    wire_optional_fleet_hooks();
    attach_session(session, force_tmux, force_tmux == Some(false), false)
}

fn cmd_logs(args: &[String]) -> i32 {
    if args.iter().any(|a| a == "-f") {
        return reject_short_flag("-f", "--follow");
    }
    if args.iter().any(|a| a == "--wiretap") {
        let wt: Vec<String> = args.iter().filter(|a| a.as_str() != "--wiretap").cloned().collect();
        if wt.is_empty() || wt.iter().all(|a| a.starts_with('-')) {
            let _ = writeln_stderr("Usage: arouter logs <session> --wiretap [--raw] [--limit N]");
            return 1;
        }
        return wiretap::cmd_fleet_wiretap(&wt);
    }
    if args.is_empty() {
        let _ = writeln_stderr("Usage: arouter logs <session> [--follow] | arouter logs <session> --wiretap [--raw] [--limit N]");
        return 1;
    }
    let follow = args[1..].iter().any(|a| a == "--follow");
    tail_logs(&args[0], follow)
}

fn cmd_config(rest: &[String]) -> i32 {
    match rest.first().map(|s| s.as_str()) {
        Some("resolve") | Some("defaults") | Some("set-default") => return crate::config::config_main(rest),
        _ => {}
    }
    let mut eng = None;
    let mut i = 0;
    while i < rest.len() {
        let tok = rest[i].as_str();
        if tok == "-e" || tok.starts_with("-e=") {
            return reject_short_flag("-e", "--engine");
        }
        if tok == "--engine" {
            if let Some(val) = rest.get(i + 1) {
                eng = Some(val.clone());
            }
            i += 2;
            continue;
        }
        if let Some(val) = tok.strip_prefix("--engine=") {
            eng = Some(val.to_string());
            i += 1;
            continue;
        }
        if !tok.starts_with('-') && eng.is_none() {
            eng = Some(tok.to_string());
        }
        i += 1;
    }
    let stdin = io::stdin();
    let mut lock = stdin.lock();
    configure_interactive_from(eng.as_deref(), &mut lock as &mut dyn BufRead)
}

pub fn run() -> i32 {
    match collect_utf8_args(env::args_os()) {
        Ok(argv) => run_from(&argv),
        Err(code) => code,
    }
}

pub fn parse_os_args(args: impl IntoIterator<Item = OsString>) -> Vec<String> {
    let mut out = Vec::new();
    for arg in args {
        match arg.into_string() {
            Ok(text) => out.push(text),
            Err(_) => return Vec::new(),
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_lock::env_guard;

    #[test]
    fn help_short_flags_and_show() {
        let _g = env_guard();
        let code = run_from(&["arouter".into(), "--help".into()]);
        assert_eq!(code, 0);
        assert_eq!(run_from(&["arouter".into(), "-h".into()]), 2);
        assert_eq!(run_from(&["arouter".into(), "-s".into()]), 2);
        assert_eq!(run_from(&["arouter".into(), "logs".into(), "-f".into()]), 2);
        assert_eq!(run_from(&["arouter".into(), "kill".into()]), 1);
        assert_eq!(run_from(&["arouter".into(), "resume".into(), "-d".into()]), 2);
        let dir = std::env::temp_dir().join(format!("cli-show-{}", std::process::id()));
        let _ = std::fs::create_dir_all(&dir);
        env::set_var("ATOOLS_CONFIG", dir.join("missing.json"));
        assert_eq!(run_from(&["arouter".into(), "--get".into(), "cheap".into()]), 0);
        assert_eq!(run_from(&["arouter".into(), "--show".into(), "nope".into()]), 1);
        assert_eq!(run_from(&["arouter".into(), "--bogus".into()]), 2);
        assert_eq!(run_from(&["arouter".into(), "not-a-command".into()]), 2);
        assert_eq!(run_from(&["arouter".into(), "config".into(), "resolve".into(), "auto".into(), "goose".into()]), 2);
        assert_eq!(run_from(&["arouter".into(), "config".into(), "defaults".into()]), 0);
        assert_eq!(run_from(&["arouter".into(), "config".into(), "resolve".into(), "cheap".into(), "goose".into()]), 0);
        env::remove_var("ATOOLS_CONFIG");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn rejects_non_utf8_args() {
        use std::os::unix::ffi::OsStringExt;
        let bad = OsString::from_vec(vec![0x61, 0xff]);
        let err = collect_utf8_args([OsString::from("arouter"), bad.clone()]).unwrap_err();
        assert_eq!(err, 2);
        let parsed = parse_os_args([OsString::from("arouter"), bad]);
        assert!(parsed.is_empty());
        assert_eq!(run_from(&parsed), 2);
    }
}
