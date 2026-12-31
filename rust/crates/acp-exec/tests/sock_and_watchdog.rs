// SPDX-License-Identifier: Apache-2.0
//! Tempdir Unix sockets, HumanGate allow_always strip, stderr flood, watchdog.

use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

use acp_exec::sock::{
    bind_sock, check_run_id, check_sock_path, run_sock_path, serve_ctl_conn, serve_tctl_conn,
    sock_path_len, strip_allow_always, SockClient, TctlStore, CTL_SOCK_NAME, MAX_SOCK_PATH_BYTES,
    TCTL_SOCK_NAME,
};
use acp_exec::stderr_ring::{StderrRing, STDERR_RING_BYTES};
use acp_exec::watchdog::{TerminationReason, Watchdog};
use serde_json::json;
use tempfile::tempdir;

fn connect_retry(path: &std::path::Path) -> SockClient {
    let deadline = Instant::now() + Duration::from_secs(2);
    loop {
        match SockClient::connect(path) {
            Ok(client) => return client,
            Err(err) => {
                if Instant::now() > deadline {
                    panic!("connect {}: {err}", path.display());
                }
                thread::sleep(Duration::from_millis(10));
            }
        }
    }
}

fn spawn_stderr_flood() -> std::process::Child {
    Command::new("/bin/sh")
        .arg("-c")
        .arg("dd if=/dev/zero bs=160000 count=1 2>/dev/null | tr '\\0' '\\n' >&2")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn flood")
}

#[test]
fn run_id_and_sun_len_guards() {
    assert!(check_run_id("r_0123456789abcdef").is_ok());
    assert!(check_run_id("r_0123456789abcde").is_err());
    assert!(check_run_id("r_0123456789ABCDEF").is_err());
    assert!(check_run_id("x_0123456789abcdef").is_err());
    assert!(check_run_id("r_0123456789abcdeg").is_err());

    let dir = tempdir().expect("tempdir");
    let ok = run_sock_path(dir.path(), "r_0123456789abcdef", CTL_SOCK_NAME).expect("short path");
    assert!(sock_path_len(&ok) < MAX_SOCK_PATH_BYTES);
    assert!(run_sock_path(dir.path(), "R_0123456789abcdef", CTL_SOCK_NAME).is_err());

    let mut long = PathBuf::from("/tmp/");
    long.push("p".repeat(MAX_SOCK_PATH_BYTES));
    assert!(sock_path_len(&long) >= MAX_SOCK_PATH_BYTES);
    assert!(check_sock_path(&long).is_err());
    assert!(bind_sock(&long).is_err());
}

#[test]
fn ctl_sock_roundtrip_and_allow_always_strip() {
    let dir = tempdir().expect("tempdir");
    let path = dir.path().join(CTL_SOCK_NAME);
    let listener = bind_sock(&path).expect("bind ctl");
    let server = thread::spawn(move || serve_ctl_conn(&listener).expect("serve ctl"));

    let mut client = connect_retry(&path);
    let pong = client.call(&json!({"op": "ping"})).expect("ping");
    assert_eq!(pong["op"], "pong");
    assert_eq!(pong["ok"], true);

    let prompt = client
        .call(&json!({"op": "prompt", "text": "hello"}))
        .expect("prompt");
    assert_eq!(prompt["ok"], true);

    let elicit = client
        .call(&json!({"op": "elicitation_reply", "value": "ok"}))
        .expect("elicitation");
    assert_eq!(elicit["ok"], true);

    let cancel = client.call(&json!({"op": "cancel"})).expect("cancel");
    assert_eq!(cancel["ok"], true);

    let reply = client
        .call(&json!({
            "op": "permission_reply",
            "decision": "allow_always",
            "optionId": "allow_always",
            "allow_always": true
        }))
        .expect("permission_reply");
    assert_eq!(reply["ok"], true);
    assert_eq!(reply["stripped"], true);
    let payload = &reply["payload"];
    assert_eq!(payload["decision"], "allow_once");
    assert_eq!(payload["optionId"], "allow_once");
    assert!(payload.get("allow_always").is_none());
    let encoded = payload.to_string();
    assert!(!encoded.contains("allow_always"));

    let once = client
        .call(&json!({"op": "permission_reply", "decision": "allow_once"}))
        .expect("allow_once");
    assert_eq!(once["stripped"], false);
    assert_eq!(once["payload"]["decision"], "allow_once");

    drop(client);
    server.join().expect("ctl server");
}

#[test]
fn tctl_sock_ask_patch_and_view() {
    let dir = tempdir().expect("tempdir");
    let path = dir.path().join(TCTL_SOCK_NAME);
    let listener = bind_sock(&path).expect("bind tctl");
    let server = thread::spawn(move || {
        let mut store = TctlStore::default();
        serve_tctl_conn(&listener, &mut store).expect("serve tctl");
        store
    });

    let mut client = connect_retry(&path);
    let ask = client
        .call(&json!({"op": "ask", "question": "continue?"}))
        .expect("ask");
    assert_eq!(ask["ok"], true);

    let patched = client
        .call(&json!({
            "op": "state_patch",
            "expect_rev": 0,
            "patch": {"phase": "run", "n": 1}
        }))
        .expect("patch");
    assert_eq!(patched["ok"], true);
    assert_eq!(patched["rev"], 1);
    assert_eq!(patched["data"]["phase"], "run");

    let conflict = client
        .call(&json!({
            "op": "state_patch",
            "expect_rev": 0,
            "patch": {"phase": "stale"}
        }))
        .expect("conflict");
    assert_eq!(conflict["ok"], false);
    assert_eq!(conflict["error"], "conflict");
    assert_eq!(conflict["rev"], 1);

    let view = client
        .call(&json!({"op": "view_publish", "view": {"text": "hi"}}))
        .expect("view");
    assert_eq!(view["ok"], true);

    drop(client);
    let store = server.join().expect("tctl server");
    assert_eq!(store.rev, 1);
    assert_eq!(store.data["phase"], "run");
}

#[test]
fn strip_allow_always_rewrites_nested_payloads() {
    let mut v = json!({
        "outcome": {"optionId": "allow_always"},
        "nested": ["allow_always", {"k": "allow_once"}]
    });
    assert!(strip_allow_always(&mut v) >= 2);
    assert_eq!(v["outcome"]["optionId"], "allow_once");
    assert_eq!(v["nested"][0], "allow_once");
}

#[test]
fn stderr_flood_does_not_deadlock() {
    let mut child = spawn_stderr_flood();
    let stderr = child.stderr.take().expect("stderr pipe");
    let mut ring = StderrRing::spawn(stderr);

    let deadline = Instant::now() + Duration::from_secs(8);
    let status = loop {
        if let Some(st) = child.try_wait().expect("try_wait") {
            break st;
        }
        if Instant::now() > deadline {
            let _ = child.kill();
            panic!("stderr flood deadlocked the child pipe");
        }
        thread::sleep(Duration::from_millis(10));
    };
    assert!(status.success(), "flood child status {status}");
    ring.join();

    let mut child = spawn_stderr_flood();
    let stderr = child.stderr.take().expect("stderr pipe 2");
    let mut ring = StderrRing::spawn(stderr);
    let status = child.wait().expect("wait flood 2");
    assert!(status.success());
    ring.join();
    let snap = ring.snapshot();
    assert!(
        snap.total_bytes > 128 * 1024,
        "expected >128KiB stderr, got {}",
        snap.total_bytes
    );
    assert!(snap.bytes.len() <= STDERR_RING_BYTES);
    assert!(snap.line_count > 0);
}

#[test]
fn idle_and_empty_turn_watchdog_triggers() {
    let idle = Watchdog::new(Duration::from_secs(30), Duration::from_millis(40), 8);
    thread::sleep(Duration::from_millis(70));
    assert_eq!(idle.poll(), Some(TerminationReason::Idle));

    let mut progress = Watchdog::new(Duration::from_secs(30), Duration::from_millis(80), 8);
    thread::sleep(Duration::from_millis(30));
    progress.note_progress();
    thread::sleep(Duration::from_millis(30));
    assert_eq!(progress.poll(), None);

    let mut empty = Watchdog::new(Duration::from_secs(30), Duration::from_secs(30), 3);
    empty.note_turn(true);
    empty.note_turn(true);
    assert_eq!(empty.poll(), None);
    empty.note_turn(true);
    assert_eq!(empty.poll(), Some(TerminationReason::EmptyTurns));
    empty.note_turn(false);
    assert_eq!(empty.poll(), None);

    let wall = Watchdog::new(Duration::from_millis(30), Duration::from_secs(30), 8);
    thread::sleep(Duration::from_millis(50));
    assert_eq!(wall.poll(), Some(TerminationReason::WallClock));
}

#[test]
fn ctl_path_helper_uses_run_dir() {
    let dir = tempdir().expect("tempdir");
    let p = run_sock_path(dir.path(), "r_aaaaaaaaaaaaaaaa", TCTL_SOCK_NAME).unwrap();
    assert!(p.ends_with(TCTL_SOCK_NAME));
}
