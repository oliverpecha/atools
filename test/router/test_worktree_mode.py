"""WI-TOOLS_D52-WTMODE: --worktree-mode, RuntimeMaxSec, and dual-mode D-61 fields."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BIN_AROUTER = REPO_ROOT / "bin" / "arouter"
GOOSE_SH = REPO_ROOT / "engines" / "goose.sh"
GOOSE_SYSTEMD = REPO_ROOT / "engines" / "libexec" / "goose_systemd.sh"
D61_KEYS = ("resolved_engine", "resolved_model", "resolved_family", "execution_class")


def _clean_env(**extra: str) -> dict[str, str]:
    env = os.environ.copy()
    for key in (
        "ATOOLS_SESSION_LABEL",
        "ATOOLS_SESSION_NAME",
        "ATOOLS_WORKTREE_MODE",
        "ATOOLS_INSTRUCTIONS_FILE",
        "ATOOLS_EXECUTION_CLASS",
        "ATOOLS_SUBWORKER_ACTIVE",
        "ATOOLS_MAX_TURNS",
        "ATOOLS_MAX_ACTIONS",
        "ATOOLS_SINGLE_SHOT",
        "ATOOLS_CANONICAL_ID",
        "ATOOLS_AROUTER_BIN",
        "ATOOLS_USE_PY",
        "ATOOLS_DRY_RUN_FLAGS",
        "ATOOLS_IN_SANDBOX_UNIT",
        "ATOOLS_WORKTREE_NO_SYSTEMD",
    ):
        env.pop(key, None)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    env["ATOOLS_NOTIFY_DISABLE"] = "1"
    env["ATOOLS_TEST_MODE"] = "1"
    env["ATOOLS_TEST_GOOSE_BIN"] = "/bin/true"
    env.update(extra)
    return env

FAMILY_CASES = [
    ("openrouter:anthropic/claude-sonnet-4", "goose", "anthropic"),
    ("google_flex:gemini-2.5-pro", "goose", "google"),
    ("default", "grok", "xai"),
    ("weird-vendor-xyz", "goose", "unknown"),
]


def _arouter_help_has_worktree(path: Path) -> bool:
    if not path.is_file() or not os.access(path, os.X_OK):
        return False
    proc = subprocess.run([str(path), "--help"], capture_output=True, text=True, check=False)
    return "--worktree-mode" in (proc.stdout or "")


def _require_rust_arouter() -> Path:
    candidates: list[Path] = []
    env_bin = (os.environ.get("ATOOLS_AROUTER_BIN") or "").strip()
    if env_bin:
        candidates.append(Path(env_bin))
    candidates.append(Path("/usr/local/libexec/atools/arouter"))
    candidates.append(REPO_ROOT / "rust" / "target" / "release" / "arouter")
    candidates.append(REPO_ROOT / "rust" / "target" / "debug" / "arouter")
    cargo_dir = (os.environ.get("CARGO_TARGET_DIR") or "").strip()
    if cargo_dir:
        candidates.append(Path(cargo_dir) / "debug" / "arouter")

    for cand in candidates:
        if _arouter_help_has_worktree(cand):
            return cand

    if os.environ.get("ATOOLS_ALLOW_DEV_AROUTER_FALLBACK") == "1":
        dev = Path("/tmp/wt-s3-pre-d52/rust/target/debug/arouter")
        if _arouter_help_has_worktree(dev):
            return dev

    in_tree = [
        REPO_ROOT / "rust" / "target" / "release" / "arouter",
        REPO_ROOT / "rust" / "target" / "debug" / "arouter",
    ]
    if cargo_dir:
        in_tree.append(Path(cargo_dir) / "debug" / "arouter")
    for cand in in_tree:
        if cand.is_file() and os.access(cand, os.X_OK) and not _arouter_help_has_worktree(cand):
            pytest.fail(f"in-tree {cand} exists but --help lacks --worktree-mode")

    installed = Path("/usr/local/libexec/atools/arouter")
    in_tree_present = any(p.is_file() and os.access(p, os.X_OK) for p in in_tree)
    if installed.is_file() and not _arouter_help_has_worktree(installed) and not in_tree_present:
        pytest.skip(
            "Rust arouter with --worktree-mode not yet installed at "
            "/usr/local/libexec/atools/arouter (pending Step 1C G0.5 install)"
        )
    pytest.fail("Rust arouter with --worktree-mode not found")


def test_bin_parses_worktree_mode_dry_run():
    env = _clean_env(ATOOLS_DRY_RUN_FLAGS="1", ATOOLS_USE_PY="1")
    res = subprocess.run(
        [
            "bash",
            str(BIN_AROUTER),
            "--engine",
            "goose",
            "--tier",
            "cheap",
            "--label",
            "wt-flag-L1",
            "--worktree-mode",
            "Reply with ok",
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=REPO_ROOT,
    )
    assert res.returncode == 0, res.stderr
    assert "WORKTREE_MODE=1" in res.stdout


def test_python_cli_consume_worktree_mode(monkeypatch):
    monkeypatch.delenv("ATOOLS_WORKTREE_MODE", raising=False)
    from router.cli import consume_launch_flags

    monkeypatch.setenv("ATOOLS_WORKTREE_MODE", "0")
    out = consume_launch_flags(["arouter", "--worktree-mode", "--help"])
    assert os.environ.get("ATOOLS_WORKTREE_MODE") == "1"
    assert out == ["arouter", "--help"]
    monkeypatch.delenv("ATOOLS_WORKTREE_MODE", raising=False)


def test_worktree_mode_rejects_subworker_exit_64():
    env = _clean_env(
        ATOOLS_WORKTREE_MODE="1",
        ATOOLS_DRY_RUN_FLAGS="1",
        ATOOLS_SESSION_NAME="job-L2",
        ATOOLS_SESSION_LABEL="job-L2",
    )
    res = subprocess.run(["bash", str(GOOSE_SH), "cheap", "noop"], capture_output=True, text=True, env=env)
    assert res.returncode == 64
    assert "subworker" in res.stderr.lower() or "64" in res.stderr


def test_worktree_mode_l1_dry_run_preserves_git(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    git_dir = tmp_path / ".git"
    assert git_dir.exists()
    env = _clean_env(
        ATOOLS_WORKTREE_MODE="1",
        ATOOLS_DRY_RUN_FLAGS="1",
        ATOOLS_SESSION_NAME="job-L1",
        ATOOLS_SESSION_LABEL="job-L1",
    )
    res = subprocess.run(["bash", str(GOOSE_SH), "cheap", "noop"], capture_output=True, text=True, env=env, cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert "WORKTREE_MODE=1" in res.stdout
    assert git_dir.exists()
    assert (git_dir / "HEAD").exists() or git_dir.is_dir()


def test_unset_worktree_keeps_pod_fs_fail_closed():
    text = GOOSE_SH.read_text(encoding="utf-8")
    assert "pod_fs.py" in text
    assert "ATOOLS_WORKTREE_MODE" in text
    env = _clean_env(
        ATOOLS_DRY_RUN_FLAGS="1",
        ATOOLS_SESSION_NAME="job-L2",
        ATOOLS_SESSION_LABEL="job-L2",
    )
    res = subprocess.run(["bash", str(GOOSE_SH), "cheap", "noop"], capture_output=True, text=True, env=env)
    assert res.returncode == 0, res.stderr
    assert "IS_SUBWORKER=true" in res.stdout
    assert "WORKTREE_MODE=0" in res.stdout


def test_dynamic_runtime_max_sec_from_watchdog():
    script = f"""
set -euo pipefail
source {GOOSE_SYSTEMD}
WATCHDOG_TIMEOUT=45m
got="$(watchdog_to_runtime_max_sec)"
[[ "$got" == 2700 ]]
WATCHDOG_TIMEOUT=off
got="$(watchdog_to_runtime_max_sec)"
[[ "$got" == 1800 ]]
WATCHDOG_TIMEOUT=30m
service_base_props 0 0 /tmp /tmp
printf '%s\\n' "${{SERVICE_PROPS[@]}}"
"""
    res = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    assert "RuntimeMaxSec=1800" in res.stdout or "RuntimeMaxSec=1800" in res.stderr
    script2 = f"""
set -euo pipefail
source {GOOSE_SYSTEMD}
WATCHDOG_TIMEOUT=45m
service_base_props 0 0 /tmp /tmp
printf '%s\\n' "${{SERVICE_PROPS[@]}}"
"""
    res2 = subprocess.run(["bash", "-c", script2], capture_output=True, text=True)
    assert res2.returncode == 0, res2.stderr
    assert "RuntimeMaxSec=2700" in res2.stdout


def test_q1_resolved_family_mapper():
    from router.process.metadata import resolved_family

    for model, engine, family in FAMILY_CASES:
        assert resolved_family(model, engine) == family, (model, engine)
    assert resolved_family("nvidia:mistralai/codestral-latest", "goose") == "mistral"
    assert resolved_family("auto", "claude-code") == "anthropic"
    assert resolved_family("nvidia:nvidia/llama-3.1-nemotron-70b", "goose") == "meta"
    assert resolved_family("weird-vendor-foo1", "goose") == "unknown"


def _assert_d61(meta: dict, *, engine: str, model: str, family: str, exec_class: str) -> None:
    for key in D61_KEYS:
        assert key in meta, key
    assert meta["resolved_engine"] == engine
    assert meta["resolved_model"] == model
    assert meta["resolved_family"] == family
    assert meta["execution_class"] == exec_class


def test_d61_python_foreground(tmp_path, monkeypatch):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path))
    monkeypatch.setenv("ATOOLS_LOG_DIR", str(tmp_path))
    monkeypatch.delenv("ATOOLS_EXECUTION_CLASS", raising=False)
    from router.process.metadata import write_foreground_session_audit

    for model, engine, family in FAMILY_CASES:
        path = write_foreground_session_audit("fg-job", "cheap", model, engine)
        meta = json.loads(path.read_text(encoding="utf-8"))
        _assert_d61(meta, engine=engine, model=model, family=family, exec_class="L1")


def test_d61_python_detach(tmp_path, monkeypatch):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path))
    monkeypatch.setenv("ATOOLS_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("ATOOLS_NOTIFY_DISABLE", "1")
    monkeypatch.delenv("ATOOLS_EXECUTION_CLASS", raising=False)
    import router.process as proc
    from router.process.spawn import spawn_detached_session

    boot = tmp_path / "boot.sh"
    boot.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    monkeypatch.setattr(proc, "list_active_tmux_sessions", lambda: {})
    monkeypatch.setattr(proc, "create_runner_script", lambda **_k: boot)
    monkeypatch.setattr(proc, "prepare_live_tmux", lambda *_a, **_k: None)
    monkeypatch.setattr(proc, "_verify_and_attach_pipe_pane", lambda *_a, **_k: True)

    class _R:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr(proc.subprocess, "run", lambda *_a, **_k: _R())
    rc = spawn_detached_session(
        session_name="py-detach-L1",
        tier="cheap",
        model="openrouter:anthropic/claude-3-haiku",
        engine="goose",
        engine_script=str(GOOSE_SH),
        dispatch_args=["openrouter:anthropic/claude-3-haiku", "hi"],
        watchdog_timeout="30m",
        kill_grace="3s",
    )
    assert rc == 0
    meta = json.loads((tmp_path / "py-detach-L1.json").read_text(encoding="utf-8"))
    _assert_d61(
        meta,
        engine="goose",
        model="openrouter:anthropic/claude-3-haiku",
        family="anthropic",
        exec_class="L1",
    )


def test_d61_python_cli_write_session_meta_subprocess(tmp_path):
    env = {
        **os.environ,
        "ATOOLS_SESSION_DIR": str(tmp_path),
        "ATOOLS_LOG_DIR": str(tmp_path),
        "PYTHONPATH": str(REPO_ROOT / "src"),
        "ATOOLS_NOTIFY_DISABLE": "1",
        "ATOOLS_USE_PY": "1",
    }
    env.pop("ATOOLS_EXECUTION_CLASS", None)
    res = subprocess.run(
        [
            sys.executable,
            "-m",
            "router.cli",
            "write-session-meta",
            "--session-name",
            "py-cli-fg",
            "--tier",
            "cheap",
            "--model",
            "default",
            "--engine",
            "grok",
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    meta = json.loads((tmp_path / "py-cli-fg.json").read_text(encoding="utf-8"))
    _assert_d61(meta, engine="grok", model="default", family="xai", exec_class="L1")


@pytest.mark.parametrize("model,engine,family", FAMILY_CASES)
def test_d61_rust_foreground_and_write_meta(tmp_path, model, engine, family):
    rust_bin = _require_rust_arouter()
    env = {
        **os.environ,
        "ATOOLS_SESSION_DIR": str(tmp_path),
        "ATOOLS_LOG_DIR": str(tmp_path),
        "ATOOLS_NOTIFY_DISABLE": "1",
    }
    env.pop("ATOOLS_EXECUTION_CLASS", None)
    label = f"rs-fg-{family}"
    res = subprocess.run(
        [
            str(rust_bin),
            "write-session-meta",
            "--session-name",
            label,
            "--tier",
            "cheap",
            "--model",
            model,
            "--engine",
            engine,
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr + res.stdout
    meta = json.loads((tmp_path / f"{label}.json").read_text(encoding="utf-8"))
    _assert_d61(meta, engine=engine, model=model, family=family, exec_class="L1")


def test_d61_rust_detach_writes_before_tmux(tmp_path):
    rust_bin = _require_rust_arouter()
    env = {
        **os.environ,
        "ATOOLS_SESSION_DIR": str(tmp_path),
        "ATOOLS_LOG_DIR": str(tmp_path),
        "ATOOLS_NOTIFY_DISABLE": "1",
        "PATH": "/usr/bin:/bin",
    }
    env.pop("ATOOLS_EXECUTION_CLASS", None)
    fake_engine = tmp_path / "fake-engine.sh"
    fake_engine.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    fake_engine.chmod(0o755)
    res = subprocess.run(
        [
            str(rust_bin),
            "spawn-detached",
            "--session-name",
            "rs-detach-L1",
            "--tier",
            "cheap",
            "--model",
            "google_flex:gemini-2.5-flash",
            "--engine",
            "goose",
            "--engine-script",
            str(fake_engine),
            "--watchdog",
            "30m",
            "--kill-grace",
            "1s",
            "--",
            "google_flex:gemini-2.5-flash",
            "hi",
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    meta_path = tmp_path / "rs-detach-L1.json"
    if not meta_path.is_file():
        pytest.fail(f"rust detach did not write metadata rc={res.returncode} stderr={res.stderr} stdout={res.stdout}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    _assert_d61(
        meta,
        engine="goose",
        model="google_flex:gemini-2.5-flash",
        family="google",
        exec_class="L1",
    )


def test_bin_arouter_foreground_py_writes_session_json(tmp_path):
    env = _clean_env(
        ATOOLS_SESSION_DIR=str(tmp_path),
        ATOOLS_LOG_DIR=str(tmp_path),
        ATOOLS_USE_PY="1",
        ATOOLS_DRY_RUN_FLAGS="1",
    )
    res = subprocess.run(
        [
            "bash",
            str(BIN_AROUTER),
            "--engine",
            "goose",
            "--tier",
            "cheap",
            "--label",
            "bin-fg-L1",
            "noop",
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    meta_path = tmp_path / "bin-fg-L1.json"
    assert meta_path.is_file(), res.stdout + res.stderr
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    for key in D61_KEYS:
        assert key in meta, key
    assert meta["resolved_engine"] == "goose"
    assert meta["execution_class"] == "L1"
    assert str(meta["resolved_family"])
    assert str(meta["resolved_model"])


def test_bin_arouter_foreground_rust_writes_session_json(tmp_path):
    rust_bin = _require_rust_arouter()
    env = _clean_env(
        ATOOLS_SESSION_DIR=str(tmp_path),
        ATOOLS_LOG_DIR=str(tmp_path),
        ATOOLS_AROUTER_BIN=str(rust_bin),
        ATOOLS_DRY_RUN_FLAGS="1",
    )
    env.pop("ATOOLS_USE_PY", None)
    res = subprocess.run(
        [
            "bash",
            str(BIN_AROUTER),
            "--engine",
            "goose",
            "--tier",
            "cheap",
            "--label",
            "bin-rs-fg-L1",
            "noop",
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr + res.stdout
    meta_path = tmp_path / "bin-rs-fg-L1.json"
    assert meta_path.is_file(), res.stdout + res.stderr
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    for key in D61_KEYS:
        assert key in meta, key
    assert meta["resolved_engine"] == "goose"
    assert meta["execution_class"] == "L1"
    assert str(meta["resolved_family"])
    assert str(meta["resolved_model"])


def _worktree_layout(tmp_path: Path) -> tuple[Path, Path, Path, Path, Path]:
    repo = tmp_path / "ws" / "repo"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "README").write_text("wt\n", encoding="utf-8")
    outbox = tmp_path / "mailboxes" / "implementer" / "outbox"
    outbox.mkdir(parents=True)
    (tmp_path / "mailboxes" / "implementer" / "inbox").mkdir(parents=True)
    argv_log = tmp_path / "goose_argv.txt"
    env_log = tmp_path / "goose_env.txt"
    fake = tmp_path / "fake-goose.sh"
    fake.write_text(
        f"""#!/usr/bin/env bash
printf '%s\\n' "$@" > "{argv_log}"
{{
  printf 'GOOGLE_HOST=%s\\n' "${{GOOGLE_HOST-}}"
  printf 'ATOOLS_THINKING=%s\\n' "${{ATOOLS_THINKING-}}"
  printf 'GOOSE_THINKING_EFFORT=%s\\n' "${{GOOSE_THINKING_EFFORT-}}"
  printf 'GOOSE_AUTO_COMPACT_THRESHOLD=%s\\n' "${{GOOSE_AUTO_COMPACT_THRESHOLD-}}"
}} > "{env_log}"
mkdir -p "$(pwd)/../../mailboxes/implementer/outbox"
printf '%s\\n' '{{"ok":true}}' > "$(pwd)/../../mailboxes/implementer/outbox/closure.json"
exit "${{FAKE_GOOSE_EXIT:-3}}"
""",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return repo, outbox, fake, argv_log, env_log


def test_worktree_mode_mixed_files_header_exit_64():
    env = _clean_env(
        ATOOLS_WORKTREE_MODE="1",
        ATOOLS_SESSION_NAME="impl-001",
        ATOOLS_SESSION_LABEL="impl-001",
        ATOOLS_WORKTREE_NO_SYSTEMD="1",
    )
    res = subprocess.run(
        ["bash", str(GOOSE_SH), "cheap", "FILES: src/foo.py\nplease edit"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert res.returncode == 64, res.stderr
    assert "FILES" in res.stderr or "VERIFY" in res.stderr or "64" in res.stderr


def test_worktree_mode_mixed_verify_header_exit_64():
    env = _clean_env(
        ATOOLS_WORKTREE_MODE="1",
        ATOOLS_SESSION_NAME="impl-001",
        ATOOLS_SESSION_LABEL="impl-001",
        ATOOLS_WORKTREE_NO_SYSTEMD="1",
    )
    res = subprocess.run(
        ["bash", str(GOOSE_SH), "cheap", "VERIFY: pytest -q\nimplement"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert res.returncode == 64, res.stderr


def test_worktree_nondry_goose_run_preserves_git_and_outbox(tmp_path):
    repo, outbox, fake, argv_log, env_log = _worktree_layout(tmp_path)
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    env = _clean_env(
        ATOOLS_WORKTREE_MODE="1",
        ATOOLS_TEST_GOOSE_BIN=str(fake),
        ATOOLS_WORKTREE_NO_SYSTEMD="1",
        ATOOLS_IN_SANDBOX_UNIT="1",
        ATOOLS_SESSION_NAME="impl-001",
        ATOOLS_SESSION_LABEL="impl-001",
        ATOOLS_SESSIONS_ROOT=str(sessions),
        ATOOLS_SESSION_DIR=str(sessions),
        ATOOLS_LOG_DIR=str(sessions),
        FAKE_GOOSE_EXIT="3",
        GOOGLE_API_KEY="dummy-key",
        GOOGLE_HOST="http://127.0.0.1:18432/google_flex",
        ATOOLS_THINKING="high",
        GOOSE_THINKING_EFFORT="high",
    )
    res = subprocess.run(
        ["bash", str(GOOSE_SH), "cheap", "implement the change"],
        capture_output=True,
        text=True,
        env=env,
        cwd=repo,
    )
    assert res.returncode == 3, res.stderr + res.stdout
    argv = argv_log.read_text(encoding="utf-8")
    assert argv.split()[0] == "run"
    assert "session" not in argv.split()
    assert "pod_fs.py" not in (res.stdout + res.stderr)
    assert (repo / ".git").exists()
    assert (outbox / "closure.json").is_file()
    dumped = env_log.read_text(encoding="utf-8")
    assert "GOOGLE_HOST=http://127.0.0.1:18432/google_flex" in dumped
    assert "ATOOLS_THINKING=high" in dumped
    assert "GOOSE_THINKING_EFFORT=high" in dumped
    assert "GOOSE_AUTO_COMPACT_THRESHOLD=" in dumped


def test_worktree_systemd_env_declares_google_host_setenv():
    text = GOOSE_SYSTEMD.read_text(encoding="utf-8")
    assert "WT_SD_ENV" in text
    assert 'GOOGLE_HOST:+--setenv="GOOGLE_HOST=${GOOGLE_HOST}"' in text
    assert "GOOSE_AUTO_COMPACT_THRESHOLD=" in text
    assert "GOOSE_CONTEXT_STRATEGY=" in text
    assert "GOOSE_MAX_TOKENS=" in text


def test_unset_worktree_l2_missing_headers_exit_64_nondry(tmp_path):
    env = _clean_env(
        ATOOLS_SESSION_NAME="job-L2",
        ATOOLS_SESSION_LABEL="job-L2",
        ATOOLS_SESSIONS_ROOT=str(tmp_path / "sessions"),
        ATOOLS_SESSION_DIR=str(tmp_path / "sessions"),
        ATOOLS_TEST_API_KEY="dummy-key",
        GOOGLE_API_KEY="dummy-key",
    )
    (tmp_path / "sessions").mkdir()
    res = subprocess.run(
        ["bash", str(GOOSE_SH), "cheap", "headerless prompt without files"],
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
        timeout=60,
    )
    assert res.returncode == 64, res.stderr + res.stdout
