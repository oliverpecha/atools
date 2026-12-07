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


def test_all_playbook_items_have_rich_operator_instructions(capsys, monkeypatch) -> None:
    """Every R1-R33 item must include self-contained action, expected outcome, and pass criteria, and print them interactively."""
    import importlib.util
    from pathlib import Path

    ap_path = Path(__file__).resolve().parent / "attest_playbook.py"
    spec = importlib.util.spec_from_file_location("attest_playbook", str(ap_path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert len(mod.PLAYBOOK_ITEMS) == 33
    for idx, item in enumerate(mod.PLAYBOOK_ITEMS, 1):
        assert item["id"] == f"R{idx}"
        assert len(str(item.get("title") or "").strip()) >= 10, f"{item['id']} missing title"
        for field in ("why", "action", "expected", "check"):
            val = str(item.get(field) or "").strip()
            assert len(val) >= 20, f"{item['id']} missing detailed {field}"
    pb_md = ap_path.parents[2] / "docs/architecture/rehearsals/E2E_REHEARSAL_PLAYBOOK.md"
    pb_txt = pb_md.read_text(encoding="utf-8")
    for idx in range(1, 34):
        assert f"#### R{idx} —" in pb_txt


def test_observed_status_and_multiline_notes_render_in_report() -> None:
    import importlib.util

    ap_path = Path(__file__).resolve().parent / "attest_playbook.py"
    spec = importlib.util.spec_from_file_location("attest_playbook_obs", str(ap_path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    state = {
        "candidate_ref": "10-branch-candidate",
        "candidate_sha": "abc1234",
        "owner": "root",
        "results": {
            "R20": {
                "status": "OBSERVED",
                "comment": "Topic opened cleanly.\nLatency was 4.2s on first turn.",
                "observation": "Topic opened cleanly.\nLatency was 4.2s on first turn.",
            },
            "R25": {
                "status": "PASS",
                "comment": "Clean.",
                "observation": "Clean.",
            },
        },
    }
    report = mod._render_report(state)
    assert "**1 PASS**" in report
    assert "**1 OBSERVED**" in report
    assert "## Detailed Written Observations & Notes" in report
    assert "### R20 —" in report
    assert "> Latency was 4.2s on first turn." in report
