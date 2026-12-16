//! Goose session name/id matching.

use std::path::{Path, PathBuf};

use rusqlite::Connection;
use serde_json::{Map, Value};

use super::goose::{
    build_session, get_goose_sessions, get_goose_sessions_from_db, goose_db_path, map_str, pod_label_re,
    query_maps, GooseSession, RawMsg, RawSession,
};
use super::meta::{load_all_session_names, parse_record_start_time};
use super::ReaderError;
use crate::storage::transcripts::open_sqlite_readonly;

fn records_match(records: &[Map<String, Value>], clean: &str) -> Vec<Map<String, Value>> {
    records
        .iter()
        .filter(|r| {
            ["id", "session", "label", "name", "engine_session_id", "chat_id"].iter().any(|f| {
                r.get(*f).and_then(|v| v.as_str()) == Some(clean)
            })
        })
        .cloned()
        .collect()
}

fn dedupe_recs(matching: Vec<Map<String, Value>>, clean: &str) -> Result<Vec<Map<String, Value>>, ReaderError> {
    if matching.len() <= 1 {
        return Ok(matching);
    }
    let mut deduped = Vec::new();
    let mut seen = std::collections::HashSet::new();
    for r in matching {
        let k = r
            .get("id")
            .or_else(|| r.get("engine_session_id"))
            .or_else(|| r.get("chat_id"))
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        if !k.is_empty() && !seen.insert(k) {
            continue;
        }
        deduped.push(r);
    }
    if deduped.len() > 1 {
        let bound: Vec<_> = deduped
            .iter()
            .filter(|r| {
                r.get("id").and_then(|v| v.as_str()).is_some_and(|s| !s.is_empty())
                    || r.get("engine_session_id").and_then(|v| v.as_str()).is_some_and(|s| !s.is_empty())
            })
            .cloned()
            .collect();
        if bound.len() == 1 {
            deduped = bound;
        }
    }
    if deduped.len() > 1 {
        return Err(ReaderError::Ambiguous(format!(
            "Ambiguous Goose session target '{clean}' matches {} records",
            deduped.len()
        )));
    }
    Ok(deduped)
}

enum Fetch {
    FallThrough,
    Done(Box<Option<GooseSession>>),
}

fn fetch_single(dbp: &Path, clean: &str, rec: Option<&Map<String, Value>>, strict: bool) -> Result<Fetch, ReaderError> {
    if !dbp.is_file() {
        return Ok(Fetch::FallThrough);
    }
    let Ok(conn) = open_sqlite_readonly(dbp) else {
        return Ok(Fetch::FallThrough);
    };
    let cl = clean.to_lowercase();
    let mut id_keys = vec![cl.clone()];
    if let Some(rest) = cl.strip_prefix("none-") {
        id_keys.push(rest.to_string());
    }
    let placeholders = vec!["?"; id_keys.len()].join(",");
    let sql = format!(
        "SELECT * FROM sessions WHERE session_type = 'user' AND lower(id) IN ({placeholders}) ORDER BY updated_at DESC, created_at DESC"
    );
    let params: Vec<&dyn rusqlite::ToSql> = id_keys.iter().map(|s| s as &dyn rusqlite::ToSql).collect();
    let id_rows = query_maps(&conn, &sql, &params);
    if id_rows.len() == 1 {
        return Ok(Fetch::Done(Box::new(Some(load_one(&conn, &id_rows[0])))));
    }
    let name_rows = query_maps(
        &conn,
        "SELECT * FROM sessions WHERE session_type = 'user' AND lower(name) = ? ORDER BY updated_at DESC, created_at DESC",
        &[&cl],
    );
    if name_rows.len() > 1 {
        return Err(ReaderError::Ambiguous(format!(
            "Ambiguous Goose session name '{clean}' matches {} sessions in SQLite",
            name_rows.len()
        )));
    }
    if name_rows.len() == 1 && !strict {
        return Ok(Fetch::Done(Box::new(Some(load_one(&conn, &name_rows[0])))));
    }
    if let Some(rec) = rec {
        let cid = ["engine_session_id", "chat_id", "resumed_from", "session_id"]
            .iter()
            .find_map(|k| rec.get(*k).and_then(|v| v.as_str()))
            .unwrap_or("")
            .trim()
            .to_string();
        if !cid.is_empty() && cid != clean {
            let cid_l = cid.to_lowercase();
            let cid_rows = query_maps(
                &conn,
                "SELECT * FROM sessions WHERE session_type = 'user' AND (lower(id) = ? OR lower(name) = ?) ORDER BY updated_at DESC, created_at DESC LIMIT 1",
                &[&cid_l, &cid_l],
            );
            if let Some(row) = cid_rows.first() {
                return Ok(Fetch::Done(Box::new(Some(load_one(&conn, row)))));
            }
        }
        let rec_uuid = rec.get("id").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
        if !rec_uuid.is_empty() {
            let ru = rec_uuid.to_lowercase();
            let uuid_rows = query_maps(
                &conn,
                "SELECT * FROM sessions WHERE session_type = 'user' AND (lower(name) = ? OR lower(id) = ?) ORDER BY updated_at DESC, created_at DESC",
                &[&ru, &ru],
            );
            if uuid_rows.len() == 1 {
                return Ok(Fetch::Done(Box::new(Some(load_one(&conn, &uuid_rows[0])))));
            }
        }
        if strict {
            return Ok(Fetch::Done(Box::new(None)));
        }
    }
    if strict {
        return Ok(Fetch::Done(Box::new(None)));
    }
    Ok(Fetch::FallThrough)
}

fn load_one(conn: &Connection, row: &Map<String, Value>) -> GooseSession {
    let sid = map_str(row, "id");
    let msg_rows = query_maps(
        conn,
        "SELECT session_id, role, content_json, metadata_json, created_timestamp FROM messages WHERE session_id = ? ORDER BY id ASC",
        &[&sid],
    );
    let msgs: Vec<RawMsg> = msg_rows
        .iter()
        .map(|m| RawMsg {
            _session_id: map_str(m, "session_id"),
            role: map_str(m, "role"),
            content_json: map_str(m, "content_json"),
            metadata_json: map_str(m, "metadata_json"),
        })
        .collect();
    build_session(&RawSession { map: row.clone() }, &msgs, false, "")
}

pub fn match_goose_session_for_arouter(
    session_name: &str,
    strict: bool,
    db_path: Option<&Path>,
    records: Option<&[Map<String, Value>]>,
    gsessions: Option<&[GooseSession]>,
    light: bool,
) -> Result<Option<GooseSession>, ReaderError> {
    let mut clean = session_name.trim().to_string();
    if let Some(rest) = clean.strip_prefix("goose:") {
        clean = rest.to_string();
    }
    if clean.is_empty() {
        return Ok(None);
    }
    let owned_records;
    let records = if let Some(r) = records {
        r
    } else {
        owned_records = load_all_session_names();
        &owned_records
    };
    let matching = dedupe_recs(records_match(records, &clean), &clean)?;
    let rec = matching.first();

    let mut target_db = db_path.map(|p| p.to_path_buf());
    if target_db.is_none() {
        if let Some(rec) = rec {
            let lbl = rec
                .get("label")
                .or_else(|| rec.get("session"))
                .and_then(|v| v.as_str())
                .unwrap_or("");
            let pod_db = rec
                .get("artifacts")
                .and_then(|v| v.get("pod_db"))
                .and_then(|v| v.as_str())
                .map(|s| s.to_string())
                .filter(|s| !s.is_empty())
                .or_else(|| {
                    if pod_label_re().is_match(lbl) {
                        let root = std::env::var("ATOOLS_PODS_ROOT")
                            .unwrap_or_else(|_| "/var/lib/atools/pods".to_string());
                        Some(format!("{root}/{lbl}/home/.local/share/goose/sessions/sessions.db"))
                    } else {
                        None
                    }
                });
            if let Some(pod) = pod_db {
                let p = PathBuf::from(&pod);
                if p.is_file() {
                    target_db = Some(p);
                }
            }
        }
    }

    if gsessions.is_none() && !light {
        let eff = target_db.clone().unwrap_or_else(goose_db_path);
        if eff.is_file() {
            match fetch_single(&eff, &clean, rec, strict)? {
                Fetch::Done(single) => {
                    let mut single = *single;
                    if let Some(g) = single.as_mut() {
                        if target_db.is_some() {
                            g.db_path = target_db.as_ref().map(|p| p.display().to_string());
                        }
                    }
                    return Ok(single);
                }
                Fetch::FallThrough => {}
            }
        }
    }

    let owned_sessions;
    let sessions: &[GooseSession] = if let Some(db) = target_db.as_ref() {
        owned_sessions = get_goose_sessions_from_db(db, light);
        &owned_sessions
    } else if let Some(g) = gsessions {
        g
    } else {
        owned_sessions = get_goose_sessions(light);
        &owned_sessions
    };
    if sessions.is_empty() {
        return Ok(None);
    }
    let cl = clean.to_lowercase();
    let mut id_matches: Vec<&GooseSession> = sessions.iter().filter(|g| g.id.to_lowercase() == cl).collect();
    if let Some(rest) = cl.strip_prefix("none-") {
        id_matches.extend(sessions.iter().filter(|g| g.id.to_lowercase() == rest));
    }
    if id_matches.len() == 1 {
        let mut g = id_matches[0].clone();
        if let Some(db) = &target_db {
            g.db_path = Some(db.display().to_string());
        }
        return Ok(Some(g));
    }
    let name_matches: Vec<&GooseSession> = sessions.iter().filter(|g| g.name.to_lowercase() == cl).collect();
    if name_matches.len() > 1 {
        return Err(ReaderError::Ambiguous(format!(
            "Ambiguous Goose session name '{clean}' matches {} sessions in SQLite",
            name_matches.len()
        )));
    }
    if name_matches.len() == 1 && !strict {
        let mut g = name_matches[0].clone();
        if let Some(db) = &target_db {
            g.db_path = Some(db.display().to_string());
        }
        return Ok(Some(g));
    }
    if let Some(rec) = rec {
        let cid = ["engine_session_id", "chat_id", "resumed_from", "session_id"]
            .iter()
            .find_map(|k| rec.get(*k).and_then(|v| v.as_str()))
            .unwrap_or("")
            .trim()
            .to_string();
        if !cid.is_empty() && cid != clean {
            let cid_l = cid.to_lowercase();
            if let Some(g) = sessions.iter().find(|g| g.id.to_lowercase() == cid_l || g.name.to_lowercase() == cid_l) {
                let mut g = g.clone();
                if let Some(db) = &target_db {
                    g.db_path = Some(db.display().to_string());
                }
                return Ok(Some(g));
            }
        }
        let rec_uuid = rec.get("id").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
        if !rec_uuid.is_empty() {
            let ru = rec_uuid.to_lowercase();
            let uuid_matches: Vec<_> = sessions
                .iter()
                .filter(|g| g.name.to_lowercase() == ru || g.id.to_lowercase() == ru)
                .collect();
            if uuid_matches.len() == 1 {
                let mut g = uuid_matches[0].clone();
                if let Some(db) = &target_db {
                    g.db_path = Some(db.display().to_string());
                }
                return Ok(Some(g));
            }
        }
        if strict {
            return Ok(None);
        }
        let prompt = rec.get("prompt").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
        let start_time = parse_record_start_time(rec.get("start_time").or_else(|| rec.get("created_at")));
        if !prompt.is_empty() {
            let p30: String = prompt.chars().take(30).collect();
            for g in sessions {
                let fq = &g.first_query;
                if !fq.is_empty() && fq != "N/A" {
                    let f30: String = fq.chars().take(30).collect();
                    if prompt.starts_with(&f30) || fq.starts_with(&p30) {
                        return Ok(Some(g.clone()));
                    }
                }
            }
        }
        if let Some(start_time) = start_time {
            let mut best: Option<&GooseSession> = None;
            let mut best_delta = 300.0_f64;
            for g in sessions {
                if let Some(c_ms) = g.created_ms {
                    let delta = ((c_ms as f64 / 1000.0) - start_time).abs();
                    if delta < best_delta {
                        best_delta = delta;
                        best = Some(g);
                    }
                }
            }
            if let Some(g) = best {
                return Ok(Some(g.clone()));
            }
        }
    }
    Ok(None)
}
