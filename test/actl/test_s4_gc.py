"""S4-L3: conservative Option C actl gc."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from actl import cli, cmd_gc
from actl.errors import UsageError
from actl.hashing import canonical_json
from actl.layout import Layout

TAG = "2026-11-01_gc-demo"
TAG_B = "2026-11-02_gc-other"
SESSION = "impl-gc-demo-001"
NOW = datetime(2026, 12, 25, 12, 0, 0, tzinfo=timezone.utc)


def _idle(_name: str) -> bool:
    return False


def _write_state(layout: Layout, tag: str, status: str) -> None:
    state = {
        "run_id": "run-gc",
        "sprint_tag": tag,
        "repo": layout.repo,
        "seq": 0,
        "epoch": 1,
        "status": status,
        "active_stage": None,
        "active_spec": None,
        "active_solution_key": None,
        "active_oracle_draft": None,
        "active_oracle": None,
        "active_contract": None,
        "attempts": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "closures_submitted": 0,
        "hard_caps_tripped": 0,
        "grants": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "tmux_sessions": [],
    }
    layout.state_file(tag).write_bytes(canonical_json(state) + b"\n")


def _sprint_toml(layout: Layout, tag: str) -> None:
    layout.sprint_toml(tag).write_text(
        "\n".join(
            [
                f'sprint_tag = "{tag}"',
                f'base_sha = "{"0" * 40}"',
                f'repo = "{layout.repo}"',
                'status = "draft"',
                'spec_source = "architect_qna"',
                "after = []",
                'approval_live_run = "architect"',
                'solution_key_exposure = "full"',
                "owner_review_triggers = []",
                "min_attempts_before_block = 2",
                "max_epochs = 3",
                'repo_test_cmd = "python3 -m pytest test -q -rf"',
                "",
                "[max_attempts]",
                "oracle = 3",
                "implementer = 2",
                "live = 2",
                "curator = 2",
                "",
                "[hard_cap.implementer]",
                'wall_clock = "45m"',
                "turns = 60",
                "",
            ]
        ),
        encoding="utf-8",
    )


def make_layout(tmp_path: Path, tag: str = TAG, status: str = "done") -> Layout:
    layout = Layout(tmp_path / "actl-root")
    layout.ensure_sprint_tree(tag)
    _write_state(layout, tag, status)
    _sprint_toml(layout, tag)
    ledger = layout.root / "sprints" / layout.repo / tag / "runs-sessions" / "implementer"
    ledger.mkdir(parents=True, exist_ok=True)
    return layout


def _age(path: Path, when: datetime) -> None:
    ts = when.timestamp()
    os.utime(path, (ts, ts), follow_symlinks=False)


def _ledger(layout: Layout, tag: str = TAG) -> Path:
    return layout.root / "sprints" / layout.repo / tag / "runs-sessions" / "implementer"


def _write_session(
    layout: Layout,
    *,
    started_at: str | None,
    exit_text: str | None = None,
    json_text: str | None = None,
    mtime: datetime | None = None,
    tag: str = TAG,
    session: str = SESSION,
) -> tuple[Path, Path]:
    role_dir = _ledger(layout, tag)
    json_path = role_dir / f"{session}.json"
    exit_path = role_dir / f"{session}.exit"
    if json_text is None:
        doc = {"unit_name": f"arouter-sbx-{session}.service"}
        if started_at is not None:
            doc["started_at"] = started_at
        json_path.write_text(json.dumps(doc) + "\n", encoding="utf-8")
    else:
        json_path.write_text(json_text, encoding="utf-8")
    if exit_text is not None:
        exit_path.write_text(exit_text, encoding="utf-8")
    stamp = mtime or (NOW - timedelta(days=40))
    _age(json_path, stamp)
    if exit_path.exists():
        _age(exit_path, stamp)
    return json_path, exit_path


@pytest.fixture(autouse=True)
def _idle_probes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cmd_gc, "_probe_systemd", _idle)
    monkeypatch.setattr(cmd_gc, "_probe_tmux", _idle)
    monkeypatch.setattr(cmd_gc, "_utcnow", lambda: NOW)


def test_discover_commands_registers_gc() -> None:
    parser = argparse.ArgumentParser(prog="actl")
    sub = parser.add_subparsers(dest="command", required=True)
    stems = cli.discover_commands(sub)
    assert "cmd_gc" in stems
    args = parser.parse_args(["gc", "--older-than", "30", "--dry-run", "--json"])
    assert args.older_than == 30
    assert args.dry_run is True
    assert args.json is True
    assert args.sprint is None
    defaulted = parser.parse_args(["gc"])
    assert defaulted.older_than == 30


def test_negative_older_than_is_usage_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    layout = make_layout(tmp_path)
    monkeypatch.setenv("ACTL_ROOT", str(layout.root))
    rc = cli.main(["gc", "--older-than", "-1", "--json"])
    assert rc == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    with pytest.raises(UsageError):
        cmd_gc.run_gc(layout, older_than_days=-3)


def test_dry_run_json_does_not_mutate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    layout = make_layout(tmp_path)
    log = layout.logs_dir(TAG) / "impl-001.log"
    log.write_text("old\n", encoding="utf-8")
    _age(log, NOW - timedelta(days=40))
    monkeypatch.setenv("ACTL_ROOT", str(layout.root))
    rc = cli.main(["gc", "--sprint", TAG, "--dry-run", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["dry_run"] is True
    assert payload["older_than"] == 30
    assert log.is_file()
    reasons = {(i["path"], i["decision"], i["reason"]) for i in payload["items"]}
    assert (str(log), "deleted", "expired") in reasons


def test_live_gc_deletes_expired_log(tmp_path: Path) -> None:
    layout = make_layout(tmp_path)
    log = layout.logs_dir(TAG) / "impl-001.log"
    log.write_text("old\n", encoding="utf-8")
    _age(log, NOW - timedelta(days=40))
    report = cmd_gc.run_gc(layout, older_than_days=30, sprint=TAG, dry_run=False, now_utc=NOW)
    assert not log.exists()
    assert any(i["path"] == str(log) and i["decision"] == "deleted" and i["reason"] == "expired" for i in report["items"])


def test_newer_than_cutoff_and_thirty_day_boundary(tmp_path: Path) -> None:
    layout = make_layout(tmp_path)
    newer = layout.logs_dir(TAG) / "impl-001.log"
    boundary = layout.logs_dir(TAG) / "impl-002.log"
    newer.write_text("new\n", encoding="utf-8")
    boundary.write_text("edge\n", encoding="utf-8")
    _age(newer, NOW - timedelta(days=29, hours=23))
    _age(boundary, NOW - timedelta(days=30))
    report = cmd_gc.run_gc(layout, older_than_days=30, sprint=TAG, dry_run=True, now_utc=NOW)
    by_path = {i["path"]: i for i in report["items"]}
    assert by_path[str(newer)]["reason"] == "newer_than_cutoff"
    assert by_path[str(newer)]["decision"] == "retained"
    assert by_path[str(boundary)]["reason"] == "expired"
    assert by_path[str(boundary)]["decision"] == "deleted"
    assert newer.is_file() and boundary.is_file()


def test_running_sprint_is_retained(tmp_path: Path) -> None:
    layout = make_layout(tmp_path, status="running")
    log = layout.logs_dir(TAG) / "impl-001.log"
    log.write_text("old\n", encoding="utf-8")
    _age(log, NOW - timedelta(days=90))
    report = cmd_gc.run_gc(layout, sprint=TAG, now_utc=NOW)
    assert log.is_file()
    assert all(i["reason"] == "sprint_running" for i in report["items"])


def test_corrupt_state_fails_safe(tmp_path: Path) -> None:
    layout = make_layout(tmp_path)
    log = layout.logs_dir(TAG) / "impl-001.log"
    log.write_text("old\n", encoding="utf-8")
    _age(log, NOW - timedelta(days=90))
    layout.state_file(TAG).write_text("{not-json", encoding="utf-8")
    report = cmd_gc.run_gc(layout, sprint=TAG, now_utc=NOW)
    assert log.is_file()
    assert all(i["reason"] == "malformed_ledger" for i in report["items"])


def test_is_active_systemd_and_tmux(tmp_path: Path) -> None:
    layout = make_layout(tmp_path)
    _write_session(layout, started_at=(NOW - timedelta(hours=2)).isoformat(), exit_text="0\n")
    assert cmd_gc.is_active_session(
        layout, TAG, SESSION, now_utc=NOW, systemd_probe=lambda _n: True, tmux_probe=_idle
    )
    active, reason = cmd_gc.session_activity(
        layout, TAG, SESSION, now_utc=NOW, systemd_probe=_idle, tmux_probe=lambda _n: True
    )
    assert active is True and reason == "active_tmux_session"
    active, reason = cmd_gc.session_activity(
        layout, TAG, SESSION, now_utc=NOW, systemd_probe=lambda _n: True, tmux_probe=_idle
    )
    assert active is True and reason == "active_systemd_unit"


def test_pending_exit_within_and_beyond_wall_clock(tmp_path: Path) -> None:
    layout = make_layout(tmp_path)
    started = NOW - timedelta(minutes=10)
    _write_session(layout, started_at=started.isoformat(), exit_text=None)
    active, reason = cmd_gc.session_activity(
        layout, TAG, SESSION, now_utc=NOW, systemd_probe=_idle, tmux_probe=_idle
    )
    assert active is True and reason == "pending_exit_within_wall_clock"

    layout2 = make_layout(tmp_path / "beyond")
    old_start = NOW - timedelta(seconds=45 * 60 + 60 + 5)
    json_path, _ = _write_session(
        layout2, started_at=old_start.isoformat(), exit_text=None, mtime=NOW - timedelta(days=40)
    )
    active, reason = cmd_gc.session_activity(
        layout2, TAG, SESSION, now_utc=NOW, systemd_probe=_idle, tmux_probe=_idle
    )
    assert active is False and reason is None
    report = cmd_gc.run_gc(layout2, sprint=TAG, now_utc=NOW, systemd_probe=_idle, tmux_probe=_idle)
    assert not json_path.exists()
    assert any(i["reason"] == "expired" and i["decision"] == "deleted" for i in report["items"])


def test_clock_skew_and_malformed_json_fail_safe(tmp_path: Path) -> None:
    layout = make_layout(tmp_path)
    _write_session(layout, started_at=(NOW + timedelta(hours=1)).isoformat(), exit_text=None)
    active, reason = cmd_gc.session_activity(
        layout, TAG, SESSION, now_utc=NOW, systemd_probe=_idle, tmux_probe=_idle
    )
    assert active is True and reason == "clock_skew"

    layout_bad = make_layout(tmp_path / "bad")
    json_path, _ = _write_session(layout_bad, started_at=None, json_text="{nope", mtime=NOW - timedelta(days=40))
    active, reason = cmd_gc.session_activity(
        layout_bad, TAG, SESSION, now_utc=NOW, systemd_probe=_idle, tmux_probe=_idle
    )
    assert active is True and reason == "malformed_ledger"
    report = cmd_gc.run_gc(layout_bad, sprint=TAG, now_utc=NOW)
    assert json_path.is_file()
    assert any(i["reason"] == "malformed_ledger" for i in report["items"])


def test_missing_started_at_and_malformed_exit(tmp_path: Path) -> None:
    layout = make_layout(tmp_path)
    _write_session(layout, started_at=None, exit_text=None)
    assert cmd_gc.is_active_session(layout, TAG, SESSION, now_utc=NOW, systemd_probe=_idle, tmux_probe=_idle)
    layout2 = make_layout(tmp_path / "exit")
    _write_session(layout2, started_at=NOW.isoformat(), exit_text="not-an-int\n")
    active, reason = cmd_gc.session_activity(
        layout2, TAG, SESSION, now_utc=NOW, systemd_probe=_idle, tmux_probe=_idle
    )
    assert active is True and reason == "malformed_ledger"


def test_gc_skips_active_session_artifacts(tmp_path: Path) -> None:
    layout = make_layout(tmp_path)
    json_path, _ = _write_session(
        layout,
        started_at=(NOW - timedelta(minutes=5)).isoformat(),
        exit_text=None,
        mtime=NOW - timedelta(days=40),
    )
    report = cmd_gc.run_gc(layout, sprint=TAG, now_utc=NOW)
    assert json_path.is_file()
    assert any(i["reason"] == "pending_exit_within_wall_clock" for i in report["items"])


def test_symlink_escape_rejected(tmp_path: Path) -> None:
    layout = make_layout(tmp_path)
    outside = tmp_path / "outside.log"
    outside.write_text("secret\n", encoding="utf-8")
    _age(outside, NOW - timedelta(days=90))
    link = layout.logs_dir(TAG) / "impl-009.log"
    link.symlink_to(outside)
    report = cmd_gc.run_gc(layout, sprint=TAG, now_utc=NOW)
    assert link.is_symlink()
    assert outside.is_file()
    assert any(i["path"] == str(link) and i["reason"] == "symlink_escape_rejected" for i in report["items"])


def test_state_lock_is_acquired_and_contended(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = make_layout(tmp_path)
    log = layout.logs_dir(TAG) / "impl-001.log"
    log.write_text("old\n", encoding="utf-8")
    _age(log, NOW - timedelta(days=40))
    seen: list[str] = []
    real = cmd_gc.state_lock

    def wrapped(layout_obj: Layout, tag: str):
        seen.append(tag)
        return real(layout_obj, tag)

    monkeypatch.setattr(cmd_gc, "state_lock", wrapped)
    cmd_gc.run_gc(layout, sprint=TAG, dry_run=True, now_utc=NOW)
    assert seen == [TAG]

    lock_path = layout.state_lock(TAG)
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import fcntl,os,sys,time\n"
            "fd=os.open(sys.argv[1], os.O_CREAT|os.O_RDWR, 0o600)\n"
            "fcntl.flock(fd, fcntl.LOCK_EX)\n"
            "sys.stdout.write('locked\\n'); sys.stdout.flush()\n"
            "time.sleep(20)\n",
            str(lock_path),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "locked"
        started = time.monotonic()
        worker = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "from actl.layout import Layout\n"
                "from actl import cmd_gc\n"
                "from datetime import datetime, timezone\n"
                "import sys\n"
                "layout=Layout(sys.argv[1])\n"
                "cmd_gc.run_gc(layout, sprint=sys.argv[2], dry_run=True,\n"
                " now_utc=datetime(2026,12,25,12,0,tzinfo=timezone.utc),\n"
                " systemd_probe=lambda n: False, tmux_probe=lambda n: False)\n"
                "sys.stdout.write('done\\n')\n",
                str(layout.root),
                TAG,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")},
        )
        time.sleep(0.6)
        assert worker.poll() is None
        holder.kill()
        holder.wait(timeout=5)
        out, err = worker.communicate(timeout=10)
        assert worker.returncode == 0, err
        assert "done" in out
        assert time.monotonic() - started >= 0.6
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait(timeout=5)


def test_discovers_sprints_in_sorted_order(tmp_path: Path) -> None:
    layout = make_layout(tmp_path, tag=TAG_B)
    make_layout(tmp_path, tag=TAG)
    for tag in (TAG, TAG_B):
        log = layout.logs_dir(tag) / "impl-001.log"
        log.write_text("old\n", encoding="utf-8")
        _age(log, NOW - timedelta(days=40))
    report = cmd_gc.run_gc(layout, dry_run=True, now_utc=NOW)
    sprints = [i["sprint"] for i in report["items"]]
    assert sprints == sorted(sprints)
    assert TAG in sprints and TAG_B in sprints
