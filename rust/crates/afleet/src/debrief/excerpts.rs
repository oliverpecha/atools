use serde_json::Value;

use crate::cards::strip_legacy_turn_chrome;
use crate::hooks;
use crate::jsonutil::py_str_or_empty;
use crate::state::{session_meta_dir, turn_stamp_path};

pub fn session_user_and_ready_excerpts(session_name: &str) -> (String, String) {
    let mut user = String::new();
    let mut ready = String::new();
    if let Some(Value::Object(tel)) = hooks::get_session_turn_telemetry(session_name) {
        user = py_str_or_empty(tel.get("last_user_msg")).trim().to_string();
        if py_str_or_empty(tel.get("last_role")).trim() == "assistant" {
            let has_ready = turn_stamp_path(session_name, Some(&session_meta_dir())).is_file();
            let killed_before_ready = crate::state::is_session_killed(session_name, None) && !has_ready;
            if !killed_before_ready {
                ready = strip_legacy_turn_chrome(&py_str_or_empty(tel.get("last_msg")))
                    .trim()
                    .to_string();
            }
        }
    }
    if user.is_empty() {
        if let Some(Value::Object(meta)) = hooks::load_session_metadata(session_name) {
            user = py_str_or_empty(meta.get("prompt")).trim().to_string();
            if user.is_empty() {
                user = py_str_or_empty(meta.get("followup")).trim().to_string();
            }
        }
    }
    (user, ready)
}
