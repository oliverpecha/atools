//! `afleet notify` maintenance commands.

use std::ffi::OsString;

use super::api;
use super::finished::notify_session_finished;
use crate::stdio::{stderr_line, stdout_line};

pub fn main_from(args: &[OsString]) -> i32 {
    crate::core::install_production_hooks();
    let mut rest = Vec::new();
    for arg in args.iter().skip(1) {
        match arg.to_str() {
            Some(text) => rest.push(text.to_string()),
            None => {
                stderr_line("afleet: argument is not valid UTF-8");
                return 2;
            }
        }
    }
    let cmd = rest.first().map(String::as_str).unwrap_or("");
    match cmd {
        "--ledger-status" | "ledger" => {
            let rows = api::cross_check_ledger_sessions(None);
            stdout_line(&format!("Unclosed ledger topics: {}", rows.len()));
            for row in rows {
                let tid = row.get("thread_id").and_then(|v| v.as_i64()).unwrap_or(0);
                let session = row.get("session").and_then(|v| v.as_str()).unwrap_or("");
                let cid = row.get("canonical_id").and_then(|v| v.as_str()).unwrap_or("");
                let engine = row.get("engine").and_then(|v| v.as_str()).unwrap_or("-");
                let tier = row.get("tier").and_then(|v| v.as_str()).unwrap_or("-");
                let model = row.get("model").and_then(|v| v.as_str()).unwrap_or("-");
                let status = row.get("status").and_then(|v| v.as_str()).unwrap_or("");
                let created = row.get("created").and_then(|v| v.as_str()).unwrap_or("");
                stdout_line(&format!(
                    "  tid={tid:<6} session={session:<24} cid={cid:<32} engine={engine:<7} tier={tier:<8} model={model:<18} status={status} created={created}"
                ));
            }
            0
        }
        "--purge-unclosed" => {
            let purged = api::purge_unclosed_ledger_topics(&[], 0.4);
            stdout_line(&format!("Purged {} unclosed ledger topics: {purged:?}", purged.len()));
            0
        }
        "--remove-all-topics" | "remove-all-topics" | "--delete-all-topics" | "delete-all-topics" => {
            let removed = api::delete_all_forum_topics(true, 0.4);
            stdout_line(&format!("Removed {} forum topics: {removed:?}", removed.len()));
            0
        }
        "--clear-general" | "clear-general" => {
            let count = api::clear_forum_topic_messages("arouter-fleet", &[]);
            stdout_line(&format!("Cleared {count} messages in General."));
            0
        }
        "--announce-started" | "announce-started" => {
            let session = rest.get(1).map(|s| s.trim()).unwrap_or("");
            if session.is_empty() {
                stderr_line("Usage: afleet notify --announce-started <label> [prompt]");
                return 2;
            }
            let prompt = if rest.len() > 2 { rest[2..].join(" ") } else { String::new() };
            let _ = super::announce::announce_session_started(session, &prompt, "", "");
            0
        }
        "" => {
            stderr_line("Usage: afleet notify <session> [exit_code]");
            2
        }
        session => {
            let code = rest.get(1).and_then(|s| s.parse::<i64>().ok());
            std::thread::sleep(std::time::Duration::from_millis(400));
            let _ = notify_session_finished(session, code);
            0
        }
    }
}
