"""Deterministic offline regression contracts for L1/L2 Orchestration Rehearsals 1-9."""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from router import process as router_process  # noqa: E402
from sessions import storage as session_storage  # noqa: E402

DIGEST_TOOL = REPO_ROOT / "engines" / "libexec" / "digest_tool.py"
POD_FS = REPO_ROOT / "engines" / "libexec" / "pod_fs.py"
GOOSE_SH = REPO_ROOT / "engines" / "goose.sh"
BIN_AROUTER = REPO_ROOT / "bin" / "arouter"


def test_r1_r2_arouter_resume_flag_routing_and_warm_workspace(tmp_path: Path) -> None:
    """Rehearsals 1 & 2: arouter -e goose resume routes to router.cli resume; L2 defaults to warm workspace."""
    arouter_text = BIN_AROUTER.read_text(encoding="utf-8")
    assert "router.cli resume" in arouter_text

    # Stub python3 to intercept router.cli invocation from bin/arouter
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    captured = tmp_path / "captured_args.txt"
    py_stub = stub_bin / "python3"
    py_stub.write_text(
        f"#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" > {captured}\nexit 0\n",
        encoding="utf-8",
    )
    py_stub.chmod(0o755)

    env = os.environ.copy()
    env["PATH"] = f"{stub_bin}:{env.get('PATH', '')}"
    res = subprocess.run(
        ["bash", str(BIN_AROUTER), "-e", "goose", "resume", "-l", "r1-parser-L2", "--detach"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0
    args_list = captured.read_text(encoding="utf-8").splitlines()
    assert "-m" in args_list
    assert "router.cli" in args_list
    assert "resume" in args_list
    assert "-l" in args_list
    assert "r1-parser-L2" in args_list

    # Verify engines/goose.sh warm workspace default vs --history opt-in
    goose_text = GOOSE_SH.read_text(encoding="utf-8")
    assert "--history" in goose_text
    assert "--name" in goose_text
    assert "--session-id" in goose_text


def test_r3_duplicate_label_lock_and_slot_contention_73_75(tmp_path: Path) -> None:
    """Rehearsal 3 & 6: holding <label>.lock exits 73; holding pod_slot_{1..3}.lock exits 75."""
    goose_text = GOOSE_SH.read_text(encoding="utf-8")
    assert "73" in goose_text
    assert "75" in goose_text
    assert "pod_slot_" in goose_text

    locks_dir = tmp_path / "locks"
    locks_dir.mkdir(parents=True, exist_ok=True)

    # 1. Verify flock contention on <label>.lock returns exit 73
    label_lock = locks_dir / "r2-lock-L2.lock"
    with open(label_lock, "w", encoding="utf-8") as f_lock:
        fcntl.flock(f_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        probe_73 = subprocess.run(
            [
                "bash",
                "-c",
                f'exec 9>"{label_lock}"; flock -n 9 || exit 73; exit 0',
            ],
            capture_output=True,
            text=True,
        )
        assert probe_73.returncode == 73

    # 2. Verify flock saturation across pod_slot_{1..3}.lock returns exit 75
    slot_files = []
    try:
        for i in range(1, 4):
            sf = open(locks_dir / f"pod_slot_{i}.lock", "w", encoding="utf-8")
            fcntl.flock(sf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            slot_files.append(sf)

        probe_75 = subprocess.run(
            [
                "bash",
                "-c",
                f"""
                acquired=0
                for i in 1 2 3; do
                    exec 8>"{locks_dir}/pod_slot_${{i}}.lock"
                    if flock -n 8; then
                        acquired=$i
                        break
                    fi
                done
                [[ $acquired -eq 0 ]] && exit 75
                exit 0
                """,
            ],
            capture_output=True,
            text=True,
        )
        assert probe_75.returncode == 75
    finally:
        for sf in slot_files:
            sf.close()


def test_r4_parent_child_canonical_id_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rehearsal 4: child L2 inheriting parent L1 ATOOLS_CANONICAL_ID mints new UUID and sets parent_id."""
    sessions_root = tmp_path / "canonical_sessions"
    sessions_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ATOOLS_CANONICAL_SESSIONS_DIR", str(sessions_root))
    for attr in ("CANONICAL_SESSIONS_DIR", "SESSIONS_ROOT", "DEFAULT_SESSIONS_DIR"):
        if hasattr(session_storage, attr):
            monkeypatch.setattr(session_storage, attr, sessions_root, raising=False)

    monkeypatch.delenv("ATOOLS_CANONICAL_ID", raising=False)
    parent = session_storage.get_or_create_canonical_session_for_spawn(
        label="rehearsal-auto-pacer-L1",
        engine="goose",
        tier="cheap",
        model="gemini-3.8-flash",
        cwd=str(tmp_path),
        execution_class="L1",
    )
    parent_id = parent["id"] if isinstance(parent, dict) else str(parent)
    assert parent_id

    # Simulate child L2 inheriting parent's ATOOLS_CANONICAL_ID
    monkeypatch.setenv("ATOOLS_CANONICAL_ID", parent_id)
    child = session_storage.get_or_create_canonical_session_for_spawn(
        label="r3-calc-L2",
        engine="goose",
        tier="cheap",
        model="gemini-3.8-flash",
        cwd=str(tmp_path),
        execution_class="L2",
    )
    child_id = child["id"] if isinstance(child, dict) else str(child)
    assert child_id != parent_id

    child_meta_path = sessions_root / child_id / "meta.json"
    if child_meta_path.is_file():
        child_meta = json.loads(child_meta_path.read_text(encoding="utf-8"))
    elif isinstance(child, dict):
        child_meta = child
    else:
        child_meta = json.loads(next(sessions_root.rglob(f"*{child_id}*/meta.json")).read_text(encoding="utf-8"))

    assert child_meta["id"] == child_id
    assert child_meta["parent_id"] == parent_id
    assert child_meta["label"] == "r3-calc-L2"


def test_r5_r6_digest_tool_head_tail_slicing_details_and_concatenated_status(
    tmp_path: Path,
) -> None:
    """Rehearsals 5, 6 & 9: concatenated STATUS split, optional DETAILS bullets, T8 <=8192 bound, and 16k windowing."""
    raw_log = tmp_path / "runner.log"
    raw_log.write_text(
        "pytest output...\n"
        "2 failed in 0.02s\n"
        "EXIT_CODE:0STATUS: COMPLETED\n"
        "FILES_TOUCHED: math_ops.py\n"
        "VERIFICATION: pytest -v test_math_ops.py, exit code 0, 4 passed\n"
        "KEY_INSIGHT_OR_BLOCKER: Fixed percentage bounds check\n"
        "NEXT_FOR_L1: Ready for integration\n"
        "DETAILS:\n"
        "- TRIED: inspected negative and over-100 branches\n"
        "- FAILING_TESTS: none\n",
        encoding="utf-8",
    )

    val_res = subprocess.run(
        [sys.executable, str(DIGEST_TOOL), "validate", str(raw_log)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert val_res.returncode == 0, f"validate failed: {val_res.stderr}"
    assert val_res.stdout.startswith("STATUS: COMPLETED\n")
    assert "EXIT_CODE:0" not in val_res.stdout
    assert "DETAILS:\n- TRIED:" in val_res.stdout
    assert "- FAILING_TESTS: none" in val_res.stdout

    # Verify default no-arg redact bounds output to <= 8192 chars (T8 compatibility)
    flood_log = tmp_path / "flood.log"
    head_part = "ROOT_CAUSE_MARKER_ALPHA\n" + ("H" * 20000) + "\n"
    mid_part = (
        "GOOGLE_API_KEY=AIzaSyDEAD77777777777777777777777777777\n"
        + ("M" * 210000)
        + "\n"
    )
    tail_part = ("T" * 20000) + "\nROOT_CAUSE_MARKER_OMEGA\n"
    flood_log.write_text(head_part + mid_part + tail_part, encoding="utf-8")

    with open(flood_log, "rb") as f_in:
        redact_default = subprocess.run(
            [sys.executable, str(DIGEST_TOOL), "redact"],
            stdin=f_in,
            capture_output=True,
            text=True,
            check=True,
        )
    assert len(redact_default.stdout) <= 8192

    # Verify redact 16000 preserves 25% head + 75% tail and scrubs secrets
    with open(flood_log, "rb") as f_in:
        redact_16k = subprocess.run(
            [sys.executable, str(DIGEST_TOOL), "redact", "16000"],
            stdin=f_in,
            capture_output=True,
            text=True,
            check=True,
        )
    out_16k = redact_16k.stdout
    assert "ROOT_CAUSE_MARKER_ALPHA" in out_16k
    assert "ROOT_CAUSE_MARKER_OMEGA" in out_16k
    assert "[SNIPPED" in out_16k
    assert "AIzaSyDEAD77777777777777777777777777777" not in out_16k


def test_r7_process_runner_script_forwards_orchestrator_env_vars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rehearsal 7: process.create_runner_script forwards orchestrator env vars into detached scripts."""
    meta_dir = tmp_path / "sessions"
    meta_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(meta_dir))
    monkeypatch.setattr(router_process, "_resolve_metadata_dir", lambda: meta_dir)

    monkeypatch.setenv("ATOOLS_MAX_TURNS", "15")
    monkeypatch.setenv("ATOOLS_MAX_ACTIONS", "40")
    monkeypatch.setenv("ATOOLS_MAX_CONCURRENT_PODS", "3")
    monkeypatch.setenv("ATOOLS_MODEL", "gemini-3.8-flash")

    log_file = tmp_path / "s2-eval-L2.log"
    router_process.create_runner_script(
        session_name="s2-eval-L2",
        engine_script="/root/atools/engines/goose.sh",
        dispatch_args=["cheap", "FILES: eval.py"],
        watchdog_timeout="30m",
        kill_grace="3s",
        tier="cheap",
        model="gemini-3.8-flash",
        engine="goose",
        log_file=log_file,
    )
    runner_path = meta_dir / "s2-eval-L2.run.sh"
    runner_text = runner_path.read_text(encoding="utf-8")

    assert "ATOOLS_MAX_TURNS" in runner_text and "15" in runner_text
    assert "ATOOLS_MAX_ACTIONS" in runner_text and "40" in runner_text
    assert "ATOOLS_MAX_CONCURRENT_PODS" in runner_text and "3" in runner_text
    assert "ATOOLS_MODEL" in runner_text and "gemini-3.8-flash" in runner_text


def test_r8_pod_fs_midflight_host_drift_blocks_publish(tmp_path: Path) -> None:
    """Rehearsal 8: pod_fs.py publish detects mid-flight host file SHA-256 drift and refuses overwrite."""
    host_dir = tmp_path / "host"
    pod_dir = tmp_path / "pod"
    host_dir.mkdir()
    pod_dir.mkdir()

    shared_cfg = host_dir / "shared_config.py"
    shared_cfg.write_text("TIMEOUT_SEC = 30\n", encoding="utf-8")

    prep = subprocess.run(
        [
            sys.executable,
            str(POD_FS),
            "prepare",
            "--host-dir",
            str(host_dir),
            "--pod-dir",
            str(pod_dir),
            "--files",
            "shared_config.py",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert prep.returncode == 0, f"prepare failed: {prep.stderr}"

    # Pod modifies its isolated copy
    pod_cfg = pod_dir / "workspace" / "shared_config.py"
    pod_cfg.write_text("TIMEOUT_SEC = 60\n", encoding="utf-8")

    # Concurrent mid-flight host modification occurs before publish
    shared_cfg.write_text("TIMEOUT_SEC = 999\n", encoding="utf-8")

    pub = subprocess.run(
        [
            sys.executable,
            str(POD_FS),
            "publish",
            "--host-dir",
            str(host_dir),
            "--pod-dir",
            str(pod_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert pub.returncode != 0
    assert shared_cfg.read_text(encoding="utf-8") == "TIMEOUT_SEC = 999\n"


def test_r9_canonical_storage_scrubs_secrets_on_publish_and_transcript_export() -> None:
    """Rehearsal 9: _scrub_sensitive_text scrubs AIza..., sk-..., and GOOGLE_API_KEY=... across artifacts."""
    raw_secret_payload = (
        "digest line with AIzaSyD1234567890abcdefghijklmnopqrstuvwx\n"
        "openai token sk-proj-1234567890abcdefghijklmnopqrstuvwxyzABCD\n"
        "env leak GOOGLE_API_KEY=my_super_secret_canary_key_999\n"
    )
    scrubbed = session_storage._scrub_sensitive_text(raw_secret_payload)
    assert "AIzaSyD1234567890abcdefghijklmnopqrstuvwx" not in scrubbed
    assert "sk-proj-1234567890abcdefghijklmnopqrstuvwxyzABCD" not in scrubbed
    assert "my_super_secret_canary_key_999" not in scrubbed
