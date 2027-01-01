// SPDX-License-Identifier: Apache-2.0
//! Deterministic ACP NDJSON replay, Goose dedup, ledger, SHA-256, and manifest tests.

use acp_exec::events::{EventCursorReader, EventSpoolWriter};
use acp_exec::ledger::Ledger;
use acp_exec::manifest::{
    sha256_hex, verify_manifest, write_exit_code, write_manifest, RunManifest,
};
use acp_exec::protocol::{
    encode_ndjson_line, parse_inbound_ndjson, ElicitationRequest, ExecMode, OutboundFrame,
    PermissionRequest, PromptParams, SessionNewParams, SessionUpdate,
};
use serde_json::{json, Value};
use std::fs;
use std::io::Cursor;
use tempfile::TempDir;

fn corpus_45() -> String {
    let mut lines = Vec::new();
    lines.push(
        r#"{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":1,"agentCapabilities":{}}}"#.into(),
    );
    lines.push(r#"{"jsonrpc":"2.0","id":2,"result":{"sessionId":"sess_replay"}}"#.into());
    for i in 0..38 {
        lines.push(format!(
            r#"{{"jsonrpc":"2.0","method":"session/update","params":{{"sessionId":"sess_replay","update":{{"sessionUpdate":"agent_message_chunk","content":{{"type":"text","text":"chunk-{i}"}}}}}}}}"#
        ));
    }
    lines.push(r#"{"jsonrpc":"2.0","id":10,"method":"session/request_permission","params":{"sessionId":"sess_replay","options":[{"optionId":"allow","name":"Allow","kind":"allow_once"}],"toolCall":{"toolCallId":"call_1","title":"read"}}}"#.into());
    lines.push(r#"{"jsonrpc":"2.0","id":11,"method":"elicitation/create","params":{"mode":"form","sessionId":"sess_replay","message":"Need a name","requestedSchema":{"type":"object","properties":{"name":{"type":"string"}}}}}"#.into());
    lines.push(r#"{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"sess_replay","update":{"sessionUpdate":"usage_update","used":120,"size":200000,"cost":{"amount":0.012,"currency":"USD"}}}}"#.into());
    lines.push(r#"{"jsonrpc":"2.0","id":3,"result":{"stopReason":"end_turn","usage":{"totalTokens":30,"inputTokens":20,"outputTokens":10,"cachedReadTokens":4,"cachedWriteTokens":2}}}"#.into());
    lines.push(r#"{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"sess_replay","update":{"sessionUpdate":"session_info_update","title":"done"}}}"#.into());
    assert_eq!(lines.len(), 45);
    let mut body = lines.join("\n");
    body.push('\n');
    body
}

#[test]
fn nist_sha256_vectors() {
    assert_eq!(
        sha256_hex(b""),
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    );
    assert_eq!(
        sha256_hex(b"abc"),
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    );
    assert_eq!(
        sha256_hex(b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq"),
        "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1"
    );
}

#[test]
fn ndjson_replay_45_frames() {
    let replay = parse_inbound_ndjson(Cursor::new(corpus_45())).expect("parse 45");
    assert_eq!(replay.frames.len(), 45);
    assert_eq!(replay.skipped_duplicates, 0);
    assert!(replay.truncated_tail.is_none());
    assert_eq!(
        replay.frames[1]
            .result
            .as_ref()
            .and_then(|r| r.get("sessionId"))
            .and_then(Value::as_str),
        Some("sess_replay")
    );
    let update: SessionUpdate = replay.frames[2].session_update().expect("session update");
    assert_eq!(update.session_id, "sess_replay");
    let perm: PermissionRequest = replay.frames[40]
        .permission_request()
        .expect("permission request");
    assert_eq!(perm.session_id, "sess_replay");
    let elic: ElicitationRequest = replay.frames[41]
        .elicitation_request()
        .expect("elicitation request");
    assert_eq!(elic.message, "Need a name");
    assert_eq!(replay.frames[43].stop_reason(), Some("end_turn"));

    let encoded = encode_ndjson_line(
        &OutboundFrame::session_new(
            2,
            &SessionNewParams {
                cwd: "/tmp/work".into(),
                mcp_servers: vec![],
            },
        )
        .expect("session_new"),
    )
    .expect("encode");
    assert!(encoded.ends_with('\n'));
    assert!(encoded.contains("session/new"));

    let dir = TempDir::new().expect("tempdir");
    let events_path = dir.path().join("events.jsonl");
    let mut writer = EventSpoolWriter::create(&events_path).expect("spool");
    for (i, frame) in replay.frames.iter().enumerate() {
        let kind = frame
            .method
            .clone()
            .unwrap_or_else(|| "response".to_string());
        writer
            .append(
                &kind,
                serde_json::to_value(frame).expect("frame json"),
                1_000 + i as u64,
            )
            .expect("append");
    }
    assert_eq!(writer.total_seq(), 45);
    let mut reader = EventCursorReader::open(&events_path).expect("cursor");
    let first = reader.tail().expect("tail");
    assert_eq!(first.len(), 45);
    assert_eq!(first[0].seq, 1);
    assert_eq!(first[44].seq, 45);
    assert_eq!(reader.seq_cursor(), 45);
    assert!(reader.byte_cursor() > 0);
    assert!(reader.tail().expect("second tail").is_empty());
}

#[test]
fn goose_live_transcript_and_fallback_dedup() {
    let ndjson = concat!(
        r#"{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"s","update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"keep"}}}}"#,
        "\n",
        r#"{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"s","update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"dup-live"}},"_meta":{"goose":{"liveTranscript":true}}}}"#,
        "\n",
        r#"{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"s","update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"dup-fallback"},"_meta":{"goose":{"fallbackContent":true}}}}}"#,
        "\n",
        r#"{"jsonrpc":"2.0","method":"session/update","_meta":{"goose":{"liveTranscript":true}},"params":{"sessionId":"s","update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"dup-top"}}}}"#,
        "\n",
        r#"{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"s","update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"keep-2"}}}}"#,
        "\n",
    );
    let replay = parse_inbound_ndjson(Cursor::new(ndjson)).expect("dedup parse");
    assert_eq!(replay.skipped_duplicates, 3);
    assert_eq!(replay.frames.len(), 2);
    let texts: Vec<&str> = replay
        .frames
        .iter()
        .filter_map(|f| {
            f.params
                .as_ref()?
                .get("update")?
                .get("content")?
                .get("text")?
                .as_str()
        })
        .collect();
    assert_eq!(texts, ["keep", "keep-2"]);
}

#[test]
fn truncated_tail_eof_recovery() {
    let mut ndjson = corpus_45();
    ndjson.push_str(
        r#"{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"sess_replay""#,
    );
    let replay = parse_inbound_ndjson(Cursor::new(ndjson)).expect("truncated parse");
    assert_eq!(replay.frames.len(), 45);
    let tail = replay.truncated_tail.expect("TruncatedTail");
    assert_eq!(tail.kind, "TruncatedTail");
    assert!(tail.raw.contains("session/update"));
}

#[test]
fn ledger_totals_from_usage_and_end_turn() {
    let ndjson = concat!(
        r#"{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"s","update":{"sessionUpdate":"usage_update","used":50,"size":1000,"cost":{"amount":0.01,"currency":"USD"},"inputTokens":8,"outputTokens":2,"cachedReadTokens":1,"cachedWriteTokens":1}}}"#,
        "\n",
        r#"{"jsonrpc":"2.0","id":3,"result":{"stopReason":"end_turn","usage":{"totalTokens":30,"inputTokens":20,"outputTokens":10,"cachedReadTokens":4,"cachedWriteTokens":2}}}"#,
        "\n",
        r#"{"jsonrpc":"2.0","id":4,"result":{"stopReason":"end_turn","usage":{"totalTokens":12,"inputTokens":7,"outputTokens":5,"cachedReadTokens":1,"cachedWriteTokens":0}}}"#,
        "\n",
        r#"{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"s","update":{"sessionUpdate":"usage_update","used":90,"size":1000,"cost":{"amount":0.04,"currency":"USD"}}}}"#,
        "\n",
    );
    let replay = parse_inbound_ndjson(Cursor::new(ndjson)).expect("ledger parse");
    let mut ledger = Ledger::new();
    for frame in &replay.frames {
        ledger.observe_inbound(frame);
    }
    assert_eq!(ledger.input_tokens, 35);
    assert_eq!(ledger.output_tokens, 17);
    assert_eq!(ledger.cache_read_tokens, 6);
    assert_eq!(ledger.cache_write_tokens, 3);
    assert_eq!(ledger.turns, 2);
    assert!((ledger.total_cost_usd - 0.04).abs() < 1e-12);

    let dir = TempDir::new().expect("tempdir");
    let path = dir.path().join("ledger.json");
    ledger.write_atomic(&path).expect("write ledger");
    let loaded = Ledger::load(&path).expect("load ledger");
    assert_eq!(loaded, ledger);
}

#[test]
fn manifest_tamper_verification() {
    let dir = TempDir::new().expect("tempdir");
    let events_path = dir.path().join("events.jsonl");
    let mut writer = EventSpoolWriter::create(&events_path).expect("spool");
    writer
        .append("session/update", json!({"n": 1}), 10)
        .expect("append");
    writer
        .append("response", json!({"stopReason": "end_turn"}), 20)
        .expect("append");
    let events = fs::read(&events_path).expect("read events");
    let manifest = RunManifest {
        run_id: "run-1".into(),
        engine: "goose".into(),
        model: "test-model".into(),
        mode: ExecMode::Oneshot.as_str().to_string(),
        events_sha256: sha256_hex(&events),
        events_bytes: events.len() as u64,
        total_seq: writer.total_seq(),
        exit_code: 0,
        started_at_ms: 10,
        finished_at_ms: 20,
    };
    write_manifest(dir.path(), &manifest).expect("write manifest");
    write_exit_code(dir.path(), 0).expect("write exit");
    let verified = verify_manifest(dir.path()).expect("verify");
    assert_eq!(verified, manifest);

    let typed_new = SessionNewParams {
        cwd: "/tmp/work".into(),
        mcp_servers: vec![],
    };
    let typed_prompt = PromptParams {
        session_id: "sess_replay".into(),
        prompt: vec![json!({"type": "text", "text": "hi"})],
    };
    assert_eq!(typed_new.cwd, "/tmp/work");
    assert_eq!(typed_prompt.session_id, "sess_replay");
    assert_eq!(ExecMode::Batch.as_str(), "batch");
    assert_eq!(ExecMode::Interactive.as_str(), "interactive");

    let mut tampered = events;
    tampered[0] ^= 0x01;
    fs::write(&events_path, tampered).expect("tamper events");
    let err = verify_manifest(dir.path()).expect_err("tamper must fail");
    let msg = err.to_string();
    assert!(msg.contains("mismatch"), "{msg}");
}
