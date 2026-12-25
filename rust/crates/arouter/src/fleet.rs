//! Local fleet daemon control and forum-topic ledger.

use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use serde_json::{json, Value};

use crate::io_util::{now_epoch, writeln_stdout};
use crate::process::store::atomic_write_text;

fn write_text(path: &Path, content: &str) {
    let _ = atomic_write_text(path, content, 0o600);
}

fn topics_lock_path() -> PathBuf {
    let mut lock = topics_path().into_os_string();
    lock.push(".lock");
    PathBuf::from(lock)
}

fn with_topics_lock<T>(f: impl FnOnce() -> T) -> T {
    let lock_path = topics_lock_path();
    if let Some(parent) = lock_path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let file = fs::OpenOptions::new().create(true).write(true).truncate(false).open(&lock_path).ok();
    if let Some(file) = &file {
        let _ = file.lock();
    }
    let out = f();
    if let Some(file) = &file {
        let _ = file.unlock();
    }
    out
}

pub fn fleet_dir() -> PathBuf {
    if let Some(p) = env::var_os("ATOOLS_FLEET_DIR") {
        if !p.is_empty() {
            return PathBuf::from(p);
        }
    }
    let mut home = env::var_os("HOME").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("."));
    home.push(".atools/arouter");
    home
}

pub fn pid_path() -> PathBuf {
    fleet_dir().join("fleet.pid")
}

pub fn topics_path() -> PathBuf {
    if let Some(p) = env::var_os("ATOOLS_SESSION_DIR") {
        if !p.is_empty() {
            return PathBuf::from(p).join("arouter-fleet.topics.json");
        }
    }
    fleet_dir().join("arouter-fleet.topics.json")
}

pub fn fleet_status() -> bool {
    let path = pid_path();
    let Ok(text) = fs::read_to_string(&path) else {
        return false;
    };
    let Ok(pid) = text.trim().parse::<i32>() else {
        return false;
    };
    if pid <= 0 {
        return false;
    }
    Command::new("kill").args(["-0", &pid.to_string()]).status().map(|s| s.success()).unwrap_or(false)
}

pub fn start_fleet() -> bool {
    if fleet_status() {
        return true;
    }
    let dir = fleet_dir();
    let _ = fs::create_dir_all(&dir);
    let exe = env::current_exe().unwrap_or_else(|_| PathBuf::from("arouter"));
    match Command::new(exe).args(["fleet", "run"]).spawn() {
        Ok(child) => {
            write_text(&pid_path(), &format!("{}\n", child.id()));
            true
        }
        Err(_) => false,
    }
}

pub fn stop_fleet() -> bool {
    let path = pid_path();
    let text = fs::read_to_string(&path).unwrap_or_default();
    if let Ok(pid) = text.trim().parse::<i32>() {
        if pid > 0 && pid != std::process::id() as i32 {
            let _ = Command::new("kill").args(["-15", &pid.to_string()]).status();
        }
    }
    let _ = fs::remove_file(path);
    true
}

pub fn run_fleet() {
    let dir = fleet_dir();
    let _ = fs::create_dir_all(&dir);
    write_text(&pid_path(), &format!("{}\n", std::process::id()));
    if env::var("ATOOLS_FLEET_ONCE").ok().as_deref() == Some("1") {
        write_text(&dir.join("tick"), &format!("{}\n", now_epoch()));
        return;
    }
    loop {
        if !pid_path().is_file() {
            break;
        }
        std::thread::sleep(std::time::Duration::from_secs(2));
    }
}

pub fn load_topics() -> Value {
    fs::read_to_string(topics_path()).ok().and_then(|t| serde_json::from_str(&t).ok()).unwrap_or_else(|| json!({"topics": {}}))
}

pub fn delete_all_forum_topics(include_kept: bool) -> Vec<i64> {
    with_topics_lock(|| {
        let data = load_topics();
        let mut deleted = Vec::new();
        if let Some(topics) = data.get("topics").and_then(|v| v.as_object()) {
            for (k, val) in topics {
                let kept = val.get("keep").and_then(|v| v.as_bool()).unwrap_or(false);
                if kept && !include_kept {
                    continue;
                }
                if let Some(id) = val.get("thread_id").and_then(|v| v.as_i64()).or_else(|| k.parse().ok()) {
                    if id > 0 {
                        deleted.push(id);
                    }
                }
            }
        }
        let mut payload = json!({"topics": {}});
        if let Some(settings) = data.get("settings") {
            if let Some(obj) = payload.as_object_mut() {
                obj.insert("settings".into(), settings.clone());
            }
        }
        if let Ok(text) = serde_json::to_string_pretty(&payload) {
            write_text(&topics_path(), &format!("{text}\n"));
        }
        deleted.sort_unstable();
        deleted
    })
}

pub fn clear_forum_topic_messages(name: &str) -> usize {
    let path = fleet_dir().join(format!("{name}.messages.json"));
    let count = fs::read_to_string(&path)
        .ok()
        .and_then(|t| serde_json::from_str::<Value>(&t).ok())
        .and_then(|v| v.as_array().map(|a| a.len()))
        .unwrap_or(0);
    write_text(&path, "[]\n");
    count
}

pub fn cross_check_ledger_sessions() -> Vec<Value> {
    let data = load_topics();
    let mut rows = Vec::new();
    let Some(topics) = data.get("topics").and_then(|v| v.as_object()) else {
        return rows;
    };
    for (k, val) in topics {
        if !val.is_object() {
            continue;
        }
        let status = val.get("status").and_then(|v| v.as_str()).unwrap_or("open");
        if status == "closed" {
            continue;
        }
        rows.push(json!({
            "thread_id": val.get("thread_id").and_then(|v| v.as_i64()).unwrap_or_else(|| k.parse().unwrap_or(0)),
            "session": val.get("session").and_then(|v| v.as_str()).unwrap_or("-"),
            "canonical_id": val.get("canonical_id").and_then(|v| v.as_str()).unwrap_or(""),
            "engine": val.get("engine").and_then(|v| v.as_str()).unwrap_or("-"),
            "tier": val.get("tier").and_then(|v| v.as_str()).unwrap_or("-"),
            "model": val.get("model").and_then(|v| v.as_str()).unwrap_or("-"),
            "status": status,
            "created": val.get("created").and_then(|v| v.as_str()).unwrap_or(""),
        }));
    }
    rows
}

pub fn session_meta_dir() -> PathBuf {
    env::var_os("ATOOLS_SESSION_DIR").map(PathBuf::from).filter(|p| !p.as_os_str().is_empty()).unwrap_or_else(crate::process::store::get_sessions_root)
}

pub fn meta_dirs() -> Vec<PathBuf> {
    let mut dirs = vec![session_meta_dir()];
    let root = crate::process::store::get_sessions_root();
    if !dirs.contains(&root) {
        dirs.push(root);
    }
    let default = PathBuf::from("/var/log/atools/sessions");
    if !dirs.contains(&default) {
        dirs.push(default);
    }
    dirs
}

pub fn register_fleet_hooks() {
    crate::hooks::register_hook("session_started", |payload| {
        let session = payload.get("session").and_then(|v| v.as_str()).unwrap_or("");
        if session.is_empty() || env::var("ATOOLS_NOTIFY_DISABLE").ok().as_deref() == Some("1") {
            return;
        }
        let _ = crate::notify::send_push(&format!("arouter {session}"), "session started");
    });
}

pub fn cmd_fleet(args: &[String]) -> i32 {
    let action = args.first().map(|s| s.to_ascii_lowercase()).unwrap_or_else(|| "status".into());
    match action.as_str() {
        "start" => {
            let ok = start_fleet();
            let _ = writeln_stdout(if ok { "started" } else { "start failed" });
            if ok { 0 } else { 1 }
        }
        "stop" => {
            let ok = stop_fleet();
            let _ = writeln_stdout(if ok { "stopped" } else { "stop failed" });
            if ok { 0 } else { 1 }
        }
        "status" => {
            let running = fleet_status();
            let _ = writeln_stdout(if running { "running" } else { "stopped" });
            if running { 0 } else { 1 }
        }
        "run" => {
            run_fleet();
            0
        }
        "delete-all-topics" | "delete_all_topics" | "cleartopics" | "nuke-topics" => {
            let deleted = delete_all_forum_topics(true);
            let _ = writeln_stdout(&format!("Deleted {} forum topic(s): {deleted:?}", deleted.len()));
            0
        }
        "clear" | "clear-general" => {
            let count = clear_forum_topic_messages("arouter-fleet");
            let _ = writeln_stdout(&format!("Cleared {count} message(s) in General."));
            0
        }
        "ledger" | "topics-ledger" => {
            let rows = cross_check_ledger_sessions();
            let _ = writeln_stdout(&format!("Unclosed ledger topics: {}", rows.len()));
            for r in rows {
                let _ = writeln_stdout(&format!(
                    "  tid={:<6} session={:<24} cid={:<32} engine={:<7} tier={:<8} model={:<18} status={} created={}",
                    r["thread_id"].as_i64().unwrap_or(0),
                    r["session"].as_str().unwrap_or("-"),
                    r["canonical_id"].as_str().unwrap_or(""),
                    r["engine"].as_str().unwrap_or("-"),
                    r["tier"].as_str().unwrap_or("-"),
                    r["model"].as_str().unwrap_or("-"),
                    r["status"].as_str().unwrap_or(""),
                    r["created"].as_str().unwrap_or("")
                ));
            }
            0
        }
        "wiretap" => super_wiretap(&args[1..]),
        _ => {
            let _ = crate::io_util::writeln_stderr("Usage: arouter fleet [start|stop|status|run|ledger|clear|delete-all-topics|wiretap]");
            1
        }
    }
}

fn super_wiretap(args: &[String]) -> i32 {
    crate::cli::wiretap::cmd_fleet_wiretap(args)
}

pub fn read_topic_message_ids(label: &str, meta_dir: &Path) -> (Vec<i64>, Vec<i64>) {
    let mut topics = Vec::new();
    let mut msgs = Vec::new();
    let path = meta_dir.join(format!("{label}.tg_msgs"));
    let Ok(text) = fs::read_to_string(path) else {
        return (topics, msgs);
    };
    let Ok(raw) = serde_json::from_str::<Value>(&text) else {
        return (topics, msgs);
    };
    let rows = raw.get("messages").and_then(|v| v.as_array()).cloned().or_else(|| raw.as_array().cloned()).unwrap_or_default();
    for r in rows {
        if let Some(th) = r.get("thread").or_else(|| r.get("message_thread_id")).and_then(|v| v.as_i64()) {
            if th > 0 {
                topics.push(th);
            }
        }
        if let Some(mid) = r.get("id").or_else(|| r.get("message_id")).and_then(|v| v.as_i64()) {
            if mid > 0 {
                msgs.push(mid);
            }
        }
    }
    (topics, msgs)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_lock::env_guard;

    #[test]
    fn ledger_and_topics_roundtrip() {
        let _g = env_guard();
        let dir = std::env::temp_dir().join(format!("fleet-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        env::set_var("ATOOLS_FLEET_DIR", &dir);
        env::set_var("ATOOLS_SESSION_DIR", &dir);
        fs::write(
            topics_path(),
            r#"{"topics":{"9":{"thread_id":9,"session":"job","canonical_id":"abc","engine":"goose","tier":"cheap","model":"g","status":"open","created":"t","keep":false},"3":{"thread_id":3,"status":"closed"}}}"#,
        )
        .unwrap();
        let rows = cross_check_ledger_sessions();
        assert_eq!(rows.len(), 1);
        assert_eq!(rows[0]["thread_id"], 9);
        fs::write(dir.join("arouter-fleet.messages.json"), r#"[{"id":1},{"id":2}]"#).unwrap();
        assert_eq!(clear_forum_topic_messages("arouter-fleet"), 2);
        let deleted = delete_all_forum_topics(true);
        assert_eq!(deleted, vec![3, 9]);
        env::remove_var("ATOOLS_FLEET_DIR");
        env::remove_var("ATOOLS_SESSION_DIR");
        let _ = fs::remove_dir_all(&dir);
    }
}
