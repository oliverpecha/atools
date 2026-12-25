"""WI-S3CBG8-ACTL_DETACH_STATE: sprint ledger fallback and stale tmux_sessions cleanup."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import pytest

from actl import cmd_verify_impl, cmd_wait
from actl.layout import Layout
from actl.next_rules import phase3
from actl.seq import read_state

TAG = "2026-12-25_detach"
SESSION = "impl-detach-001"


def _state(**over: object) -> dict:
    doc = {
        "run_id": "run-detach000001",
        "sprint_tag": TAG,
        "repo": "target-repo",
        "seq": 0,
        "epoch": 1,
        "status": "running",
        "active_stage": "implementer",
        "active_spec": "spec-001.md",
        "active_solution_key": None,
        "active_oracle_draft": None,
        "active_oracle": None,
        "active_contract": "contract-005.json",
        "attempts": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "closures_submitted": 0,
        "hard_caps_tripped": 0,
        "grants": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "tmux_sessions": [SESSION],
    }
    doc.update(over)
    return doc


def _layout(tmp_path: Path, **state_over: object) -> Layout:
    lay = Layout(tmp_path / "g")
    lay.ensure_sprint_tree(TAG)
    (lay.sprint_dir(TAG) / "sprint.toml").write_text(
        'repo = "target-repo"\n'
        f'base_sha = "{"a" * 40}"\n'
        'solution_key_exposure = "hidden"\n'
        "[max_attempts]\nimplementer = 2\n",
        encoding="utf-8",
    )
    lay.state_file(TAG).write_text(json.dumps(_state(**state_over)) + "\n", encoding="utf-8")
    return lay


def _ledger(lay: Layout) -> Path:
    path = lay.runs_dir(TAG).parent / "runs-sessions" / "implementer"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _wait_args(**over: object) -> argparse.Namespace:
    ns = argparse.Namespace(
        session_name=SESSION,
        sprint=TAG,
        timeout=1,
        poll_interval=0.01,
        json=True,
    )
    for key, value in over.items():
        setattr(ns, key, value)
    return ns


def _verify_args(**over: object) -> argparse.Namespace:
    ns = argparse.Namespace(
        sprint=TAG,
        closure=None,
        worktree=None,
        no_fail_fast=False,
        strict_tripwire=False,
        json=False,
    )
    for key, value in over.items():
        setattr(ns, key, value)
    return ns


def test_cmd_wait_sprint_reads_ledger_exit_pops_session_and_restores_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("ATOOLS_SESSION_DIR", raising=False)
    monkeypatch.delenv("ATOOLS_LOG_DIR", raising=False)
    lay = _layout(tmp_path)
    ledger = _ledger(lay)
    (ledger / f"{SESSION}.exit").write_text("0\n", encoding="utf-8")
    (ledger / f"{SESSION}.log").write_text("session log\n", encoding="utf-8")

    monkeypatch.setattr(cmd_wait.shutil, "which", lambda _n: "/bin/tmux")
    monkeypatch.setattr("router.process.list_active_tmux_sessions", lambda: {})
    seen_env: list[str | None] = []
    real_wait = cmd_wait.wait_session

    def wrapped_wait(*args, **kwargs):
        seen_env.append(os.environ.get("ATOOLS_SESSION_DIR"))
        return real_wait(*args, **kwargs)

    monkeypatch.setattr(cmd_wait, "wait_session", wrapped_wait)

    rc = cmd_wait.handler(_wait_args(), lay)
    assert rc == 0
    info = json.loads(capsys.readouterr().out)
    assert info["lost"] is False
    assert info["exit_code"] == 0
    assert seen_env == [str(ledger)]
    assert "ATOOLS_SESSION_DIR" not in os.environ
    assert read_state(lay, TAG)["tmux_sessions"] == []
    archived = lay.logs_dir(TAG) / "impl-001.log"
    assert archived.is_file()
    assert archived.read_text(encoding="utf-8") == "session log\n"


def test_cmd_wait_does_not_override_existing_session_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = str(tmp_path / "host-sessions")
    Path(host).mkdir()
    monkeypatch.setenv("ATOOLS_SESSION_DIR", host)
    lay = _layout(tmp_path)
    monkeypatch.setattr(cmd_wait.shutil, "which", lambda _n: "/bin/tmux")
    seen: list[str | None] = []

    def fake_wait(*_a, **_k):
        seen.append(os.environ.get("ATOOLS_SESSION_DIR"))
        return {"name": SESSION, "exit_code": 0, "hard_cap": False, "lost": False, "log_sha256": None}

    monkeypatch.setattr(cmd_wait, "wait_session", fake_wait)
    monkeypatch.setattr(cmd_wait, "archive_session_log", lambda *_a, **_k: None)
    assert cmd_wait.handler(_wait_args(json=False), lay) == 0
    assert seen == [host]
    assert os.environ.get("ATOOLS_SESSION_DIR") == host


def test_cmd_verify_impl_reads_ledger_exit_when_session_dir_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ATOOLS_SESSION_DIR", raising=False)
    lay = _layout(tmp_path)
    ledger = _ledger(lay)
    (ledger / f"{SESSION}.exit").write_text("0\n", encoding="utf-8")
    monkeypatch.setattr("router.process.list_active_tmux_sessions", lambda: {})
    monkeypatch.setattr("router.process.read_exit_code", lambda _n: None)

    info = cmd_verify_impl._session_info_from_state(lay, TAG)
    assert info is None


def test_cmd_verify_impl_ledger_hard_cap_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ATOOLS_SESSION_DIR", raising=False)
    lay = _layout(tmp_path)
    ledger = _ledger(lay)
    (ledger / f"{SESSION}.exit").write_text("124\n", encoding="utf-8")
    monkeypatch.setattr("router.process.list_active_tmux_sessions", lambda: {})
    monkeypatch.setattr("router.process.read_exit_code", lambda _n: None)

    info = cmd_verify_impl._session_info_from_state(lay, TAG)
    assert info is not None
    assert info["exit_code"] == 124
    assert info["hard_cap"] is True
    assert info["lost"] is False


def test_cmd_verify_impl_still_lost_without_ledger_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ATOOLS_SESSION_DIR", raising=False)
    lay = _layout(tmp_path)
    monkeypatch.setattr("router.process.list_active_tmux_sessions", lambda: {})
    monkeypatch.setattr("router.process.read_exit_code", lambda _n: None)

    info = cmd_verify_impl._session_info_from_state(lay, TAG)
    assert info is not None
    assert info["lost"] is True


def test_cmd_verify_impl_pops_inactive_tmux_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lay = _layout(tmp_path, tmux_sessions=[SESSION, "impl-detach-live"])
    monkeypatch.setattr(cmd_verify_impl, "_session_info_from_state", lambda *_a, **_k: None)
    monkeypatch.setattr(
        cmd_verify_impl,
        "verify_impl",
        lambda *_a, **_k: {"halt": None, "exit_code": 0},
    )
    monkeypatch.setattr(
        "router.process.list_active_tmux_sessions",
        lambda: {"impl-detach-live": 1.0},
    )
    monkeypatch.setattr("router.process.read_exit_code", lambda _n: 0)

    assert cmd_verify_impl.handler(_verify_args(), lay) == 0
    assert read_state(lay, TAG)["tmux_sessions"] == ["impl-detach-live"]


def _lost_probe(_name: str) -> dict:
    return {"running": False, "lost": True}


def test_phase3_prefers_outbox_closure_over_stale_lost_session(tmp_path: Path) -> None:
    lay = _layout(tmp_path)
    outbox = lay.outbox(TAG, "implementer")
    outbox.mkdir(parents=True, exist_ok=True)
    closure = outbox / "closure.json"
    closure.write_text("{}\n", encoding="utf-8")
    ws = lay.root / "sprints" / lay.repo / TAG / "workspaces" / "implementer-001"
    ws.mkdir(parents=True, exist_ok=True)

    got = phase3.evaluate(lay, TAG, session_probe=_lost_probe)
    assert got is not None
    assert got["action"] == "verify"
    assert "--closure" in got["command"]
    assert str(closure) in got["command"]


def test_phase3_green_verification_skips_stale_lost_session(tmp_path: Path) -> None:
    lay = _layout(tmp_path)
    ws = lay.root / "sprints" / lay.repo / TAG / "workspaces" / "implementer-001"
    ws.mkdir(parents=True, exist_ok=True)
    (lay.runs_dir(TAG) / "verification-007.json").write_text(
        json.dumps(
            {
                "kind": "verification",
                "seq": 7,
                "parent": "closure-006.json",
                "exit_code": 0,
                "failing_step": None,
                "stage": "offline",
            }
        ),
        encoding="utf-8",
    )

    got = phase3.evaluate(lay, TAG, session_probe=_lost_probe)
    assert got is not None
    assert got["action"] == "done"


def test_phase3_verification_covering_last_ws_seq_skips_lost_session(tmp_path: Path) -> None:
    lay = _layout(
        tmp_path,
        attempts={"oracle": 0, "implementer": 1, "live": 0, "curator": 0},
    )
    ws = lay.root / "sprints" / lay.repo / TAG / "workspaces" / "implementer-001"
    ws.mkdir(parents=True, exist_ok=True)
    (lay.runs_dir(TAG) / "closure-006.json").write_text("{}\n", encoding="utf-8")
    (lay.runs_dir(TAG) / "verification-007.json").write_text(
        json.dumps(
            {
                "kind": "verification",
                "seq": 7,
                "parent": "closure-006.json",
                "exit_code": 1,
                "failing_step": "G3",
                "stage": "offline",
            }
        ),
        encoding="utf-8",
    )

    got = phase3.evaluate(lay, TAG, session_probe=_lost_probe)
    assert got is not None
    assert got["action"] == "dispatch"
    assert got["reason"] == "Retry implementer attempt after red verification"


def test_phase3_ledger_exit_prevents_lost_when_session_dir_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ATOOLS_SESSION_DIR", raising=False)
    lay = _layout(tmp_path)
    ledger = _ledger(lay)
    (ledger / f"{SESSION}.exit").write_text("0\n", encoding="utf-8")
    ws = lay.root / "sprints" / lay.repo / TAG / "workspaces" / "implementer-001"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(phase3, "_session_running", lambda _n, _p: False)
    monkeypatch.setattr("router.process.read_exit_code", lambda _n: None)

    got = phase3.evaluate(lay, TAG)
    assert got is not None
    assert got["reason"] != "Session lost without exit code; record red G2 verification"
    assert got["action"] == "verify"
    assert "--closure" not in got["command"]
