//! History record assembly and the static session list.

use std::collections::HashSet;
use std::path::Path;
use std::sync::OnceLock;

use atools_core::duration::format_compact_duration;
use atools_core::labels::label_depth_level;
use regex::Regex;
use serde_json::{Map, Value};

use crate::out::out_println;
use crate::reader::{
    display_model, find_session_name, format_table_clock, format_table_utc,     get_goose_sessions, get_session_meta, load_all_session_names, loose_canonical_sessions,
    match_goose_session_for_arouter, pick_display_name, resolve_session_path, GooseSession,
    LooseSession, ReaderError,
};
use crate::history_role::{
    class_from_records, filter_records_by_role, first_non_empty, role_badge, role_from_records,
};
use crate::storage::primitives::parse_utc_to_epoch;
use crate::storage::transcripts::get_unique_session_files;

#[derive(Debug, Clone)]
pub enum HistoryError {
    Contract(String),
    Ambiguous(String),
}

impl std::fmt::Display for HistoryError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            HistoryError::Contract(m) | HistoryError::Ambiguous(m) => f.write_str(m),
        }
    }
}

impl std::error::Error for HistoryError {}

impl From<ReaderError> for HistoryError {
    fn from(err: ReaderError) -> Self {
        match err {
            ReaderError::Contract(m) => HistoryError::Contract(m),
            ReaderError::Ambiguous(m) => HistoryError::Ambiguous(m),
        }
    }
}

#[derive(Clone, Debug)]
pub struct HistoryRecord {
    pub idx: usize,
    pub uuid: String,
    pub full_id: String,
    pub canonical_id: String,
    pub engine_session_id: String,
    pub name: String,
    pub label: String,
    pub session: String,
    pub clock: String,
    pub date: String,
    pub model: String,
    pub tier: String,
    pub duration: String,
    pub elapsed: String,
    pub until: String,
    pub finished: String,
    pub query: String,
    pub engine: String,
    pub status: String,
    pub owner_user: String,
    pub role: String,
    pub execution_class: String,
}

fn goose_full_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^20\d{6}_\d+$").expect("valid goose id regex"))
}

fn goose_disp_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^\d{4}(\d{4}_\d+)$").expect("valid goose display regex"))
}

fn iso_ms(s: &str) -> Option<i64> {
    if s.trim().is_empty() {
        return None;
    }
    let secs = parse_utc_to_epoch(Some(&Value::String(s.to_string())))?;
    Some((secs * 1000.0).round() as i64)
}

fn finished_cell(clock: &str, date: &str) -> String {
    let parts: Vec<&str> = [clock, date].into_iter().filter(|s| !s.is_empty() && *s != "N/A").collect();
    if parts.is_empty() { "—".into() } else { parts.join(" ") }
}

fn chars_take(s: &str, n: usize) -> String {
    s.chars().take(n).collect()
}

fn fit(s: &str, width: usize) -> String {
    let t = chars_take(s, width);
    format!("{t:<width$}")
}

fn first_user_query(path: &Path) -> String {
    crate::reader::list_meta::list_first_user_query(path)
}

fn label_and_tier(session_name: &str, records: &[Map<String, Value>]) -> (String, String) {
    let mut label = session_name.trim().to_string();
    let mut tier = String::new();
    for rec in records {
        let sess = rec.get("session").and_then(|v| v.as_str()).unwrap_or("");
        let lab = rec.get("label").and_then(|v| v.as_str()).unwrap_or("");
        if !session_name.is_empty() && (session_name == sess || session_name == lab) {
            label = if !lab.is_empty() { lab.to_string() } else if !sess.is_empty() { sess.to_string() } else { label };
            tier = rec.get("tier").and_then(|v| v.as_str()).unwrap_or("").to_string();
            break;
        }
    }
    let shown = if tier.is_empty() { "—".to_string() } else { tier };
    if label.is_empty() { ("—".into(), shown) } else { (label, shown) }
}

fn blank_record() -> HistoryRecord {
    HistoryRecord {
        idx: 0,
        uuid: String::new(),
        full_id: String::new(),
        canonical_id: String::new(),
        engine_session_id: String::new(),
        name: String::new(),
        label: String::new(),
        session: String::new(),
        clock: String::new(),
        date: String::new(),
        model: String::new(),
        tier: String::new(),
        duration: String::new(),
        elapsed: String::new(),
        until: String::new(),
        finished: String::new(),
        query: String::new(),
        engine: String::new(),
        status: String::new(),
        owner_user: String::new(),
        role: String::new(),
        execution_class: String::new(),
    }
}

fn from_canonical(
    cmeta: &LooseSession,
    records: &[Map<String, Value>],
    goose_main: &[GooseSession],
) -> (i64, HistoryRecord) {
    let mut query = cmeta.prompt.trim().to_string();
    let tpath = cmeta.dir.join("transcript.jsonl");
    if query.is_empty() && tpath.is_file() {
        query = first_user_query(&tpath);
    }
    let mut title = if cmeta.name.is_empty() { cmeta.label.clone() } else { cmeta.name.clone() };
    let c_ms = iso_ms(&cmeta.created_at).unwrap_or(0);
    let mut ended_ms = iso_ms(&cmeta.updated_at).unwrap_or(c_ms);
    let delta_ms = (ended_ms as i128) - (c_ms as i128);
    let mut dur = if delta_ms >= 0 && c_ms > 0 {
        format_compact_duration((delta_ms as f64) / 1000.0)
    } else {
        "0s".into()
    };
    if cmeta.engine.eq_ignore_ascii_case("goose") && !cmeta.native_id.is_empty() {
        let g = match_goose_session_for_arouter(&cmeta.native_id, true, None, Some(records), Some(goose_main), true)
            .ok()
            .flatten()
            .or_else(|| {
                match_goose_session_for_arouter(&cmeta.id, true, None, Some(records), Some(goose_main), true)
                    .ok()
                    .flatten()
            });
        if let Some(g) = g {
            if query.is_empty() || query == "N/A" {
                query = if g.first_query.is_empty() { query } else { g.first_query };
            }
            if let Some(ms) = g.updated_ms {
                if ms != 0 {
                    ended_ms = ms;
                }
            }
            if !g.duration.is_empty() && g.duration != "0s" {
                dur = g.duration;
            }
            if !g.name.is_empty() {
                title = g.name;
            }
        }
    }
    if query.is_empty() {
        query = format!("[{} · {}]", cmeta.status, cmeta.transcript_state);
    }
    let clock = if ended_ms != 0 { format_table_clock(Some(ended_ms)) } else { "N/A".into() };
    let date = if ended_ms != 0 { format_table_utc(Some(ended_ms)) } else { "N/A".into() };
    let mut rec = blank_record();
    rec.uuid = chars_take(&cmeta.id, 8);
    rec.full_id = cmeta.id.clone();
    rec.canonical_id = cmeta.id.clone();
    rec.engine_session_id = cmeta.native_id.clone();
    rec.name = title;
    rec.label = cmeta.label.clone();
    rec.session = cmeta.label.clone();
    rec.clock = clock.clone();
    rec.date = date.clone();
    rec.model = display_model(&cmeta.model);
    rec.tier = cmeta.tier.clone();
    rec.duration = dur.clone();
    rec.elapsed = dur;
    rec.finished = finished_cell(&clock, &date);
    rec.query = query;
    rec.engine = cmeta.engine.to_lowercase();
    rec.status = cmeta.status.clone();
    rec.role = first_non_empty(
        &cmeta.role,
        role_from_records(records, &[&cmeta.id, &cmeta.label, &cmeta.native_id]),
    );
    rec.execution_class = first_non_empty(
        &cmeta.execution_class,
        class_from_records(records, &[&cmeta.id, &cmeta.label, &cmeta.native_id]),
    );
    (ended_ms, rec)
}

pub fn get_all_history_records(limit: Option<usize>, strict: bool) -> Result<Vec<HistoryRecord>, HistoryError> {
    let records = load_all_session_names();
    let goose_main = get_goose_sessions(true);
    let mut combined: Vec<(i64, HistoryRecord)> = Vec::new();
    let mut seen_canonical = HashSet::new();
    let mut seen_native = HashSet::new();

    for cmeta in loose_canonical_sessions() {
        if cmeta.id.is_empty() || !seen_canonical.insert(cmeta.id.clone()) {
            continue;
        }
        if !cmeta.native_id.is_empty() {
            seen_native.insert(cmeta.native_id.clone());
        }
        combined.push(from_canonical(&cmeta, &records, &goose_main));
    }

    for p in get_unique_session_files() {
        let full_id = p.parent().and_then(|d| d.file_name()).map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
        if seen_canonical.contains(&full_id) || seen_native.contains(&full_id) {
            continue;
        }
        seen_native.insert(full_id.clone());
        let uid = chars_take(&full_id, 8);
        let mut meta = get_session_meta(&uid);
        crate::reader::enrich_meta_from_transcript(&mut meta, &p.to_string_lossy());
        let ended = meta.get("updated_ms").and_then(|v| v.as_i64()).or_else(|| meta.get("created_ms").and_then(|v| v.as_i64())).unwrap_or(0);
        let query = first_user_query(&p);
        let query = if query.is_empty() { "N/A".into() } else { query };
        let session_name = match find_session_name(&meta, &query, &records) {
            Ok(s) => s,
            Err(err) => {
                if strict { return Err(err.into()); }
                String::new()
            }
        };
        let (label_disp, tier_disp) = label_and_tier(&session_name, &records);
        let clock = if ended != 0 { format_table_clock(Some(ended)) } else { "N/A".into() };
        let date = if ended != 0 { format_table_utc(Some(ended)) } else { "N/A".into() };
        let path_s = p.to_string_lossy().replace('\\', "/");
        let engine = records.iter().find_map(|r| {
            if r.get("session").and_then(|v| v.as_str()) != Some(session_name.as_str()) {
                return None;
            }
            let eng = r.get("engine").and_then(|v| v.as_str()).unwrap_or("").trim();
            if eng.is_empty() { None } else { Some(eng.to_string()) }
        }).unwrap_or_else(|| if path_s.contains("/.cursor/") { "cursor".into() } else { "grok".into() });
        let mut rec = blank_record();
        rec.uuid = uid;
        rec.name = pick_display_name(&session_name, &meta, &full_id);
        rec.role = role_from_records(&records, &[&full_id, &session_name, &label_disp]);
        rec.execution_class = class_from_records(&records, &[&full_id, &session_name, &label_disp]);
        rec.label = label_disp;
        rec.full_id = full_id;
        rec.clock = clock.clone();
        rec.date = date.clone();
        rec.model = display_model(meta.get("model").and_then(|v| v.as_str()).unwrap_or("-"));
        rec.tier = tier_disp;
        rec.duration = meta.get("duration").and_then(|v| v.as_str()).unwrap_or("-").to_string();
        rec.elapsed = rec.duration.clone();
        rec.finished = finished_cell(&clock, &date);
        rec.query = query;
        rec.engine = engine;
        combined.push((ended, rec));
    }

    for g in &goose_main {
        if seen_canonical.contains(&g.id) || seen_native.contains(&g.id) {
            continue;
        }
        seen_native.insert(g.id.clone());
        let ended = g.updated_ms.or(g.created_ms).unwrap_or(0);
        let query = if g.first_query.is_empty() { "N/A".into() } else { g.first_query.clone() };
        let mut stub = Map::new();
        if let Some(ms) = g.created_ms {
            stub.insert("created_ms".into(), Value::from(ms));
        }
        stub.insert("title".into(), Value::String(g.name.clone()));
        stub.insert("id".into(), Value::String(g.id.clone()));
        let direct: Vec<String> = records.iter().filter_map(|r| {
            let lab = r.get("label").or_else(|| r.get("session")).and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
            if !g.name.is_empty() && lab == g.name { Some(lab) } else { None }
        }).collect();
        let session_name = if direct.len() == 1 {
            direct[0].clone()
        } else {
            match find_session_name(&stub, &query, &records) {
                Ok(s) => s,
                Err(err) => {
                    if strict { return Err(err.into()); }
                    String::new()
                }
            }
        };
        let (label_disp, mut tier_disp) = label_and_tier(&session_name, &records);
        if tier_disp == "—" {
            tier_disp = "cheap".into();
        }
        let clock = if ended != 0 { format_table_clock(Some(ended)) } else { "N/A".into() };
        let date = if ended != 0 { format_table_utc(Some(ended)) } else { "N/A".into() };
        let mut rec = blank_record();
        rec.uuid = g.id.clone();
        rec.name = pick_display_name(&session_name, &stub, &g.id);
        rec.role = role_from_records(&records, &[&g.id, &session_name, &label_disp]);
        rec.execution_class = class_from_records(&records, &[&g.id, &session_name, &label_disp]);
        rec.label = label_disp;
        rec.full_id = g.id.clone();
        rec.clock = clock.clone();
        rec.date = date.clone();
        rec.model = display_model(&g.model);
        rec.tier = tier_disp;
        rec.duration = if g.duration.is_empty() { "-".into() } else { g.duration.clone() };
        rec.elapsed = rec.duration.clone();
        rec.finished = finished_cell(&clock, &date);
        rec.query = query;
        rec.engine = "goose".into();
        combined.push((ended, rec));
    }

    if crate::multi_uid::multi_uid_enabled() {
        for (dir, owner) in crate::multi_uid::session_meta_dirs() {
            for raw in crate::multi_uid::load_json_records(&dir, &owner) {
                let cid = raw.get("id").or_else(|| raw.get("session")).or_else(|| raw.get("label")).and_then(|v| v.as_str()).unwrap_or("").to_string();
                if cid.is_empty() || seen_canonical.contains(&cid) || seen_native.contains(&cid) {
                    continue;
                }
                seen_canonical.insert(cid.clone());
                let mut rec = blank_record();
                rec.uuid = chars_take(&cid, 8);
                rec.full_id = cid.clone();
                rec.name = raw.get("name").and_then(|v| v.as_str()).unwrap_or(&cid).to_string();
                rec.label = raw.get("label").or_else(|| raw.get("session")).and_then(|v| v.as_str()).unwrap_or("—").to_string();
                rec.session = raw.get("session").and_then(|v| v.as_str()).unwrap_or(&cid).to_string();
                rec.model = display_model(raw.get("model").and_then(|v| v.as_str()).unwrap_or("-"));
                rec.tier = raw.get("tier").and_then(|v| v.as_str()).unwrap_or("—").to_string();
                rec.engine = raw.get("engine").and_then(|v| v.as_str()).unwrap_or("grok").to_string();
                rec.query = raw.get("prompt").and_then(|v| v.as_str()).unwrap_or("N/A").to_string();
                rec.status = raw.get("status").and_then(|v| v.as_str()).unwrap_or("recorded").to_string();
                rec.owner_user = raw.get("owner_user").and_then(|v| v.as_str()).unwrap_or(&owner).to_string();
                rec.role = raw.get("role").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
                rec.execution_class = raw.get("execution_class").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
                combined.push((0, rec));
            }
        }
    }

    combined.sort_by_key(|a| std::cmp::Reverse(a.0));
    if let Some(limit) = limit {
        combined.truncate(limit);
    }
    let mut records_out = Vec::new();
    for (idx, (_ts, mut rec)) in combined.into_iter().enumerate() {
        rec.idx = idx + 1;
        records_out.push(rec);
    }
    Ok(records_out)
}

pub fn get_recent_history(limit: usize) -> Result<Vec<HistoryRecord>, HistoryError> {
    get_all_history_records(Some(limit), true)
}

pub fn list_sessions_filtered(role_filter: Option<&str>) {
    let mut records = filter_records_by_role(
        get_all_history_records(None, false).unwrap_or_default(),
        role_filter,
    );
    for (idx, rec) in records.iter_mut().enumerate() {
        rec.idx = idx + 1;
    }
    if records.is_empty() {
        out_println("No agent sessions found.");
        return;
    }
    out_println(&format!("\n{}", "=".repeat(130)));
    out_println(&format!(
        " {} {} {} {} {} {} {} {} {} QUERY",
        fit("#", 4),
        fit("ID", 10),
        fit("NAME", 16),
        fit("LABEL", 14),
        fit("ELAPSED", 8),
        fit("FINISHED", 12),
        fit("ENGINE", 7),
        fit("TIER", 8),
        fit("MODEL", 14),
    ));
    out_println(&"=".repeat(130));
    for r in &records {
        let uid = chars_take(&r.uuid, 16);
        let disp = if goose_full_re().is_match(&uid) {
            goose_disp_re().captures(&uid).and_then(|c| c.get(1)).map(|m| m.as_str().to_string()).unwrap_or_else(|| chars_take(&uid, 8))
        } else {
            chars_take(&uid, 8)
        };
        let id_cell = format!("[{}]", fit(&disp, 8));
        let mut q = if r.query.chars().count() > 38 {
            format!("{}..", chars_take(&r.query, 38))
        } else {
            r.query.clone()
        };
        q.push_str(&role_badge(&r.role));
        let name = if r.name.is_empty() { "-".into() } else { r.name.clone() };
        let label = if r.label.is_empty() { "—".into() } else { r.label.clone() };
        let tier = if r.tier.is_empty() { "—".into() } else { r.tier.clone() };
        let model = if r.model.is_empty() { "-".into() } else { r.model.clone() };
        let eng = if r.engine.is_empty() { "grok".into() } else { r.engine.clone() };
        let owner_bit = if crate::multi_uid::should_show_owner(&r.owner_user) { format!(" @{}", r.owner_user) } else { String::new() };
        out_println(&format!(
            " {} {} {} {} {} {} {} {} {} {}{}",
            fit(&r.idx.to_string(), 4),
            fit(&id_cell, 10),
            fit(&name, 16),
            fit(&label, 14),
            fit(&r.duration, 8),
            fit(&r.finished, 12),
            fit(&eng, 7),
            fit(&chars_take(&tier, 10), 8),
            fit(&model, 14),
            q,
            owner_bit
        ));
    }
    out_println(&"=".repeat(130));
    out_println("💡 Run 'asessions <id|label|#>' to view full execution transcript.");
    out_println("💡 Run 'asessions <id|label|#> --summary' for metadata and token economics.");
    out_println("💡 Run 'asessions rm <id|label|#...>' to delete test sessions.");
    out_println("");
}

pub fn explorer_record_label(rec: &HistoryRecord) -> String {
    for val in [&rec.label, &rec.session] {
        let val = val.trim();
        if !val.is_empty() && val != "—" && val != "-" && val != "N/A" {
            return val.to_string();
        }
    }
    String::new()
}

pub fn explorer_depth_level(rec: &HistoryRecord) -> Option<u32> {
    label_depth_level(&explorer_record_label(rec))
}

pub fn explorer_is_sub_depth(rec: &HistoryRecord) -> bool {
    if rec.role.trim().eq_ignore_ascii_case("subworker") {
        return true;
    }
    if rec.execution_class.trim().eq_ignore_ascii_case("L2") {
        return true;
    }
    matches!(explorer_depth_level(rec), Some(level) if level >= 2)
}

pub fn explorer_is_main_depth(rec: &HistoryRecord) -> bool {
    !explorer_is_sub_depth(rec)
}

pub fn filter_explorer_records(records: &[HistoryRecord], mode: &str) -> Vec<HistoryRecord> {
    match mode {
        "sub" => records.iter().filter(|r| explorer_is_sub_depth(r)).cloned().collect(),
        "all" => records.to_vec(),
        _ => records.iter().filter(|r| explorer_is_main_depth(r)).cloned().collect(),
    }
}

pub fn take_recent_main_history(records: &[HistoryRecord], active_keys: &HashSet<String>, limit: Option<usize>) -> Vec<HistoryRecord> {
    let mut recent = Vec::new();
    for r in records {
        let uid8 = chars_take(&if r.uuid.is_empty() { r.full_id.clone() } else { r.uuid.clone() }, 8).to_lowercase();
        let cid8 = chars_take(&r.canonical_id, 8).to_lowercase();
        let eng8 = chars_take(&r.engine_session_id, 8).to_lowercase();
        let lbl = r.label.clone().if_empty_session(&r.session).trim().to_lowercase();
        let hit = (!uid8.is_empty() && active_keys.contains(&uid8))
            || (!cid8.is_empty() && active_keys.contains(&cid8))
            || (!eng8.is_empty() && active_keys.contains(&eng8))
            || (!lbl.is_empty() && active_keys.contains(&lbl));
        if hit || !explorer_is_main_depth(r) {
            continue;
        }
        recent.push(r.clone());
        if let Some(limit) = limit {
            if recent.len() >= limit {
                break;
            }
        }
    }
    recent
}

trait LabelFallback {
    fn if_empty_session(&self, session: &str) -> String;
}

impl LabelFallback for String {
    fn if_empty_session(&self, session: &str) -> String {
        let v = if self.trim().is_empty() { session } else { self };
        v.to_string()
    }
}

fn short_row_index(s: &str) -> Option<usize> {
    let s = s.trim();
    if s.is_empty() || s.len() > 4 || !s.chars().all(|c| c.is_ascii_digit()) {
        return None;
    }
    let n: usize = s.parse().ok()?;
    if n == 0 {
        None
    } else {
        Some(n)
    }
}

fn history_row<'a>(records: &'a [HistoryRecord], target: &str) -> Option<&'a HistoryRecord> {
    let row = short_row_index(target)?;
    records.iter().find(|rec| rec.idx == row)
}

pub fn resolve_for_show(target: &str, name_only: bool) -> Result<Option<(String, String)>, HistoryError> {
    if !name_only {
        if let Some(hit) = resolve_session_path(target, false)? {
            return Ok(Some(hit));
        }
        if short_row_index(target).is_some() {
            let recs = get_all_history_records(None, false)?;
            if let Some(r) = history_row(&recs, target) {
                if !r.canonical_id.is_empty() {
                    if let Some(hit) = resolve_session_path(&r.canonical_id, false)? {
                        return Ok(Some(hit));
                    }
                }
                if !r.full_id.is_empty() {
                    return Ok(resolve_session_path(&r.full_id, false)?);
                }
            }
        }
        return Ok(None);
    }
    Ok(resolve_session_path(target, name_only)?)
}

#[cfg(test)]
#[path = "history_tests.rs"]
mod tests;
