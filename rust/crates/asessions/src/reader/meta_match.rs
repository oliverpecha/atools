//! Legacy session-name matching.

use serde_json::{Map, Value};

use super::meta::{is_synthetic_label, parse_record_start_time};
use super::ReaderError;

fn rec_label(rec: &Map<String, Value>) -> String {
    rec.get("label")
        .or_else(|| rec.get("session"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string()
}

fn unique_label(
    candidates: Vec<&Map<String, Value>>,
    stage: &str,
) -> Result<Option<String>, ReaderError> {
    let mut unique = Vec::new();
    let mut seen = std::collections::HashSet::new();
    if candidates.len() > 1 {
        for c in candidates {
            let lbl = rec_label(c);
            if !lbl.is_empty() && !seen.insert(lbl) {
                continue;
            }
            unique.push(c);
        }
    } else {
        unique = candidates;
    }
    if unique.len() > 1 {
        return Err(ReaderError::Ambiguous(format!(
            "Ambiguous legacy history {stage} match: {} candidate records",
            unique.len()
        )));
    }
    Ok(unique.first().map(|rec| rec_label(rec)).filter(|s| !s.is_empty()))
}

fn seq_id_re() -> &'static regex::Regex {
    static RE: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    RE.get_or_init(|| regex::Regex::new(r"^\d{8}_\d+$").expect("valid seq id regex"))
}

pub fn find_session_name(
    meta: &Map<String, Value>,
    query: &str,
    session_records: &[Map<String, Value>],
) -> Result<String, ReaderError> {
    let created_ms = meta.get("created_ms").and_then(|v| v.as_i64());
    let created_sec = created_ms.map(|ms| ms as f64 / 1000.0);
    let mut ordered: Vec<&Map<String, Value>> = session_records.iter().collect();
    ordered.sort_by_key(|r| usize::from(is_synthetic_label(&rec_label(r))));

    let meta_id = meta
        .get("id")
        .or_else(|| meta.get("chat_id"))
        .or_else(|| meta.get("full_id"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_lowercase();
    if !meta_id.is_empty() {
        let mut id_matches = Vec::new();
        for rec in &ordered {
            let label = rec_label(rec);
            if label.is_empty() {
                continue;
            }
            let is_seq_meta = seq_id_re().is_match(&meta_id);
            let mut matched = false;
            for key in ["engine_session_id", "session_id", "chat_id", "resumed_from", "full_id", "id"] {
                let value = rec
                    .get(key)
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .trim()
                    .to_lowercase();
                if value.is_empty() || value == label.to_lowercase() {
                    continue;
                }
                let is_match = if is_seq_meta || seq_id_re().is_match(&value) {
                    value == meta_id
                } else {
                    value == meta_id
                        || (value.len() >= 8 && meta_id.starts_with(&value))
                        || (meta_id.len() >= 8 && value.starts_with(&meta_id))
                };
                if is_match {
                    matched = true;
                    break;
                }
            }
            if matched {
                id_matches.push(*rec);
            }
        }
        if let Some(label) = unique_label(id_matches, "identifier-prefix")? {
            return Ok(label);
        }
    }

    let clean_query = query.trim();
    if !clean_query.is_empty() && clean_query != "N/A" {
        let mut prompt_matches = Vec::new();
        let q30: String = clean_query.chars().take(30).collect();
        for rec in &ordered {
            let label = rec_label(rec);
            let prompt = rec.get("prompt").and_then(|v| v.as_str()).unwrap_or("").trim();
            if label.is_empty() || prompt.is_empty() {
                continue;
            }
            let p30: String = prompt.chars().take(30).collect();
            if prompt.starts_with(&q30) || clean_query.starts_with(&p30) {
                prompt_matches.push(*rec);
            }
        }
        if let Some(label) = unique_label(prompt_matches, "prompt")? {
            return Ok(label);
        }
    }

    if let Some(created_sec) = created_sec {
        let mut timestamp_matches = Vec::new();
        for rec in &ordered {
            let label = rec_label(rec);
            if label.is_empty() || is_synthetic_label(&label) {
                continue;
            }
            if let Some(start) = parse_record_start_time(rec.get("start_time")) {
                if (start - created_sec).abs() < 300.0 {
                    timestamp_matches.push(*rec);
                }
            }
        }
        if let Some(label) = unique_label(timestamp_matches, "timestamp-proximity")? {
            return Ok(label);
        }
    }
    Ok(String::new())
}
