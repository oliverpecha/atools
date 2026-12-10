//! Last conversational activity. Adoption, topic, and log-pipe stamps are fallbacks only.

use std::path::{Path, PathBuf};

use serde_json::Value;

use crate::hooks;
use crate::jsonutil::{f64_or, py_str_or_empty, read_json_map};

use super::file_mtime;
use super::session_meta_dir;

fn starts(a: &str, b: &str) -> bool {
    !b.is_empty() && a.starts_with(b)
}

fn prefix8(s: &str) -> &str {
    crate::jsonutil::take_chars(s, 8)
}

fn transcript_matches(session_name: &str, sha: &str, full_id: &str, chat_id: &str) -> bool {
    let sha_hit = !sha.is_empty()
        && (session_name == sha || starts(session_name, sha) || starts(sha, session_name));
    let full_hit = !full_id.is_empty()
        && (session_name == full_id
            || starts(session_name, prefix8(full_id))
            || starts(full_id, session_name));
    let chat_sha = !chat_id.is_empty()
        && !sha.is_empty()
        && (starts(chat_id, sha) || starts(sha, prefix8(chat_id)));
    let chat_full = !chat_id.is_empty()
        && !full_id.is_empty()
        && (starts(full_id, chat_id) || starts(chat_id, prefix8(full_id)));
    sha_hit || full_hit || chat_sha || chat_full
}

fn push_pos(buf: &mut Vec<f64>, v: f64) {
    if v > 0.0 {
        buf.push(v);
    }
}

pub fn session_last_activity_ts(
    session_name: &str,
    meta_dir: Option<&Path>,
    topic_path: Option<&Path>,
    include_transcript: bool,
) -> f64 {
    if session_name.is_empty() {
        return 0.0;
    }
    let meta = meta_dir.map(Path::to_path_buf).unwrap_or_else(session_meta_dir);
    let mut conv: Vec<f64> = Vec::new();
    let mut transcript_mtime = 0.0;
    if include_transcript {
        if let Some(Value::Object(tel)) = hooks::get_session_turn_telemetry(session_name) {
            let sha = py_str_or_empty(tel.get("sha"));
            let full_id = py_str_or_empty(tel.get("full_id"));
            let meta_path = meta.join(format!("{session_name}.json"));
            let mut chat_id = String::new();
            if meta_path.is_file() {
                if let Some(map) = read_json_map(&meta_path) {
                    chat_id = py_str_or_empty(map.get("chat_id"));
                    if chat_id.is_empty() {
                        chat_id = py_str_or_empty(map.get("resumed_from"));
                    }
                }
            }
            if transcript_matches(session_name, &sha, &full_id, &chat_id) {
                transcript_mtime = f64_or(tel.get("mtime"), 0.0);
            }
            push_pos(&mut conv, transcript_mtime);
        }
    }

    push_pos(&mut conv, file_mtime(&meta.join(format!("{session_name}.turn_stamp"))));
    let meta_path = meta.join(format!("{session_name}.json"));
    if meta_path.is_file() {
        if let Some(data) = read_json_map(&meta_path) {
            push_pos(&mut conv, f64_or(data.get("start_time"), 0.0));
        }
    }
    if include_transcript {
        if let Some(Value::Object(cmeta)) = hooks::load_session_metadata(session_name) {
            push_pos(&mut conv, f64_or(cmeta.get("start_time"), 0.0));
        }
    }
    if let Some(max) = conv.iter().copied().reduce(f64::max) {
        return max;
    }

    let mut fallback: Vec<f64> = Vec::new();
    let mut exit_mtime = file_mtime(&meta.join(format!("{session_name}.exit")));
    if exit_mtime <= 0.0 && include_transcript {
        if let Some(p) = hooks::router_exit_path(session_name) {
            exit_mtime = file_mtime(&p);
        }
    }
    push_pos(&mut fallback, exit_mtime);
    let mut json_mtime = file_mtime(&meta_path);
    if json_mtime <= 0.0 && include_transcript {
        if let Some(p) = hooks::router_metadata_path(session_name) {
            json_mtime = file_mtime(&p);
        }
    }
    push_pos(&mut fallback, json_mtime);
    if include_transcript {
        if let Some(p) = hooks::router_log_path(session_name) {
            push_pos(&mut fallback, file_mtime(&p));
        }
    }
    if let Some(max) = fallback.iter().copied().reduce(f64::max) {
        return max;
    }
    let topic_owned: PathBuf;
    let tpath: &Path = if let Some(p) = topic_path {
        p
    } else {
        topic_owned = meta.join(format!("{session_name}.tg_topic"));
        &topic_owned
    };
    let topic_mtime = file_mtime(tpath);
    if exit_mtime > 0.0 && topic_mtime > 0.0 {
        return exit_mtime.min(topic_mtime);
    }
    topic_mtime
}
