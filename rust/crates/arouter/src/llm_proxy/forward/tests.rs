#![cfg(test)]

use std::fs;
use std::io::{ErrorKind, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};

use super::super::parse_retry_after;
use super::{
    curl_command_args, exchange, origin_authority, parse_dump_headers, request_id, upstream_request_url, ExchangeReq, Permit,
};

#[test]
fn url_and_curl_args_include_https_streaming_flags() {
    assert_eq!(upstream_request_url("https://integrate.api.nvidia.com", "/v1/models"), "https://integrate.api.nvidia.com/v1/models");
    assert_eq!(upstream_request_url("http://127.0.0.1:9", "/v1/x"), "http://127.0.0.1:9/v1/x");
    assert_eq!(origin_authority("https://integrate.api.nvidia.com/v1"), "integrate.api.nvidia.com");
    let args = curl_command_args(
        "https://integrate.api.nvidia.com/v1/chat/completions",
        "POST",
        &[("Authorization".into(), "Bearer z".into())],
        None,
        Path::new("/tmp/hdr"),
        5.0,
    );
    assert!(args.iter().any(|a| a == "-sS"));
    assert!(args.iter().any(|a| a == "-N"));
    assert!(args.iter().any(|a| a == "--no-buffer"));
    assert!(args.iter().any(|a| a == "--dump-header"));
    assert!(args.iter().any(|a| a == "-g"));
    assert!(args.windows(2).any(|w| w[0] == "-H" && w[1] == "User-Agent:"));
    assert!(args.windows(2).any(|w| w[0] == "-H" && w[1] == "Accept:"));
    let auth = args.iter().position(|a| a == "Authorization: Bearer z").unwrap();
    let stripped = args.iter().position(|a| a == "User-Agent:").unwrap();
    assert!(stripped < auth);
    assert_eq!(args.last().map(String::as_str), Some("https://integrate.api.nvidia.com/v1/chat/completions"));
        let parsed = parse_dump_headers("HTTP/1.1 503 Service Unavailable\r\nRetry-After: 3\r\nX-Request-Id: abc\r\n\r\n").unwrap();
        assert_eq!(parsed.code, 503);
        assert_eq!(parsed.reason, "Service Unavailable");
        assert_eq!(parse_retry_after(&parsed.headers), Some(3.0));
        assert_eq!(request_id(&parsed.headers), "abc");
}

#[test]
fn permit_blocks_until_release() {
    let first = Permit::acquire("unit-gate", 1);
    let (tx, rx) = mpsc::channel();
    thread::spawn(move || {
        let _second = Permit::acquire("unit-gate", 1);
        let _ = tx.send(());
    });
    assert!(rx.recv_timeout(Duration::from_millis(80)).is_err());
    drop(first);
    assert!(rx.recv_timeout(Duration::from_millis(500)).is_ok());
}

struct LogGuard {
    prev: PathBuf,
}

impl Drop for LogGuard {
    fn drop(&mut self) {
        let prev = self.prev.clone();
        super::super::configure_runtime(|rt| rt.log_path = prev);
    }
}

fn use_log(path: PathBuf) -> LogGuard {
    let prev = super::super::with_runtime(|rt| rt.log_path.clone());
    super::super::configure_runtime(|rt| rt.log_path = path);
    LogGuard { prev }
}

fn read_req(stream: &mut TcpStream) {
    stream.set_read_timeout(Some(Duration::from_secs(2))).ok();
    let mut buf = Vec::new();
    let mut tmp = [0u8; 2048];
    loop {
        match stream.read(&mut tmp) {
            Ok(0) => break,
            Ok(n) => {
                buf.extend_from_slice(&tmp[..n]);
                if let Some(i) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
                    let head = String::from_utf8_lossy(&buf[..i]);
                    let cl = head.lines().find_map(|line| {
                        let (k, v) = line.split_once(':')?;
                        if k.eq_ignore_ascii_case("content-length") {
                            v.trim().parse::<usize>().ok()
                        } else {
                            None
                        }
                    }).unwrap_or(0);
                    if buf.len() >= i + 4 + cl {
                        break;
                    }
                }
            }
            Err(_) => break,
        }
    }
}

fn req<'a>(url: &'a str, backoff: &'a [f64]) -> ExchangeReq<'a> {
    ExchangeReq {
        method: "POST",
        client_path: "/v1/chat/completions",
        upstream_url: url,
        upstream_path: "/v1/chat/completions",
        provider: "nvidia",
        model: "m",
        injected_effort: "",
        headers: &[],
        body: br#"{"model":"m"}"#,
        timeout: 3.0,
        idle_timeout: 30.0,
        backoff,
        max_concurrency: 4,
    }
}

#[test]
fn retries_then_streams_sse_and_logs_real_status() {
    let _env = crate::test_lock::env_guard();
    let dir = tempfile::tempdir().unwrap();
    let log_path = dir.path().join("proxy.jsonl");
    let _guard = use_log(log_path.clone());
    let upstream = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = upstream.local_addr().unwrap().port();
    let flag = Arc::new(AtomicBool::new(false));
    let flag_up = flag.clone();
    let (ready_tx, ready_rx) = mpsc::channel();
    thread::spawn(move || {
        for phase in 0..2 {
            let mut sock = upstream.accept().unwrap().0;
            read_req(&mut sock);
            if phase == 0 {
                let body = b"{\"error\":\"rate\"}";
                let head = format!(
                    "HTTP/1.1 429 Too Many Requests\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                    body.len()
                );
                sock.write_all(head.as_bytes()).unwrap();
                sock.write_all(body).unwrap();
                continue;
            }
            sock.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nX-Request-Id: sse-1\r\nConnection: close\r\n\r\ndata: one\n\n").unwrap();
            let start = Instant::now();
            let mut early = false;
            while start.elapsed() < Duration::from_secs(2) {
                if flag_up.load(Ordering::SeqCst) {
                    early = true;
                    break;
                }
                thread::sleep(Duration::from_millis(10));
            }
            let _ = sock.write_all(b"data: two\n\n");
            let _ = ready_tx.send(early);
            break;
        }
    });
    let client_lis = TcpListener::bind("127.0.0.1:0").unwrap();
    let client_addr = client_lis.local_addr().unwrap();
    let flag_down = flag.clone();
    let reader = thread::spawn(move || {
        let mut sock = client_lis.accept().unwrap().0;
        sock.set_read_timeout(Some(Duration::from_secs(4))).ok();
        let mut got = Vec::new();
        let mut tmp = [0u8; 1024];
        let start = Instant::now();
        while start.elapsed() < Duration::from_secs(4) {
            match sock.read(&mut tmp) {
                Ok(0) => break,
                Ok(n) => {
                    got.extend_from_slice(&tmp[..n]);
                    if got.windows(9).any(|w| w == b"data: one") {
                        flag_down.store(true, Ordering::SeqCst);
                    }
                    if got.windows(9).any(|w| w == b"data: two") {
                        break;
                    }
                }
                Err(err) if err.kind() == ErrorKind::WouldBlock || err.kind() == ErrorKind::TimedOut => continue,
                Err(_) => break,
            }
        }
        got
    });
    let mut client = TcpStream::connect(client_addr).unwrap();
    let url = format!("http://127.0.0.1:{port}/v1/chat/completions");
    let backoff = [0.01, 0.01, 0.01, 0.01, 0.01];
    exchange(&mut client, &req(&url, &backoff));
    drop(client);
    let got = reader.join().unwrap();
    let early = ready_rx.recv_timeout(Duration::from_secs(5)).unwrap_or(false);
    assert!(early, "SSE chunk was buffered until the upstream finished");
    let text = String::from_utf8_lossy(&got);
    assert!(text.contains("HTTP/1.1 200"));
    assert!(text.contains("data: one"));
    assert!(text.contains("data: two"));
    let raw = fs::read_to_string(&log_path).unwrap();
    let line = raw.lines().last().unwrap();
    let v: serde_json::Value = serde_json::from_str(line).unwrap();
    assert_eq!(v["final_status"], 200);
    assert!(v["attempts"].as_u64().unwrap_or(0) >= 2);
    assert_eq!(v["statuses"][0], 429);
    assert_eq!(v["statuses"][1], 200);
    assert_eq!(v["request_id"], "sse-1");
    assert!(v.get("exhausted").is_none());
}

#[test]
fn logs_non_retryable_upstream_status() {
    let _env = crate::test_lock::env_guard();
    let dir = tempfile::tempdir().unwrap();
    let log_path = dir.path().join("proxy.jsonl");
    let _guard = use_log(log_path.clone());
    let upstream = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = upstream.local_addr().unwrap().port();
    thread::spawn(move || {
        let mut sock = upstream.accept().unwrap().0;
        read_req(&mut sock);
        let body = b"{\"error\":\"nope\"}";
        let head = format!(
            "HTTP/1.1 500 Internal Server Error\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
            body.len()
        );
        let _ = sock.write_all(head.as_bytes());
        let _ = sock.write_all(body);
    });
    let client_lis = TcpListener::bind("127.0.0.1:0").unwrap();
    let addr = client_lis.local_addr().unwrap();
    let reader = thread::spawn(move || {
        let mut sock = client_lis.accept().unwrap().0;
        sock.set_read_timeout(Some(Duration::from_secs(3))).ok();
        let mut got = Vec::new();
        let mut tmp = [0u8; 1024];
        loop {
            match sock.read(&mut tmp) {
                Ok(0) => break,
                Ok(n) => got.extend_from_slice(&tmp[..n]),
                Err(err) if err.kind() == ErrorKind::WouldBlock || err.kind() == ErrorKind::TimedOut => break,
                Err(_) => break,
            }
        }
        got
    });
    let mut client = TcpStream::connect(addr).unwrap();
    let url = format!("http://127.0.0.1:{port}/v1/chat/completions");
    exchange(&mut client, &req(&url, &[0.01, 0.01]));
    drop(client);
    let got = reader.join().unwrap();
    let text = String::from_utf8_lossy(&got);
    assert!(text.starts_with("HTTP/1.1 500"));
    assert!(text.contains("nope"));
    let raw = fs::read_to_string(&log_path).unwrap();
    let v: serde_json::Value = serde_json::from_str(raw.lines().last().unwrap()).unwrap();
    assert_eq!(v["final_status"], 500);
    assert_ne!(v["final_status"], 200);
}

#[test]
fn refused_upstream_logs_502_not_200() {
    let _env = crate::test_lock::env_guard();
    let dir = tempfile::tempdir().unwrap();
    let log_path = dir.path().join("proxy.jsonl");
    let _guard = use_log(log_path.clone());
    let probe = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = probe.local_addr().unwrap().port();
    drop(probe);
    let mut client = Vec::new();
    let url = format!("http://127.0.0.1:{port}/v1/chat/completions");
    let backoff = [0.0];
    exchange(&mut client, &req(&url, &backoff));
    let text = String::from_utf8_lossy(&client);
    assert!(text.starts_with("HTTP/1.1 502"));
    let raw = fs::read_to_string(&log_path).unwrap();
    let v: serde_json::Value = serde_json::from_str(raw.lines().last().unwrap()).unwrap();
    assert_eq!(v["final_status"], 502);
    assert_ne!(v["final_status"], 200);
    assert_eq!(v["exhausted"], true);
    assert!(v["statuses"].as_array().unwrap().iter().all(|s| s.as_i64() == Some(-1)));
}
