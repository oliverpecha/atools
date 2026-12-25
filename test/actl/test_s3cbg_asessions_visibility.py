"""Live actl tmux sessions stay visible to asessions when caller ATOOLS_SESSION_DIR is unset."""
from __future__ import annotations

import json
import subprocess

from router import process


def test_live_impl_session_visible_without_caller_session_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("ATOOLS_SESSION_DIR", raising=False)
    empty_canon = tmp_path / "empty_canon"
    empty_canon.mkdir()
    monkeypatch.setenv("ATOOLS_SESSIONS_ROOT", str(empty_canon))
    process._SESSION_CANONICAL_MAP.clear()

    session_name = "impl-x"
    session_dir = tmp_path / "actl_sessions"
    session_dir.mkdir()
    (session_dir / f"{session_name}.json").write_text(
        json.dumps(
            {
                "session": session_name,
                "label": session_name,
                "tier": "balanced",
                "model": "m",
                "engine": "e",
                "start_time": 1.0,
            }
        ),
        encoding="utf-8",
    )
    boot = session_dir / f"{session_name}.boot.sh"
    boot.write_text("#!/bin/bash\n", encoding="utf-8")
    pane_cmd = f"bash '{boot}'"

    def fake_run(cmd, *args, **kwargs):
        argv = list(cmd) if not isinstance(cmd, str) else cmd.split()
        if argv[:2] == ["tmux", "list-sessions"]:
            return subprocess.CompletedProcess(argv, 0, f"{session_name}|1700000000\n", "")
        if argv[:2] == ["tmux", "show-environment"]:
            return subprocess.CompletedProcess(argv, 1, "", "unknown variable: ATOOLS_SESSION_DIR")
        if argv[:2] == ["tmux", "list-panes"]:
            if "-a" in argv:
                return subprocess.CompletedProcess(argv, 0, "", "")
            return subprocess.CompletedProcess(argv, 0, pane_cmd + "\n", "")
        return subprocess.CompletedProcess(argv, 0, pane_cmd + "\n", "")

    monkeypatch.setattr(process.subprocess, "run", fake_run)

    loaded = process.load_session_metadata(session_name)
    assert loaded is not None
    assert loaded.get("session") == session_name
    assert loaded.get("tier") == "balanced"

    running = process.get_running_sessions()
    match = [row for row in running if row.get("session") == session_name]
    assert match, f"{session_name} missing from get_running_sessions(): {running!r}"
    assert match[0]["session"] == session_name
