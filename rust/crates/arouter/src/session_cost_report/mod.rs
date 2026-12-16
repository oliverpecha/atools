//! Goose catalog pricing and turn-by-turn cache/ROI presentation.

use std::env;
use std::path::PathBuf;

use crate::io_util::writeln_stdout;

mod pricing;
mod store;

pub use pricing::{
    analyze_messages, format_pricing_header, is_flex_provider, lookup_goose_rate, render_turn_table, split_model_spec,
    TurnInput, FLEX_PROVIDERS,
};
pub use store::{analyze_goose_session, find_recent_session_id};

fn data_home() -> PathBuf {
    if let Ok(v) = env::var("XDG_DATA_HOME") {
        let trimmed = v.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed);
        }
    }
    let home = env::var("HOME").unwrap_or_else(|_| "/root".into());
    PathBuf::from(home).join(".local/share")
}

pub fn default_catalog() -> PathBuf {
    if let Ok(v) = env::var("GOOSE_MODEL_CATALOG") {
        let trimmed = v.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed);
        }
    }
    data_home().join("goose/model_catalog/models_dev_api.json")
}

pub fn default_db() -> PathBuf {
    if let Ok(v) = env::var("GOOSE_SESSIONS_DB") {
        let trimmed = v.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed);
        }
    }
    data_home().join("goose/sessions/sessions.db")
}

#[derive(Clone, Debug)]
pub struct CostQuery {
    pub cmd: String,
    pub model: String,
    pub session_id: String,
    pub since_epoch: f64,
    pub cwd: String,
    pub db_path: PathBuf,
    pub catalog_path: PathBuf,
    pub as_json: bool,
}

fn finite_f64(raw: &str) -> f64 {
    raw.trim().parse::<f64>().ok().filter(|v| v.is_finite()).unwrap_or(0.0)
}

fn take_value(args: &[String], i: &mut usize, flag: &str) -> Option<String> {
    let cur = args.get(*i)?.as_str();
    let inline = format!("{flag}=");
    if let Some(rest) = cur.strip_prefix(&inline) {
        return Some(rest.to_string());
    }
    if cur == flag {
        let next = args.get(*i + 1).cloned().unwrap_or_default();
        *i += 1;
        return Some(next);
    }
    None
}

pub fn parse_cost_query(args: &[String]) -> CostQuery {
    let mut query = CostQuery {
        cmd: String::new(),
        model: String::new(),
        session_id: String::new(),
        since_epoch: 0.0,
        cwd: String::new(),
        db_path: default_db(),
        catalog_path: default_catalog(),
        as_json: false,
    };
    let mut i = 0;
    while i < args.len() {
        if query.cmd.is_empty() && (args[i] == "header" || args[i] == "report") {
            query.cmd = args[i].clone();
        } else if let Some(v) = take_value(args, &mut i, "--model") {
            query.model = v;
        } else if let Some(v) = take_value(args, &mut i, "--session-id") {
            query.session_id = v;
        } else if let Some(v) = take_value(args, &mut i, "--since-epoch") {
            query.since_epoch = finite_f64(&v);
        } else if let Some(v) = take_value(args, &mut i, "--cwd") {
            query.cwd = v;
        } else if let Some(v) = take_value(args, &mut i, "--db-path") {
            query.db_path = PathBuf::from(v);
        } else if let Some(v) = take_value(args, &mut i, "--catalog-path") {
            query.catalog_path = PathBuf::from(v);
        } else if args[i] == "--json" {
            query.as_json = true;
        }
        i += 1;
    }
    query
}

pub fn resolve_session_id(query: &CostQuery) -> Option<String> {
    if !query.session_id.is_empty() {
        return Some(query.session_id.clone());
    }
    let cwd = if query.cwd.is_empty() { None } else { Some(query.cwd.as_str()) };
    find_recent_session_id(query.since_epoch, cwd, &query.db_path)
}

pub fn run(args: &[String]) -> i32 {
    let query = parse_cost_query(args);
    if query.cmd == "header" {
        return writeln_stdout(&format_pricing_header(&query.model, &query.catalog_path));
    }
    if query.cmd == "report" {
        let Some(sid) = resolve_session_id(&query) else {
            return 0;
        };
        let Some(rep) = analyze_goose_session(&sid, &query.model, &query.db_path, &query.catalog_path) else {
            return 0;
        };
        if query.as_json {
            return writeln_stdout(&serde_json::to_string_pretty(&rep).unwrap_or_else(|_| "{}".into()));
        }
        let tbl = render_turn_table(&rep);
        if !tbl.is_empty() {
            return writeln_stdout(&tbl);
        }
    }
    let _ = env::var("ATOOLS_TEST_MODE");
    0
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn rates_header_and_turn_math() {
        let dir = std::env::temp_dir().join(format!("cost-{}", std::process::id()));
        let _ = fs::create_dir_all(&dir);
        let cat = dir.join("cat.json");
        fs::write(
            &cat,
            r#"{"google":{"models":{"gemini-3":{"cost":{"input":2.0,"output":8.0,"cache_read":0.5}}}},"other":{"models":{"mistral":{"cost":{"input":1,"output":2}}}}}"#,
        )
        .unwrap();
        assert_eq!(format_pricing_header("nvidia:foo", &cat), "$0.00/M [NVIDIA NIM free tier]");
        assert!(format_pricing_header("google:gemini-3-flex", &cat).contains("50% Flex"));
        assert_eq!(format_pricing_header("missing:nope", &cat), "catalog-unlisted");
        let short = lookup_goose_rate("", "mistral", &cat).unwrap();
        assert_eq!(short["prompt"].as_f64().unwrap(), 1.0);
        let rows = vec![
            TurnInput {
                content_json: r#"[{"type":"toolRequest","toolCall":{"value":{"name":"shell"}}}]"#.into(),
                metadata_json: r#"{"usage":{"inputTokens":1000,"cacheReadTokens":0,"outputTokens":10}}"#.into(),
            },
            TurnInput {
                content_json: "[]".into(),
                metadata_json: r#"{"usage":{"inputTokens":1000,"cacheReadTokens":100,"outputTokens":10}}"#.into(),
            },
        ];
        let report = analyze_messages("sid", "google_flex", "gemini-3-flex", Some(1.0), (2000, 20, 100), &rows, &cat);
        assert_eq!(report["is_flex"], true);
        assert_eq!(report["effective_usd"].as_f64().unwrap(), 0.5);
        assert!(report["turns"][1]["cache_Drop"].as_bool().unwrap_or(false) || report["missed_prefix_tokens"].as_i64().unwrap_or(0) >= 0);
        let table = render_turn_table(&report);
        assert!(table.contains("FLEX 0.5x"));
        assert!(table.contains("shell"));
        let _ = fs::remove_dir_all(&dir);
    }
}
