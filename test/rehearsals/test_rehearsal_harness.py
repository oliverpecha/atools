"""Offline unit tests for branch/worktree live Telegram rehearsal harness & strict reconciliation."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REHEARSALS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(REHEARSALS_DIR))
import reconcile_rehearsal as rr  # noqa: E402


def _write_wire(path: Path, events: list[dict]) -> None:
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")


def test_strict_live_passes_clean_run_and_writes_attested_ledger(tmp_path: Path) -> None:
    run_dir = tmp_path / "run_ok"
    run_dir.mkdir()
    _write_wire(
        run_dir / "tg_wire.jsonl",
        [
            {
                "ts": "2026-12-04T13:45:00Z",
                "method": "sendMessage",
                "status": 200,
                "request": {"chat_id": 1, "text": "hello"},
                "response": {"ok": True, "result": {"message_id": 42}},
            },
            {
                "ts": "2026-12-04T13:45:02Z",
                "method": "answerCallbackQuery",
                "status": 200,
                "request": {"callback_query_id": "abc"},
                "response": {"ok": True, "result": True},
            },
        ],
    )
    (run_dir / "arouter-fleet.log").write_text("INFO fleet started\nINFO callback ok\n", encoding="utf-8")
    ledger = tmp_path / "rehearsals_ledger.jsonl"

    report = rr.reconcile(
        run_dir,
        ledger_path=ledger,
        profile="live-telegram",
        commit_sha="deadbee",
        strict_live=True,
        candidate_ref="wip/candidate",
        attest_owner="root",
    )
    assert report["pass"] is True
    assert report["invariants"]["wire_http_200_parity"]["pass"] is True
    assert report["invariants"]["zero_daemon_tracebacks"]["pass"] is True
    assert report["invariants"]["zero_builtin_secret_leaks"]["pass"] is True
    assert (run_dir / "SHA256SUMS.txt").is_file()

    rows = [json.loads(ln) for ln in ledger.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(rows) == 1
    assert rows[0]["commit_sha"] == "deadbee"
    assert rows[0]["candidate_ref"] == "wip/candidate"
    assert rows[0]["attest_owner"] == "root"
    assert len(rows[0]["sha256sums_sha256"]) == 64


def test_strict_live_fails_on_http_400_traceback_and_secret_leak(tmp_path: Path) -> None:
    run_dir = tmp_path / "run_bad"
    run_dir.mkdir()
    _write_wire(
        run_dir / "tg_wire.jsonl",
        [
            {
                "ts": "2026-12-04T13:45:00Z",
                "method": "sendMessage",
                "status": 400,
                "error": "Bad Request",
                "request": {"chat_id": 1, "text": "oops"},
                "response": {"ok": False},
            }
        ],
    )
    (run_dir / "arouter-fleet.log").write_text(
        "Traceback (most recent call last):\n  KeyError: 'x'\nleaked nvapi-1234567890abcdef\n",
        encoding="utf-8",
    )
    report = rr.reconcile(run_dir, strict_live=True, commit_sha="bad0001")
    assert report["pass"] is False
    assert report["invariants"]["wire_http_200_parity"]["pass"] is False
    assert report["invariants"]["zero_daemon_tracebacks"]["pass"] is False
    assert report["invariants"]["zero_builtin_secret_leaks"]["pass"] is False


def test_cli_gates_reject_mutually_exclusive_branch_and_worktree() -> None:
    for script in ("run_live_rehearsals.sh", "run_live_telegram_rehearsal.sh"):
        res = subprocess.run(
            ["bash", str(REHEARSALS_DIR / script), "--branch", "main", "--worktree", "/tmp"],
            capture_output=True,
            text=True,
        )
        assert res.returncode == 2
        assert "not both" in res.stderr


def test_cli_dry_gate_skips_without_live_env() -> None:
    res = subprocess.run(
        ["bash", str(REHEARSALS_DIR / "run_live_telegram_rehearsal.sh")],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "ATOOLS_LIVE_REHEARSAL": "0"},
    )
    assert res.returncode == 0
    assert "SKIPPED" in res.stdout
