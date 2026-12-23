# Authored-by: Grok (Cursor Auto), T1 R11, Reviewed-by: pending
"""Gap9 killing tests for actl.session mutants (agent r1e, seed 20261102)."""
from __future__ import annotations

import inspect
import json
import os
import stat
import subprocess
import types
from pathlib import Path

import pytest

from actl.hashing import file_sha256
from actl.layout import Layout
from actl.session import (
    REPO_ROOT,
    archive_session_log,
    compute_wait_timeout,
    scan_tripwires,
    start_session,
    wait_session,
)
import actl.session as session_mod

TAG = "2026-11-02_gap9-r1e"
SESSION = "impl-gap9-001"


def _full_proxy(mod: object, **overrides: object) -> types.SimpleNamespace:
    payload = {key: value for key, value in vars(mod).items() if not str(key).startswith("__")}
    payload.update(overrides)
    return types.SimpleNamespace(**payload)


def _session_shutil(monkeypatch: pytest.MonkeyPatch, which=None) -> None:
    fn = which or (lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(session_mod, "shutil", _full_proxy(session_mod.shutil, which=fn))


def _session_subprocess(monkeypatch: pytest.MonkeyPatch, run) -> None:
    monkeypatch.setattr(
        session_mod,
        "subprocess",
        _full_proxy(session_mod.subprocess, run=run),
    )


def _session_time(monkeypatch: pytest.MonkeyPatch, times: list[float]) -> None:
    leftover = list(times)

    def monotonic() -> float:
        if len(leftover) > 1:
            return leftover.pop(0)
        return leftover[0]

    monkeypatch.setattr(
        session_mod,
        "time",
        _full_proxy(session_mod.time, monotonic=monotonic, sleep=lambda _s: None),
    )


def _tmux_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    _session_shutil(
        monkeypatch,
        which=lambda name: f"/usr/bin/{name}" if name == "tmux" else None,
    )


def _wait_exit(
    monkeypatch: pytest.MonkeyPatch,
    *,
    active: object,
    exit_code: object,
    times: list[float],
    kill=None,
) -> None:
    _tmux_ok(monkeypatch)
    _session_time(monkeypatch, times)
    monkeypatch.setattr(
        "router.process.list_active_tmux_sessions",
        active if callable(active) else (lambda: active),
    )
    if kill is not None:
        monkeypatch.setattr("router.process.kill_session", kill)
    monkeypatch.setattr("router.process.read_exit_code", lambda _n: exit_code)
    monkeypatch.setattr("router.process.get_log_path", lambda _n: Path("no-such-gap9-log"))


def test_repo_root_parents_index_points_at_src_actl_session() -> None:
    # session.py:17 site 1/1 parents[2] -> parents[3]
    assert (REPO_ROOT / "src" / "actl" / "session.py").is_file()
    assert (REPO_ROOT / "bin" / "arouter").is_file()


def test_start_session_repo_bin_arouter_when_which_misses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    def fake_run(cmd, **_kwargs):
        seen.append(str(cmd[0]))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    _session_shutil(monkeypatch, which=lambda name: "/usr/bin/tmux" if name == "tmux" else None)
    _session_subprocess(monkeypatch, run=fake_run)
    rc = start_session(SESSION, tmp_path, "implement the feature")
    assert rc == 0
    assert seen[0].endswith("/bin/arouter")
    assert Path(seen[0]).is_file()


def test_compute_wait_timeout_parses_hour_wall_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # session.py:48 site 1/1 == -> !=  and  session.py:49 site 1/1 3600 -> 3601
    monkeypatch.delenv("ATOOLS_KILL_GRACE", raising=False)
    got = compute_wait_timeout({"hard_cap": {"implementer": {"wall_clock": "2h"}}})
    assert got == 7233  # 2*3600 + grace 3 + 30


def test_start_session_empty_instruction_does_not_return_rc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # session.py:76 site 2/3 or -> and
    launched = False

    def fake_run(cmd, **_kwargs):
        nonlocal launched
        launched = True
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    _session_shutil(monkeypatch)
    _session_subprocess(monkeypatch, run=fake_run)
    returned = False
    try:
        start_session(SESSION, tmp_path, "")
        returned = True
    except Exception:
        pass
    assert returned is False
    assert launched is False


def test_start_session_non_ascii_instruction_does_not_return_rc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launched = False

    def fake_run(cmd, **_kwargs):
        nonlocal launched
        launched = True
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    _session_shutil(monkeypatch)
    _session_subprocess(monkeypatch, run=fake_run)
    returned = False
    try:
        start_session(SESSION, tmp_path, "Implement café feature")
        returned = True
    except Exception:
        pass
    assert returned is False
    assert launched is False


def test_start_session_passes_text_true(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # session.py:106 site 1/1 text=True -> False
    seen: dict[str, object] = {}

    def fake_run(*_args, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(_args[0], 0, stdout="", stderr="")

    _session_shutil(monkeypatch)
    _session_subprocess(monkeypatch, run=fake_run)
    rc = start_session(SESSION, tmp_path, "implement the feature")
    assert rc == 0
    assert seen.get("text") is True
    assert seen.get("stdin") is subprocess.DEVNULL


def test_wait_session_signature_default_timeout_is_2700() -> None:
    # session.py:113 site 1/1 2700 -> 2701  (S1A-3 / INTERFACES.md)
    default = inspect.signature(wait_session).parameters["timeout_s"].default
    assert default == 2700


def test_wait_session_omitted_timeout_uses_2700_on_fake_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _wait_exit(
        monkeypatch,
        active={},
        exit_code=0,
        times=[0.0, 2700.5],
        kill=lambda _n: 0,
    )
    res = wait_session(SESSION, poll_interval_s=0.01)
    assert res["hard_cap"] is True
    assert res["lost"] is False


def test_wait_session_deadline_equality_is_overrun(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # session.py:131 site 1/1 < -> <=
    _wait_exit(
        monkeypatch,
        active={},
        exit_code=0,
        times=[0.0, 5.0, 5.0, 5.0, 5.0],
        kill=lambda _n: 0,
    )
    res = wait_session(SESSION, timeout_s=5, poll_interval_s=0.01)
    assert res["hard_cap"] is True
    assert res["lost"] is False
    assert res["exit_code"] == 0


def test_wait_session_fallback_kill_captures_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # session.py:144 site 1/1 capture_output=True -> False
    seen: dict[str, object] = {}

    def fake_run(*_args, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(_args[0], 0, stdout="", stderr="")

    def boom(_name: str) -> int:
        raise RuntimeError("kill_session failed")

    _session_subprocess(monkeypatch, run=fake_run)
    _wait_exit(
        monkeypatch,
        active={SESSION: 1.0},
        exit_code=124,
        times=[0.0, 2.0],
        kill=boom,
    )
    res = wait_session(SESSION, timeout_s=1, poll_interval_s=0.01)
    assert res["hard_cap"] is True
    assert res["exit_code"] == 124
    assert seen.get("capture_output") is True
    assert seen.get("stdin") is subprocess.DEVNULL


def test_wait_session_watchdog_lost_is_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # session.py:157 site 1/1 lost False -> True
    _wait_exit(
        monkeypatch,
        active={SESSION: 1.0},
        exit_code=0,
        times=[0.0, 2.0],
        kill=lambda _n: 0,
    )
    res = wait_session(SESSION, timeout_s=1, poll_interval_s=0.01)
    assert res["hard_cap"] is True
    assert res["lost"] is False


def test_wait_session_grace_deadline_equality_stays_lost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # session.py:165 site 2/2 < -> <=
    reads = {"n": 0}

    def fake_read(_name: str):
        reads["n"] += 1
        if reads["n"] == 1:
            return None
        return 0

    _tmux_ok(monkeypatch)
    leftover = [0.0, 0.1, 0.1, 1.1, 1.1, 9.0]

    def monotonic() -> float:
        if len(leftover) > 1:
            return leftover.pop(0)
        return leftover[0]

    monkeypatch.setattr(
        session_mod,
        "time",
        _full_proxy(session_mod.time, monotonic=monotonic, sleep=lambda _s: None),
    )
    monkeypatch.setattr("router.process.list_active_tmux_sessions", lambda: {})
    monkeypatch.setattr("router.process.read_exit_code", fake_read)
    monkeypatch.setattr("router.process.get_log_path", lambda _n: Path("no-such-gap9-log"))
    res = wait_session(SESSION, timeout_s=1, poll_interval_s=0.01)
    assert res["lost"] is True
    assert res["exit_code"] is None
    assert res["hard_cap"] is False


def test_wait_session_lost_result_flags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # session.py:178 hard_cap False -> True; session.py:179 lost True -> False
    _wait_exit(
        monkeypatch,
        active={},
        exit_code=None,
        times=[0.0, 0.0, 0.0, 9.0, 9.0],
    )
    res = wait_session(SESSION, timeout_s=1, poll_interval_s=0.01)
    assert res["lost"] is True
    assert res["hard_cap"] is False
    assert res["exit_code"] is None


def test_wait_session_exit_124_is_hard_cap_after_disappear(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # session.py:183 site 1/2 124 -> 125
    _wait_exit(
        monkeypatch,
        active={},
        exit_code=124,
        times=[0.0, 0.0, 0.0, 9.0, 9.0],
    )
    res = wait_session(SESSION, timeout_s=1, poll_interval_s=0.01)
    assert res["exit_code"] == 124
    assert res["hard_cap"] is True
    assert res["lost"] is False


def test_archive_session_log_creates_missing_logs_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # session.py:202 site 1/2 parents=True -> False
    layout = Layout(tmp_path / "graph")
    src = tmp_path / "src.log"
    src.write_bytes(b"gap9-archive-bytes")
    monkeypatch.setattr("router.process.get_log_path", lambda _n: src)
    monkeypatch.setattr("router.process.get_exit_path", lambda _n: tmp_path / "missing.exit")
    got = archive_session_log(layout, TAG, 1, SESSION)
    dest = layout.logs_dir(TAG) / "impl-001.log"
    assert dest.is_file()
    assert dest.read_bytes() == b"gap9-archive-bytes"
    assert got == file_sha256(src)


def test_archive_session_log_when_logs_dir_already_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # session.py:202 site 2/2 exist_ok=True -> False
    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    src = tmp_path / "src.log"
    src.write_bytes(b"gap9-existing-logs-dir")
    monkeypatch.setattr("router.process.get_log_path", lambda _n: src)
    monkeypatch.setattr("router.process.get_exit_path", lambda _n: tmp_path / "missing.exit")
    got = archive_session_log(layout, TAG, 2, SESSION)
    dest = layout.logs_dir(TAG) / "impl-002.log"
    assert dest.is_file()
    assert dest.read_bytes() == b"gap9-existing-logs-dir"
    assert got == file_sha256(src)


def test_archive_session_log_mode_is_0644(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # session.py:212 site 1/1 0o644 -> 0o645
    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    src = tmp_path / "src.log"
    src.write_bytes(b"gap9-mode-bytes")
    monkeypatch.setattr("router.process.get_log_path", lambda _n: src)
    monkeypatch.setattr("router.process.get_exit_path", lambda _n: tmp_path / "missing.exit")
    old = os.umask(0)
    try:
        archive_session_log(layout, TAG, 3, SESSION)
    finally:
        os.umask(old)
    dest = layout.logs_dir(TAG) / "impl-003.log"
    assert dest.is_file()
    assert stat.S_IMODE(dest.stat().st_mode) == 0o644


def test_scan_tripwires_skips_non_jsonl_file_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # session.py:255 site 1/2 and -> or
    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    txt = tmp_path / "notes.txt"
    txt.write_text("records/gap9-not-a-jsonl-root\n", encoding="utf-8")
    monkeypatch.setenv("ATOOLS_CURSOR_HOME", str(txt))
    hits = scan_tripwires(layout, TAG, 1, log_path=tmp_path / "missing.log")
    assert hits == []


def test_scan_tripwires_non_o1_failing_step_is_not_an_exclusion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # session.py:298 site 1/1 and -> or
    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    prior = layout.inbox(TAG, "implementer") / "prior_attempt.json"
    prior.write_text(
        json.dumps({"failing_step": "records/gap9-not-o1-token"}),
        encoding="utf-8",
    )
    log = tmp_path / "dirty.log"
    log.write_text("records/gap9-not-o1-token\n", encoding="utf-8")
    monkeypatch.setenv("ATOOLS_CURSOR_HOME", str(tmp_path / "empty_cursor"))
    (tmp_path / "empty_cursor").mkdir()
    hits = scan_tripwires(layout, TAG, 1, log_path=log)
    assert hits
    assert hits[0]["pattern"] == "records/"
    assert hits[0]["source"] == "log"


def test_scan_tripwires_excludes_padded_contract_string_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # session.py:318 site 1/1 or -> and
    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    padded = "  records/gap9-padded-contract-value"
    contract = layout.inbox(TAG, "implementer") / "contract-001.json"
    contract.write_text(json.dumps({"note": padded}, separators=(",", ":")), encoding="utf-8")
    log = tmp_path / "gov.log"
    log.write_text(padded + "\n", encoding="utf-8")
    monkeypatch.setenv("ATOOLS_CURSOR_HOME", str(tmp_path / "empty_cursor"))
    (tmp_path / "empty_cursor").mkdir()
    hits = scan_tripwires(layout, TAG, 1, log_path=log)
    assert hits == []


def test_scan_tripwires_excerpt_is_capped_at_300(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # session.py:331 site 1/1 300 -> 301
    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    body = "records/" + ("x" * 400)
    log = tmp_path / "long.log"
    log.write_text(body + "\n", encoding="utf-8")
    monkeypatch.setenv("ATOOLS_CURSOR_HOME", str(tmp_path / "empty_cursor"))
    (tmp_path / "empty_cursor").mkdir()
    hits = scan_tripwires(layout, TAG, 1, log_path=log)
    assert hits
    assert hits[0]["excerpt"] == body[:300]
    assert len(hits[0]["excerpt"]) == 300


def test_scan_tripwires_log_line_numbers_are_one_based(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # session.py:341 site 1/1 1 -> 2
    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    log = tmp_path / "one.log"
    log.write_text("records/gap9-first-log-line\n", encoding="utf-8")
    monkeypatch.setenv("ATOOLS_CURSOR_HOME", str(tmp_path / "empty_cursor"))
    (tmp_path / "empty_cursor").mkdir()
    hits = scan_tripwires(layout, TAG, 1, log_path=log)
    assert hits
    assert hits[0]["line_no"] == 1
    assert hits[0]["source"] == "log"
