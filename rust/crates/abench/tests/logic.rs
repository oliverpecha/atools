use std::fs;
use std::io::{Read, Write};
use std::net::TcpListener;
use std::path::PathBuf;
use std::process::Command;
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use abench::adapters::{parse_cursor_json, DirectOpenAISSEAdapter};
use abench::{
    adapter_names, get_adapter, load_manifest, sha256_file, validate_result, validate_suite_schema,
    Adapter, AdapterResult,
};

fn scratch() -> PathBuf {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let dir = std::env::temp_dir().join(format!("w2-abench-{nanos}"));
    fs::create_dir_all(&dir).unwrap();
    dir
}

fn write(path: &std::path::Path, body: &str) {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).unwrap();
    }
    fs::write(path, body).unwrap();
}

#[test]
fn sha256_matches_hashlib() {
    let dir = scratch();
    let file = dir.join("blob.txt");
    fs::write(&file, b"abc").unwrap();
    let got = sha256_file(&file).unwrap();
    let py = Command::new("/usr/bin/python3")
        .arg("-c")
        .arg("import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())")
        .arg(&file)
        .output()
        .unwrap();
    assert!(py.status.success());
    assert_eq!(got, String::from_utf8_lossy(&py.stdout).trim());
    let _ = fs::remove_dir_all(dir);
}

#[test]
fn manifest_yaml_and_schema_errors() {
    let dir = scratch();
    let yaml = dir.join("suite.yaml");
    write(
        &yaml,
        "suite_id: ys\noutput_dir: /tmp/out\nuser_prompt: hello\nruns:\n  - slug: a\n    adapter: cursor_cli\n    model: m\n    out_filename: a.md\n",
    );
    let suite = load_manifest(&yaml).unwrap();
    assert_eq!(suite.suite_id, "ys");
    assert_eq!(suite.runs[0].mode, "single-shot");
    assert_eq!(suite.runs[0].timeout_sec, 10800);
    assert!(validate_suite_schema(&suite).is_empty());

    let bad = dir.join("bad.json");
    write(
        &bad,
        r#"{"suite_id":"bad id","output_dir":"/tmp/o","user_prompt":"x","validators":{"require_any_patterns":["("]},"runs":[{"slug":"a","adapter":"nope","model":"m","out_filename":"a.md"},{"slug":"a","adapter":"nope","model":"m","out_filename":"b.md"}]}"#,
    );
    let suite = load_manifest(&bad).unwrap();
    let errs = validate_suite_schema(&suite);
    assert!(errs.iter().any(|e| e.contains("Invalid suite_id")));
    assert!(errs.iter().any(|e| e.contains("Invalid validator regex")));
    assert!(errs.iter().any(|e| e.contains("Duplicate run slug")));
    let _ = fs::remove_dir_all(dir);
}

#[test]
fn validators_classify_systemic_short_and_pass() {
    let dir = scratch();
    let path = dir.join("s.json");
    write(
        &path,
        r#"{"suite_id":"s","output_dir":"/tmp/o","user_prompt":"hi","validators":{"min_bytes":5,"require_any_patterns":["VERDICT"]},"runs":[{"slug":"a","adapter":"cursor_cli","model":"m","out_filename":"a.md"}]}"#,
    );
    let suite = load_manifest(&path).unwrap();
    let cfg = &suite.validators;
    let compact = AdapterResult {
        ok: true,
        raw_output: "Exceeded auto-compact threshold".into(),
        ..AdapterResult::default()
    };
    let out = validate_result(&compact, cfg, false);
    assert!(out.systemic_stop && out.code == 42);

    let short = AdapterResult {
        ok: true,
        content: "no".into(),
        ..AdapterResult::default()
    };
    let out = validate_result(&short, cfg, false);
    assert!(!out.passed && out.code == 43);

    let ok = AdapterResult {
        ok: true,
        content: "\u{1b}[31mVERDICT ready\u{1b}[0m\n".into(),
        ..AdapterResult::default()
    };
    let out = validate_result(&ok, cfg, false);
    assert!(out.passed, "{}", out.reason);
    assert!(out.cleaned_body.contains("VERDICT"));
    assert!(!out.cleaned_body.contains('\u{1b}'));

    let missing = AdapterResult {
        exit_code: 404,
        error: Some("HTTP 404: missing".into()),
        ..AdapterResult::default()
    };
    let out = validate_result(&missing, cfg, false);
    assert_eq!(out.code, 404);
    let _ = fs::remove_dir_all(dir);
}

#[test]
fn cli_dry_run_prefilter_and_hard_stop() {
    let bin = env!("CARGO_BIN_EXE_abench");
    let dir = scratch();
    let out = dir.join("out");
    let work = dir.join("work");
    let suite = dir.join("suite.json");
    let body = format!(
        r#"{{"suite_id":"s1","output_dir":"{}","work_dir":"{}","user_prompt":"hello","cooldown_sec":0,"max_consec_fails":1,"runs":[{{"slug":"r1","adapter":"direct_openai_sse","model":"abenchtest:m","out_filename":"r1.md","params":{{"max_tokens":128}}}}]}}"#,
        out.display(),
        work.display()
    );
    write(&suite, &body);
    let dry = Command::new(bin)
        .args(["run", suite.to_str().unwrap(), "--dry-run"])
        .output()
        .unwrap();
    assert!(
        dry.status.success(),
        "{}",
        String::from_utf8_lossy(&dry.stderr)
    );
    let text = String::from_utf8_lossy(&dry.stdout);
    assert!(text.contains("DRY-RUN suite=s1"));
    assert!(text.contains("selected=1/1"));
    assert!(text.contains(
        "r1 | direct_openai_sse | abenchtest:m | mode=single-shot | params={'max_tokens': 128}"
    ));

    let stopped = Command::new(bin)
        .args(["run", suite.to_str().unwrap()])
        .output()
        .unwrap();
    assert!(!stopped.status.success());
    let stop = fs::read_to_string(out.join("BENCH_STOPPED.md")).unwrap();
    assert!(stop.contains("Code: 48"), "{stop}");
    assert!(out.join("r1.md").is_file());

    let pre = dir.join("pre.json");
    let pre_body = format!(
        r#"{{"suite_id":"pre1","output_dir":"{}","work_dir":"{}","user_prompt":"hello","cooldown_sec":0,"runs":[{{"slug":"p","adapter":"cursor_cli","model":"m","out_filename":"p.md","pre_filtered_status":"404","pre_filtered_reason":"gone"}}]}}"#,
        dir.join("pout").display(),
        dir.join("pwork").display()
    );
    write(&pre, &pre_body);
    let ran = Command::new(bin)
        .args(["run", pre.to_str().unwrap()])
        .output()
        .unwrap();
    assert!(
        ran.status.success(),
        "{}",
        String::from_utf8_lossy(&ran.stderr)
    );
    let report = fs::read_to_string(dir.join("pout").join("p.md")).unwrap();
    assert!(report.contains("- Status Tag: 404"));
    assert!(report.contains("gone"));
    let state = fs::read_to_string(dir.join("pwork").join("state.txt")).unwrap();
    assert!(state.contains("STATE=COMPLETE"));
    let _ = fs::remove_dir_all(dir);
}

#[test]
fn cursor_usage_and_registered_adapters() {
    let (content, extra) = parse_cursor_json(
        r#"{"result":"hello","is_error":false,"usage":{"inputTokens":3,"outputTokens":4,"reasoningTokens":1}}"#,
    );
    assert_eq!(content, "hello");
    let usage = extra.get("usage").unwrap();
    assert_eq!(usage.get("prompt_tokens").unwrap().as_i64(), Some(3));
    assert_eq!(usage.get("total_tokens").unwrap().as_i64(), Some(7));
    let mut names = adapter_names();
    names.sort();
    assert_eq!(
        names,
        vec![
            "arouter_goose".to_string(),
            "cursor_cli".to_string(),
            "direct_openai_sse".to_string(),
            "grok_cli".to_string(),
        ]
    );
    assert!(get_adapter("direct_openai_sse").is_some());
    let retired = ["lite", "llm"].concat();
    assert!(get_adapter(&retired).is_none());
    assert!(!names.iter().any(|name| name == &retired));
}

fn serve_once(
    status: &str,
    content_type: &str,
    body: &str,
) -> (String, std::sync::mpsc::Receiver<String>) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = listener.local_addr().unwrap().port();
    let status = status.to_string();
    let content_type = content_type.to_string();
    let body = body.to_string();
    let (tx, rx) = std::sync::mpsc::channel();
    thread::spawn(move || {
        let (mut sock, _) = listener.accept().unwrap();
        let req = read_http_request(&mut sock);
        let _ = tx.send(req);
        let resp = format!(
            "{status}\r\nContent-Type: {content_type}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
            body.len()
        );
        let _ = sock.write_all(resp.as_bytes());
    });
    (format!("http://127.0.0.1:{port}/v1/chat/completions"), rx)
}

fn read_http_request(sock: &mut std::net::TcpStream) -> String {
    let _ = sock.set_read_timeout(Some(Duration::from_secs(3)));
    let mut buf = Vec::new();
    let mut tmp = [0u8; 2048];
    let mut header_end = None;
    let mut need = 0usize;
    loop {
        match sock.read(&mut tmp) {
            Ok(0) => break,
            Ok(n) => {
                buf.extend_from_slice(&tmp[..n]);
                if header_end.is_none() {
                    if let Some(pos) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
                        let end = pos + 4;
                        header_end = Some(end);
                        need = content_length(&buf[..end]);
                    }
                }
                if let Some(end) = header_end {
                    if buf.len() >= end + need {
                        break;
                    }
                }
            }
            Err(_) => break,
        }
        if buf.len() > 2_000_000 {
            break;
        }
    }
    String::from_utf8_lossy(&buf).into_owned()
}

fn content_length(header: &[u8]) -> usize {
    let text = String::from_utf8_lossy(header);
    for line in text.split("\r\n") {
        let lower = line.to_ascii_lowercase();
        if let Some(rest) = lower.strip_prefix("content-length:") {
            return rest.trim().parse().unwrap_or(0);
        }
    }
    0
}

fn sse_suite(dir: &std::path::Path, api_url: &str, timeout: i64) -> abench::SuiteConfig {
    let path = dir.join("suite.json");
    let body = format!(
        r#"{{"suite_id":"sse","output_dir":"{out}","work_dir":"{work}","system_prompt":"SYS-MARKER","user_prompt":"hi","runs":[{{"slug":"r1","adapter":"direct_openai_sse","model":"ollama:demo-model","out_filename":"r1.md","params":{{"api_url":"{url}","sock_timeout_sec":{timeout},"max_tokens":32,"temperature":0}}}}]}}"#,
        out = dir.join("out").display(),
        work = dir.join("work").display(),
        url = api_url,
        timeout = timeout,
    );
    write(&path, &body);
    load_manifest(&path).unwrap()
}

#[test]
fn direct_openai_sse_parses_stream_via_curl() {
    let dir = scratch();
    let sse = "\
data: {\"choices\":[{\"delta\":{\"reasoning_content\":\"ab\",\"content\":\"X\"},\"finish_reason\":null}]}\n\n\
data: not-json\n\n\
data: {\"choices\":[{\"delta\":{\"reasoning\":\"c\",\"content\":\"Y\"},\"finish_reason\":\"stop\"}],\"usage\":{\"total_tokens\":9}}\n\n\
data: [DONE]\n\n\
data: {\"choices\":[{\"delta\":{\"content\":\"Z\"}}]}\n";
    let (url, captured) = serve_once("HTTP/1.1 200 OK", "text/event-stream", sse);
    let suite = sse_suite(&dir, &url, 5);
    let work = dir.join("work");
    let result = DirectOpenAISSEAdapter.run(&suite, &suite.runs[0], "PROMPT-MARKER", &work, None);
    assert!(result.ok, "{:?}", result.error);
    assert_eq!(result.content, "XY");
    assert_eq!(result.reasoning, "abc");
    assert_eq!(result.finish_reason.as_deref(), Some("stop"));
    assert_eq!(
        result.usage.get("total_tokens").and_then(|v| v.as_i64()),
        Some(9)
    );
    assert_eq!(
        result.extra_meta.get("wire_model").and_then(|v| v.as_str()),
        Some("demo-model")
    );
    let reasoning = fs::read_to_string(work.join("runs").join("r1").join("reasoning.txt")).unwrap();
    assert_eq!(reasoning, "abc");
    let req = captured.recv_timeout(Duration::from_secs(2)).unwrap();
    assert!(req.starts_with("POST "), "{req}");
    assert!(req
        .to_ascii_lowercase()
        .contains("accept: text/event-stream"));
    assert!(req.contains("SYS-MARKER"));
    assert!(req.contains("PROMPT-MARKER"));
    assert!(req.contains("demo-model"));
    let _ = fs::remove_dir_all(dir);
}

#[test]
fn direct_openai_http_status_and_timeout() {
    let dir = scratch();
    let missing = "m".repeat(700);
    let (url, _) = serve_once("HTTP/1.1 404 Not Found", "application/json", &missing);
    let suite = sse_suite(&dir, &url, 5);
    let result = DirectOpenAISSEAdapter.run(
        &suite,
        &suite.runs[0],
        "PROMPT-MARKER",
        &dir.join("work"),
        None,
    );
    assert!(!result.ok);
    assert_eq!(result.exit_code, 404);
    assert_eq!(
        result
            .extra_meta
            .get("http_status")
            .and_then(|v| v.as_i64()),
        Some(404)
    );
    assert_eq!(result.raw_output.chars().count(), 600);
    assert_eq!(
        result.error.as_deref(),
        Some(format!("HTTP 404: {}", "m".repeat(600)).as_str())
    );

    let (url, _) = serve_once("HTTP/1.1 429 Too Many Requests", "text/plain", "slow-down");
    let suite = sse_suite(&dir, &url, 5);
    let result = DirectOpenAISSEAdapter.run(
        &suite,
        &suite.runs[0],
        "PROMPT-MARKER",
        &dir.join("work"),
        None,
    );
    assert!(!result.ok);
    assert_eq!(result.exit_code, 1);
    assert_eq!(
        result
            .extra_meta
            .get("http_status")
            .and_then(|v| v.as_i64()),
        Some(429)
    );
    assert_eq!(result.error.as_deref(), Some("HTTP 429: slow-down"));
    assert_eq!(result.raw_output, "slow-down");

    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = listener.local_addr().unwrap().port();
    thread::spawn(move || {
        if let Ok((sock, _)) = listener.accept() {
            thread::sleep(Duration::from_secs(10));
            drop(sock);
        }
    });
    let suite = sse_suite(
        &dir,
        &format!("http://127.0.0.1:{port}/v1/chat/completions"),
        1,
    );
    let result = DirectOpenAISSEAdapter.run(
        &suite,
        &suite.runs[0],
        "PROMPT-MARKER",
        &dir.join("work"),
        None,
    );
    assert!(!result.ok);
    assert_eq!(result.exit_code, 1);
    assert!(result.elapsed_sec < 3.0, "elapsed {}", result.elapsed_sec);
    let err = result.error.unwrap_or_default();
    assert!(err.contains("CurlError"), "{err}");
    assert!(err.contains("timed out"), "{err}");
    assert!(result.extra_meta.get("http_status").is_none());
    let _ = fs::remove_dir_all(dir);
}

#[test]
fn manifest_retired_adapter_is_unknown() {
    let bin = env!("CARGO_BIN_EXE_abench");
    let dir = scratch();
    let retired = ["lite", "llm"].concat();
    let suite = dir.join("suite.json");
    write(
        &suite,
        &format!(
            r#"{{"suite_id":"s","output_dir":"{out}","user_prompt":"hi","runs":[{{"slug":"r","adapter":"{retired}","model":"m","out_filename":"r.md"}}]}}"#,
            out = dir.join("out").display(),
        ),
    );
    let out = Command::new(bin)
        .args(["validate", suite.to_str().unwrap()])
        .output()
        .unwrap();
    assert!(!out.status.success());
    let err = String::from_utf8_lossy(&out.stderr);
    assert!(
        err.contains(&format!("unknown adapter '{retired}'")),
        "{err}"
    );
    let _ = fs::remove_dir_all(dir);
}
