//! Launch-wizard keyboards and the removed-session resume picker.

use serde_json::{Map, Value};

use crate::cards::strip_wrapping_quotes;
use crate::hooks;
use crate::jsonutil::py_str;
use crate::notify::display_session_label;

use super::callbacks_util::{btn, clip_tg};
use super::wizard::{modes_from_hooks, removed_batch_entries};

const KEYCAPS: [&str; 10] = ["1\u{fe0f}\u{20e3}", "2\u{fe0f}\u{20e3}", "3\u{fe0f}\u{20e3}", "4\u{fe0f}\u{20e3}", "5\u{fe0f}\u{20e3}", "6\u{fe0f}\u{20e3}", "7\u{fe0f}\u{20e3}", "8\u{fe0f}\u{20e3}", "9\u{fe0f}\u{20e3}", "\u{1f51f}"];

pub type Picker = (String, Vec<Vec<Map<String, Value>>>);

fn str_field(obj: &Map<String, Value>, key: &str) -> String {
    obj.get(key).map(py_str).unwrap_or_default().trim().to_string()
}

pub fn build_mode_picker() -> Picker {
    let modes = modes_object();
    let text = "\u{26a1} **Starting New Session**\n──────\nChoose a mode that reflects the budget you are allowing to this agent:".to_string();
    let mut kb = Vec::new();
    for key in ["expert", "lunch", "drink", "pennies", "zero"] {
        if let Some(spec) = modes.get(key).and_then(|v| v.as_object()) {
            let lbl = spec.get("label").and_then(|v| v.as_str()).unwrap_or(key);
            kb.push(vec![btn(lbl, &format!("new:mode:{key}"))]);
        }
    }
    kb.push(vec![btn("\u{2716}\u{fe0f} cancel", "new:cancel")]);
    (text, kb)
}

pub fn build_modes_readme_card() -> Picker {
    let modes = modes_object();
    let mut lines = vec![
        "\u{1f3a8} **Modes**".to_string(),
        "Modes pair a budget level with a concrete engine and model.".into(),
        "──────".into(),
    ];
    for key in ["zero", "pennies", "drink", "lunch", "expert"] {
        let Some(spec) = modes.get(key).and_then(|v| v.as_object()) else { continue };
        let lbl = spec.get("label").and_then(|v| v.as_str()).unwrap_or(key);
        let eng = str_field(spec, "engine");
        let model = str_field(spec, "model");
        let desc = str_field(spec, "description");
        let detail = if !eng.is_empty() && !model.is_empty() { format!("`{eng}/{model}`") } else { "manual engine & tier".into() };
        let extra = if desc.is_empty() { String::new() } else { format!(" — {desc}") };
        lines.push(format!("• {lbl}: {detail}{extra}"));
    }
    let kb = vec![vec![btn("\u{25c0}\u{fe0f} back", "new:back"), btn("\u{2716}\u{fe0f} cancel", "new:cancel")]];
    (lines.join("\n"), kb)
}

pub fn build_engine_picker() -> Picker {
    let engines = engine_rows();
    let text = "\u{26a1} **Starting New Session**\nStep 2/4 — Choose an **engine**:".to_string();
    let row = engines.iter().map(|(name, _)| btn(name, &format!("new:eng:{name}"))).collect();
    let kb = vec![row, vec![btn("\u{25c0}\u{fe0f} back", "new:back"), btn("\u{2716}\u{fe0f} cancel", "new:cancel")]];
    (text, kb)
}

pub fn build_tier_picker(engine: &str) -> Picker {
    let engines = engine_rows();
    let tiers = engines.iter().find(|(name, _)| name == engine).map(|(_, map)| map.clone()).unwrap_or_else(|| {
        let mut map = Map::new();
        for key in ["cheap", "balanced", "smart"] {
            map.insert(key.into(), Value::String(String::new()));
        }
        map
    });
    let mut order: Vec<String> = ["cheap", "balanced", "smart"].into_iter().filter(|t| tiers.contains_key(*t)).map(|s| s.to_string()).collect();
    if order.is_empty() {
        order = tiers.keys().cloned().collect();
    }
    let mut lines = vec!["\u{26a1} **Starting New Session**".to_string(), format!("Engine: `{engine}`"), "Step 3/4 — Choose a **tier**:".into()];
    for tier in &order {
        let model = tiers.get(tier).map(py_str).unwrap_or_default();
        let model = model.trim();
        if !model.is_empty() {
            lines.push(format!("• `{tier}` → `{model}`"));
        }
    }
    let row = order.iter().map(|tier| btn(tier, &format!("new:tier:{engine}:{tier}"))).collect();
    let kb = vec![row, vec![btn("\u{25c0}\u{fe0f} back", "new:mode:expert"), btn("\u{2716}\u{fe0f} cancel", "new:cancel")]];
    (lines.join("\n"), kb)
}

pub fn build_label_wait_card(step_x: i64, step_y: i64, back_cb: &str) -> Picker {
    let text = format!("\u{26a1} **Starting New Session**\n──────\nStep {step_x}/{step_y} • Give session a label (send message)");
    let kb = vec![
        vec![btn("\u{23ed}\u{fe0f} skip", "new:skip")],
        vec![btn("\u{25c0}\u{fe0f} back", back_cb), btn("\u{2716}\u{fe0f} cancel", "new:cancel")],
    ];
    (text, kb)
}

pub fn format_removed_resume_picker(batch_id: &str) -> Picker {
    let items = resume_items(batch_id);
    if items.is_empty() {
        return ("No removed sessions available to resume.".into(), vec![vec![btn("\u{2716}\u{fe0f} close", "fleetopt:close")]]);
    }
    let mut lines = vec!["\u{25b6}\u{fe0f} **Resume Removed Session**".to_string(), String::new()];
    let mut row = Vec::new();
    let mut kb = Vec::new();
    for (n, item) in items.iter().enumerate() {
        let idx = n + 1;
        let label = clip_tg(&display_session_label(&item.0), 18);
        let cap = KEYCAPS.get(n).copied().unwrap_or("");
        let prefix = if cap.is_empty() { idx.to_string() } else { cap.to_string() };
        lines.push(format!("{prefix} **{label}**"));
        if !item.2.is_empty() {
            lines.push(item.2.clone());
        }
        lines.push(String::new());
        row.push(btn(&idx.to_string(), &format!("remgo:{batch_id}:{idx}")));
        if row.len() >= 5 {
            kb.push(std::mem::take(&mut row));
        }
    }
    if !row.is_empty() {
        kb.push(row);
    }
    kb.push(vec![btn("\u{2716}\u{fe0f} close", "fleetopt:close")]);
    lines.push("Tap a number to resume its topic.".into());
    (lines.join("\n").trim().to_string(), kb)
}

fn resume_items(batch_id: &str) -> Vec<(String, String, String)> {
    let mut out = Vec::new();
    for item in removed_batch_entries(batch_id).into_iter().take(10) {
        let Some(obj) = item.as_object() else { continue };
        let session = obj.get("session").map(py_str).unwrap_or_default();
        let session = session.trim().to_string();
        if session.is_empty() {
            continue;
        }
        let sha: String = obj.get("sha").map(py_str).unwrap_or_else(|| "-".into()).chars().take(8).collect();
        let user = obj.get("user").map(py_str).unwrap_or_default();
        let query = if user.trim().is_empty() { obj.get("query").map(py_str).unwrap_or_default() } else { user };
        out.push((session, if sha.is_empty() { "-".into() } else { sha }, clip_tg(&strip_wrapping_quotes(query.trim()), 42)));
    }
    out
}

fn modes_object() -> Map<String, Value> {
    modes_from_hooks().as_object().cloned().unwrap_or_default()
}

fn engine_rows() -> Vec<(String, Map<String, Value>)> {
    if let Some(Value::Object(cfg)) = hooks::load_router_config() {
        if let Some(Value::Object(engines)) = cfg.get("engines") {
            let rows: Vec<_> = engines.iter().filter_map(|(k, v)| v.as_object().map(|m| (k.clone(), m.clone()))).collect();
            if !rows.is_empty() {
                return rows;
            }
        }
    }
    vec![
        ("goose".into(), object_tiers(&[("cheap", "cheap"), ("balanced", "balanced"), ("smart", "smart")])),
        ("cursor".into(), object_tiers(&[("cheap", "auto"), ("balanced", "balanced"), ("smart", "smart")])),
    ]
}

fn object_tiers(pairs: &[(&str, &str)]) -> Map<String, Value> {
    pairs.iter().map(|(k, v)| ((*k).to_string(), Value::String((*v).into()))).collect()
}
