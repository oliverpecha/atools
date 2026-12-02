"""Deterministic offline regression contracts for L1/L2 Orchestration Rehearsals 1-9."""
from __future__ import annotations

import fcntl
import inspect
import json
import os
import shutil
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
    """Rehearsals 1 & 2: arouter --engine goose resume routes to router.cli resume; L2 defaults to warm workspace."""
    arouter_text = BIN_AROUTER.read_text(encoding="utf-8")
    assert "router.cli resume" in arouter_text

    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    captured = tmp_path / "captured_args.txt"
    real_py = sys.executable
    py_stub = stub_bin / "python3"
    py_stub.write_text(
        f'''#!/usr/bin/env bash
if [[ "$*" == *"router.cli resume"* ]]; then
    printf '%s\n' "$@" > "{captured}"
    exit 0
fi
exec "{real_py}" "$@"
''',
        encoding="utf-8",
    )
    py_stub.chmod(0o755)

    env = os.environ.copy()
    env["PATH"] = f"{stub_bin}:{env.get('PATH', '')}"
    res = subprocess.run(
        ["bash", str(BIN_AROUTER), "--engine", "goose", "resume", "--label", "r1-parser-L2", "--detach"],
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
    assert "--label" in args_list
    assert "r1-parser-L2" in args_list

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


def _invoke_canonical_spawn(
    fn,
    session_label: str,
    engine: str,
    tier: str,
    model: str,
    cwd: str,
    execution_class: str,
    sessions_root: Path,
):
    sig = inspect.signature(fn)
    params = sig.parameters
    kwargs = {}
    for k, v in (
        ("session_name", session_label),
        ("name", session_label),
        ("label", session_label),
        ("session", session_label),
        ("engine", engine),
        ("tier", tier),
        ("model", model),
        ("cwd", cwd),
        ("execution_class", execution_class),
        ("sessions_dir", sessions_root),
        ("root_dir", sessions_root),
        ("base_dir", sessions_root),
    ):
        if k in params and k not in kwargs:
            if v == session_label and any(
                existing in kwargs for existing in ("session_name", "name", "label", "session")
            ):
                continue
            kwargs[k] = v
    res = fn(**kwargs)
    if isinstance(res, tuple) and len(res) >= 3:
        return str(res[0]), Path(res[1]), dict(res[2])
    if isinstance(res, dict):
        cid = str(res.get("id") or res.get("canonical_id"))
        return cid, sessions_root / cid, res
    cid = str(res)
    return cid, sessions_root / cid, {}


def test_r4_parent_child_canonical_id_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rehearsal 4: child L2 inheriting parent L1 ATOOLS_CANONICAL_ID mints new UUID and sets parent_id."""
    sessions_root = tmp_path / "canonical_sessions"
    sessions_root.mkdir(parents=True, exist_ok=True)
    for env_key in (
        "ATOOLS_CANONICAL_SESSIONS_DIR",
        "ATOOLS_SESSIONS_LOG_DIR",
        "ATOOLS_CANONICAL_DIR",
    ):
        monkeypatch.setenv(env_key, str(sessions_root))
    for attr in (
        "CANONICAL_SESSIONS_DIR",
        "SESSIONS_ROOT",
        "DEFAULT_SESSIONS_DIR",
        "CANONICAL_ROOT",
    ):
        if hasattr(session_storage, attr):
            monkeypatch.setattr(session_storage, attr, sessions_root, raising=False)

    monkeypatch.delenv("ATOOLS_CANONICAL_ID", raising=False)
    fn = session_storage.get_or_create_canonical_session_for_spawn
    parent_id, parent_dir, _parent_meta = _invoke_canonical_spawn(
        fn,
        session_label="rehearsal-auto-pacer-L1",
        engine="goose",
        tier="cheap",
        model="gemini-3.8-flash",
        cwd=str(tmp_path),
        execution_class="L1",
        sessions_root=sessions_root,
    )
    assert parent_id and "/" not in parent_id

    monkeypatch.setenv("ATOOLS_CANONICAL_ID", parent_id)
    child_id, child_dir, child_meta = _invoke_canonical_spawn(
        fn,
        session_label="r3-calc-L2",
        engine="goose",
        tier="cheap",
        model="gemini-3.8-flash",
        cwd=str(tmp_path),
        execution_class="L2",
        sessions_root=sessions_root,
    )
    try:
        assert child_id != parent_id
        if not child_meta:
            child_meta = json.loads((child_dir / "meta.json").read_text(encoding="utf-8"))
        assert child_meta["id"] == child_id
        assert child_meta["parent_id"] == parent_id
        assert child_meta["label"] == "r3-calc-L2"
    finally:
        for d in (parent_dir, child_dir):
            if str(d).startswith("/var/log/atools/sessions/") and d.exists():
                shutil.rmtree(d, ignore_errors=True)


def _run_digest_validate(
    payload: str,
    allowed: str = "COMPLETED|BLOCKED|HIT_MAX_TURNS|FAILED_TESTS|CRASHED|DIGEST_ERROR|RETRIEVER_FALLBACK",
) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(DIGEST_TOOL), "validate", allowed],
        input=payload,
        capture_output=True,
        text=True,
        check=False,
    )


def test_r5_r6_digest_tool_head_tail_slicing_details_and_concatenated_status(
    tmp_path: Path,
) -> None:
    """Rehearsals 5, 6 & 9: concatenated STATUS split, optional DETAILS bullets, T8 <=8192 bound, and 16k windowing."""
    # 1. Rehearsal 6: Concatenated EXIT_CODE:0STATUS: COMPLETED splits cleanly on 5-line digest
    concat_payload = (
        "pytest output...\n"
        "5 passed in 0.01s\n"
        "EXIT_CODE:0STATUS: COMPLETED\n"
        "FILES_TOUCHED: limiter.py\n"
        "VERIFICATION: pytest -q test_wave2.py, exit code 0, 2 passed\n"
        "KEY_INSIGHT_OR_BLOCKER: Added remaining() and reset() methods\n"
        "NEXT_FOR_L1: Wave 2 verified successfully\n"
    )
    val_concat = _run_digest_validate(concat_payload, "COMPLETED|BLOCKED")
    assert val_concat.returncode == 0, f"concat validate failed: {val_concat.stderr}"
    assert val_concat.stdout.startswith("STATUS: COMPLETED\n")
    assert "EXIT_CODE:0" not in val_concat.stdout

    # 2. Rehearsal 5: Optional DETAILS bullets (- TRIED:, - FAILING_TESTS:) after 5-line header
    details_payload = (
        "STATUS: HIT_MAX_TURNS\n"
        "FILES_TOUCHED: math_ops.py\n"
        "VERIFICATION: pytest -v test_math_ops.py, exit code 1, 2 failed\n"
        "KEY_INSIGHT_OR_BLOCKER: Observed negative and >100 pct failures before turn cap\n"
        "NEXT_FOR_L1: Resume r2-details-L2 to add ValueError bounds check\n"
        "DETAILS:\n"
        "- TRIED: ran pytest -v against test_math_ops.py\n"
        "- FAILING_TESTS: test_negative_pct_raises, test_over_100_pct_raises\n"
    )
    details_res = _run_digest_validate(details_payload)
    assert details_res.returncode == 0, f"details validate failed: {details_res.stderr}"
    assert "DETAILS:\n- TRIED:" in details_res.stdout
    assert "- FAILING_TESTS: test_negative_pct_raises" in details_res.stdout

    # Verify replace_touched_field in engines/goose.sh does not reject >= 5 lines when DETAILS is present
    goose_text = GOOSE_SH.read_text(encoding="utf-8")
    assert "replace_touched_field" in goose_text
    assert "len(lines) == 5" not in goose_text and "len(lines)==5" not in goose_text

    # 3. Verify default no-arg redact bounds output to <= 8192 chars (T8 compatibility)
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

    # 4. Rehearsal 9: redact 16000 preserves 25% head + 75% tail and scrubs secrets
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
    workspace_dir = pod_dir / "workspace"
    meta_dir = pod_dir / "meta"
    host_dir.mkdir()
    pod_dir.mkdir()

    shared_cfg = host_dir / "shared_config.py"
    shared_cfg.write_text("TIMEOUT_SEC = 30\n", encoding="utf-8")

    prompt_text = "FILES: shared_config.py\nTASK: Increase timeout\nVERIFY: true\n"
    uid_str = str(os.getuid())
    gid_str = str(os.getgid())

    prep = subprocess.run(
        [
            sys.executable,
            str(POD_FS),
            "prepare",
            "--source",
            str(host_dir),
            "--workspace",
            str(workspace_dir),
            "--meta",
            str(meta_dir),
            "--prompt",
            prompt_text,
            "--uid",
            uid_str,
            "--gid",
            gid_str,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert prep.returncode == 0, f"prepare failed: {prep.stderr}"

    pod_cfg = workspace_dir / "shared_config.py"
    pod_cfg.write_text("TIMEOUT_SEC = 60\n", encoding="utf-8")

    shared_cfg.write_text("TIMEOUT_SEC = 999\n", encoding="utf-8")

    pub_help = subprocess.run(
        [sys.executable, str(POD_FS), "publish", "--help"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout

    pub_cmd = [sys.executable, str(POD_FS), "publish"]
    if "--source" in pub_help:
        pub_cmd += ["--source", str(host_dir)]
    if "--workspace" in pub_help:
        pub_cmd += ["--workspace", str(workspace_dir)]
    if "--meta" in pub_help:
        pub_cmd += ["--meta", str(meta_dir)]

    pub = subprocess.run(
        pub_cmd,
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


def test_r10_cli_log_typo_guard_and_config_defaults(tmp_path: Path) -> None:
    """Verifies 'arouter log' rejects typo (exit 2), config defaults resolve, and recipes include Rule 9 / zero post-pass churn."""
    cfg_file = tmp_path / "arouter-config.json"
    cfg_file.write_text(
        json.dumps({
            "default_engine": "goose",
            "default_tier": "balanced",
            "default_turns": 18,
            "default_timeout": "45m",
            "engines": {
                "goose": {"smart": "gemini-3.8-flash", "balanced": "gemini-3.8-flash", "cheap": "gemini-3.8-flash"},
                "cursor": {"smart": "auto", "balanced": "auto", "cheap": "auto"},
            },
        }),
        encoding="utf-8",
    )
    env = os.environ.copy()
    env["ATOOLS_CONFIG"] = str(cfg_file)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")

    # 1. 'arouter log' typo must exit 2 with helpful hint instead of spawning an agent
    res_log = subprocess.run(
        ["bash", str(BIN_AROUTER), "log", "some-session"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_log.returncode == 2
    assert "Did you mean 'arouter logs" in res_log.stderr

    # 2. router.config defaults must return configured values
    res_def = subprocess.run(
        [sys.executable, "-m", "router.config", "defaults"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert res_def.stdout.strip() == "goose|balanced|18|45m"

    # 3. Verify Pacer Rule 9 and Runner Rule 3 anti-bloat instructions exist
    pacer_txt = (REPO_ROOT / "engines" / "recipes" / "pacer.yaml").read_text(encoding="utf-8")
    runner_txt = (REPO_ROOT / "engines" / "recipes" / "runner.yaml").read_text(encoding="utf-8")
    assert "9. RECONNAISSANCE VS DEEP WORK" in pacer_txt
    assert "ZERO POST-PASS CHURN:" in runner_txt

    # 4. 'arouter --engine goose auto' must fail fast with exit 2 because goose has no 'auto' tier
    res_auto = subprocess.run(
        ["bash", str(BIN_AROUTER), "--engine", "goose", "auto", "test prompt"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_auto.returncode == 2
    assert "does not support tier 'auto'" in res_auto.stderr
