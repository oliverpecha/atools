//! Mid-run AcpEventHub restart: zero dropped frames, Bark alerts, MobileHttpTransport.

use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::os::unix::net::UnixListener;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use acp_exec::events::EventSpoolWriter;
use afleet::acp_hub::{ledger_path, AcpEventHub};
use serde_json::{json, Value};

const RUN_ID: &str = "r_0123456789abcdef";
const TOKEN: &str = "mobile-secret";

fn env_lock() -> std::sync::MutexGuard<'static, ()> {
    static LOCK: Mutex<()> = Mutex::new(());
    LOCK.lock().unwrap_or_else(|e| e.into_inner())
}

struct Restore(Vec<(&'static str, Option<String>)>);

impl Restore {
    fn set(pairs: &[(&'static str, Option<&str>)]) -> Self {
        let mut saved = Vec::new();
        for (key, value) in pairs {
            saved.push((*key, std::env::var(key).ok()));
            match value {
                Some(v) => std::env::set_var(key, v),
                None => std::env::remove_var(key),
            }
        }
        Self(saved)
    }
}

impl Drop for Restore {
    fn drop(&mut self) {
        for (key, prev) in self.0.drain(..).rev() {
            match prev {
                Some(v) => std::env::set_var(key, v),
                None => std::env::remove_var(key),
            }
        }
    }
}

fn bark_alert(kind: &str, seq: u64) -> Value {
    json!({
        "title": format!("afleet {kind}"),
        "body": format!("run {RUN_ID} {kind} seq={seq}"),
        "group": "afleet",
        "isArchive": 1,
        "subtitle": RUN_ID
    })
}

fn telegram_alert(kind: &str, seq: u64, url: &str) -> Value {
    json!({
        "text": format!("afleet {kind} {RUN_ID} seq={seq}"),
        "reply_markup": {"inline_keyboard": [[{"text": "[Open Artifact]", "web_app": {"url": url}}]]}
    })
}

fn spawn_ctl(run_dir: &Path) -> Arc<Mutex<Vec<Value>>> {
    let sock = run_dir.join("ctl.sock");
    let _ = fs::remove_file(&sock);
    let listener = UnixListener::bind(&sock).expect("bind ctl.sock");
    let seen = Arc::new(Mutex::new(Vec::new()));
    let captured = Arc::clone(&seen);
    thread::spawn(move || {
        for stream in listener.incoming() {
            let Ok(mut stream) = stream else { continue };
            let mut reader = BufReader::new(stream.try_clone().expect("clone"));
            let mut line = String::new();
            if reader.read_line(&mut line).is_err() {
                continue;
            }
            let req: Value = serde_json::from_str(line.trim()).unwrap_or(json!({}));
            captured.lock().unwrap_or_else(|e| e.into_inner()).push(req.clone());
            let op = req.get("op").and_then(Value::as_str).unwrap_or("").to_string();
            let mut resp = json!({"ok": true, "op": op}).to_string();
            resp.push('\n');
            let _ = stream.write_all(resp.as_bytes());
            let _ = stream.flush();
        }
    });
    let start = Instant::now();
    while start.elapsed() < Duration::from_secs(2) {
        if sock.exists() {
            break;
        }
        thread::sleep(Duration::from_millis(10));
    }
    seen
}

fn seqs(frames: &[afleet::acp_hub::HubFrame]) -> Vec<u64> {
    frames.iter().map(|f| f.seq).collect()
}

fn wait_ready(addr: SocketAddr) {
    let start = Instant::now();
    while start.elapsed() < Duration::from_secs(2) {
        if TcpStream::connect_timeout(&addr, Duration::from_millis(50)).is_ok() {
            return;
        }
        thread::sleep(Duration::from_millis(20));
    }
    panic!("mobile front door did not accept connections");
}

fn http_exchange(addr: SocketAddr, req: &str, timeout: Duration) -> String {
    let mut stream = TcpStream::connect_timeout(&addr, Duration::from_secs(2)).expect("connect");
    stream.set_read_timeout(Some(timeout)).unwrap();
    stream.write_all(req.as_bytes()).unwrap();
    let mut buf = Vec::new();
    let _ = stream.read_to_end(&mut buf);
    String::from_utf8_lossy(&buf).into_owned()
}

fn sse_seqs(addr: SocketAddr, rid: &str, want: usize) -> Vec<u64> {
    let req = format!(
        "GET /v1/runs/{rid}/stream?after_seq=0 HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer {TOKEN}\r\nConnection: close\r\n\r\n"
    );
    let start = Instant::now();
    let mut found = Vec::new();
    while start.elapsed() < Duration::from_secs(3) {
        let body = http_exchange(addr, &req, Duration::from_millis(400));
        found.clear();
        for line in body.lines() {
            if let Some(data) = line.strip_prefix("data: ") {
                if let Ok(v) = serde_json::from_str::<Value>(data) {
                    if let Some(seq) = v.get("seq").and_then(Value::as_u64) {
                        found.push(seq);
                    }
                }
            }
        }
        if found.len() >= want {
            return found;
        }
        thread::sleep(Duration::from_millis(40));
    }
    found
}

fn post_action(addr: SocketAddr, body: &Value) -> Value {
    let payload = body.to_string();
    let req = format!(
        "POST /v1/actions HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer {TOKEN}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{payload}",
        payload.len()
    );
    let raw = http_exchange(addr, &req, Duration::from_secs(3));
    let json_body = raw.split("\r\n\r\n").nth(1).unwrap_or("");
    serde_json::from_str(json_body).unwrap_or(Value::Null)
}

#[test]
fn mid_run_restart_drops_zero_frames_and_emits_exact_alerts() {
    let _guard = env_lock();
    let dir = tempfile::tempdir().expect("temp");
    let state = dir.path().to_path_buf();
    let run_dir = state.join("runs").join(RUN_ID);
    fs::create_dir_all(&run_dir).unwrap();
    let _env = Restore::set(&[
        ("ATOOLS_STATE_DIR", state.to_str()),
        ("ATOOLS_SESSION_DIR", state.to_str()),
        ("ATOOLS_MOBILE_PUBLIC_URL", Some("https://mobile.example.test")),
        ("ATOOLS_NOTIFY_DISABLE", Some("1")),
        ("ATOOLS_MOBILE_TOKEN", Some(TOKEN)),
    ]);

    let events_path = run_dir.join("events.jsonl");
    let mut spool = EventSpoolWriter::create(&events_path).expect("spool");
    spool.append_now("session/update", json!({"method":"session/update","params":{"update":{"content":{"text":"hello"}}}})).unwrap();
    spool.append_now("session/update", json!({"method":"session/update","params":{}})).unwrap();

    let mut hub = AcpEventHub::open_at(&state).expect("open hub");
    let first = hub.poll().expect("poll 1");
    assert_eq!(seqs(&first), vec![1, 2]);
    assert!(hub.alerts().is_empty());

    spool.append_now("session/request_permission", json!({"jsonrpc":"2.0","id":11,"method":"session/request_permission","params":{"sessionId":"sess","options":[{"optionId":"allow_once"}]}})).unwrap();
    spool.append_now("elicitation/create", json!({"jsonrpc":"2.0","id":12,"method":"elicitation/create","params":{"mode":"form","message":"Need a name"}})).unwrap();

    let second = hub.poll().expect("poll 2");
    assert_eq!(seqs(&second), vec![3, 4]);
    assert_eq!(hub.alerts().len(), 2);
    assert_eq!(hub.alerts()[0].kind, "permission_request");
    assert_eq!(hub.alerts()[0].bark, bark_alert("permission_request", 3));
    assert_eq!(hub.alerts()[0].telegram, telegram_alert("permission_request", 3, "https://mobile.example.test/app"));
    assert_eq!(hub.alerts()[1].kind, "elicitation");
    assert_eq!(hub.alerts()[1].bark, bark_alert("elicitation", 4));
    assert_eq!(hub.alerts()[1].telegram, telegram_alert("elicitation", 4, "https://mobile.example.test/app"));

    let ledger: Value = serde_json::from_str(&fs::read_to_string(ledger_path(&state)).unwrap()).unwrap();
    assert_eq!(ledger[RUN_ID]["run_id"], RUN_ID);
    assert_eq!(ledger[RUN_ID]["last_seq"], 4);
    let offset = ledger[RUN_ID]["byte_offset"].as_u64().expect("byte_offset");
    assert_eq!(offset, fs::metadata(&events_path).unwrap().len());

    drop(hub);

    let mut resumed = AcpEventHub::open_at(&state).expect("reopen hub");
    let replay = resumed.poll().expect("poll after restart");
    assert!(replay.is_empty(), "restart must not duplicate frames: {replay:?}");
    assert!(resumed.alerts().is_empty());
    assert_eq!(resumed.cursor(RUN_ID).map(|c| c.last_seq), Some(4));

    spool.append_now("artifact_ready", json!({"artifact_id":"art1","path":"index.html"})).unwrap();
    spool.append_now("exit.code", json!({"code": 7})).unwrap();

    let third = resumed.poll().expect("poll 3");
    assert_eq!(seqs(&third), vec![5, 6]);
    assert_eq!(resumed.alerts().len(), 2);
    assert_eq!(resumed.alerts()[0].kind, "artifact_ready");
    assert_eq!(resumed.alerts()[0].bark, bark_alert("artifact_ready", 5));
    assert_eq!(
        resumed.alerts()[0].telegram,
        telegram_alert("artifact_ready", 5, "https://mobile.example.test/artifacts/art1/")
    );
    assert_eq!(resumed.alerts()[1].kind, "exit.code");
    assert_eq!(resumed.alerts()[1].bark, bark_alert("exit.code", 6));

    let all_seqs: Vec<u64> = first.iter().chain(second.iter()).chain(third.iter()).map(|f| f.seq).collect();
    assert_eq!(all_seqs, vec![1, 2, 3, 4, 5, 6]);
}

#[test]
fn mobile_http_publishes_frames_and_routes_ctl_replies() {
    let _guard = env_lock();
    let dir = tempfile::tempdir().expect("temp");
    let state = dir.path().to_path_buf();
    let run_dir = state.join("runs").join(RUN_ID);
    fs::create_dir_all(&run_dir).unwrap();
    let _env = Restore::set(&[
        ("ATOOLS_STATE_DIR", state.to_str()),
        ("ATOOLS_SESSION_DIR", state.to_str()),
        ("ATOOLS_MOBILE_PUBLIC_URL", Some("https://mobile.example.test")),
        ("ATOOLS_NOTIFY_DISABLE", Some("1")),
        ("ATOOLS_MOBILE_TOKEN", Some(TOKEN)),
    ]);

    let mut spool = EventSpoolWriter::create(run_dir.join("events.jsonl")).unwrap();
    spool.append_now("session/update", json!({"method":"session/update","params":{}})).unwrap();
    spool.append_now("permission_request", json!({"tool":"read"})).unwrap();
    spool.append_now("elicitation", json!({"message":"Need a name"})).unwrap();

    let mut hub = AcpEventHub::open_at(&state).unwrap();
    let addr = hub.bind_mobile_loopback(0).expect("bind mobile");
    wait_ready(addr);
    assert!(hub.mobile_addr().is_some());
    let frames = hub.poll().unwrap();
    assert_eq!(seqs(&frames), vec![1, 2, 3]);
    assert_eq!(seqs(hub.published_frames()), vec![1, 2, 3]);
    assert_eq!(hub.alerts()[0].bark, bark_alert("permission_request", 2));
    assert_eq!(hub.alerts()[1].bark, bark_alert("elicitation", 3));

    let published = sse_seqs(addr, RUN_ID, 3);
    assert_eq!(published, vec![1, 2, 3], "MobileHttpTransport must receive tailed frames");

    let seen = spawn_ctl(&run_dir);
    let steer = post_action(addr, &json!({"action":"steer","rid": RUN_ID, "text":"nudge"}));
    assert_eq!(steer["ok"], true, "{steer}");
    let gate = post_action(addr, &json!({"action":"permission_reply","rid": RUN_ID, "optionId":"allow_once"}));
    assert_eq!(gate["ok"], true, "{gate}");
    let elicit = post_action(addr, &json!({"action":"elicitation_reply","rid": RUN_ID, "value":{"action":"accept","content":{"name":"n"}}}));
    assert_eq!(elicit["ok"], true, "{elicit}");

    let captured = seen.lock().unwrap_or_else(|e| e.into_inner()).clone();
    assert_eq!(captured.len(), 3, "{captured:?}");
    assert_eq!(captured[0]["op"], "steer");
    assert_eq!(captured[0]["text"], "nudge");
    assert_eq!(captured[1]["op"], "permission_reply");
    assert_eq!(captured[1]["optionId"], "allow_once");
    assert_eq!(captured[2]["op"], "elicitation_reply");
}

#[test]
fn canonical_kind_names_also_alert() {
    let _guard = env_lock();
    let dir = tempfile::tempdir().expect("temp");
    let state: PathBuf = dir.path().to_path_buf();
    let run_dir = state.join("runs").join(RUN_ID);
    fs::create_dir_all(&run_dir).unwrap();
    let _env = Restore::set(&[
        ("ATOOLS_STATE_DIR", state.to_str()),
        ("ATOOLS_MOBILE_PUBLIC_URL", None),
        ("ATOOLS_NOTIFY_DISABLE", Some("1")),
    ]);
    let mut spool = EventSpoolWriter::create(run_dir.join("events.jsonl")).unwrap();
    spool.append_now("permission_request", json!({"tool":"read"})).unwrap();
    spool.append_now("elicitation", json!({"message":"Need a name"})).unwrap();
    let mut hub = AcpEventHub::open_at(&state).unwrap();
    let frames = hub.poll().unwrap();
    assert_eq!(seqs(&frames), vec![1, 2]);
    assert_eq!(hub.alerts()[0].bark, bark_alert("permission_request", 1));
    assert_eq!(hub.alerts()[1].bark, bark_alert("elicitation", 2));
    assert_eq!(hub.alerts()[0].telegram, json!({"text": format!("afleet permission_request {RUN_ID} seq=1")}));
}
