"""S5-L2: locked idempotent archive-then-delete closeout."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from actl import cmd_gc, closeout
from actl.errors import StateIntegrityError
from actl.hashing import canonical_json, file_sha256
from actl.layout import Layout
from actl.sprint import SESSIONS_HEADER

TAG = "2026-12-01_closeout-demo"
SESSION = "impl-closeout-001"
NOW = datetime(2026, 12, 26, 9, 0, 0, tzinfo=timezone.utc)
HEAD = "a" * 40
BASE = "b" * 40
ZERO64 = "c" * 64


def _idle(_name: str) -> bool:
    return False


@pytest.fixture(autouse=True)
def _idle_probes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cmd_gc, "_probe_systemd", _idle)
    monkeypatch.setattr(cmd_gc, "_probe_tmux", _idle)
    monkeypatch.setattr(cmd_gc, "_utcnow", lambda: NOW)


def _write_state(layout: Layout, status: str = "done") -> None:
    state = {
        "run_id": "run-closeout",
        "sprint_tag": TAG,
        "repo": layout.repo,
        "seq": 7,
        "epoch": 1,
        "status": status,
        "active_stage": "closeout",
        "active_spec": "spec-001.md",
        "active_solution_key": None,
        "active_oracle_draft": None,
        "active_oracle": "oracle-003",
        "active_contract": "contract-005.json",
        "attempts": {"oracle": 1, "implementer": 1, "live": 0, "curator": 0},
        "closures_submitted": 1,
        "hard_caps_tripped": 0,
        "grants": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "tmux_sessions": [],
    }
    layout.state_file(TAG).write_bytes(canonical_json(state) + b"\n")


def _sprint_toml(layout: Layout) -> None:
    layout.sprint_toml(TAG).write_text(
        "\n".join(
            [
                f'sprint_tag = "{TAG}"',
                f'base_sha = "{BASE}"',
                f'repo = "{layout.repo}"',
                'status = "frozen"',
                'spec_source = "imported"',
                "after = []",
                'live_run = "none"',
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
                "",
            ]
        ),
        encoding="utf-8",
    )


def _qual() -> dict:
    return {
        "kind": "qualification",
        "seq": 4,
        "parent": None,
        "id": "qualification-004",
        "oracle": "oracle-003",
        "spec": "spec-001.md",
        "base_sha": BASE,
        "manifest_sha256": ZERO64,
        "null_base": "red",
        "solution_key_guards": "green",
        "solution_key_green": "3/3",
        "solution_key_repo_test": "green",
        "mutants": [],
        "diagnostic_case": "none",
    }


def _ver(exit_code: int = 0) -> dict:
    return {
        "kind": "verification",
        "seq": 7,
        "parent": "contract-005.json",
        "id": "verification-007",
        "stage": "offline",
        "oracle": "oracle-003",
        "contract": "contract-005.json",
        "head": HEAD,
        "exit_code": exit_code,
        "steps": [],
        "failing_step": None if exit_code == 0 else "proofs",
        "failing_line": None if exit_code == 0 else "fail",
        "tripwires": [],
        "halt": None,
        "session": None,
    }


def _contract() -> dict:
    return {
        "kind": "contract",
        "seq": 5,
        "parent": None,
        "id": "contract-005",
        "epoch": 1,
        "base_sha": BASE,
        "spec": {"seq": 1, "id": "spec-001", "sha256": ZERO64},
        "oracle": {"seq": 3, "id": "oracle-003", "manifest_sha256": ZERO64},
        "qual": {"seq": 4, "id": "qualification-004", "sha256": ZERO64},
        "sprint_sha256": ZERO64,
        "scope": {"path": "scope.txt", "sha256": ZERO64},
    }


def make_ready(tmp_path: Path, *, exit_code: int = 0, verification: bool = True) -> Layout:
    layout = Layout(tmp_path / "actl-root")
    layout.ensure_sprint_tree(TAG)
    _write_state(layout)
    _sprint_toml(layout)
    (layout.sprint_dir(TAG) / "qualification-004.json").write_text(
        json.dumps(_qual(), indent=2) + "\n", encoding="utf-8"
    )
    (layout.sprint_dir(TAG) / "contract-005.json").write_text(
        json.dumps(_contract(), indent=2) + "\n", encoding="utf-8"
    )
    layout.sessions_file(TAG).write_text(
        SESSIONS_HEADER
        + "1\timpl-closeout-001\timplementer\tgoose\tmodel-a\tfamily-a\t3\t1\t100\t0.0100\t0\t\t\n"
        + "2\tchal-closeout-001\tchallenger\tgrok\tmodel-b\tfamily-b\t2\t1\t50\t0.0200\t0\t\t\n",
        encoding="utf-8",
    )
    if verification:
        (layout.runs_dir(TAG) / "verification-007.json").write_text(
            json.dumps(_ver(exit_code), indent=2) + "\n", encoding="utf-8"
        )
    (layout.logs_dir(TAG) / "impl-closeout-001.log").write_text("log\n", encoding="utf-8")
    return layout


def _close(layout: Layout, **kwargs):
    return closeout.closeout_sprint(
        layout,
        TAG,
        closed_at="2026-12-26T09:00:00Z",
        systemd_probe=_idle,
        tmux_probe=_idle,
        **kwargs,
    )


def test_happy_path_archive_then_delete(tmp_path: Path) -> None:
    layout = make_ready(tmp_path)
    sprints = layout.root / "sprints" / layout.repo / TAG
    records = layout.sprint_dir(TAG)
    result = _close(layout)
    assert result["ok"] is True
    assert result["already_closed"] is False
    archive = records / "closeout"
    for name in (
        "sessions.tsv",
        "verification-007.json",
        "qualification-004.json",
        "closeout.md",
        "manifest.json",
    ):
        assert (archive / name).is_file(), name
    manifest = json.loads((archive / "manifest.json").read_text(encoding="utf-8"))
    for name, digest in manifest["files"].items():
        assert file_sha256(archive / name) == digest
    md = (archive / "closeout.md").read_text(encoding="utf-8")
    for heading in (
        "## 1. Identity",
        "## 2. Outcome",
        "## 3. Effort",
        "## 4. Models",
        "## 5. Decisions & Exceptions",
        "## 6. Backlog",
        "## 7. Artifact Index",
        "## 8. Sign-Off Pointers",
    ):
        assert heading in md
    tsv = (layout.records / layout.repo / "closeouts.tsv").read_text(encoding="utf-8")
    rows = [ln for ln in tsv.splitlines() if ln.strip()]
    assert rows[0].startswith("sprint_tag\t")
    assert len(rows) == 2
    assert rows[1].startswith(TAG + "\t")
    assert not sprints.exists()
    assert records.is_dir()
    assert (records / "sprint.toml").is_file()


def test_rerun_idempotent(tmp_path: Path) -> None:
    layout = make_ready(tmp_path)
    first = _close(layout)
    archive = layout.sprint_dir(TAG) / "closeout"
    md_sha = file_sha256(archive / "closeout.md")
    second = _close(layout)
    third = _close(layout)
    assert first["already_closed"] is False
    assert second["ok"] is True and second["already_closed"] is True
    assert third["ok"] is True and third["already_closed"] is True
    tsv = (layout.records / layout.repo / "closeouts.tsv").read_text(encoding="utf-8")
    assert len([ln for ln in tsv.splitlines() if ln.strip()]) == 2
    assert file_sha256(archive / "closeout.md") == md_sha
    assert not (layout.root / "sprints" / layout.repo / TAG).exists()


def test_crash_leftover_tmp_is_wiped(tmp_path: Path) -> None:
    layout = make_ready(tmp_path)
    tmp = layout.sprint_dir(TAG) / "closeout.tmp"
    tmp.mkdir()
    (tmp / "partial.txt").write_text("crash\n", encoding="utf-8")
    result = _close(layout)
    assert result["ok"] is True
    assert not tmp.exists()
    assert (layout.sprint_dir(TAG) / "closeout" / "closeout.md").is_file()
    assert not (layout.root / "sprints" / layout.repo / TAG).exists()


def test_crash_after_replace_before_tsv_and_delete(tmp_path: Path) -> None:
    layout = make_ready(tmp_path)
    _close(layout)
    sprints = layout.root / "sprints" / layout.repo / TAG
    archive = layout.sprint_dir(TAG) / "closeout"
    # Reconstruct the post-replace, pre-tsv/pre-delete crash window.
    layout.ensure_sprint_tree(TAG)
    _write_state(layout)
    layout.sessions_file(TAG).write_text(SESSIONS_HEADER, encoding="utf-8")
    tsv = layout.records / layout.repo / "closeouts.tsv"
    tsv.unlink()
    assert archive.is_dir()
    assert sprints.is_dir()
    result = _close(layout)
    assert result["ok"] is True
    assert result["already_closed"] is True
    rows = [ln for ln in tsv.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(rows) == 2
    assert not sprints.exists()
    assert archive.is_dir()


def test_crash_after_tsv_before_delete(tmp_path: Path) -> None:
    layout = make_ready(tmp_path)
    _close(layout)
    sprints = layout.root / "sprints" / layout.repo / TAG
    layout.ensure_sprint_tree(TAG)
    _write_state(layout)
    tsv = layout.records / layout.repo / "closeouts.tsv"
    before = tsv.read_text(encoding="utf-8")
    result = _close(layout)
    assert result["already_closed"] is True
    assert tsv.read_text(encoding="utf-8") == before
    assert not sprints.exists()


def test_active_session_refuses_and_leaves_sprints(tmp_path: Path) -> None:
    layout = make_ready(tmp_path)
    ledger = layout.root / "sprints" / layout.repo / TAG / "runs-sessions" / "implementer"
    ledger.mkdir(parents=True, exist_ok=True)
    started = (NOW - timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (ledger / f"{SESSION}.json").write_text(
        json.dumps({"unit_name": f"arouter-sbx-{SESSION}.service", "started_at": started})
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(StateIntegrityError, match=SESSION):
        _close(layout)
    assert (layout.root / "sprints" / layout.repo / TAG).is_dir()
    assert not (layout.sprint_dir(TAG) / "closeout").exists()


def test_missing_and_red_verification_refuse(tmp_path: Path) -> None:
    missing = make_ready(tmp_path / "missing", verification=False)
    with pytest.raises(StateIntegrityError, match="verification"):
        _close(missing)
    assert (missing.root / "sprints" / missing.repo / TAG).is_dir()

    red = make_ready(tmp_path / "red", exit_code=1)
    with pytest.raises(StateIntegrityError, match="not green"):
        _close(red)
    assert (red.root / "sprints" / red.repo / TAG).is_dir()


def test_state_lock_contention_blocks_until_released(tmp_path: Path) -> None:
    layout = make_ready(tmp_path)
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
        env = os.environ.copy()
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2] / "src")
        worker = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "from actl.layout import Layout\n"
                "from actl.closeout import closeout_sprint\n"
                "import sys\n"
                "layout = Layout(sys.argv[1])\n"
                "closeout_sprint(layout, sys.argv[2], closed_at='2026-12-26T09:00:00Z',\n"
                "    systemd_probe=lambda _n: False, tmux_probe=lambda _n: False)\n"
                "sys.stdout.write('done\\n'); sys.stdout.flush()\n",
                str(layout.root),
                TAG,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        time.sleep(0.6)
        assert worker.poll() is None
        holder.kill()
        holder.wait(timeout=5)
        out, err = worker.communicate(timeout=10)
        assert worker.returncode == 0, err
        assert "done" in out
        assert (layout.sprint_dir(TAG) / "closeout" / "closeout.md").is_file()
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait(timeout=5)
