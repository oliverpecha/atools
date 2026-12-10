use std::io::Write;
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;

use serde_json::Value;

use crate::atomic_file::atomic_write_text;
use crate::jsonutil::{py_falsy, py_int, py_str_or_empty};
use crate::sha256::{sha256_hex, sha256_hex16};

use super::normalize_ws;
use super::paths::{turn_stamp_path, user_stamp_path, user_turn_claim_path};

pub fn user_prompt_hash(text: &str) -> String {
    sha256_hex16(normalize_ws(text).as_bytes())
}

pub fn prompts_match(a: &str, b: &str) -> bool {
    let na = normalize_ws(a);
    let nb = normalize_ws(b);
    if na.is_empty() || nb.is_empty() {
        return false;
    }
    if na == nb {
        return true;
    }
    let na_len = na.chars().count();
    let nb_len = nb.chars().count();
    na_len > 40 && nb_len > 40 && (na.contains(&nb) || nb.contains(&na))
}

pub fn remember_user_prompt(session_name: &str, user_text: &str, meta_dir: Option<&Path>) -> bool {
    let clean = user_text.trim();
    if session_name.is_empty() || clean.is_empty() {
        return false;
    }
    let ustamp = user_stamp_path(session_name, meta_dir);
    atomic_write_text(&ustamp, &format!("{}\n", user_prompt_hash(clean))).is_ok()
}

pub fn launch_prompt_already_mirrored(session_name: &str, meta_dir: Option<&Path>) -> bool {
    if session_name.is_empty() {
        return false;
    }
    user_stamp_path(session_name, meta_dir).is_file()
}

pub fn user_prompt_recorded(session_name: &str, user_text: &str, meta_dir: Option<&Path>) -> bool {
    let clean = user_text.trim();
    if clean.is_empty() {
        return true;
    }
    if launch_prompt_already_mirrored(session_name, meta_dir) {
        let ustamp = user_stamp_path(session_name, meta_dir);
        let stored = std::fs::read_to_string(&ustamp)
            .map(|t| t.trim().to_string())
            .unwrap_or_default();
        if stored == user_prompt_hash(clean) {
            return true;
        }
    }
    user_turn_claim_path(session_name, clean, meta_dir).is_file()
}

pub fn claim_user_prompt(session_name: &str, user_text: &str, meta_dir: Option<&Path>) -> bool {
    let clean = user_text.trim();
    if session_name.is_empty() || clean.is_empty() {
        return false;
    }
    if user_prompt_recorded(session_name, clean, meta_dir) {
        return false;
    }
    let marker = user_turn_claim_path(session_name, clean, meta_dir);
    let created = (|| -> std::io::Result<()> {
        if let Some(parent) = marker.parent() {
            std::fs::create_dir_all(parent)?;
        }
        let mut fp = std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o644)
            .open(&marker)?;
        fp.write_all(b"1\n")?;
        Ok(())
    })();
    if created.is_err() {
        return false;
    }
    remember_user_prompt(session_name, clean, meta_dir);
    true
}

pub fn release_user_prompt(session_name: &str, user_text: &str, meta_dir: Option<&Path>) {
    let clean = user_text.trim();
    if session_name.is_empty() || clean.is_empty() {
        return;
    }
    let _ = std::fs::remove_file(user_turn_claim_path(session_name, clean, meta_dir));
    let ustamp = user_stamp_path(session_name, meta_dir);
    if ustamp.is_file() {
        if let Ok(text) = std::fs::read_to_string(&ustamp) {
            if text.trim() == user_prompt_hash(clean) {
                let _ = std::fs::remove_file(&ustamp);
            }
        }
    }
}

pub fn turn_fingerprint(telemetry: &Value) -> String {
    let obj = telemetry.as_object();
    let sha = obj.map(|m| py_str_or_empty(m.get("sha"))).unwrap_or_default();
    let last_msg = obj.map(|m| py_str_or_empty(m.get("last_msg"))).unwrap_or_default();
    let msg_part = if last_msg.is_empty() {
        String::new()
    } else {
        sha256_hex16(last_msg.as_bytes())
    };
    let user_turns = obj
        .and_then(|m| m.get("user_turns"))
        .filter(|v| !py_falsy(v))
        .and_then(py_int)
        .unwrap_or(0);
    let blob = if user_turns > 0 {
        format!("{sha}|u{user_turns}|{msg_part}")
    } else {
        format!("{sha}|{msg_part}")
    };
    sha256_hex(blob.as_bytes())
}

pub fn turn_already_notified(session_name: &str, telemetry: &Value, meta_dir: Option<&Path>) -> bool {
    let stamp = turn_stamp_path(session_name, meta_dir);
    if !stamp.is_file() {
        return false;
    }
    match std::fs::read_to_string(stamp) {
        Ok(text) => text.trim() == turn_fingerprint(telemetry),
        Err(_) => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn claim_is_exclusive() {
        let dir = tempfile::tempdir().expect("temp");
        let meta = Some(dir.path());
        assert!(prompts_match("hello   world", "hello world"));
        assert!(claim_user_prompt("sess", "ping", meta));
        assert!(!claim_user_prompt("sess", "ping", meta));
        assert!(user_prompt_recorded("sess", "ping", meta));
        release_user_prompt("sess", "ping", meta);
        assert!(claim_user_prompt("sess", "ping", meta));
        let fp = turn_fingerprint(&json!({"sha": "abc", "last_msg": "yo", "user_turns": 1}));
        assert_eq!(fp.len(), 64);
    }
}
