//! Grok TUI thinking blocks posted as milestone cards.

use std::sync::{Arc, Mutex};

use serde_json::{Map, Value};

use crate::jsonutil::py_int;
use crate::state::bubble_fingerprint;

pub type GrokStatusCardFn = Arc<dyn Fn(&str, &str, &mut Map<String, Value>, &Map<String, Value>, &str, &str) -> bool + Send + Sync>;

fn card_slot() -> &'static Mutex<Option<GrokStatusCardFn>> {
    static SLOT: Mutex<Option<GrokStatusCardFn>> = Mutex::new(None);
    &SLOT
}

/// Test double for [`super::milestones::emit_status_card`]. Production leaves this unset.
pub fn set_grok_status_card_fn(f: Option<GrokStatusCardFn>) {
    *card_slot().lock().unwrap_or_else(|e| e.into_inner()) = f;
}

fn emit_card(
    session: &str,
    excerpt: &str,
    sess: &mut Map<String, Value>,
    telemetry: &Map<String, Value>,
    kind: &str,
    event_id: &str,
) -> bool {
    if let Some(f) = card_slot().lock().unwrap_or_else(|e| e.into_inner()).clone() {
        return f(session, excerpt, sess, telemetry, kind, event_id);
    }
    super::milestones::emit_status_card(session, excerpt, sess, telemetry, kind, event_id)
}

fn user_turns(telemetry: &Map<String, Value>) -> i64 {
    telemetry.get("user_turns").and_then(py_int).unwrap_or(0)
}

fn fps(sess: &Map<String, Value>) -> Vec<String> {
    sess.get("grok_milestone_fps")
        .and_then(|v| v.as_array())
        .map(|items| items.iter().filter_map(|v| v.as_str().map(|s| s.to_string())).collect())
        .unwrap_or_default()
}

fn excerpt_900(body: &str) -> String {
    if body.chars().count() <= 900 {
        return body.to_string();
    }
    let cut: String = body.chars().take(899).collect();
    format!("{}…", cut.trim_end())
}

/// True when a Grok thought card already posted for this user turn.
pub fn grok_milestone_hold(engine: &str, sess: &Map<String, Value>, telemetry: &Map<String, Value>) -> bool {
    let eng = engine.trim().to_ascii_lowercase();
    if eng != "grok" && eng != "grok-cli" {
        return false;
    }
    if fps(sess).is_empty() {
        return false;
    }
    sess.get("grok_milestone_turn").and_then(py_int) == Some(user_turns(telemetry))
}

/// Emit thinking text that has left the open pane block.
///
/// Cards use the milestone kind. Streaming text stays in `grok_open_thought`
/// until the block closes, collapses, or scrolls off.
pub fn emit_grok_pane_milestones(
    session: &str,
    pane_txt: &str,
    sess: &mut Map<String, Value>,
    telemetry: &Map<String, Value>,
) -> bool {
    let turns = user_turns(telemetry);
    if sess.get("grok_milestone_turn").and_then(py_int) != Some(turns) {
        sess.insert("grok_milestone_turn".into(), Value::from(turns));
        sess.insert("grok_milestone_fps".into(), Value::Array(Vec::new()));
        sess.remove("grok_open_thought");
    }
    let visible = atools_tmux::pane::grok_visible_thoughts(pane_txt);
    let mut open_text = String::new();
    let mut closed = Vec::new();
    for item in visible {
        if item.collapsed {
            continue;
        }
        let text = item.text.trim().to_string();
        if text.is_empty() {
            continue;
        }
        if item.closed {
            closed.push(text);
        } else {
            open_text = text;
        }
    }
    let prev = sess.get("grok_open_thought").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
    let mut posted = false;
    let sha = telemetry.get("sha").and_then(|v| v.as_str()).unwrap_or("");
    let mut emit = |text: &str, sess: &mut Map<String, Value>| {
        let body = text.trim();
        if body.chars().count() < 12 {
            return;
        }
        let fp = bubble_fingerprint(body);
        if fps(sess).iter().any(|seen| seen == &fp) {
            return;
        }
        let excerpt = excerpt_900(body);
        let event_id = format!("milestone:{sha}:{turns}:grok:{fp}");
        if emit_card(session, &excerpt, sess, telemetry, "milestone", &event_id) {
            let mut seen = fps(sess);
            seen.push(fp);
            sess.insert(
                "grok_milestone_fps".into(),
                Value::Array(seen.into_iter().map(Value::String).collect()),
            );
            posted = true;
        }
    };
    if !prev.is_empty() && open_text.is_empty() && !closed.iter().any(|text| text == &prev) {
        emit(&prev, sess);
    }
    for text in &closed {
        emit(text, sess);
    }
    if open_text.is_empty() {
        sess.remove("grok_open_thought");
    } else {
        sess.insert("grok_open_thought".into(), Value::String(open_text));
    }
    posted
}
