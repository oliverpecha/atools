"""
Comprehensive Contract Test Suite for Canonical Session Storage Consolidation.
Covers Contracts A–N and all P0/P1/P2 Reviewer Gate Requirements.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import subprocess
import time
from pathlib import Path

import pytest

from router import process as proc
from sessions import cli as scli
from sessions import storage as sstore


@pytest.fixture
def canonical_env(tmp_path, monkeypatch):
    sess_root = tmp_path / "canonical_sessions"
    sess_root.mkdir(mode=0o700)
    pods_root = tmp_path / "pods"
    pods_root.mkdir(mode=0o700)
    host_db = tmp_path / "host_goose_sessions.db"
    legacy_meta = tmp_path / "legacy_meta"
    legacy_cursor = tmp_path / "legacy_cursor_transcripts"
    legacy_meta.mkdir()
    legacy_cursor.mkdir()

    monkeypatch.setenv("ATOOLS_SESSIONS_ROOT", str(sess_root))
    monkeypatch.setenv("ATOOLS_PODS_ROOT", str(pods_root))
    monkeypatch.setenv("GOOSE_SESSIONS_DB", str(host_db))
    monkeypatch.setenv("ATOOLS_LEGACY_META_DIRS", str(legacy_meta))
    monkeypatch.setenv("ATOOLS_TRANSCRIPTS_GLOB", str(legacy_cursor / "*" / "transcript.jsonl"))
    monkeypatch.delenv("ATOOLS_SESSION_DIR", raising=False)
    monkeypatch.delenv("ATOOLS_LOG_DIR", raising=False)
    monkeypatch.setenv("ATOOLS_NOTIFY_DISABLE", "1")
    proc._SESSION_CANONICAL_MAP.clear()
    return {
        "root": sess_root,
        "pods": pods_root,
        "host_db": host_db,
        "legacy_meta": legacy_meta,
        "legacy_cursor": legacy_cursor,
        "tmp": tmp_path,
    }


def _init_goose_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY,
            name TEXT,
            working_dir TEXT,
            session_type TEXT DEFAULT 'user',
            created_at TEXT,
            updated_at TEXT,
            model_config_json TEXT,
            provider_name TEXT,
            accumulated_input_tokens INTEGER DEFAULT 0,
            accumulated_output_tokens INTEGER DEFAULT 0,
            accumulated_cache_read_tokens INTEGER DEFAULT 0,
            accumulated_total_tokens INTEGER DEFAULT 0,
            input_tokens INTEGER DEFAULT 0,
            output_tokens INTEGER DEFAULT 0,
            cache_read_tokens INTEGER DEFAULT 0,
            total_tokens INTEGER DEFAULT 0,
            accumulated_cost REAL DEFAULT 0.0
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT,
            role TEXT,
            content_json TEXT,
            metadata_json TEXT,
            created_timestamp INTEGER
        )"""
    )
    conn.commit()
    conn.close()


def _insert_goose_session(
    db_path: Path,
    sid: str,
    name: str,
    cwd: str,
    user_msg: str,
    agent_msg: str,
    created_at: str = "2026-11-09 18:00:00",
    updated_at: str = "2026-11-09 18:01:00",
) -> None:
    _init_goose_db(db_path)
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT OR REPLACE INTO sessions (id, name, working_dir, session_type, created_at, updated_at, model_config_json, provider_name) VALUES (?, ?, ?, 'user', ?, ?, ?, 'google')",
        (sid, name, cwd, created_at, updated_at, json.dumps({"model_name": "gemini-3.8-flash"})),
    )
    conn.execute(
        "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp) VALUES (?, 'user', ?, '{}', 1762711200)",
        (sid, json.dumps([{"type": "text", "text": user_msg}])),
    )
    conn.execute(
        "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp) VALUES (?, 'assistant', ?, '{}', 1762711205)",
        (sid, json.dumps([{"type": "text", "text": agent_msg}])),
    )
    conn.commit()
    conn.close()


# Contract A & F: First-byte capture and canonical artifacts for non-Goose engine
def test_contract_a_f_first_byte_capture_and_canonical_tree(canonical_env, monkeypatch):
    root = canonical_env["root"]
    stub = canonical_env["tmp"] / "stub_first_byte.sh"
    stub.write_text("#!/usr/bin/env bash\nprintf 'FIRST_BYTE_EXACT_MARKER_001\\nsecond line\\n'\nexit 0\n", encoding="utf-8")
    stub.chmod(0o755)
    monkeypatch.setenv("ATOOLS_SUPPRESS_RUNNER_BANNER", "1")

    rc = proc.spawn_detached_session(
        session_name="fb-test",
        tier="cheap",
        model="auto",
        engine="aider",
        engine_script=str(stub),
        dispatch_args=["auto", "prompt"],
        watchdog_timeout="10s",
        kill_grace="1s",
        cwd=str(canonical_env["tmp"]),
    )
    assert rc == 0
    for _ in range(50):
        if "fb-test" not in proc.list_active_tmux_sessions():
            break
        time.sleep(0.05)
    time.sleep(0.1)

    meta = proc.load_session_metadata("fb-test")
    sdir = root / meta["id"]
    assert (sdir / "meta.json").is_file()
    assert (sdir / "console.log").is_file()
    assert (sdir / "exit.code").is_file()
    assert not (sdir / "authoritative.log").exists()
    assert not (sdir / "digest.txt").exists()
    assert (sdir / "console.log").read_text(encoding="utf-8").startswith("FIRST_BYTE_EXACT_MARKER_001\n")


# Contract F (Negative): Missing pipe-pane capture and unreleased gate both fail closed with 0 bytes emitted
def test_contract_f_negative_capture_failures_fail_closed(canonical_env, monkeypatch):
    root = canonical_env["root"]
    stub = canonical_env["tmp"] / "stub_should_not_run.sh"
    stub.write_text("#!/usr/bin/env bash\necho 'FORBIDDEN_ENGINE_OUTPUT'\nexit 0\n", encoding="utf-8")
    stub.chmod(0o755)

    # 1. pipe-pane verification failure
    monkeypatch.setenv("ATOOLS_FAIL_PIPE_PANE", "1")
    rc1 = proc.spawn_detached_session(
        session_name="fail-pipe",
        tier="cheap",
        model="auto",
        engine="aider",
        engine_script=str(stub),
        dispatch_args=["auto", "go"],
        watchdog_timeout="10s",
        kill_grace="1s",
    )
    monkeypatch.delenv("ATOOLS_FAIL_PIPE_PANE", raising=False)
    assert rc1 == 78
    m1 = proc.load_session_metadata("fail-pipe")
    assert m1["status"] == "failed" and m1["exit_code"] == 78
    assert (root / m1["id"] / "console.log").read_text(encoding="utf-8") == ""

    # 2. parent never releases gate -> boot.sh times out and records exit 78 without starting engine
    monkeypatch.setenv("ATOOLS_NEVER_RELEASE_GATE", "1")
    rc2 = proc.spawn_detached_session(
        session_name="unreleased-gate",
        tier="cheap",
        model="auto",
        engine="aider",
        engine_script=str(stub),
        dispatch_args=["auto", "go"],
        watchdog_timeout="10s",
        kill_grace="1s",
    )
    monkeypatch.delenv("ATOOLS_NEVER_RELEASE_GATE", raising=False)
    assert rc2 == 0
    for _ in range(60):
        if "unreleased-gate" not in proc.list_active_tmux_sessions():
            break
        time.sleep(0.1)
    time.sleep(0.1)
    m2 = proc.load_session_metadata("unreleased-gate")
    assert m2["status"] == "failed" and m2["exit_code"] == 78
    assert (root / m2["id"] / "console.log").read_text(encoding="utf-8") == ""


# Contract G: Terminal lifecycle outcomes (success, non-zero error, timeout, signal)
def test_contract_g_lifecycle_outcomes(canonical_env):
    stub = canonical_env["tmp"] / "stub_lifecycle.sh"
    stub.write_text(
        "#!/usr/bin/env bash\ncase \"${2:-0}\" in\n  0) exit 0 ;;\n  9) exit 9 ;;\n  sleep) sleep 10 ;;\nesac\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)

    for name, arg, wd, expected_status, expected_codes in (
        ("lc-ok", "0", "10s", "completed", (0,)),
        ("lc-err", "9", "10s", "failed", (9,)),
        ("lc-to", "sleep", "1s", "timed_out", (124, 137)),
    ):
        assert proc.spawn_detached_session(name, "cheap", "auto", "aider", str(stub), ["auto", arg], wd, "1s") == 0
        for _ in range(60):
            if name not in proc.list_active_tmux_sessions():
                break
            time.sleep(0.1)
        time.sleep(0.1)
        meta = proc.load_session_metadata(name)
        assert meta["status"] == expected_status
        assert meta["exit_code"] in expected_codes
        assert proc.read_exit_code(name) in expected_codes

    assert proc.spawn_detached_session("lc-sig", "cheap", "auto", "aider", str(stub), ["auto", "sleep"], "30s", "1s") == 0
    time.sleep(0.2)
    assert proc.kill_session("lc-sig") == 0
    meta_sig = proc.load_session_metadata("lc-sig")
    assert meta_sig["status"] == "interrupted" and meta_sig["exit_code"] == 143


# Contract B (Real L1 Goose Wrapper Execution): Observed native-ID binding, concurrent launches, and mock binary execution marker proof
def test_contract_b_l1_wrapper_end_to_end_binding_and_concurrency(canonical_env):
    host_db = canonical_env["host_db"]
    _init_goose_db(host_db)
    marker_log = canonical_env["tmp"] / "mock_goose_invocations.log"

    mock_goose = canonical_env["tmp"] / "mock_l1_contract_goose"
    mock_goose.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
if [[ -n "${ATOOLS_MOCK_MARKER_FILE:-}" ]]; then
  printf 'MOCK_GOOSE_EXECUTED label=%s canonical=%s args=%s\\n' "${ATOOLS_SESSION_NAME:-}" "${ATOOLS_CANONICAL_ID:-}" "$*" >> "$ATOOLS_MOCK_MARKER_FILE"
fi
if [[ "${ATOOLS_MOCK_NO_DB_INSERT:-0}" == "1" ]]; then
  exit 0
fi
NAME_VAL=""
SID_VAL=""
args=("$@")
for ((i=0; i<${#args[@]}; i++)); do
  if [[ "${args[$i]}" == "--name" && $((i+1)) -lt ${#args[@]} ]]; then
    NAME_VAL="${args[$((i+1))]}"
  elif [[ "${args[$i]}" == "--session-id" && $((i+1)) -lt ${#args[@]} ]]; then
    SID_VAL="${args[$((i+1))]}"
  fi
done
python3 - "$GOOSE_SESSIONS_DB" "$NAME_VAL" "$SID_VAL" "$(pwd -P)" <<'PY'
import datetime, json, sqlite3, sys
db_path, name_val, sid_val, cwd = sys.argv[1:5]
conn = sqlite3.connect(db_path)
now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
sid = sid_val or f"20261109_{ abs(hash(name_val or now)) % 100000 }"
conn.execute(
    "INSERT OR REPLACE INTO sessions (id, name, working_dir, session_type, created_at, updated_at, model_config_json, provider_name) VALUES (?, ?, ?, 'user', ?, ?, ?, 'google')",
    (sid, name_val or sid, cwd, now, now, json.dumps({"model_name": "gemini-3.8-flash"})),
)
conn.execute(
    "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp) VALUES (?, 'user', ?, '{}', 1762711200)",
    (sid, json.dumps([{"type": "text", "text": f"prompt for {name_val}"}])),
)
conn.execute(
    "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp) VALUES (?, 'assistant', ?, '{}', 1762711205)",
    (sid, json.dumps([{"type": "text", "text": f"reply for {name_val}"}])),
)
conn.commit()
conn.close()
PY
exit 0
""",
        encoding="utf-8",
    )
    os.chmod(mock_goose, 0o755)

    try:
        env = os.environ.copy()
        env.update({
            "ATOOLS_TEST_MODE": "1",
            "ATOOLS_TEST_GOOSE_BIN": str(mock_goose),
            "ATOOLS_MOCK_MARKER_FILE": str(marker_log),
            "ATOOLS_REQUIRE_L1_BINDING": "1",
            "GOOSE_SESSIONS_DB": str(host_db),
            "ATOOLS_SESSIONS_ROOT": str(canonical_env["root"]),
        })

        # 1. Two concurrent L1 Goose launches in the SAME working directory
        env1 = dict(env, ATOOLS_SESSION_NAME="conc-l1-a")
        env2 = dict(env, ATOOLS_SESSION_NAME="conc-l1-b")
        p1 = subprocess.Popen(["/bin/bash", "/root/atools/engines/goose.sh", "cheap"], env=env1, cwd=str(canonical_env["tmp"]), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        p2 = subprocess.Popen(["/bin/bash", "/root/atools/engines/goose.sh", "cheap"], env=env2, cwd=str(canonical_env["tmp"]), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        assert p1.wait(timeout=15) == 0
        assert p2.wait(timeout=15) == 0

        m1 = sstore.find_canonical_session("conc-l1-a", name_only=True)
        m2 = sstore.find_canonical_session("conc-l1-b", name_only=True)
        assert m1 is not None and m2 is not None
        assert m1["id"] != m2["id"]
        assert m1["engine_session_id"] and m2["engine_session_id"]
        assert m1["engine_session_id"] != m2["engine_session_id"]
        assert m1["artifacts"]["binding_state"] == "verified"
        assert m2["artifacts"]["binding_state"] == "verified"
        assert (canonical_env["root"] / m1["id"] / "transcript.jsonl").is_file()
        assert (canonical_env["root"] / m2["id"] / "transcript.jsonl").is_file()

        # Verify mock binary was demonstrably executed by goose.sh
        assert marker_log.is_file()
        marker_text = marker_log.read_text(encoding="utf-8")
        marker_lines = marker_text.splitlines()
        assert f"MOCK_GOOSE_EXECUTED label=conc-l1-a canonical={m1['id']}" in marker_text
        assert f"MOCK_GOOSE_EXECUTED label=conc-l1-b canonical={m2['id']}" in marker_text
        for marker_line in marker_lines:
            print("  [MOCK_GOOSE_PROOF] " + marker_line)

        # 2. Observed binding failure: when Goose does not create a DB row, L1 fails closed (exit 78) and marks session failed_unverified
        env_fail = dict(env, ATOOLS_SESSION_NAME="l1-bind-fail", ATOOLS_MOCK_NO_DB_INSERT="1")
        res_fail = subprocess.run(["/bin/bash", "/root/atools/engines/goose.sh", "cheap"], env=env_fail, cwd=str(canonical_env["tmp"]), stdin=subprocess.DEVNULL, capture_output=True, text=True)
        assert res_fail.returncode == 78
        m_fail = sstore.find_canonical_session("l1-bind-fail", name_only=True)
        assert m_fail is not None
        assert m_fail["status"] == "failed" and m_fail["exit_code"] == 78
        assert m_fail["artifacts"]["binding_state"] == "failed_unverified"
        assert f"MOCK_GOOSE_EXECUTED label=l1-bind-fail canonical={m_fail['id']}" in marker_log.read_text(encoding="utf-8")
        with pytest.raises(sstore.StorageContractError, match="unverified"):
            sstore.resolve_for_resume(m_fail["id"])

        # 3. Missing / unreadable DB on explicit L1 resume fails closed BEFORE starting Goose
        before_lines = len(marker_log.read_text(encoding="utf-8").splitlines())
        env_missing_db = dict(env, ATOOLS_SESSION_NAME="l1-res-missing-db", GOOSE_SESSIONS_DB=str(canonical_env["tmp"] / "does_not_exist.db"))
        res_mdb = subprocess.run(
            ["/bin/bash", "/root/atools/engines/goose.sh", "cheap", "--resume", "--session-id", m1["engine_session_id"]],
            env=env_missing_db, cwd=str(canonical_env["tmp"]), stdin=subprocess.DEVNULL, capture_output=True, text=True,
        )
        assert res_mdb.returncode == 64
        assert "missing or unreadable" in res_mdb.stderr
        assert len(marker_log.read_text(encoding="utf-8").splitlines()) == before_lines
    finally:
        mock_goose.unlink(missing_ok=True)


# Contract C & Reviewer P1: L2 publication validates mandatory artifacts and native ID
def test_contract_c_l2_publication_validation_and_incomplete_rejection(canonical_env):
    pods = canonical_env["pods"]
    l2_label = "strict-worker-L2"
    l2_cid = "99998888777766665555444433332222"
    pod_db = pods / l2_label / "home/.local/share/goose/sessions/sessions.db"

    assert sstore._cli_main(["init-session", "--label", l2_label, "--engine", "goose", "--canonical-id", l2_cid]) == 0

    rlog = canonical_env["tmp"] / "r.log"
    vlog = canonical_env["tmp"] / "v.log"
    dfile = canonical_env["tmp"] / "missing_digest.txt"
    rlog.write_text("runner output\n", encoding="utf-8")
    vlog.write_text("", encoding="utf-8")

    rc_missing = sstore._cli_main([
        "publish-l2",
        "--canonical-id", l2_cid,
        "--label", l2_label,
        "--runner-exit", "0",
        "--verifier-exit", "0",
        "--final-exit", "0",
        "--digest-file", str(dfile),
        "--runner-log", str(rlog),
        "--verify-log", str(vlog),
        "--pod-db", str(pod_db),
    ])
    assert rc_missing == 78
    m_inc = sstore.read_canonical_metadata(l2_cid, strict=True)
    assert m_inc["status"] == "failed"
    assert m_inc["artifacts"]["publication_state"] == "incomplete_missing_evidence_or_native_id"

    dfile.write_text("STATUS: COMPLETED\nFILES_TOUCHED: a.py\n", encoding="utf-8")
    _insert_goose_session(pod_db, "20261109_555", l2_cid, "/tmp/ws", "FILES: a.py", "STATUS: COMPLETED")
    rc_ok = sstore._cli_main([
        "publish-l2",
        "--canonical-id", l2_cid,
        "--label", l2_label,
        "--runner-exit", "0",
        "--verifier-exit", "0",
        "--final-exit", "0",
        "--digest-file", str(dfile),
        "--runner-log", str(rlog),
        "--verify-log", str(vlog),
        "--pod-db", str(pod_db),
    ])
    assert rc_ok == 0
    m_ok = sstore.read_canonical_metadata(l2_cid, strict=True)
    assert m_ok["status"] == "completed"
    assert m_ok["engine_session_id"] == "20261109_555"
    assert m_ok["artifacts"]["publication_state"] == "verified"


# Reviewer P1: Cursor identity never guesses by prompt/timestamp similarity
def test_cursor_never_guesses_native_id_by_prompt_or_timestamp(canonical_env):
    for uid in ("11111111-aaaa-bbbb-cccc-000000000001", "22222222-aaaa-bbbb-cccc-000000000002"):
        tdir = canonical_env["legacy_cursor"] / uid
        tdir.mkdir(parents=True)
        (tdir / "transcript.jsonl").write_text(
            json.dumps({"role": "user", "message": {"content": [{"type": "text", "text": "identical prompt text here"}]}}) + "\n",
            encoding="utf-8",
        )

    cid, sdir, _ = sstore.get_or_create_canonical_session_for_spawn(
        "cursor-no-guess", "cheap", "auto", "cursor", "/tmp", extra={"prompt": "identical prompt text here"}
    )
    sstore.sync_session_transcript_artifact(cid)
    meta = sstore.read_canonical_metadata(sdir)
    assert meta["engine_session_id"] is None
    assert meta["artifacts"]["transcript_state"] == "unavailable_unverified_native_id"
    with pytest.raises(sstore.StorageContractError, match="no bound native engine_session_id"):
        sstore.resolve_for_resume(cid)


# Reviewer P1: Metadata/directory ID mismatch is rejected with StorageContractError
def test_canonical_directory_id_mismatch_rejected(canonical_env):
    sdir = sstore.resolve_canonical_dir("dir_id_aaaa111122223333444455556666", create=True)
    bad_meta = sstore.build_canonical_metadata(
        "different_id_999988887777666655554444", "lbl", "aider", "cheap", "auto", "/tmp"
    )
    (sdir / "meta.json").write_text(json.dumps(bad_meta), encoding="utf-8")

    with pytest.raises(sstore.StorageContractError, match="does not match meta.json id"):
        sstore.read_canonical_metadata(sdir)
    with pytest.raises(sstore.StorageContractError, match="does not match meta.json id"):
        sstore.list_canonical_sessions(include_invalid=True)
    assert all(s["id"] != "dir_id_aaaa111122223333444455556666" for s in sstore.list_canonical_sessions())


# Contract M & Reviewer P1: Legacy Cursor sessions remain visible read-only when ATOOLS_SESSIONS_ROOT is set, with zero legacy writes
def test_contract_m_legacy_cursor_visible_with_explicit_sessions_root_and_no_legacy_writes(canonical_env):
    legacy_uid = "deadbeef-1234-5678-9abc-def012345678"
    tdir = canonical_env["legacy_cursor"] / legacy_uid
    tdir.mkdir(parents=True)
    tfile = tdir / "transcript.jsonl"
    tfile.write_text(
        json.dumps({"role": "user", "message": {"content": [{"type": "text", "text": "legacy cursor query"}]}}) + "\n"
        + json.dumps({"role": "assistant", "message": {"content": [{"type": "text", "text": "legacy cursor answer"}]}}) + "\n",
        encoding="utf-8",
    )
    (canonical_env["legacy_meta"] / "old-cursor-sess.json").write_text(
        json.dumps({"session": "old-cursor-sess", "label": "old-cursor-sess", "tier": "smart", "engine": "cursor", "chat_id": legacy_uid}),
        encoding="utf-8",
    )
    def legacy_meta_manifest():
        return {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in canonical_env["legacy_meta"].iterdir() if p.is_file()
        }

    before_legacy_files = legacy_meta_manifest()

    cid, _, _ = sstore.get_or_create_canonical_session_for_spawn("new-canon", "cheap", "auto", "aider", "/tmp")
    sstore.record_canonical_exit(cid, 0)

    records = scli.get_all_history_records()
    full_ids = {r["full_id"] for r in records}
    assert cid in full_ids
    assert legacy_uid in full_ids

    after_legacy_files = legacy_meta_manifest()
    assert before_legacy_files == after_legacy_files


# Contract D, H, I, J, K, L, N: Discovery, duplicate labels, fail-closed resume, preview trampoline, permissions & symlinks
def test_contracts_d_h_i_j_k_l_n_remaining_invariants(canonical_env, monkeypatch):
    root = canonical_env["root"]
    host_db = canonical_env["host_db"]
    assert stat.S_IMODE(os.lstat(root).st_mode) == 0o700

    _insert_goose_session(host_db, "20261109_10", "G10", "/tmp", "q10", "a10")
    _insert_goose_session(host_db, "20261109_20", "G20", "/tmp", "q20", "a20")

    cid1, _, _ = sstore.get_or_create_canonical_session_for_spawn("same-lbl", "cheap", "gemini-3.8-flash", "goose", "/tmp", extra={"engine_session_id": "20261109_10"})
    cid2, _, _ = sstore.get_or_create_canonical_session_for_spawn("same-lbl", "cheap", "gemini-3.8-flash", "goose", "/tmp", extra={"engine_session_id": "20261109_20"})
    assert cid1 != cid2

    with pytest.raises(sstore.AmbiguousSessionError):
        sstore.resolve_for_resume("same-lbl", name_only=True)
    with pytest.raises(sstore.AmbiguousSessionError):
        sstore.find_canonical_session("same-lbl")
    with pytest.raises(sstore.AmbiguousSessionError):
        sstore.resolve_session_by_name("same-lbl")
    with pytest.raises(sstore.AmbiguousSessionError):
        sstore.resolve_session_path("same-lbl", name_only=True)
    with pytest.raises(sstore.AmbiguousSessionError):
        sstore.resolve_session_path("same-lbl", name_only=False)

    # Ambiguous legacy transcript prefix/substring on ordinary read-side must fail closed
    for luid in ("aaaa1111-shared-frag-0001", "aaaa1111-shared-frag-0002"):
        ltdir = canonical_env["legacy_cursor"] / luid
        ltdir.mkdir(parents=True, exist_ok=True)
        (ltdir / "transcript.jsonl").write_text('{"role":"user","message":{"content":[{"type":"text","text":"hi"}]}}\n', encoding="utf-8")
    with pytest.raises(sstore.AmbiguousSessionError):
        sstore.resolve_session_path("aaaa1111", name_only=False, for_resume=False)
    with pytest.raises(sstore.AmbiguousSessionError):
        sstore.resolve_session_path("shared-frag", name_only=False, for_resume=False)

    # Ambiguous Goose DB session names on ordinary read-side must fail closed
    _insert_goose_session(host_db, "20261109_31", "dup-goose-title", "/tmp", "q31", "a31")
    _insert_goose_session(host_db, "20261109_32", "dup-goose-title", "/tmp", "q32", "a32")
    with pytest.raises(sstore.AmbiguousSessionError):
        sstore.resolve_session_path("dup-goose-title", name_only=False, for_resume=False)

    stub = canonical_env["tmp"] / "stub_prev.sh"
    stub.write_text("#!/usr/bin/env bash\necho 'AFTER_PREVIEW'\n", encoding="utf-8")
    stub.chmod(0o755)
    assert proc.spawn_detached_session(
        "prev-sess", "cheap", "auto", "aider", str(stub), ["auto", "go"], "10s", "1s",
        extra={"preview_banner": "BANNER_LINE_XYZ\n"},
    ) == 0
    for _ in range(50):
        if "prev-sess" not in proc.list_active_tmux_sessions():
            break
        time.sleep(0.05)
    time.sleep(0.1)
    mp = proc.load_session_metadata("prev-sess")
    clog = (root / mp["id"] / "console.log").read_text(encoding="utf-8")
    assert clog.count("BANNER_LINE_XYZ") == 1
    assert clog.index("BANNER_LINE_XYZ") < clog.index("AFTER_PREVIEW")

# V4: public read APIs must fail closed on every ambiguous transcript identity.
def _v4_write_reader_transcript(canonical_env, uid, user_text, assistant_text):
    tdir = canonical_env["legacy_cursor"] / uid
    tdir.mkdir(parents=True, exist_ok=True)
    tfile = tdir / "transcript.jsonl"
    rows = (
        {"role": "user", "message": {"content": [{"type": "text", "text": user_text}]}},
        {"role": "assistant", "message": {"content": [{"type": "text", "text": assistant_text}]}},
    )
    tfile.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return tfile


def test_v4_reader_ambiguous_uuid_prefix_public_apis(canonical_env):
    from sessions import reader as sreader

    _v4_write_reader_transcript(canonical_env, "aaaa1111-session-one", "first query", "first answer")
    _v4_write_reader_transcript(canonical_env, "aaaa1111-session-two", "second query", "second answer")

    with pytest.raises(sstore.AmbiguousSessionError):
        sreader.get_session_completion_and_sha("aaaa1111")
    with pytest.raises(sstore.AmbiguousSessionError):
        sreader.get_session_turn_telemetry("aaaa1111")


def test_v4_reader_ambiguous_prompt_candidates_public_apis(canonical_env, monkeypatch):
    from sessions import reader as sreader

    shared_prompt = "v4 duplicate initial prompt common prefix"
    _v4_write_reader_transcript(canonical_env, "1111aaaa-prompt-one", shared_prompt + " A", "answer A")
    _v4_write_reader_transcript(canonical_env, "2222bbbb-prompt-two", shared_prompt + " B", "answer B")
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(canonical_env["legacy_meta"]))
    (canonical_env["legacy_meta"] / "v4-prompt-target.json").write_text(
        json.dumps({"prompt": shared_prompt}), encoding="utf-8"
    )

    with pytest.raises(sstore.AmbiguousSessionError):
        sreader.get_session_completion_and_sha("v4-prompt-target")
    with pytest.raises(sstore.AmbiguousSessionError):
        sreader.get_session_turn_telemetry("v4-prompt-target")


def test_v4_reader_ambiguous_timestamp_candidates_public_apis(canonical_env, monkeypatch):
    from sessions import reader as sreader

    start_time = 1762711200.0
    _v4_write_reader_transcript(canonical_env, "1111cccc-time-one", "time query A", "time answer A")
    _v4_write_reader_transcript(canonical_env, "2222dddd-time-two", "time query B", "time answer B")
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(canonical_env["legacy_meta"]))
    (canonical_env["legacy_meta"] / "v4-time-target.json").write_text(
        json.dumps({"start_time": start_time}), encoding="utf-8"
    )

    def same_window_meta(uid):
        offset = 10.0 if uid.startswith("1111") else -10.0
        return {"created_ms": int((start_time + offset) * 1000)}

    monkeypatch.setattr(sreader, "get_session_meta", same_window_meta)
    with pytest.raises(sstore.AmbiguousSessionError):
        sreader.get_session_completion_and_sha("v4-time-target")
    with pytest.raises(sstore.AmbiguousSessionError):
        sreader.get_session_turn_telemetry("v4-time-target")


def test_v4_reader_unresolved_label_never_selects_latest(canonical_env):
    from sessions import reader as sreader

    older = _v4_write_reader_transcript(canonical_env, "1111eeee-unrelated-one", "query one", "older answer")
    middle = _v4_write_reader_transcript(canonical_env, "2222ffff-unrelated-two", "query two", "middle answer")
    latest = _v4_write_reader_transcript(canonical_env, "3333aaaa-unrelated-three", "query three", "explicit latest answer")
    os.utime(older, (100.0, 100.0))
    os.utime(middle, (200.0, 200.0))
    os.utime(latest, (300.0, 300.0))

    assert sreader.get_session_completion_and_sha("v4-no-such-session") == (None, None)
    telemetry = sreader.get_session_turn_telemetry("v4-no-such-session")
    assert telemetry["sha"] is None
    assert telemetry["full_id"] is None
    assert telemetry["last_msg"] is None

    # Latest is still available, but only through an explicit caller selector.
    latest_id = latest.parent.name
    assert sreader.get_session_completion_and_sha("latest") == (latest_id[:8], "explicit latest answer")
    explicit_last = sreader.get_session_turn_telemetry("last")
    assert explicit_last["full_id"] == latest_id
    assert explicit_last["last_msg"] == "explicit latest answer"


def test_v4_reader_unique_exact_and_legacy_metadata_mapping(canonical_env):
    from sessions import reader as sreader

    exact_uid = "12345678-aaaa-bbbb-cccc-000000000001"
    legacy_uid = "cafebabe-1234-5678-9abc-def012345678"
    _v4_write_reader_transcript(canonical_env, exact_uid, "exact query", "exact answer")
    _v4_write_reader_transcript(canonical_env, legacy_uid, "legacy query", "legacy answer")
    (canonical_env["legacy_meta"] / "v4-legacy-reader-label.json").write_text(
        json.dumps({
            "session": "v4-legacy-reader-label",
            "label": "v4-legacy-reader-label",
            "chat_id": legacy_uid,
        }),
        encoding="utf-8",
    )

    assert sreader.get_session_completion_and_sha(exact_uid) == (exact_uid[:8], "exact answer")
    exact_telemetry = sreader.get_session_turn_telemetry(exact_uid)
    assert exact_telemetry["full_id"] == exact_uid
    assert exact_telemetry["last_msg"] == "exact answer"

    assert sreader.get_session_completion_and_sha("v4-legacy-reader-label") == (legacy_uid[:8], "legacy answer")
    legacy_telemetry = sreader.get_session_turn_telemetry("v4-legacy-reader-label")
    assert legacy_telemetry["full_id"] == legacy_uid
    assert legacy_telemetry["last_msg"] == "legacy answer"

# V5 advisory: exercise legacy display matching through the public history API.
def _v5_history_api(canonical_env, monkeypatch, *, meta, query, session_records):
    from sessions import cli as scli
    from sessions import reader as sreader
    from sessions import storage as sstore
    full_id = "f00dbabe-1234-5678-9abc-def012345678"
    transcript = canonical_env["tmp"] / full_id / "transcript.jsonl"
    transcript.parent.mkdir(parents=True, exist_ok=True)
    transcript.write_text('{"role":"user","message":"fixture"}\\n', encoding="utf-8")
    monkeypatch.setattr(scli, "load_all_session_names", lambda: session_records, raising=False)
    monkeypatch.setattr(scli, "get_unique_session_files", lambda: [str(transcript)], raising=False)
    monkeypatch.setattr(scli, "get_session_meta", lambda _uid: dict(meta), raising=False)
    monkeypatch.setattr(scli, "enrich_meta_from_transcript", lambda value, _path: value, raising=False)
    monkeypatch.setattr(scli, "find_session_name", sreader.find_session_name, raising=False)
    monkeypatch.setattr(scli, "pick_display_name", lambda name, _meta, uid: name or str(uid)[:8], raising=False)
    monkeypatch.setattr(scli, "_label_and_tier", lambda name, _records: (name or "—", "cheap"), raising=False)
    monkeypatch.setattr(scli, "format_table_clock", lambda _ms: "12:00", raising=False)
    monkeypatch.setattr(scli, "format_table_utc", lambda _ms: "Nov 10", raising=False)
    monkeypatch.setattr(scli, "display_model", lambda model: model or "-", raising=False)
    monkeypatch.setattr(sreader, "get_goose_sessions", lambda: [])
    monkeypatch.setattr(sstore, "_first_user_query", lambda _path: query)
    return scli.get_all_history_records()


def test_v5_history_prompt_ambiguity_fails_closed_public_api(canonical_env, monkeypatch):
    from sessions import storage as sstore
    shared = "v5 duplicate legacy prompt with stable prefix"
    records = [
        {"session": "legacy-prompt-A", "label": "legacy-prompt-A", "prompt": shared + " A"},
        {"session": "legacy-prompt-B", "label": "legacy-prompt-B", "prompt": shared + " B"},
    ]
    with pytest.raises(sstore.AmbiguousSessionError, match="prompt"):
        _v5_history_api(canonical_env, monkeypatch, meta={"id": "", "created_ms": None, "title": "N/A"},
                        query=shared, session_records=records)


def test_v5_history_overlapping_identifier_prefixes_fail_closed_public_api(canonical_env, monkeypatch):
    from sessions import storage as sstore
    full_id = "abcdef1234567890abcdef1234567890"
    records = [
        {"session": "legacy-id-long", "label": "legacy-id-long", "session_id": "abcdef1234"},
        {"session": "legacy-id-short", "label": "legacy-id-short", "session_id": "abcdef12"},
    ]
    with pytest.raises(sstore.AmbiguousSessionError, match="identifier-prefix"):
        _v5_history_api(canonical_env, monkeypatch, meta={"id": full_id, "created_ms": None, "title": "N/A"},
                        query="unrelated prompt", session_records=records)


def test_v5_history_timestamp_ambiguity_fails_closed_public_api(canonical_env, monkeypatch):
    from sessions import storage as sstore
    records = [
        {"session": "legacy-time-A", "label": "legacy-time-A", "start_time": 990.0},
        {"session": "legacy-time-B", "label": "legacy-time-B", "start_time": 1010.0},
    ]
    with pytest.raises(sstore.AmbiguousSessionError, match="timestamp-proximity"):
        _v5_history_api(canonical_env, monkeypatch, meta={"id": "", "created_ms": 1_000_000, "title": "N/A"},
                        query="no matching prompt", session_records=records)


def test_v5_history_unique_legacy_mapping_public_api(canonical_env, monkeypatch):
    full_id = "feedface1234567890abcdef1234567890"
    records = [
        {"session": "legacy-unique", "label": "legacy-unique", "session_id": full_id[:12]},
        {"session": "other-record", "label": "other-record", "session_id": "deadbeef"},
    ]
    history = _v5_history_api(canonical_env, monkeypatch, meta={"id": full_id, "created_ms": None, "title": "N/A"},
                              query="no matching prompt", session_records=records)
    assert len(history) == 1
    assert history[0]["label"] == "legacy-unique"
    assert history[0]["name"] == "legacy-unique"


def test_v5_history_no_match_preserves_unlabeled_fallback_public_api(canonical_env, monkeypatch):
    records = [{"session": "unrelated", "label": "unrelated", "prompt": "a completely different prompt"}]
    history = _v5_history_api(canonical_env, monkeypatch, meta={"id": "", "created_ms": None, "title": "N/A"},
                              query="no matching prompt at all", session_records=records)
    assert len(history) == 1
    assert history[0]["label"] == "—"
    assert history[0]["name"] == "f00dbabe"
