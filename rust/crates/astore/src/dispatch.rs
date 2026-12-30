//! User-facing asessions read / list / audit dispatch.

use std::ffi::{OsStr, OsString};
use std::path::{Path, PathBuf};

use crate::audit::{show_session, ShowRequest};
use crate::history::list_sessions_filtered;
use crate::out::{err_println, out_println};

const HELP: &str = "\
AGENT SESSIONS (asessions) - Help & Telemetry Reference
======================================================================
Usage: asessions [options]
       asessions <session_id | label | row_#> [--summary] [--last N] [--markdown]
       asessions --label <label> [--summary]
       asessions --resume <session_id | label> [--last N] [-d] [-t dur]
       asessions <session_id> --depth
       asessions rm [-f] [--dry-run] <session_id | row_#> [session_id...]

Commands & Modes:
  asessions                     Launch interactive workspace explorer
  asessions --list, -l          Display static session history table
  asessions --list --role <name> Filter list/explorer rows by persisted role
  asessions <id | label | #>    View full formatted dialogue & tool calls
  asessions <id> --markdown     Phone-readable markdown transcript (Telegram log attach)
  asessions --label <label>     View transcript by arouter label (not Engine session title)
  asessions <id | #> --summary  View metadata, duration, and token economics
  asessions <id> --depth        Print user/agent/tool turn totals only (not --timeout)
  asessions --resume <id|label> Tracked resume (tmux + ACTIVE, default watchdog 8h)
  asessions rm <id | #...>      Delete session transcripts and sqlite records
  asessions --help, -h          Show this help overview
  asessions --guide             Operator / LLM usage guide
  asessions --readme            Maintainer extension contract

Identity:
  NAME    Engine session title (explorer NAME column)
  LABEL   arouter tmux/metadata tag (--label; aliases -n / --name)
  TIER    cheap|balanced|smart|auto, agent (live), or none (resumed agent)

Interactive Explorer Controls:
  [Enter] / [r]                 Resume (audit + last 3 turns, then live Agent) / attach active
  [o]                           Open full session transcript without resuming
  [h]                           Past main sessions table (unlabeled / L0 / L1)
  [→] / [←]                     Full table: sub-sessions (L2+) / all sessions together
  [d]                           Delete highlighted session (with confirmation)
  [k]                           Kill highlighted active session
  [q] / [Ctrl+C]                Quit explorer and return to shell prompt

Resume options:
  -t, --timeout <dur>           Watchdog (same as arouter: 30, 45m, 2h, 1d, off)
  -d, --detach                  Spawn in tmux without attaching
  -L, --last N                  User turns to open before resume (default 3; --last all for every turn)
  --depth                       Print turn totals only (use this, not -t / --turns)
  --label <tag>                 Resolve by arouter label (aliases -n / --name)

Options:
  --label <tag>                 Resolve by arouter label (skip UUID match)
  --role <name>                 Case-insensitive role filter for --list / explorer
  -L, --last N                  Limit printed user turns (view default: all)
  --depth                       Turn totals only
  --markdown, --md              Print markdown instead of the TTY dump
  -f, --force                   Bypass confirmation prompt on delete
  --dry-run                     Preview files to be deleted without removing (rm only)
                                (asessions rm -n is dry-run, not label)
======================================================================";

pub fn run(args: &[OsString]) -> i32 {
    let mut utf8 = Vec::new();
    for arg in args.iter().skip(1) {
        match arg.to_str() {
            Some(s) => utf8.push(s.to_string()),
            None => {
                err_println("Error: argument is not valid UTF-8.");
                return 2;
            }
        }
    }
    dispatch(&utf8)
}

fn docs_root_from(raw: Option<&OsStr>) -> PathBuf {
    match raw {
        Some(value) if !value.is_empty() => PathBuf::from(value),
        _ => std::env::current_dir().unwrap_or_else(|_| PathBuf::from(".")),
    }
}

fn tool_doc_kind(args: &[String]) -> Option<&'static str> {
    if args.iter().any(|a| a.eq_ignore_ascii_case("--guide"))
        || args.first().is_some_and(|a| a.eq_ignore_ascii_case("guide"))
    {
        return Some("guide");
    }
    if args.iter().any(|a| a.eq_ignore_ascii_case("--readme"))
        || args.first().is_some_and(|a| a.eq_ignore_ascii_case("readme"))
    {
        return Some("readme");
    }
    None
}

fn dispatch(args: &[String]) -> i32 {
    let root = docs_root_from(std::env::var_os("ATOOLS_DOCS_ROOT").as_deref());
    dispatch_with_docs(args, &root)
}

fn dispatch_with_docs(args: &[String], docs_root: &Path) -> i32 {
    if args.iter().any(|a| {
        let l = a.to_lowercase();
        l == "--help" || l == "-h" || l == "help"
    }) {
        out_println(HELP);
        return 0;
    }
    if let Some(kind) = tool_doc_kind(args) {
        return atools_core::docs::print_tool_doc(docs_root, "asessions", kind);
    }
    let (role_filter, args) = match take_role_filter(args) {
        Ok(parsed) => parsed,
        Err(code) => return code,
    };
    let args = args.as_slice();
    if args.iter().any(|a| {
        let l = a.to_lowercase();
        l == "--list" || l == "-l" || l == "list"
    }) {
        list_sessions_filtered(role_filter.as_deref());
        return 0;
    }
    if is_resume_invocation(args) {
        return run_resume(args);
    }
    if args.first().is_some_and(|a| matches!(a.to_ascii_lowercase().as_str(), "rm" | "del" | "delete")) {
        return run_rm(args);
    }
    if args.is_empty() {
        list_sessions_filtered(role_filter.as_deref());
        return 0;
    }

    let mut summary = false;
    let mut depth = false;
    let mut markdown = false;
    let mut last_turns: Option<u64> = None;
    let mut name_only = false;
    let mut name_target: Option<String> = None;
    let mut positionals = Vec::new();
    let mut i = 0;
    while i < args.len() {
        let a = &args[i];
        if a == "--summary" || a == "-s" || a.eq_ignore_ascii_case("summary") {
            summary = true;
            i += 1;
            continue;
        }
        if a == "--markdown" || a == "--md" || a.eq_ignore_ascii_case("markdown") {
            markdown = true;
            i += 1;
            continue;
        }
        if a == "--depth" || a.eq_ignore_ascii_case("depth") {
            depth = true;
            i += 1;
            continue;
        }
        if a == "-L" || a == "--last" || a.starts_with("--last=") {
            match take_last(args, i) {
                Ok((val, next)) => {
                    last_turns = val;
                    i = next;
                }
                Err(code) => return code,
            }
            continue;
        }
        if a == "--label" || a == "-n" || a == "--name" {
            if i + 1 >= args.len() || args[i + 1].starts_with('-') {
                out_println("Usage: asessions --label <label> [--summary]");
                return 1;
            }
            name_only = true;
            name_target = Some(args[i + 1].clone());
            i += 2;
            continue;
        }
        if let Some(rest) = a.strip_prefix("--label=").or_else(|| a.strip_prefix("--name=")) {
            if rest.is_empty() {
                out_println("Usage: asessions --label=<label> [--summary]");
                return 1;
            }
            name_only = true;
            name_target = Some(rest.to_string());
            i += 1;
            continue;
        }
        if a.starts_with('-') {
            out_println(&format!("Error: Unknown option '{a}'."));
            return 1;
        }
        positionals.push(a.clone());
        i += 1;
    }

    let mut filtered = Vec::new();
    for p in positionals {
        if p.eq_ignore_ascii_case("depth") {
            depth = true;
        } else {
            filtered.push(p);
        }
    }
    let target = if name_only {
        name_target
    } else {
        filtered.first().cloned()
    };
    let Some(target) = target else {
        if depth {
            err_println("Usage: asessions <session_id | label> --depth");
            return 1;
        }
        list_sessions_filtered(role_filter.as_deref());
        return 0;
    };
    show_session(ShowRequest {
        target: &target,
        summary_only: summary,
        name_only,
        last_turns,
        depth_only: depth,
        resuming: false,
        missing_ok: false,
        markdown,
    })
}

fn take_role_filter(args: &[String]) -> Result<(Option<String>, Vec<String>), i32> {
    let mut filter = None;
    let mut kept = Vec::new();
    let mut i = 0;
    while i < args.len() {
        let a = &args[i];
        if a == "--role" {
            if i + 1 >= args.len() || args[i + 1].starts_with('-') {
                out_println("Usage: asessions --role <name>");
                return Err(1);
            }
            filter = Some(args[i + 1].clone());
            i += 2;
            continue;
        }
        if let Some(rest) = a.strip_prefix("--role=") {
            if rest.is_empty() {
                out_println("Usage: asessions --role=<name>");
                return Err(1);
            }
            filter = Some(rest.to_string());
            i += 1;
            continue;
        }
        kept.push(a.clone());
        i += 1;
    }
    Ok((filter, kept))
}

fn is_resume_invocation(args: &[String]) -> bool {
    let Some(first) = args.first() else {
        return false;
    };
    if matches!(first.to_ascii_lowercase().as_str(), "resume" | "--resume" | "-r") {
        return true;
    }
    args.iter().any(|a| a == "--resume" || a.starts_with("--resume="))
}

fn run_rm(args: &[String]) -> i32 {
    let mut force = false;
    let mut dry_run = false;
    let mut targets = Vec::new();
    for arg in args.iter().skip(1) {
        match arg.as_str() {
            "-f" | "--force" => force = true,
            "-n" | "--dry-run" => dry_run = true,
            other if other.starts_with('-') => {
                out_println(&format!("Error: Unknown option '{other}'."));
                return 1;
            }
            other => targets.push(other.to_string()),
        }
    }
    if targets.is_empty() {
        out_println("Usage: asessions rm [-f] [--dry-run|-n] <session_id|#_index> [session_id...]");
        return 1;
    }
    crate::storage::deletion::delete_sessions(&targets, dry_run, force)
}

fn run_resume(args: &[String]) -> i32 {
    let mut detach = false;
    let mut watchdog = "8h".to_string();
    let mut name_only = false;
    let mut last_turns: Option<u64> = Some(3);
    let mut target: Option<String> = None;
    let mut i = 0;
    while i < args.len() {
        let a = &args[i];
        if matches!(a.to_ascii_lowercase().as_str(), "resume" | "--resume" | "-r") {
            i += 1;
            continue;
        }
        if let Some(rest) = a.strip_prefix("--resume=") {
            if !rest.is_empty() && target.is_none() {
                target = Some(rest.to_string());
            }
            i += 1;
            continue;
        }
        if a == "-d" || a == "--detach" {
            detach = true;
            i += 1;
            continue;
        }
        if a == "-t" || a == "--timeout" {
            if i + 1 >= args.len() {
                err_println("Usage: asessions --resume <id> --timeout <dur>");
                return 1;
            }
            watchdog = args[i + 1].clone();
            i += 2;
            continue;
        }
        if a == "-L" || a == "--last" || a.starts_with("--last=") {
            match take_last(args, i) {
                Ok((val, next)) => {
                    last_turns = val;
                    i = next;
                }
                Err(code) => return code,
            }
            continue;
        }
        if a == "--label" || a == "-n" || a == "--name" {
            if i + 1 >= args.len() {
                out_println("Usage: asessions --resume --label <label>");
                return 1;
            }
            name_only = true;
            target = Some(args[i + 1].clone());
            i += 2;
            continue;
        }
        if a.starts_with('-') {
            out_println(&format!("Error: Unknown option '{a}'."));
            return 1;
        }
        if target.is_none() {
            target = Some(a.clone());
        }
        i += 1;
    }
    let Some(target) = target else {
        out_println("Usage: asessions --resume <session_id | label> [--last N] [-d] [-t dur]");
        return 1;
    };
    let preview = show_session(ShowRequest {
        target: &target,
        summary_only: false,
        name_only,
        last_turns,
        depth_only: false,
        resuming: true,
        missing_ok: false,
        markdown: false,
    });
    if preview != 0 {
        return preview;
    }
    let bin = std::env::var("ATOOLS_AROUTER_BIN").unwrap_or_else(|_| "arouter".to_string());
    let mut cmd = std::process::Command::new(bin);
    cmd.arg("resume");
    if detach {
        cmd.arg("--detach");
    }
    cmd.arg("--timeout").arg(watchdog);
    if name_only {
        cmd.arg("--label");
    }
    cmd.arg(&target);
    match cmd.status() {
        Ok(status) => status.code().unwrap_or(1),
        Err(_) => preview,
    }
}

fn take_last(args: &[String], i: usize) -> Result<(Option<u64>, usize), i32> {
    let a = &args[i];
    let (val, next) = if let Some(rest) = a.strip_prefix("--last=") {
        (rest.to_string(), i + 1)
    } else if i + 1 >= args.len() {
        err_println("Usage: asessions --last <N|all>");
        return Err(1);
    } else {
        (args[i + 1].clone(), i + 2)
    };
    if val.is_empty() {
        err_println("Usage: asessions --last <N|all>");
        return Err(1);
    }
    if matches!(val.to_ascii_lowercase().as_str(), "all" | "full" | "*" | "everything") {
        return Ok((None, next));
    }
    match val.parse::<u64>() {
        Ok(n) => Ok((Some(n), next)),
        Err(_) => {
            err_println(&format!("Error: invalid --last value '{val}'."));
            Err(1)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{dispatch_with_docs, docs_root_from, tool_doc_kind};
    use std::ffi::{OsStr, OsString};
    use std::fs;
    use std::path::{Path, PathBuf};

    fn s(text: &str) -> String {
        text.to_string()
    }

    #[test]
    fn guide_and_readme_dispatch_read_docs_root() {
        assert_eq!(tool_doc_kind(&[s("--Guide")]), Some("guide"));
        assert_eq!(tool_doc_kind(&[s("GUIDE")]), Some("guide"));
        assert_eq!(tool_doc_kind(&[s("id"), s("--readme")]), Some("readme"));
        assert_eq!(tool_doc_kind(&[s("Readme")]), Some("readme"));
        assert_eq!(tool_doc_kind(&[s("--readme"), s("--guide")]), Some("guide"));
        assert!(tool_doc_kind(&[s("session"), s("readme")]).is_none());
        assert!(tool_doc_kind(&[]).is_none());

        let root = tempfile::tempdir().expect("temp docs root");
        let guide_dir = root.path().join("docs").join("guide");
        fs::create_dir_all(&guide_dir).expect("docs/guide");
        fs::write(guide_dir.join("asessions_guide.md"), "operator guide\n").expect("guide");
        fs::write(guide_dir.join("asessions_readme.md"), "maintainer readme\n").expect("readme");

        assert_eq!(
            atools_core::docs::guide_path(root.path(), "asessions", "guide"),
            guide_dir.join("asessions_guide.md")
        );
        assert_eq!(
            atools_core::docs::guide_path(root.path(), "asessions", "--readme"),
            guide_dir.join("asessions_readme.md")
        );
        assert_eq!(dispatch_with_docs(&[s("--guide")], root.path()), 0);
        assert_eq!(dispatch_with_docs(&[s("guide")], root.path()), 0);
        assert_eq!(dispatch_with_docs(&[s("--README")], root.path()), 0);
        assert_eq!(dispatch_with_docs(&[s("readme")], root.path()), 0);
        assert_eq!(dispatch_with_docs(&[s("--help"), s("--guide")], root.path()), 0);

        let missing = tempfile::tempdir().expect("empty docs root");
        assert_eq!(dispatch_with_docs(&[s("--guide")], missing.path()), 1);
        assert_eq!(dispatch_with_docs(&[s("readme")], missing.path()), 1);

        let guide_only = tempfile::tempdir().expect("guide-only docs root");
        let guide_only_dir = guide_only.path().join("docs").join("guide");
        fs::create_dir_all(&guide_only_dir).expect("guide-only dir");
        fs::write(guide_only_dir.join("asessions_guide.md"), "only guide\n").expect("only guide");
        assert_eq!(dispatch_with_docs(&[s("--guide")], guide_only.path()), 0);
        assert_eq!(dispatch_with_docs(&[s("--readme")], guide_only.path()), 1);
    }

    #[test]
    fn non_utf8_argument_exits_2() {
        use std::os::unix::ffi::OsStringExt;
        let bad = OsString::from_vec(vec![0x61, 0xff]);
        let code = super::run(&[OsString::from("asessions"), bad]);
        assert_eq!(code, 2);
    }

    #[test]
    fn docs_root_uses_env_or_current_dir() {
        assert_eq!(
            docs_root_from(Some(OsStr::new("/opt/atools-docs"))),
            PathBuf::from("/opt/atools-docs")
        );
        let fallback = docs_root_from(None);
        assert_eq!(docs_root_from(Some(OsStr::new(""))), fallback);
        assert!(fallback.is_absolute() || fallback.as_path() == Path::new("."));
    }
}
