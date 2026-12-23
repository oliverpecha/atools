"""WI-ACTL_S3-MBOXENV: relative mailbox paths and start_session child env (B4)."""
from __future__ import annotations

import argparse
import ast
import inspect
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from actl import cmd_dispatch_impl
from actl.layout import Layout
from actl.session import start_session, wait_session, archive_session_log

SESSION = "impl-s3-mboxenv-001"
INSTRUCTION = "implement the feature"
TAG = "2026-12-23_mboxenv"


def _instruction_text() -> str:
    tree = ast.parse(Path(cmd_dispatch_impl.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        if not node.targets or not isinstance(node.targets[0], ast.Name):
            continue
        if node.targets[0].id != "instruction":
            continue
        return ast.literal_eval(node.value)
    raise AssertionError("instruction assignment not found")


def test_dispatch_impl_mailbox_paths_are_relative_to_workspace() -> None:
    text = _instruction_text()
    refs = re.findall(r"\S*mailboxes/implementer/\S+", text)
    assert refs == [
        "../../mailboxes/implementer/inbox/",
        "../../mailboxes/implementer/outbox/closure.json.",
    ]
    stripped = text.replace("../../mailboxes/", "")
    assert "./mailboxes/" not in stripped
    assert "mailboxes/implementer/" not in stripped


def test_dispatch_impl_engine_default_unchanged() -> None:
    src = Path(cmd_dispatch_impl.__file__).read_text(encoding="utf-8")
    assert 'p.add_argument("--engine", default="goose")' in src


def test_start_session_engine_signature_default_remains_cursor() -> None:
    params = inspect.signature(start_session).parameters
    assert params["engine"].default == "cursor"


def _capture_env(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, str]]:
    seen: list[dict[str, str]] = []

    def fake_run(cmd, **kwargs):
        seen.append(dict(kwargs.get("env") or {}))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("shutil.which", lambda name: f"/fake/bin/{name}")
    monkeypatch.setattr("subprocess.run", fake_run)
    return seen


def test_start_session_child_env_silent_notify_and_scrubs_subworker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ATOOLS_NOTIFY_POLICY", raising=False)
    monkeypatch.setenv("ATOOLS_SUBWORKER_ACTIVE", "1")
    seen = _capture_env(monkeypatch)
    rc = start_session(SESSION, tmp_path, INSTRUCTION)
    assert rc == 0
    env = seen[0]
    assert env.get("ATOOLS_NOTIFY_POLICY") == "silent"
    assert "ATOOLS_SUBWORKER_ACTIVE" not in env


def test_start_session_exports_sprint_session_dir_when_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ATOOLS_SESSION_DIR", raising=False)
    monkeypatch.setenv("ATOOLS_SUBWORKER_ACTIVE", "yes")
    monkeypatch.delenv("ATOOLS_NOTIFY_POLICY", raising=False)
    ws = tmp_path / "sprints" / "demo" / "demo-20261223" / "workspaces" / "implementer-001"
    ws.mkdir(parents=True)
    expected = tmp_path / "sprints" / "demo" / "demo-20261223" / "runs-sessions" / "implementer"
    seen = _capture_env(monkeypatch)
    rc = start_session(SESSION, ws, INSTRUCTION, mode="foreground")
    assert rc == 0
    env = seen[0]
    assert env.get("ATOOLS_NOTIFY_POLICY") == "silent"
    assert "ATOOLS_SUBWORKER_ACTIVE" not in env
    assert env.get("ATOOLS_SESSION_DIR") == str(expected)
    assert expected.is_dir()


def test_start_session_respects_explicit_parent_session_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = str(tmp_path / "sess")
    monkeypatch.setenv("ATOOLS_SESSION_DIR", harness)
    ws = tmp_path / "sprints" / "demo" / "demo-20261223" / "workspaces" / "implementer-001"
    ws.mkdir(parents=True)
    seen = _capture_env(monkeypatch)
    rc = start_session(SESSION, ws, INSTRUCTION)
    assert rc == 0
    assert seen[0].get("ATOOLS_SESSION_DIR") == harness


def test_start_session_wait_archive_signatures_unchanged() -> None:
    assert list(inspect.signature(start_session).parameters) == [
        "session_name",
        "worktree",
        "instruction",
        "mode",
        "tier",
        "engine",
        "wall_clock",
    ]
    assert list(inspect.signature(wait_session).parameters) == [
        "session_name",
        "timeout_s",
        "poll_interval_s",
    ]
    assert list(inspect.signature(archive_session_log).parameters) == [
        "layout",
        "tag",
        "seq",
        "session_name",
    ]


def _write_sprint(layout: Layout) -> Layout:
    layout.ensure_sprint_tree(TAG)
    sdir = layout.sprint_dir(TAG)
    (sdir / "sprint.toml").write_text(
        'repo = "target-repo"\n'
        f'base_sha = "{"a" * 40}"\n'
        'solution_key_exposure = "hidden"\n',
        encoding="utf-8",
    )
    (sdir / "spec-001.md").write_text("# spec\n", encoding="utf-8")
    (sdir / "contract-005.json").write_text(
        json.dumps({"base_sha": "a" * 40, "id": "contract-005"}) + "\n",
        encoding="utf-8",
    )
    layout.state_file(TAG).write_text(
        json.dumps(
            {
                "run_id": "run-mboxenv000001",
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
                "tmux_sessions": [],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    return layout


def _git_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(cmd, **kw):
        argv = [str(x) for x in cmd]
        if "clone" in argv:
            Path(argv[-1]).mkdir(parents=True, exist_ok=True)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(cmd_dispatch_impl.subprocess, "run", fake_run)


def test_dispatch_impl_binds_parent_session_dir_for_wait_and_restores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lay = _write_sprint(Layout(tmp_path / "g"))
    monkeypatch.setattr(
        "router.process.list_active_tmux_sessions", lambda: {}
    )
    _git_stub(monkeypatch)
    host_dir = "/var/log/atools/sessions"
    monkeypatch.setenv("ATOOLS_SESSION_DIR", host_dir)
    seen_parent: list[str | None] = []
    seen_child: list[str | None] = []

    def fake_start(*_a, **_k):
        seen_child.append(os.environ.get("ATOOLS_SESSION_DIR"))
        return 0

    def fake_wait(*_a, **_k):
        seen_parent.append(os.environ.get("ATOOLS_SESSION_DIR"))
        return {"name": "x", "exit_code": 0, "hard_cap": False, "lost": False}

    def fake_archive(*_a, **_k):
        seen_parent.append(os.environ.get("ATOOLS_SESSION_DIR"))
        return None

    def fake_verify(*_a, **_k):
        seen_parent.append(os.environ.get("ATOOLS_SESSION_DIR"))
        return {"id": "verification-001", "halt": None, "exit_code": 0}

    monkeypatch.setattr(cmd_dispatch_impl, "start_session", fake_start)
    monkeypatch.setattr(cmd_dispatch_impl, "wait_session", fake_wait)
    monkeypatch.setattr(cmd_dispatch_impl, "archive_session_log", fake_archive)
    monkeypatch.setattr(cmd_dispatch_impl, "verify_impl", fake_verify)
    monkeypatch.delenv("TMUX", raising=False)
    args = argparse.Namespace(
        sprint=TAG,
        mode="detach",
        tier="balanced",
        engine="goose",
        no_run=False,
        strict_tripwire=False,
        json=False,
    )
    rc = cmd_dispatch_impl.handler(args, lay)
    assert rc == 0
    expected = str(lay.runs_dir(TAG).parent / "runs-sessions" / "implementer")
    assert seen_child == [expected]
    assert seen_parent == [expected, expected, expected]
    assert os.environ.get("ATOOLS_SESSION_DIR") == host_dir
    assert Path(expected).is_dir()
