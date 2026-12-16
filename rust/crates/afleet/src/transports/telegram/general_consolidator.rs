//! Pre-48h `#General` group consolidation, overflow archives, and stale-message accounting.

use std::collections::{HashMap, HashSet};
use std::path::Path;
use std::sync::OnceLock;

use regex::Regex;
use serde_json::{json, Map, Value};

use super::topic_msgs::{load_topic_message_records, save_topic_message_records};
use crate::atomic_file::atomic_write_text;
use crate::jsonutil::{py_float, py_int, py_str};

pub const PERSISTENT_GROUPS: [&str; 3] = ["removal_recap", "bench_alert", "ops_error"];
pub const TELEGRAM_DELETE_LIMIT_S: f64 = 48.0 * 3600.0;
pub const DEFAULT_CONSOLIDATE_AGE_S: f64 = 36.0 * 3600.0;
pub const DIGEST_MAX_CHARS: usize = 3500;
const SUMMARY_MAX_CHARS: usize = 96;
const ARCHIVED_FOOTER: &str = "📌 Archived overflow — stays fixed past 48h (delete manually if desired).";

type SendDigest = dyn Fn(&str, &str, &[String]) -> Option<i64>;
type GroupBuckets<'a> = HashMap<&'a str, Vec<(i64, Map<String, Value>)>>;

fn noise_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"[*_~`]+").expect("markdown noise"))
}

fn tag_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"<[^>]+>").expect("html tag"))
}

fn ws_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\s+").expect("whitespace"))
}

pub fn general_consolidate_age_s() -> f64 {
    positive_env("ATOOLS_GENERAL_CONSOLIDATE_AGE_S").unwrap_or(DEFAULT_CONSOLIDATE_AGE_S)
}

pub fn general_consolidate_interval_s() -> f64 {
    positive_env("ATOOLS_GENERAL_CONSOLIDATE_INTERVAL_S").unwrap_or(1800.0)
}

fn positive_env(key: &str) -> Option<f64> {
    let raw = std::env::var(key).unwrap_or_default();
    let val = raw.trim().parse::<f64>().ok()?;
    if val.is_finite() && val > 0.0 {
        Some(val)
    } else {
        None
    }
}

fn clean_line(text: &str, limit: usize) -> String {
    let raw = tag_re().replace_all(text, " ");
    let lines: Vec<&str> = raw.lines().map(str::trim).filter(|ln| !ln.is_empty()).take(2).collect();
    let joined = lines.join(" ");
    let cleaned = ws_re().replace_all(&noise_re().replace_all(&joined, ""), " ").trim().to_string();
    if cleaned.chars().count() > limit {
        let keep = limit.saturating_sub(1).max(1);
        format!("{}…", cleaned.chars().take(keep).collect::<String>().trim_end())
    } else {
        cleaned
    }
}

pub fn compact_general_summary(text: &str, group: &str, session_name: &str) -> String {
    let raw = tag_re().replace_all(text, " ");
    let lines: Vec<&str> = raw.lines().map(str::trim).filter(|ln| !ln.is_empty()).collect();
    if group == "removal_recap" {
        let header = lines.first().map(|ln| noise_re().replace_all(ln, "").trim_end_matches([' ', '•']).trim().to_string());
        let header = header.filter(|s| !s.is_empty()).unwrap_or_else(|| {
            if session_name.is_empty() { "topic".into() } else { session_name.to_string() }
        });
        let reason = lines.iter().skip(1).take(3).find_map(|ln| {
            let low = ln.to_ascii_lowercase();
            if low.contains("removed after") {
                Some(noise_re().replace_all(ln, "").replace("removed after", "").trim().to_string())
            } else {
                None
            }
        });
        let base = if let Some(reason) = reason.filter(|s| !s.is_empty()) {
            format!("`{header}` ({reason})")
        } else if lines.first().is_some_and(|ln| ln.starts_with('🗑')) {
            clean_line(lines[0], SUMMARY_MAX_CHARS)
        } else {
            format!("`{header}` removed")
        };
        if base.chars().count() > SUMMARY_MAX_CHARS {
            return format!("{}…", base.chars().take(SUMMARY_MAX_CHARS - 1).collect::<String>().trim_end());
        }
        return base;
    }
    if group == "bench_alert" {
        return clean_line(lines.first().copied().unwrap_or(if session_name.is_empty() { "[abench]" } else { session_name }), SUMMARY_MAX_CHARS);
    }
    if group == "user" {
        let snip = clean_line(&raw, SUMMARY_MAX_CHARS.saturating_sub(8).max(20));
        return if snip.is_empty() { "👤 (message)".into() } else { format!("👤 {snip}") };
    }
    let cleaned = clean_line(&raw, SUMMARY_MAX_CHARS);
    if cleaned.is_empty() {
        if session_name.is_empty() { "notice".into() } else { session_name.to_string() }
    } else {
        cleaned
    }
}

pub fn classify_general_message(session_name: &str, body_text: &str, extra: &Map<String, Value>, is_ephemeral: bool) -> Map<String, Value> {
    let explicit = extra.get("general_group").map(py_str).unwrap_or_default().trim().to_ascii_lowercase();
    let is_digest = extra.get("general_is_digest").and_then(|v| v.as_bool()).unwrap_or(false);
    let is_archived = extra.get("general_is_archived").and_then(|v| v.as_bool()).unwrap_or(false);
    let digest_items = extra.get("general_digest_items").and_then(|v| v.as_array());
    let stripped = body_text.trim_start();
    let group = if is_archived || explicit == "archived_digest" {
        "archived_digest"
    } else if !explicit.is_empty() {
        explicit.as_str()
    } else if is_ephemeral || extra.get("ttl_s").is_some() {
        "ephemeral"
    } else if stripped.starts_with("#General Guide") {
        "guide"
    } else if stripped.starts_with("[abench]") || session_name.starts_with("abench-") {
        "bench_alert"
    } else if body_text.to_ascii_lowercase().contains("removed after ") || stripped.starts_with('🗑') {
        "removal_recap"
    } else {
        "ops_error"
    };
    let mut meta = Map::new();
    meta.insert("group".into(), Value::String(group.to_string()));
    if is_archived || group == "archived_digest" {
        let n = digest_items.map(|items| items.len()).unwrap_or(0);
        meta.insert("archived".into(), Value::Bool(true));
        meta.insert("is_digest".into(), Value::Bool(true));
        meta.insert("summary".into(), Value::String(format!("archived_digest({n})")));
    } else if is_digest {
        if let Some(items) = digest_items {
            let kept: Vec<Value> = items.iter().map(py_str).map(|s| s.trim().to_string()).filter(|s| !s.is_empty()).map(Value::String).collect();
            let n = kept.len();
            meta.insert("is_digest".into(), Value::Bool(true));
            meta.insert("items".into(), Value::Array(kept));
            meta.insert("summary".into(), Value::String(format!("digest({group}, {n})")));
        }
    } else if group != "guide" && group != "ephemeral" {
        meta.insert("summary".into(), Value::String(compact_general_summary(body_text, group, session_name)));
    }
    meta
}

fn group_header(group: &str, count: usize, archived: bool) -> String {
    let label = match (archived, group) {
        (true, "removal_recap") => "🗄️ **Archived Topic Removals",
        (true, "bench_alert") => "🗄️ **Archived [abench] Alerts",
        (true, _) => "🗄️ **Archived Operational & Error Notices",
        (false, "removal_recap") => "🧹 **Consolidated Topic Removals",
        (false, "bench_alert") => "📊 **Consolidated [abench] Alerts",
        (false, _) => "⚠️ **Consolidated Operational & Error Notices",
    };
    format!("{label} ({count})**")
}

fn render_active(group: &str, items: &[String]) -> String {
    let mut lines = vec![group_header(group, items.len(), false), "──────".into()];
    lines.extend(items.iter().map(|ln| format!("- {ln}")));
    lines.join("\n")
}

fn render_archived(group: &str, items: &[String]) -> String {
    let mut lines = vec![group_header(group, items.len(), true), "──────".into()];
    lines.extend(items.iter().map(|ln| format!("- {ln}")));
    lines.push("──────".into());
    lines.push(ARCHIVED_FOOTER.to_string());
    lines.join("\n")
}

pub struct DigestPlan {
    pub archived: Vec<(String, Vec<String>)>,
    pub active_text: String,
    pub active_items: Vec<String>,
}

pub fn plan_group_digest_cards(group: &str, items: &[String], max_chars: usize) -> DigestPlan {
    let clean: Vec<String> = items.iter().map(|s| s.trim().to_string()).filter(|s| !s.is_empty()).collect();
    if clean.is_empty() {
        return DigestPlan { archived: Vec::new(), active_text: String::new(), active_items: Vec::new() };
    }
    let full = render_active(group, &clean);
    if full.chars().count() <= max_chars {
        return DigestPlan { archived: Vec::new(), active_text: full, active_items: clean };
    }
    let mut archived = Vec::new();
    let mut remaining = clean;
    while !remaining.is_empty() && render_active(group, &remaining).chars().count() > max_chars {
        let mut pack = Vec::new();
        let mut split_at = None;
        for (idx, item) in remaining.iter().enumerate() {
            let mut cand = pack.clone();
            cand.push(item.clone());
            if render_archived(group, &cand).chars().count() <= max_chars {
                pack.push(item.clone());
            } else if pack.is_empty() {
                let budget = max_chars.saturating_sub(render_archived(group, &["x".into()]).chars().count()).saturating_sub(4).max(24);
                pack.push(format!("{}…", item.chars().take(budget).collect::<String>().trim_end()));
                split_at = Some(1);
            } else {
                split_at = Some(idx);
            }
            if split_at.is_some() {
                break;
            }
        }
        if split_at.is_none() {
            if pack.len() > 1 {
                pack.pop();
            }
            split_at = Some(pack.len());
        }
        let split_at = split_at.unwrap_or(pack.len());
        remaining = remaining.split_off(split_at.min(remaining.len()));
        if pack.is_empty() {
            break;
        }
        archived.push((render_archived(group, &pack), pack));
    }
    if remaining.is_empty() {
        DigestPlan { archived, active_text: String::new(), active_items: Vec::new() }
    } else {
        let active_text = render_active(group, &remaining);
        DigestPlan { archived, active_text, active_items: remaining }
    }
}

fn record_anomalies(anomalies: &[Value], meta: &Path) {
    if anomalies.is_empty() {
        return;
    }
    let path = meta.join("general_anomalies.json");
    let mut existing = std::fs::read_to_string(&path)
        .ok()
        .and_then(|text| serde_json::from_str::<Vec<Value>>(&text).ok())
        .unwrap_or_default();
    existing.extend(anomalies.iter().cloned());
    let body = serde_json::to_string(&existing).unwrap_or_else(|_| "[]".into());
    let _ = atomic_write_text(&path, &body);
}

pub fn consolidate_expiring_general_messages(
    now: f64,
    consolidate_age_s: f64,
    meta: &Path,
    send_digest: &SendDigest,
    delete_ids: &dyn Fn(&[i64]) -> Vec<i64>,
) -> Map<String, Value> {
    let age_thresh = consolidate_age_s.clamp(60.0, TELEGRAM_DELETE_LIMIT_S - 600.0);
    let mut records: HashMap<i64, (String, Map<String, Value>)> = HashMap::new();
    if meta.is_dir() {
        if let Ok(rd) = std::fs::read_dir(meta) {
            let mut names: Vec<String> = rd
                .flatten()
                .filter_map(|ent| {
                    let name = ent.file_name().to_string_lossy().into_owned();
                    name.strip_suffix(".tg_msgs").map(|s| s.to_string())
                })
                .collect();
            names.sort();
            for sname in names {
                for row in load_topic_message_records(&sname, meta) {
                    let mid = row.get("id").and_then(py_int).unwrap_or(0);
                    let thread = row.get("thread").and_then(py_int).unwrap_or(0);
                    if mid <= 0 || thread > 1 || records.contains_key(&mid) {
                        continue;
                    }
                    records.insert(mid, (sname.clone(), row));
                }
            }
        }
    }
    let mut anomalies = Vec::new();
    let mut expired = HashSet::new();
    let mut expiring: GroupBuckets<'_> = PERSISTENT_GROUPS.into_iter().map(|g| (g, Vec::new())).collect();
    let mut fresh: GroupBuckets<'_> = PERSISTENT_GROUPS.into_iter().map(|g| (g, Vec::new())).collect();
    let mut mids: Vec<i64> = records.keys().copied().collect();
    mids.sort_unstable();
    for mid in mids {
        let Some((sname, row)) = records.get(&mid) else { continue };
        let ts = row.get("ts").and_then(py_float).unwrap_or(0.0);
        if ts <= 0.0 {
            continue;
        }
        let age_s = now - ts;
        let raw_group = row.get("group").map(py_str).unwrap_or_default().trim().to_ascii_lowercase();
        let archived = row.get("archived").and_then(|v| v.as_bool()).unwrap_or(false) || raw_group == "archived_digest";
        if archived {
            if age_s >= TELEGRAM_DELETE_LIMIT_S {
                expired.insert(mid);
            }
            continue;
        }
        let group = if raw_group == "guide" {
            "guide"
        } else if PERSISTENT_GROUPS.contains(&raw_group.as_str()) {
            raw_group.as_str()
        } else if raw_group == "ephemeral" {
            "ephemeral"
        } else if sname.starts_with("abench-") {
            "bench_alert"
        } else {
            "ops_error"
        };
        if age_s >= TELEGRAM_DELETE_LIMIT_S {
            anomalies.push(json!({
                "id": mid,
                "session": sname,
                "group": group,
                "age_h": (age_s / 3600.0 * 100.0).round() / 100.0,
                "summary": row.get("summary").map(py_str).unwrap_or_default(),
                "detected_at": now,
                "source": "consolidator",
            }));
            expired.insert(mid);
            continue;
        }
        if age_s >= age_thresh {
            if let Some(bucket) = expiring.get_mut(group) {
                bucket.push((mid, row.clone()));
            }
        } else if row.get("is_digest").and_then(|v| v.as_bool()).unwrap_or(false) {
            if let Some(bucket) = fresh.get_mut(group) {
                bucket.push((mid, row.clone()));
            }
        }
    }
    record_anomalies(&anomalies, meta);
    let mut result = Map::new();
    result.insert("consolidated_groups".into(), Value::Object(Map::new()));
    result.insert("archived_cards".into(), Value::from(0));
    result.insert("anomalies".into(), Value::from(anomalies.len() as i64));
    let mut confirmed = expired;
    for group in PERSISTENT_GROUPS {
        let Some(exp_rows) = expiring.get(group) else { continue };
        if exp_rows.is_empty() {
            continue;
        }
        let mut merge = fresh.get(group).cloned().unwrap_or_default();
        merge.extend(exp_rows.iter().cloned());
        merge.sort_by(|a, b| {
            let ad = if a.1.get("is_digest").and_then(|v| v.as_bool()).unwrap_or(false) { 0 } else { 1 };
            let bd = if b.1.get("is_digest").and_then(|v| v.as_bool()).unwrap_or(false) { 0 } else { 1 };
            ad.cmp(&bd).then(py_float(a.1.get("ts").unwrap_or(&Value::Null)).unwrap_or(0.0).total_cmp(&py_float(b.1.get("ts").unwrap_or(&Value::Null)).unwrap_or(0.0))).then(a.0.cmp(&b.0))
        });
        let mut items = Vec::new();
        let mut source_mids = Vec::new();
        for (mid, row) in &merge {
            source_mids.push(*mid);
            if row.get("is_digest").and_then(|v| v.as_bool()).unwrap_or(false) {
                if let Some(list) = row.get("items").and_then(|v| v.as_array()) {
                    items.extend(list.iter().map(py_str).map(|s| s.trim().to_string()).filter(|s| !s.is_empty()));
                    continue;
                }
            }
            let snip = row.get("summary").map(py_str).unwrap_or_default();
            items.push(if snip.trim().is_empty() { format!("msg #{mid}") } else { snip });
        }
        let plan = plan_group_digest_cards(group, &items, DIGEST_MAX_CHARS);
        if plan.archived.is_empty() && plan.active_text.is_empty() {
            continue;
        }
        let mut archived_mids = Vec::new();
        let mut archive_failed = false;
        for (text, arch_items) in &plan.archived {
            match send_digest(group, text, arch_items) {
                Some(amid) if amid > 0 => archived_mids.push(amid),
                _ => {
                    archive_failed = true;
                    break;
                }
            }
        }
        if archive_failed {
            continue;
        }
        let new_mid = if plan.active_text.is_empty() {
            None
        } else {
            match send_digest(group, &plan.active_text, &plan.active_items) {
                Some(mid) if mid > 0 => Some(mid),
                _ => continue,
            }
        };
        let wiped = delete_ids(&source_mids);
        for mid in wiped {
            if source_mids.contains(&mid) {
                confirmed.insert(mid);
            }
        }
        if let Some(groups) = result.get_mut("consolidated_groups").and_then(|v| v.as_object_mut()) {
            groups.insert(
                group.into(),
                json!({
                    "new_mid": new_mid,
                    "archived_mids": archived_mids,
                    "active_items": plan.active_items.len(),
                }),
            );
        }
        let archived_n = result.get("archived_cards").and_then(py_int).unwrap_or(0) + archived_mids.len() as i64;
        result.insert("archived_cards".into(), Value::from(archived_n));
    }
    if !confirmed.is_empty() && meta.is_dir() {
        if let Ok(rd) = std::fs::read_dir(meta) {
            for ent in rd.flatten() {
                let name = ent.file_name().to_string_lossy().into_owned();
                let Some(sname) = name.strip_suffix(".tg_msgs") else { continue };
                let kept: Vec<Map<String, Value>> = load_topic_message_records(sname, meta)
                    .into_iter()
                    .filter(|row| !confirmed.contains(&row.get("id").and_then(py_int).unwrap_or(0)))
                    .collect();
                save_topic_message_records(sname, &kept, meta);
            }
        }
    }
    result
}
