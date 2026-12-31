//! Per-Run sentinel mint/swap/revoke/expiry and 3-root sandbox masking.

use std::fs;
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use arouter::llm_proxy::sentinel::{global_registry, host_api_key, SentinelRegistry, SENTINEL_PREFIX};
use arouter::llm_proxy::server::serve_with_runtime;
use arouter::llm_proxy::{default_runtime, ProxyRuntime};
use arouter::process::sandbox::{atools_three_root_argv, atools_three_root_props, sandbox_argv_for, scrub_raw_llm_keys, SandboxSpec};
use arouter::test_lock::env_guard;

fn scratch(label: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("sent-{label}-{}", std::process::id()));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

fn is_hex32(token: &str) -> bool {
    token.len() == SENTINEL_PREFIX.len() + 32 && token.starts_with(SENTINEL_PREFIX) && token[SENTINEL_PREFIX.len()..].chars().all(|c| c.is_ascii_hexdigit())
}

#[test]
fn mint_swap_revoke_and_expiry() {
    let _g = env_guard();
    std::env::set_var("OPENAI_API_KEY", "sk-live-openai");
    std::env::set_var("XAI_API_KEY", "xai-live");
    let reg = SentinelRegistry::new();
    let tok = reg.mint("run-a", "openai", Duration::from_secs(60));
    assert!(is_hex32(&tok), "{tok}");
    let grant = reg.lookup(&tok).expect("live grant");
    assert_eq!(grant.run_id, "run-a");
    assert_eq!(grant.provider, "openai");

    let mut headers = vec![("Authorization".into(), format!("Bearer {tok}")), ("X-Api-Key".into(), "keep-me".into())];
    reg.apply_to_headers(&mut headers).expect("swap");
    assert_eq!(headers[0].1, "Bearer sk-live-openai");
    assert_eq!(headers[1].1, "keep-me");

    let tok2 = reg.mint("run-b", "xai", Duration::from_secs(60));
    let mut xhdr = vec![("x-api-key".into(), tok2.clone())];
    reg.apply_to_headers(&mut xhdr).expect("x-api-key swap");
    assert_eq!(xhdr[0].1, "xai-live");

    assert!(reg.revoke(&tok));
    assert!(reg.lookup(&tok).is_none());
    let mut revoked = vec![("Authorization".into(), format!("Bearer {tok}"))];
    assert!(reg.apply_to_headers(&mut revoked).is_err());

    let expired = reg.mint("run-c", "openai", Duration::ZERO);
    assert!(reg.lookup(&expired).is_none());
    let mut exp_hdr = vec![("Authorization".into(), format!("Bearer {expired}"))];
    assert!(reg.apply_to_headers(&mut exp_hdr).is_err());

    let mut legacy = vec![("Authorization".into(), "Bearer sk-host-legacy".into())];
    reg.apply_to_headers(&mut legacy).expect("legacy pass-through");
    assert_eq!(legacy[0].1, "Bearer sk-host-legacy");

    std::env::remove_var("OPENAI_API_KEY");
    std::env::remove_var("XAI_API_KEY");
}

#[test]
fn unknown_sentinel_is_denied_and_host_key_lookup() {
    let _g = env_guard();
    std::env::set_var("GOOGLE_API_KEY", "g-live");
    std::env::set_var("ANTHROPIC_API_KEY", "anth-live");
    let reg = SentinelRegistry::new();
    let unknown = "r_sent_ffffffffffffffffffffffffffffffff";
    assert!(reg.lookup(unknown).is_none());
    let mut headers = vec![("Authorization".into(), format!("Bearer {unknown}"))];
    assert!(reg.apply_to_headers(&mut headers).is_err());
    assert_eq!(host_api_key("google").as_deref(), Some("g-live"));
    assert_eq!(host_api_key("anthropic").as_deref(), Some("anth-live"));
    std::env::remove_var("GOOGLE_API_KEY");
    std::env::remove_var("ANTHROPIC_API_KEY");
}

fn free_port() -> u16 {
    TcpListener::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port()
}

fn wait_listen(port: u16) {
    let start = Instant::now();
    while start.elapsed() < Duration::from_secs(5) {
        if TcpStream::connect(("127.0.0.1", port)).is_ok() {
            return;
        }
        thread::sleep(Duration::from_millis(20));
    }
    panic!("proxy did not listen on {port}");
}

fn http_exchange(port: u16, req: &str) -> String {
    let mut stream = TcpStream::connect(("127.0.0.1", port)).expect("connect proxy");
    stream.set_read_timeout(Some(Duration::from_secs(5))).ok();
    stream.write_all(req.as_bytes()).unwrap();
    let mut buf = Vec::new();
    let _ = stream.read_to_end(&mut buf);
    String::from_utf8_lossy(&buf).into_owned()
}

fn start_proxy(upstream: &str) -> (u16, ProxyRuntime) {
    let port = free_port();
    std::env::set_var("LLM_PROXY_NVIDIA_UPSTREAM", upstream);
    std::env::set_var("LLM_PROXY_LOG", scratch("log").join("proxy.jsonl"));
    let mut rt = default_runtime();
    rt.bind_host = "127.0.0.1".into();
    rt.bind_port = port;
    rt.backoff = vec![0.01];
    rt.upstream_timeout = 5.0;
    let snap = rt.clone();
    thread::spawn(move || {
        let _ = serve_with_runtime(snap);
    });
    wait_listen(port);
    (port, rt)
}

fn spawn_auth_echo() -> (u16, Arc<Mutex<String>>) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = listener.local_addr().unwrap().port();
    let seen = Arc::new(Mutex::new(String::new()));
    let seen2 = seen.clone();
    thread::spawn(move || {
        for conn in listener.incoming() {
            let Ok(mut stream) = conn else { continue };
            let mut buf = vec![0u8; 16_384];
            let n = stream.read(&mut buf).unwrap_or(0);
            let text = String::from_utf8_lossy(&buf[..n]);
            let mut captured = String::new();
            for line in text.lines() {
                let lower = line.to_ascii_lowercase();
                if lower.starts_with("authorization:") || lower.starts_with("x-api-key:") {
                    captured.push_str(line);
                    captured.push('\n');
                }
            }
            *seen2.lock().unwrap_or_else(|e| e.into_inner()) = captured;
            let body = b"{\"ok\":true}";
            let resp = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                body.len()
            );
            let _ = stream.write_all(resp.as_bytes());
            let _ = stream.write_all(body);
        }
    });
    (port, seen)
}

#[test]
fn proxy_swaps_live_sentinel_and_401s_unknown_revoked_expired() {
    let _g = env_guard();
    std::env::set_var("NVIDIA_API_KEY", "nv-real-key");
    let (up_port, seen) = spawn_auth_echo();
    let (port, _) = start_proxy(&format!("http://127.0.0.1:{up_port}"));

    let live = global_registry().mint("run-http", "nvidia", Duration::from_secs(30));
    let body = "{}";
    let live_req = format!(
        "POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer {live}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
        body.len()
    );
    let live_resp = http_exchange(port, &live_req);
    assert!(live_resp.starts_with("HTTP/1.1 200"), "{live_resp}");
    let captured = seen.lock().unwrap_or_else(|e| e.into_inner()).clone();
    assert!(captured.to_ascii_lowercase().contains("bearer nv-real-key"), "{captured}");
    assert!(!captured.contains(&live), "{captured}");

    let unknown = "r_sent_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    let bad_req = format!(
        "POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer {unknown}\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{body}"
    );
    let bad_resp = http_exchange(port, &bad_req);
    assert!(bad_resp.starts_with("HTTP/1.1 401"), "{bad_resp}");
    assert!(bad_resp.contains("Unauthorized"), "{bad_resp}");

    let revoked = global_registry().mint("run-rev", "nvidia", Duration::from_secs(30));
    assert!(global_registry().revoke(&revoked));
    let rev_req = format!(
        "POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer {revoked}\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{body}"
    );
    let rev_resp = http_exchange(port, &rev_req);
    assert!(rev_resp.starts_with("HTTP/1.1 401"), "{rev_resp}");

    let expired = global_registry().mint("run-exp", "nvidia", Duration::ZERO);
    let exp_req =
        format!("POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\nx-api-key: {expired}\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{body}");
    let exp_resp = http_exchange(port, &exp_req);
    assert!(exp_resp.starts_with("HTTP/1.1 401"), "{exp_resp}");

    let legacy_req = format!(
        "POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer legacy-host-key\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{body}"
    );
    let legacy_resp = http_exchange(port, &legacy_req);
    assert!(legacy_resp.starts_with("HTTP/1.1 200"), "{legacy_resp}");
    let captured = seen.lock().unwrap_or_else(|e| e.into_inner()).clone();
    assert!(captured.to_ascii_lowercase().contains("bearer legacy-host-key"), "{captured}");

    std::env::remove_var("NVIDIA_API_KEY");
    std::env::remove_var("LLM_PROXY_NVIDIA_UPSTREAM");
}

#[test]
fn three_root_mask_punch_through_and_key_scrub() {
    let _g = env_guard();
    let props = atools_three_root_props("aid42");
    assert!(props.iter().any(|p| p == "TemporaryFileSystem=/var/lib/atools:ro,mode=0755"));
    assert!(props.iter().any(|p| p.contains("BindReadOnlyPaths=/var/lib/atools/artifacts/aid42")));
    let argv = atools_three_root_argv("aid42");
    let joined = argv.join(" ");
    assert!(joined.contains("-p TemporaryFileSystem=/var/lib/atools:ro,mode=0755"));
    assert!(joined.contains("BindReadOnlyPaths=/var/lib/atools/artifacts/aid42"));
    assert!(!joined.contains("InaccessiblePaths=/var/lib/atools"));

    let dir = scratch("sbx");
    std::env::set_var("ATOOLS_ROOT", &dir);
    std::env::set_var("ATOOLS_ARTIFACT_ID", "aid42");
    std::env::remove_var("ATOOLS_RUN_SENTINEL");
    let spec = SandboxSpec { session: "sentjob".into(), timeout: "15s".into(), cwd: dir.clone(), deny: vec![], ro: vec![], rw: vec![], profile_home: None };
    let built = sandbox_argv_for(&spec).unwrap().join("\n");
    assert!(built.contains("TemporaryFileSystem=/var/lib/atools:ro,mode=0755"), "{built}");
    assert!(built.contains("BindReadOnlyPaths=/var/lib/atools/artifacts/aid42"), "{built}");
    assert!(!built.contains("InaccessiblePaths=/var/lib/atools"), "{built}");

    std::env::set_var("OPENAI_API_KEY", "sk-raw-openai");
    std::env::set_var("GOOGLE_API_KEY", "g-raw");
    std::env::set_var("XAI_API_KEY", "x-raw");
    std::env::set_var("ANTHROPIC_API_KEY", "a-raw");
    std::env::set_var("ATOOLS_RUN_SENTINEL", "r_sent_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb");
    let scrubbed = sandbox_argv_for(&spec).unwrap();
    let scrub_join = scrubbed.join("\n");
    assert!(scrub_join.contains("UnsetEnvironment=OPENAI_API_KEY GOOGLE_API_KEY XAI_API_KEY ANTHROPIC_API_KEY"), "{scrub_join}");
    for key in ["OPENAI_API_KEY", "GOOGLE_API_KEY", "XAI_API_KEY", "ANTHROPIC_API_KEY"] {
        assert!(scrub_join.contains(&format!("--setenv={key}=r_sent_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb")), "{scrub_join}");
    }
    for raw in ["sk-raw-openai", "g-raw", "x-raw", "a-raw"] {
        assert!(!scrub_join.contains(raw), "raw key leaked into argv: {raw}");
    }

    let mut bare = vec!["systemd-run".into()];
    scrub_raw_llm_keys(&mut bare);
    assert!(bare.iter().any(|a| a.contains("UnsetEnvironment=")));

    std::env::remove_var("ATOOLS_RUN_SENTINEL");
    std::env::remove_var("ATOOLS_ARTIFACT_ID");
    std::env::remove_var("ATOOLS_ROOT");
    std::env::remove_var("OPENAI_API_KEY");
    std::env::remove_var("GOOGLE_API_KEY");
    std::env::remove_var("XAI_API_KEY");
    std::env::remove_var("ANTHROPIC_API_KEY");
    let _ = fs::remove_dir_all(&dir);
}
