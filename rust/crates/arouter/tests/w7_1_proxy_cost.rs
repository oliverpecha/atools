//! W7-1b regression: proxy body limits, google flex wire, hermetic session cost.

use std::fs;
use std::io::Cursor;
use std::path::Path;
use std::process::Command;
use std::sync::{Mutex, MutexGuard, OnceLock};

use arouter::llm_proxy::forward::curl_scratch_modes;
use arouter::llm_proxy::inbound::{read_inbound, InboundError, MAX_BODY_BYTES};
use arouter::llm_proxy::server::unknown_route_body;
use arouter::llm_proxy::{
    default_runtime, maybe_inject_thinking, resolve_route, sanitize_idle_timeout, sanitize_upstream_timeout,
};
use arouter::session_cost_report::{
    analyze_goose_session, analyze_messages, default_catalog, default_db, format_pricing_header, lookup_goose_rate,
    parse_cost_query, render_turn_table, resolve_session_id, TurnInput,
};

fn env_lock() -> MutexGuard<'static, ()> {
    static LOCK: OnceLock<Mutex<()>> = OnceLock::new();
    LOCK.get_or_init(|| Mutex::new(())).lock().unwrap_or_else(|e| e.into_inner())
}

struct EnvGuard {
    _lock: MutexGuard<'static, ()>,
    saved: Vec<(&'static str, Option<String>)>,
}

impl EnvGuard {
    fn new(keys: &[&'static str]) -> Self {
        let saved = keys.iter().map(|k| (*k, std::env::var(k).ok())).collect();
        Self { _lock: env_lock(), saved }
    }
}

impl Drop for EnvGuard {
    fn drop(&mut self) {
        for (k, v) in &self.saved {
            match v {
                Some(val) => std::env::set_var(k, val),
                None => std::env::remove_var(k),
            }
        }
    }
}

#[test]
fn scratch_dir_is_private_and_body_is_owner_only() {
    let (dir_mode, file_mode) = curl_scratch_modes(br#"{"prompt":"secret"}"#).expect("scratch");
    assert_eq!(dir_mode, 0o700);
    assert_eq!(file_mode, 0o600);
}

#[test]
fn inbound_caps_chunked_bodies_and_drops_short_reads() {
    assert_eq!(MAX_BODY_BYTES, 32 * 1024 * 1024);
    let huge = b"POST /v1/chat HTTP/1.1\r\nContent-Length: 33554433\r\n\r\n";
    assert_eq!(read_inbound(&mut Cursor::new(&huge[..])).unwrap_err(), InboundError::TooLarge);
    let short = b"POST /v1/chat HTTP/1.1\r\nContent-Length: 8\r\n\r\nabc";
    assert_eq!(read_inbound(&mut Cursor::new(&short[..])).unwrap_err(), InboundError::Closed);
    let chunked = b"POST /gemini/v1 HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n4\r\nwxyz\r\n0\r\n\r\n";
    let req = read_inbound(&mut Cursor::new(&chunked[..])).expect("chunked");
    assert_eq!(req.body, b"wxyz");
    assert_eq!(req.path, "/gemini/v1");
    let bad = b"POST /v1 HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\n";
    assert_eq!(read_inbound(&mut Cursor::new(&bad[..])).unwrap_err(), InboundError::BadRequest);
}

#[test]
fn unknown_route_json_escapes_path() {
    let text = String::from_utf8(unknown_route_body("say \"hi\"")).expect("utf8");
    assert!(text.contains("say \\\"hi\\\""), "{text}");
    assert!(text.starts_with('{') && text.trim_end().ends_with('}'));
}

#[test]
fn google_flex_injects_tier_and_thinking_and_routes_gemini() {
    let _guard = EnvGuard::new(&[
        "GOOGLE_HOST",
        "LLM_PROXY_GOOGLE_FLEX_UPSTREAM",
        "LLM_PROXY_UPSTREAM_TIMEOUT",
        "NIM_PROXY_UPSTREAM_TIMEOUT",
        "LLM_PROXY_STREAM_IDLE_TIMEOUT",
    ]);
    std::env::remove_var("LLM_PROXY_GOOGLE_FLEX_UPSTREAM");
    std::env::set_var("GOOGLE_HOST", "https://flex.example.test");
    std::env::set_var("LLM_PROXY_UPSTREAM_TIMEOUT", "1e20");
    std::env::set_var("LLM_PROXY_STREAM_IDLE_TIMEOUT", "inf");
    let rt = default_runtime();
    assert_eq!(rt.upstreams["google_flex"].base_url, "https://flex.example.test");
    assert_eq!(rt.upstreams["gemini_flex"].base_url, "https://flex.example.test");
    assert_eq!(rt.upstream_timeout, 86_400.0);
    assert_eq!(rt.stream_idle_timeout, 180.0);
    assert_eq!(sanitize_upstream_timeout(f64::INFINITY), 300.0);
    assert_eq!(sanitize_idle_timeout(f64::NAN), 180.0);
    assert_eq!(sanitize_idle_timeout(-4.0), 0.0);

    std::env::set_var("GOOGLE_HOST", "http://127.0.0.1:18432/google_flex/effort/low");
    let local = default_runtime();
    assert!(local.upstreams["google_flex"].base_url.contains("generativelanguage.googleapis.com"));

    let (up, path, effort) = resolve_route("/gemini/effort/high/v1beta/models/gemini-3-flex:generateContent", &rt.upstreams);
    assert_eq!(up.expect("gemini alias").name, "google_flex");
    assert_eq!(effort, "high");
    assert!(path.contains("/models/gemini-3-flex:generateContent"));

    let (body, model, injected) = maybe_inject_thinking(
        br#"{"generationConfig":{}}"#,
        "/v1beta/models/gemini-3-flex:generateContent",
        "google_native_flex",
        "low",
    );
    let text = String::from_utf8(body).expect("utf8 body");
    assert!(text.contains("\"serviceTier\":\"flex\""), "{text}");
    assert!(text.contains("\"thinkingLevel\":\"low\""), "{text}");
    assert_eq!(model, "gemini-3");
    assert_eq!(injected, "low");
}

#[test]
fn session_cost_is_hermetic_and_labels_flex_roi() {
    let _guard = EnvGuard::new(&["HOME", "XDG_DATA_HOME", "GOOSE_SESSIONS_DB", "GOOSE_MODEL_CATALOG"]);
    let home = std::env::temp_dir().join(format!("w7-cost-home-{}", std::process::id()));
    let _ = fs::remove_dir_all(&home);
    fs::create_dir_all(&home).expect("home");
    std::env::remove_var("XDG_DATA_HOME");
    std::env::remove_var("GOOSE_SESSIONS_DB");
    std::env::remove_var("GOOSE_MODEL_CATALOG");
    std::env::set_var("HOME", &home);
    assert_eq!(default_db(), home.join(".local/share/goose/sessions/sessions.db"));
    assert_eq!(default_catalog(), home.join(".local/share/goose/model_catalog/models_dev_api.json"));
    let xdg = home.join("xdg");
    std::env::set_var("XDG_DATA_HOME", &xdg);
    assert_eq!(default_db(), xdg.join("goose/sessions/sessions.db"));
    let explicit = home.join("explicit.db");
    std::env::set_var("GOOSE_SESSIONS_DB", &explicit);
    assert_eq!(default_db(), explicit);

    let work = home.join("work");
    let other = home.join("other");
    fs::create_dir_all(&work).expect("work");
    fs::create_dir_all(&other).expect("other");
    let db = home.join("sessions.db");
    let cat = home.join("cat.json");
    fs::write(
        &cat,
        r#"{"gemini":{"models":{"gemini-3":{"cost":{"input":9,"output":9,"cache_read":9}}}},"google":{"models":{"gemini-3":{"cost":{"input":2,"output":8,"cache_read":0.5}}}}}"#,
    )
    .expect("cat");
    seed_db(&db, &work);
    let rate = lookup_goose_rate("gemini", "gemini-3-flex", &cat).expect("rate");
    assert_eq!(rate["prompt"].as_f64(), Some(1.0));
    assert_eq!(rate["model"].as_str(), Some("gemini-3"));
    assert!(format_pricing_header("gemini:gemini-3-flex", &cat).contains("50% Flex"));
    assert!(format_pricing_header("gemini:gemini-3-flex", &cat).contains("$1/M in"));

    let rep = analyze_goose_session("new", "gemini:gemini-3-flex", &db, &cat).expect("analyze");
    assert_eq!(rep["rate"]["prompt"].as_f64(), Some(1.0));
    let query = parse_cost_query(&[
        "report".into(),
        format!("--db-path={}", db.display()),
        "--since-epoch=1577836800".into(),
        format!("--cwd={}", work.display()),
        "--model=gemini:gemini-3-flex".into(),
    ]);
    assert_eq!(query.since_epoch, 1_577_836_800.0);
    assert_eq!(query.cwd, work.display().to_string());
    assert_eq!(query.db_path, db);
    assert_eq!(resolve_session_id(&query).as_deref(), Some("new"));
    let skipped = parse_cost_query(&[
        "report".into(),
        format!("--db-path={}", db.display()),
        "--since-epoch=9999999999".into(),
        format!("--cwd={}", work.display()),
    ]);
    assert!(resolve_session_id(&skipped).is_none());
    let wrong_cwd = parse_cost_query(&[
        "report".into(),
        format!("--db-path={}", db.display()),
        format!("--cwd={}", other.display()),
    ]);
    assert!(resolve_session_id(&wrong_cwd).is_none());

    let saved = render_turn_table(&rep);
    assert!(saved.contains("SAVED"), "{saved}");
    let loss_rows = vec![TurnInput {
        content_json: "[]".into(),
        metadata_json: r#"{"usage":{"inputTokens":10,"cacheReadTokens":0,"outputTokens":1}}"#.into(),
    }];
    let loss = analyze_messages("s", "google_flex", "gemini-3-flex", Some(80.0), (10, 1, 0), &loss_rows, &cat);
    let loss_table = render_turn_table(&loss);
    assert!(loss_table.contains("LOSS"), "{loss_table}");
    let _ = fs::remove_dir_all(&home);
}

fn seed_db(path: &Path, cwd: &Path) {
    let cwd_json = cwd.display().to_string().replace('\\', "\\\\").replace('"', "\\\"");
    let spec = format!(
        r#"[{{"id":"old","cwd":"/tmp/w7-cost-missing-old","created":"2000-01-01 00:00:00"}},{{"id":"new","cwd":"{cwd_json}","created":"2099-01-01 00:00:00"}}]"#
    );
    let status = Command::new("python3")
        .arg("-c")
        .arg(
            r#"
import json, sqlite3, sys
path, rows = sys.argv[1], json.loads(sys.argv[2])
con = sqlite3.connect(path)
con.executescript("""
CREATE TABLE sessions (
  id TEXT PRIMARY KEY,
  provider_name TEXT,
  accumulated_input_tokens INTEGER,
  accumulated_output_tokens INTEGER,
  accumulated_cache_read_tokens INTEGER,
  accumulated_cost REAL,
  model_config_json TEXT,
  working_dir TEXT,
  created_at TEXT
);
CREATE TABLE messages (
  id INTEGER PRIMARY KEY,
  session_id TEXT,
  role TEXT,
  content_json TEXT,
  metadata_json TEXT
);
""")
for i, row in enumerate(rows, 1):
    con.execute(
        "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?)",
        (row["id"], "gemini", 100, 10, 40, None, '{"model_name":"gemini-3-flex"}', row["cwd"], row["created"]),
    )
    con.execute(
        "INSERT INTO messages VALUES (?,?,?,?,?)",
        (i, row["id"], "assistant", "[]", '{"usage":{"inputTokens":1000,"cacheReadTokens":400,"outputTokens":10}}'),
    )
con.commit()
"#,
        )
        .arg(path)
        .arg(spec)
        .status()
        .expect("python3 sqlite seed");
    assert!(status.success(), "seed failed");
}
