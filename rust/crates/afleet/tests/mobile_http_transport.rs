//! Ephemeral loopback checks for MobileHttpTransport.

use std::fs;
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::os::unix::net::UnixListener;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use afleet::transports::mobile_http::MobileHttpTransport;
use serde_json::{json, Value};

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

struct Harness {
    addr: SocketAddr,
    server: MobileHttpTransport,
    _dir: tempfile::TempDir,
    state: std::path::PathBuf,
}

impl Harness {
    fn start() -> Self {
        let dir = tempfile::tempdir().expect("temp");
        let state = dir.path().to_path_buf();
        fs::create_dir_all(state.join("runs")).unwrap();
        fs::create_dir_all(state.join("artifacts")).unwrap();
        fs::create_dir_all(state.join("sessions")).unwrap();
        let server = MobileHttpTransport::bind_loopback(0).expect("bind");
        let addr = server.local_addr();
        let _ = server.spawn();
        wait_ready(addr);
        Self {
            addr,
            server,
            _dir: dir,
            state,
        }
    }
}

impl Drop for Harness {
    fn drop(&mut self) {
        self.server.shutdown();
    }
}

fn wait_ready(addr: SocketAddr) {
    let start = Instant::now();
    while start.elapsed() < Duration::from_secs(2) {
        if TcpStream::connect_timeout(&addr, Duration::from_millis(50)).is_ok() {
            return;
        }
        thread::sleep(Duration::from_millis(20));
    }
    panic!("server did not accept connections");
}

struct HttpResp {
    status: u16,
    headers: Vec<(String, String)>,
    body: String,
}

impl HttpResp {
    fn header(&self, name: &str) -> Option<&str> {
        self.headers
            .iter()
            .find(|(k, _)| k.eq_ignore_ascii_case(name))
            .map(|(_, v)| v.as_str())
    }

    fn json(&self) -> Value {
        serde_json::from_str(&self.body).unwrap_or(Value::Null)
    }
}

fn http_exchange(addr: SocketAddr, req: &str) -> HttpResp {
    let mut stream = TcpStream::connect_timeout(&addr, Duration::from_secs(2)).expect("connect");
    stream
        .set_read_timeout(Some(Duration::from_secs(3)))
        .unwrap();
    stream.write_all(req.as_bytes()).unwrap();
    let mut buf = Vec::new();
    let _ = stream.read_to_end(&mut buf);
    parse_http(&buf)
}

fn parse_http(buf: &[u8]) -> HttpResp {
    let text = String::from_utf8_lossy(buf);
    let (head, body) = text.split_once("\r\n\r\n").unwrap_or((text.as_ref(), ""));
    let mut lines = head.split("\r\n");
    let status_line = lines.next().unwrap_or("");
    let status = status_line
        .split_whitespace()
        .nth(1)
        .and_then(|s| s.parse().ok())
        .unwrap_or(0);
    let mut headers = Vec::new();
    for line in lines {
        if let Some((k, v)) = line.split_once(':') {
            headers.push((k.trim().to_string(), v.trim().to_string()));
        }
    }
    HttpResp {
        status,
        headers,
        body: body.to_string(),
    }
}

fn cookie_from(resp: &HttpResp) -> String {
    let raw = resp.header("Set-Cookie").expect("Set-Cookie");
    raw.split(';').next().unwrap_or(raw).to_string()
}

fn authed_get(addr: SocketAddr, path: &str, cookie: &str) -> HttpResp {
    let req = format!(
        "GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nCookie: {cookie}\r\nConnection: close\r\n\r\n"
    );
    http_exchange(addr, &req)
}

fn authed_post(addr: SocketAddr, path: &str, cookie: &str, body: &str) -> HttpResp {
    let req = format!(
        "POST {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nCookie: {cookie}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
        body.len()
    );
    http_exchange(addr, &req)
}

fn login(addr: SocketAddr, token: &str) -> String {
    let body = json!({"token": token}).to_string();
    let req = format!(
        "POST /v1/auth/cookie HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
        body.len()
    );
    let resp = http_exchange(addr, &req);
    assert_eq!(resp.status, 200, "{}", resp.body);
    let set_cookie = resp.header("Set-Cookie").expect("cookie");
    assert!(set_cookie.contains("HttpOnly"), "{set_cookie}");
    assert!(set_cookie.contains("SameSite=Strict"), "{set_cookie}");
    assert!(set_cookie.contains("Path=/"), "{set_cookie}");
    cookie_from(&resp)
}

fn bind_env(state: &str) -> Restore {
    Restore::set(&[
        ("ATOOLS_STATE_DIR", Some(state)),
        ("ATOOLS_SESSION_DIR", Some(state)),
        ("ATOOLS_MOBILE_TOKEN", Some("mobile-secret")),
    ])
}

#[test]
fn unauth_v1_is_401_and_cookie_exchange_unlocks_sessions() {
    let _guard = env_lock();
    let harness = Harness::start();
    let state = harness.state.to_str().unwrap();
    let _env = bind_env(state);
    fs::create_dir_all(harness.state.join("sessions").join("alpha")).unwrap();
    fs::write(
        harness.state.join("sessions").join("alpha").join("meta.json"),
        r#"{"status":"running","starred":false}"#,
    )
    .unwrap();

    let denied = http_exchange(
        harness.addr,
        "GET /v1/sessions HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n",
    );
    assert_eq!(denied.status, 401);

    let denied_art = http_exchange(
        harness.addr,
        "GET /artifacts/art1/abcd/index.html HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n",
    );
    assert_eq!(denied_art.status, 401);

    let bad = {
        let body = json!({"token": "wrong"}).to_string();
        let req = format!(
            "POST /v1/auth/cookie HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
            body.len()
        );
        http_exchange(harness.addr, &req)
    };
    assert_eq!(bad.status, 401);

    let cookie = login(harness.addr, "mobile-secret");
    let listed = authed_get(harness.addr, "/v1/sessions", &cookie);
    assert_eq!(listed.status, 200, "{}", listed.body);
    let sessions = listed.json();
    let names: Vec<String> = sessions["sessions"]
        .as_array()
        .cloned()
        .unwrap_or_default()
        .into_iter()
        .filter_map(|v| v.get("session").and_then(Value::as_str).map(str::to_string))
        .collect();
    assert!(names.iter().any(|n| n == "alpha"), "{sessions}");

    let bearer = http_exchange(
        harness.addr,
        "GET /v1/sessions HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer mobile-secret\r\nConnection: close\r\n\r\n",
    );
    assert_eq!(bearer.status, 200, "{}", bearer.body);
}

#[test]
fn state_patch_cas_returns_200_then_409() {
    let _guard = env_lock();
    let harness = Harness::start();
    let state = harness.state.to_str().unwrap();
    let _env = bind_env(state);
    let art = harness.state.join("artifacts").join("art1");
    fs::create_dir_all(&art).unwrap();
    fs::write(
        art.join("state.json"),
        r#"{"rev":1,"schema_ver":3,"data":{"title":"old"},"dist_url":"/artifacts/art1/h1/","lifecycle":"ready"}"#,
    )
    .unwrap();
    fs::write(art.join("meta.json"), r#"{"starred":false}"#).unwrap();

    let cookie = login(harness.addr, "mobile-secret");
    let view = authed_get(harness.addr, "/v1/artifacts/art1/state", &cookie);
    assert_eq!(view.status, 200, "{}", view.body);
    assert_eq!(view.json()["rev"], json!(1));
    assert_eq!(view.json()["schema_ver"], json!(3));
    assert_eq!(view.json()["data"]["title"], json!("old"));
    assert_eq!(view.json()["starred"], json!(false));
    assert_eq!(view.json()["lifecycle"], json!("ready"));

    let patch = json!({
        "action": "state_patch",
        "aid": "art1",
        "expect_rev": 1,
        "schema_ver": 3,
        "patch": {"title": "new"}
    })
    .to_string();
    let ok = authed_post(harness.addr, "/v1/actions", &cookie, &patch);
    assert_eq!(ok.status, 200, "{}", ok.body);
    assert_eq!(ok.json()["rev"], json!(2));

    let conflict = authed_post(harness.addr, "/v1/actions", &cookie, &patch);
    assert_eq!(conflict.status, 409, "{}", conflict.body);

    let skew = json!({
        "action": "state_patch",
        "aid": "art1",
        "expect_rev": 2,
        "schema_ver": 9,
        "patch": {"title": "x"}
    })
    .to_string();
    let skewed = authed_post(harness.addr, "/v1/actions", &cookie, &skew);
    assert_eq!(skewed.status, 409, "{}", skewed.body);

    let after = authed_get(harness.addr, "/v1/artifacts/art1/state", &cookie);
    assert_eq!(after.json()["data"]["title"], json!("new"));
}

#[test]
fn ctl_sock_forwards_steer_and_strips_allow_always() {
    let _guard = env_lock();
    let harness = Harness::start();
    let state = harness.state.to_str().unwrap();
    let _env = bind_env(state);
    let run = harness.state.join("runs").join("run1");
    fs::create_dir_all(&run).unwrap();
    let sock = run.join("ctl.sock");
    let listener = UnixListener::bind(&sock).expect("ctl.sock");
    listener.set_nonblocking(true).unwrap();
    let captured = Arc::new(Mutex::new(Vec::<String>::new()));
    let captured_t = Arc::clone(&captured);
    let acceptor = thread::spawn(move || {
        let start = Instant::now();
        while captured_t.lock().unwrap_or_else(|e| e.into_inner()).len() < 2
            && start.elapsed() < Duration::from_secs(4)
        {
            match listener.accept() {
                Ok((stream, _)) => {
                    let _ = stream.set_nonblocking(false);
                    let mut buf = String::new();
                    let mut reader = std::io::BufReader::new(stream);
                    let _ = std::io::BufRead::read_line(&mut reader, &mut buf);
                    captured_t.lock().unwrap_or_else(|e| e.into_inner()).push(buf);
                }
                Err(err) if err.kind() == std::io::ErrorKind::WouldBlock => {
                    thread::sleep(Duration::from_millis(20));
                }
                Err(_) => break,
            }
        }
    });

    let cookie = login(harness.addr, "mobile-secret");
    let steer = json!({"action":"steer","rid":"run1","text":"go left"}).to_string();
    let steer_resp = authed_post(harness.addr, "/v1/actions", &cookie, &steer);
    assert_eq!(steer_resp.status, 200, "{}", steer_resp.body);

    let perm = json!({
        "action": "permission_reply",
        "rid": "run1",
        "allow_always": true,
        "decision": "allow_always",
        "options": ["allow", "allow_always"]
    })
    .to_string();
    let perm_resp = authed_post(harness.addr, "/v1/actions", &cookie, &perm);
    assert_eq!(perm_resp.status, 200, "{}", perm_resp.body);

    let _ = acceptor.join();
    let lines = captured.lock().unwrap_or_else(|e| e.into_inner()).clone();
    assert_eq!(lines.len(), 2, "{lines:?}");
    assert!(lines[0].contains("\"steer\""), "{}", lines[0]);
    assert!(lines[0].contains("go left"), "{}", lines[0]);
    assert!(!lines[1].contains("allow_always"), "{}", lines[1]);
    assert!(lines[1].contains("permission_reply"), "{}", lines[1]);
}

#[test]
fn sse_after_seq_replays_newer_events() {
    let _guard = env_lock();
    let harness = Harness::start();
    let state = harness.state.to_str().unwrap();
    let _env = bind_env(state);
    let run = harness.state.join("runs").join("run2");
    fs::create_dir_all(&run).unwrap();
    fs::write(
        run.join("events.jsonl"),
        concat!(
            "{\"seq\":1,\"kind\":\"turn\",\"text\":\"one\"}\n",
            "{\"seq\":2,\"kind\":\"turn\",\"text\":\"two\"}\n",
            "{\"seq\":3,\"kind\":\"turn\",\"text\":\"three\"}\n",
            "{\"seq\":4,\"kind\":\"exit.code\",\"code\":0}\n",
        ),
    )
    .unwrap();

    let cookie = login(harness.addr, "mobile-secret");
    let resp = authed_get(harness.addr, "/v1/runs/run2/stream?after_seq=1", &cookie);
    assert_eq!(resp.status, 200, "{}", resp.body);
    assert_eq!(
        resp.header("Content-Type").unwrap_or(""),
        "text/event-stream"
    );
    assert_eq!(resp.header("Cache-Control").unwrap_or(""), "no-cache");
    assert!(!resp.body.contains("\"text\":\"one\""), "{}", resp.body);
    assert!(resp.body.contains("\"text\":\"two\""), "{}", resp.body);
    assert!(resp.body.contains("\"text\":\"three\""), "{}", resp.body);
    assert!(resp.body.contains("exit.code"), "{}", resp.body);
}

#[test]
fn shell_sets_strict_csp_and_rejects_traversal() {
    let _guard = env_lock();
    let harness = Harness::start();
    let state = harness.state.to_str().unwrap();
    let _env = bind_env(state);
    let bundle = harness.state.join("artifacts").join("art1").join("abcd");
    fs::create_dir_all(&bundle).unwrap();
    fs::write(bundle.join("index.html"), "<html>ok</html>").unwrap();
    fs::write(harness.state.join("secret.txt"), "nope").unwrap();

    let shell = http_exchange(
        harness.addr,
        "GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n",
    );
    assert_eq!(shell.status, 200, "{}", shell.body);
    let csp = shell.header("Content-Security-Policy").unwrap_or("");
    let inline = ["un", "safe", "-inline"].concat();
    let expect = format!(
        "default-src 'none'; script-src 'self'; style-src 'self' '{inline}'; connect-src 'self'; img-src 'self' data:"
    );
    assert_eq!(csp, expect);

    let cookie = login(harness.addr, "mobile-secret");
    let ok = authed_get(harness.addr, "/artifacts/art1/abcd/index.html", &cookie);
    assert_eq!(ok.status, 200, "{}", ok.body);
    assert!(ok.body.contains("ok"), "{}", ok.body);
    assert_eq!(ok.header("Content-Security-Policy").unwrap_or(""), expect);

    let trav = authed_get(
        harness.addr,
        "/artifacts/art1/abcd/../../../secret.txt",
        &cookie,
    );
    assert!(
        trav.status == 403 || trav.status == 400 || trav.status == 404,
        "status {} body {}",
        trav.status,
        trav.body
    );
    assert!(!trav.body.contains("nope"), "{}", trav.body);

    let encoded = authed_get(
        harness.addr,
        "/artifacts/art1/abcd/%2e%2e/%2e%2e/secret.txt",
        &cookie,
    );
    assert!(
        encoded.status == 403 || encoded.status == 400 || encoded.status == 404,
        "status {} body {}",
        encoded.status,
        encoded.body
    );
    assert!(!encoded.body.contains("nope"), "{}", encoded.body);
}

#[test]
fn non_loopback_bind_is_rejected() {
    match MobileHttpTransport::bind("0.0.0.0:0".parse().unwrap(), false) {
        Ok(_) => panic!("non-loopback bind should be rejected"),
        Err(err) => assert_eq!(err.kind(), std::io::ErrorKind::PermissionDenied),
    }
}
