//! Slash-command dispatch and bot-command registration.

use std::sync::OnceLock;

use regex::Regex;
use serde_json::{json, Map, Value};

use crate::core::proc::{self, arouter_bin, run_cmd};
use crate::core::watch_state::{self, ensure_sess};
use crate::core::FLEET_SESSION_NAME;
use crate::jsonutil::{now_epoch, py_int};
use crate::notify::{self, display_session_label};
use crate::timeouts::{load_fleet_timeouts, DEFAULT_TIMEOUTS};

use super::followups::send_telegram_cmd;
use super::sessions::{handle_sessions_query, send_open_topic_banner, sessions_topic_meta, topic_deeplink};
use super::wizard::{bump_general_guide, live_timer, post_general_readme_card, store_removed_batch};

fn dash_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(^|\s)[\u{2014}\u{2013}\u{2212}]([A-Za-z][A-Za-z0-9_-]*)").expect("dash"))
}

fn spawn_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"Detached session '([^']+)' spawned").expect("spawn"))
}

fn cid_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"canonical ID:\s*([A-Za-z0-9_-]+)").expect("cid"))
}

pub fn normalize_telegram_cli_text(raw: &str) -> String {
    let mut text = raw.trim().to_string();
    if text.is_empty() {
        return String::new();
    }
    text = text
        .replace(['\u{201c}', '\u{201d}', '\u{201e}', '\u{201f}'], "\"")
        .replace(['\u{2018}', '\u{2019}', '\u{201a}', '\u{201b}'], "'");
    dash_re().replace_all(&text, "${1}--$2").into_owned()
}

pub fn tokenize_telegram_launch_args(raw: &str) -> Vec<String> {
    let norm = normalize_telegram_cli_text(raw);
    if norm.is_empty() {
        return Vec::new();
    }
    shlex_split(&norm).into_iter().filter(|t| !t.is_empty()).collect()
}

pub fn shlex_split(raw: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut cur = String::new();
    let mut chars = raw.chars().peekable();
    let mut quote: Option<char> = None;
    while let Some(ch) = chars.next() {
        match quote {
            Some(q) if ch == q => quote = None,
            Some(_) if ch == '\\' => {
                if let Some(n) = chars.next() {
                    cur.push(n);
                }
            }
            Some(_) => cur.push(ch),
            None if ch == '"' || ch == '\'' => quote = Some(ch),
            None if ch.is_whitespace() => {
                if !cur.is_empty() {
                    out.push(std::mem::take(&mut cur));
                }
            }
            None if ch == '\\' => {
                if let Some(n) = chars.next() {
                    cur.push(n);
                }
            }
            None => cur.push(ch),
        }
    }
    if !cur.is_empty() {
        out.push(cur);
    }
    out
}

pub fn parse_slash_spawn_args(arg: &str) -> (String, String, String) {
    let tokens = shlex_split(arg.trim());
    let mut label = String::new();
    let mut timeout = String::new();
    let mut prompt = Vec::new();
    let mut i = 0;
    while i < tokens.len() {
        let tok = &tokens[i];
        if matches!(tok.as_str(), "-l" | "--label" | "-n" | "--name") && i + 1 < tokens.len() {
            label = tokens[i + 1].clone();
            i += 2;
            continue;
        }
        if let Some(rest) = tok.strip_prefix("--label=").or_else(|| tok.strip_prefix("--name=")) {
            label = rest.to_string();
            i += 1;
            continue;
        }
        if matches!(tok.as_str(), "-t" | "--timeout") && i + 1 < tokens.len() {
            timeout = tokens[i + 1].clone();
            i += 2;
            continue;
        }
        if let Some(rest) = tok.strip_prefix("--timeout=") {
            timeout = rest.to_string();
            i += 1;
            continue;
        }
        prompt.push(tok.clone());
        i += 1;
    }
    (label.trim().into(), timeout.trim().into(), prompt.join(" "))
}

fn system_extra(ttl: Option<f64>) -> Map<String, Value> {
    let mut extra = Map::new();
    extra.insert("mode".into(), Value::String("system".into()));
    if let Some(ttl) = ttl {
        extra.insert("ttl_s".into(), crate::jsonutil::json_f64(ttl));
        extra.insert("category".into(), Value::String("lifecycle_controls".into()));
    }
    extra
}

fn send_general(text: &str, extra: Option<&Map<String, Value>>) {
    let _ = send_telegram_cmd(FLEET_SESSION_NAME, "-", text, extra);
}

pub(crate) fn format_topics_listing(topics: &Map<String, Value>, now_ts: f64) -> String {
    let mut names: Vec<&String> = topics.keys().collect();
    names.sort();
    let mut open_lines = Vec::new();
    let mut closed_lines = Vec::new();
    for name in names {
        let Some(rec) = topics.get(name).and_then(|v| v.as_object()) else { continue };
        let st = rec.get("state").filter(|v| !crate::jsonutil::py_falsy(v)).map(crate::jsonutil::py_str).unwrap_or_else(|| "?".into());
        if st == "purged" {
            continue;
        }
        let keep = if rec.get("keep").is_some_and(|v| !crate::jsonutil::py_falsy(v)) { " \u{1f4cc}" } else { "" };
        let dt = topic_age_seconds(rec, now_ts);
        let age = if dt < 3600.0 {
            format!("{}m", (dt / 60.0) as i64)
        } else if dt < 86400.0 {
            format!("{:.1}h", dt / 3600.0)
        } else {
            format!("{:.1}d", dt / 86400.0)
        };
        let line = format!("• {name} [{st}]{keep} · {age}");
        if st == "working" || st == "ready" {
            open_lines.push(line);
        } else {
            closed_lines.push(line);
        }
    }
    let mut parts = vec!["\u{1f4c2} Forum Topics".to_string(), "Open:".into()];
    parts.extend(if open_lines.is_empty() { vec!["(none)".into()] } else { open_lines });
    parts.push("Closed:".into());
    parts.extend(if closed_lines.is_empty() { vec!["(none)".into()] } else { closed_lines });
    parts.join("\n")
}

fn topic_age_seconds(rec: &Map<String, Value>, now_ts: f64) -> f64 {
    for key in ["last_active_at", "closed_at", "created_at"] {
        let Some(raw) = rec.get(key) else { continue };
        if crate::jsonutil::py_falsy(raw) {
            continue;
        }
        let Some(reff) = crate::jsonutil::py_float(raw) else { return 0.0 };
        return (now_ts - reff).max(0.0);
    }
    0.0
}

fn topics_cmd() -> String {
    let reg = notify::load_topics_registry();
    let topics = reg.get("topics").and_then(|v| v.as_object()).cloned().unwrap_or_default();
    let text = format_topics_listing(&topics, now_epoch());
    send_general(&text, Some(&system_extra(None)));
    "topics".into()
}

pub fn handle_slash(command: &str, args: &str, message_id: Option<i64>, thread_id: Option<i64>) -> String {
    let cmd = command.trim().trim_start_matches('/').split('@').next().unwrap_or("").to_ascii_lowercase();
    let arg = args.trim();
    if matches!(cmd.as_str(), "remove_all_topics" | "remove-all-topics" | "remove_inactive_topics" | "remove-inactive-topics" | "nuke_topics" | "cleartopics" | "ps" | "sessions" | "topics" | "cheap" | "balanced" | "smart" | "garbage-collector" | "garbage_collector" | "gc" | "gctopics" | "kill") {
        if let Some(id) = message_id.filter(|n| *n > 0) {
            let _ = notify::delete_telegram_message(id, None);
        }
    }
    if cmd == "thoughts" || cmd == "thinking" {
        return thoughts_cmd(arg, thread_id);
    }
    if cmd == "clear" || cmd == "cls" {
        return clear_cmd(message_id, thread_id);
    }
    if cmd == "readme" || cmd == "help" {
        let _ = post_general_readme_card(false);
        return "readme".into();
    }
    if matches!(cmd.as_str(), "remove_all_topics" | "remove-all-topics" | "nuke_topics" | "cleartopics") {
        return remove_all();
    }
    if matches!(cmd.as_str(), "remove_inactive_topics" | "remove-inactive-topics") {
        return remove_inactive();
    }
    if cmd == "topics" {
        return topics_cmd();
    }
    if matches!(cmd.as_str(), "ps" | "sessions") {
        return handle_sessions_query(arg);
    }
    if matches!(cmd.as_str(), "cheap" | "balanced" | "smart" | "acheap" | "abalanced" | "asmart") {
        return spawn_tier(&cmd, arg);
    }
    if matches!(cmd.as_str(), "garbage-collector" | "garbage_collector" | "gc" | "gctopics") {
        let summary = crate::core::reconcile_forum_topics(None, None, 0);
        let text = format!("\u{267b}\u{fe0f} Garbage Collector: closed {}, purged {}, reopened {}", summary.closed.len(), summary.purged.len(), summary.reopened.len());
        send_general(&text, Some(&system_extra(None)));
        return "garbage-collector".into();
    }
    if cmd == "kill" {
        return kill_cmd(arg);
    }
    format!("unknown command: /{cmd}")
}

fn thoughts_cmd(arg: &str, thread_id: Option<i64>) -> String {
    let target = thread_id.filter(|t| *t > 1).and_then(notify::resolve_session_by_topic).unwrap_or_default();
    let low = arg.to_ascii_lowercase();
    if target.is_empty() {
        let val = match low.as_str() {
            "on" | "1" | "true" | "enable" => notify::set_global_forward_thinking(true),
            "off" | "0" | "false" | "disable" | "mute" => notify::set_global_forward_thinking(false),
            "toggle" | "" => notify::set_global_forward_thinking(!notify::global_forward_thinking_enabled(None)),
            _ => notify::global_forward_thinking_enabled(None),
        };
        let mut extra = system_extra(None);
        extra.insert("category".into(), Value::String("lifecycle_controls".into()));
        extra.insert("disable_notification".into(), Value::Bool(true));
        send_general(&format!("\u{1f4ad} Global silent thinking cards: **{}**.", if val { "ON" } else { "OFF" }), Some(&extra));
        return format!("thoughts:global:{}", if val { "on" } else { "off" });
    }
    match low.as_str() {
        "on" | "1" | "true" | "enable" => { let _ = notify::set_topic_forward_thinking(&target, Some(true)); }
        "off" | "0" | "false" | "disable" | "mute" => { let _ = notify::set_topic_forward_thinking(&target, Some(false)); }
        "default" | "reset" | "inherit" => { let _ = notify::set_topic_forward_thinking(&target, None); }
        "toggle" | "" => { let _ = notify::set_topic_forward_thinking(&target, Some(!notify::forward_thinking_enabled(&target, None))); }
        _ => {}
    }
    let eff = notify::forward_thinking_enabled(&target, None);
    format!("thoughts:topic:{}", if eff { "on" } else { "off" })
}

fn clear_cmd(message_id: Option<i64>, thread_id: Option<i64>) -> String {
    let mut target = FLEET_SESSION_NAME.to_string();
    if let Some(tid) = thread_id.filter(|t| *t > 1) {
        if let Some(resolved) = notify::resolve_session_by_topic(tid) {
            target = resolved;
        }
    }
    let extras = message_id.filter(|n| *n > 0).map(|n| vec![n]).unwrap_or_default();
    let deleted = notify::clear_forum_topic_messages(&target, &extras);
    if target == FLEET_SESSION_NAME {
        let _ = post_general_readme_card(false);
    }
    format!("clear: {deleted}")
}

pub fn forum_removal_entries(tids: &[i64]) -> Vec<Value> {
    let topics = notify::load_topics_registry().get("topics").and_then(|v| v.as_object().cloned()).unwrap_or_default();
    tids.iter().map(|tid| {
        let mut session = format!("topic-{tid}");
        let mut sha = "-".to_string();
        for (name, rec) in &topics {
            let Some(rec) = rec.as_object() else { continue };
            if rec.get("thread_id").and_then(py_int) != Some(*tid) {
                continue;
            }
            let named = rec.get("session").and_then(|v| v.as_str()).filter(|s| !s.is_empty()).unwrap_or(name);
            session = named.to_string();
            sha = rec.get("sha").and_then(|v| v.as_str()).unwrap_or("-").to_string();
            break;
        }
        let (user, ready_ex) = crate::debrief::session_user_and_ready_excerpts(&session);
        let ready = if !ready_ex.is_empty() {
            ready_ex
        } else {
            notify::get_topic_record(&session)
                .and_then(|rec| rec.get("last_ready_msg").and_then(|v| v.as_str()).map(|s| s.to_string()))
                .unwrap_or_default()
        };
        json!({"session": session, "sha": sha, "user": user, "ready": ready})
    }).collect()
}

fn remove_all() -> String {
    let removed = notify::delete_all_forum_topics(true, 0.2);
    if removed.is_empty() {
        let ttl = live_timer();
        let extra = system_extra(Some(ttl));
        send_general("No forum topics to remove.", Some(&extra));
        return "remove_all_topics: 0".into();
    }
    let entries = forum_removal_entries(&removed);
    let batch_id = store_removed_batch(&entries);
    let chunks = crate::cards::format_removed_all_summary_chunks(&entries, &display_session_label, 3500);
    for (idx, chunk) in chunks.iter().enumerate() {
        let mut extra = system_extra(None);
        if idx + 1 == chunks.len() {
            extra.insert(
                "keyboard".into(),
                json!([[{"text": "options", "callback_data": format!("remopts:{batch_id}")}]]),
            );
        }
        send_general(chunk, Some(&extra));
    }
    let _ = bump_general_guide();
    format!("remove_all_topics: {}", removed.len())
}

fn remove_inactive() -> String {
    let running: std::collections::HashSet<String> = proc::get_running_sessions()
        .into_iter()
        .filter_map(|v| v.as_object().and_then(|m| m.get("session").or_else(|| m.get("name")).and_then(|s| s.as_str()).map(|s| s.to_string())))
        .collect();
    let topics = notify::load_topics_registry().get("topics").and_then(|v| v.as_object()).cloned().unwrap_or_default();
    let mut entries = Vec::new();
    for (name, rec) in topics {
        let Some(rec) = rec.as_object() else { continue };
        let sess = rec.get("session").and_then(|v| v.as_str()).unwrap_or(&name).to_string();
        if sess.is_empty() || sess == FLEET_SESSION_NAME || running.contains(&sess) {
            continue;
        }
        if rec.get("state").and_then(|v| v.as_str()) == Some("purged") || rec.get("keep").and_then(|v| v.as_bool()).unwrap_or(false) {
            continue;
        }
        if notify::delete_forum_topic(&sess, None) {
            entries.push(json!({"session": sess, "sha": rec.get("sha").and_then(|v| v.as_str()).unwrap_or("-"), "user": "", "ready": ""}));
        }
    }
    if entries.is_empty() {
        send_general("No inactive topics to remove.", Some(&system_extra(Some(live_timer()))));
        return "remove_inactive_topics: 0".into();
    }
    let _ = store_removed_batch(&entries);
    for chunk in crate::cards::format_removed_inactive_summary_chunks(&entries, &display_session_label, 3500, None) {
        send_general(&chunk, Some(&system_extra(None)));
    }
    let n = entries.len();
    let _ = bump_general_guide();
    format!("remove_inactive_topics: {n}")
}

fn spawn_tier(cmd: &str, arg: &str) -> String {
    let tier = cmd.strip_prefix('a').unwrap_or(cmd);
    if arg.is_empty() {
        send_general(&format!("Usage: /{cmd} <prompt>"), Some(&system_extra(None)));
        return format!("usage: /{cmd} <prompt>");
    }
    let name = format!("tg-{tier}-{}", now_epoch() as i64);
    let mut argv = vec![arouter_bin(), "--detach".into(), "--name".into(), name.clone(), tier.into()];
    argv.extend(tokenize_telegram_launch_args(arg));
    let timeouts = load_fleet_timeouts(None, false).unwrap_or(DEFAULT_TIMEOUTS);
    let budget = crate::timeouts::safe_duration_f64(timeouts.slash_cmd_timeout_s).max(std::time::Duration::from_secs(1));
    match run_cmd(&argv, budget, None) {
        Ok((0, stdout, _)) => {
            let resolved = spawn_re().captures(&stdout).and_then(|c| c.get(1)).map(|m| m.as_str().to_string()).unwrap_or(name);
            let sha = cid_re()
                .captures(&stdout)
                .and_then(|c| c.get(1))
                .map(|m| m.as_str().chars().take(8).collect::<String>())
                .unwrap_or_else(|| "-".into());
            let mut state = watch_state::lock_watch();
            let sess = ensure_sess(&mut state, &resolved);
            sess.insert("last_tg_user_prompt".into(), Value::String(arg.into()));
            drop(state);
            let _ = notify::remember_user_prompt(&resolved, arg);
            let _ = notify::send_chat_action(&resolved, "typing", None);
            let meta = sessions_topic_meta(&resolved, &sha);
            let tid = meta.get("thread_id").and_then(crate::jsonutil::py_int).unwrap_or(0);
            if tid > 0 && !topic_deeplink(tid).is_empty() {
                let _ = send_open_topic_banner(&resolved, &sha, &format!("\u{26a1} Started `{}`", display_session_label(&resolved)), tid);
            }
            format!("spawned {tier}:{resolved}")
        }
        Ok((code, stdout, stderr)) => {
            let hint = stderr.lines().chain(stdout.lines()).last().unwrap_or("").to_string();
            let hint = if hint.is_empty() { format!("exit {code}") } else { hint };
            send_general(&format!("\u{26a0}\u{fe0f} Failed to spawn {name}: {hint}"), Some(&system_extra(None)));
            format!("spawn failed {cmd}:{name}: {hint}")
        }
        Err(err) => format!("spawn failed {cmd}:{name}: {err}"),
    }
}

fn kill_cmd(arg: &str) -> String {
    let session = arg.split_whitespace().next().unwrap_or("");
    if session.is_empty() {
        send_general("Usage: /kill <session>", Some(&system_extra(None)));
        return "usage: /kill <session>".into();
    }
    let code = proc::kill_session(session);
    if code == 0 {
        let _ = notify::begin_telegram_kill(session, "-");
    }
    let msg = if code == 0 { format!("\u{1f6d1} `{session}` was killed.") } else { format!("\u{26a0}\u{fe0f} Kill status {code}: `{session}`") };
    send_general(&msg, Some(&system_extra(None)));
    if code == 0 { format!("killed {session}") } else { format!("kill status {code}: {session}") }
}

pub fn sync_bot_commands() -> bool {
    let cfg = notify::load_notify_cfg();
    let (token, chat_id) = notify::telegram_creds(&cfg);
    if token.is_empty() {
        return false;
    }
    let url = format!("https://api.telegram.org/bot{token}/setMyCommands");
    let commands = json!([
        {"command": "sessions", "description": "List active & recent sessions"},
        {"command": "cheap", "description": "Spawn cheap tier session [--label X] [--timeout 1h]"},
        {"command": "balanced", "description": "Spawn balanced tier session [--label X] [--timeout 1h]"},
        {"command": "smart", "description": "Spawn smart tier session [--label X] [--timeout 1h]"},
        {"command": "clear", "description": "Clear General topic bot messages"},
        {"command": "remove_all_topics", "description": "Remove all session forum topics"},
        {"command": "remove_inactive_topics", "description": "Remove inactive forum topics (keeps active sessions)"},
        {"command": "gc", "description": "Run garbage collector on stale sessions"},
        {"command": "kill", "description": "Kill a running session by label"}
    ]);
    let mut scopes = vec![None, Some(json!({"type": "all_group_chats"}))];
    if !chat_id.is_empty() {
        scopes.push(Some(json!({"type": "chat", "chat_id": chat_id})));
    }
    let mut ok = false;
    let mut headers = std::collections::HashMap::new();
    headers.insert("Content-Type".into(), "application/json; charset=utf-8".into());
    for scope in scopes {
        let mut payload = Map::new();
        payload.insert("commands".into(), commands.clone());
        if let Some(scope) = scope {
            payload.insert("scope".into(), scope);
        }
        let body = serde_json::to_vec(&Value::Object(payload)).unwrap_or_default();
        if notify::post(&url, &body, &headers, 8.0).is_ok() {
            ok = true;
        }
    }
    ok
}
