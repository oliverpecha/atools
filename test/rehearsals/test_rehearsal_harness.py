"""Offline unit tests for Live UAT attestation CLI, --only grammar, and 4-stream strict reconciliation."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REHEARSALS_DIR = Path(__file__).resolve().parent
if str(REHEARSALS_DIR) not in sys.path:
    sys.path.insert(0, str(REHEARSALS_DIR))

import attest_playbook as ap  # noqa: E402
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
                "ts": "2026-12-04T13:45:01Z",
                "method": "deleteMessages",
                "status": 400,
                "request": {"chat_id": 1, "message_ids": [10, 11]},
                "response": {"ok": False, "description": "Bad Request: message to delete not found"},
            },
            {
                "ts": "2026-12-04T13:45:02Z",
                "method": "deleteForumTopic",
                "status": 400,
                "request": {"chat_id": 1, "message_thread_id": 99},
                "response": {"ok": False, "description": "Bad Request: TOPIC_ID_INVALID"},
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


def test_batch_delete_messages_unconfirmed_drop_detected(tmp_path: Path) -> None:
    run_dir = tmp_path / "batch_drop"
    run_dir.mkdir()
    _write_wire(
        run_dir / "tg_wire.jsonl",
        [
            {
                "ts": "2026-12-08T09:00:00Z",
                "method": "sendMessage",
                "status": 200,
                "request": {"chat_id": 1, "text": "a"},
                "response": {"ok": True, "result": {"message_id": 501}},
            },
            {
                "ts": "2026-12-08T09:00:01Z",
                "method": "deleteMessages",
                "status": 500,
                "request": {"chat_id": 1, "message_ids": [501]},
                "response": {"ok": False, "description": "Internal error"},
            },
        ],
    )
    (run_dir / "tg_msgs.json").write_text(json.dumps({"general": []}), encoding="utf-8")
    report = rr.reconcile(run_dir)
    assert report["pass"] is False
    assert "501" in " ".join(report["invariants"]["topic_and_message_parity"]["notes"])


def test_strict_release_gate_enforces_full_suite_skippable_and_smoke(tmp_path: Path) -> None:
    run_dir = tmp_path / "gate_check"
    run_dir.mkdir()
    _write_wire(
        run_dir / "tg_wire.jsonl",
        [
            {
                "ts": "2026-12-08T09:00:00Z",
                "method": "sendMessage",
                "status": 200,
                "request": {"chat_id": 1, "text": "ok"},
                "response": {"ok": True, "result": {"message_id": 1}},
            }
        ],
    )
    cat_ids = [str(i) for i in range(1, 13)]
    state = {
        "candidate_sha": "abc1234",
        "only_raw": "core",
        "catalogue_ids": cat_ids,
        "skippable_ids": ["11"],
        "results": {cid: {"status": "PASS"} for cid in cat_ids},
    }
    (run_dir / "attestation_state.json").write_text(json.dumps(state), encoding="utf-8")
    rep_partial = rr.reconcile(
        run_dir, strict_live=True, require_full_suite=True, commit_sha="abc1234"
    )
    assert rep_partial["pass"] is False
    assert rep_partial["invariants"]["attestation_completeness"]["pass"] is False

    state["only_raw"] = ""
    state["results"]["11"] = {"status": "SKIP"}
    (run_dir / "attestation_state.json").write_text(json.dumps(state), encoding="utf-8")
    (run_dir / "preflight_smoke.json").write_text(
        json.dumps({"pass": True, "returncode": 0, "smoke_run_dir": "/tmp/smoke"}),
        encoding="utf-8",
    )
    rep_full = rr.reconcile(
        run_dir,
        strict_live=True,
        require_full_suite=True,
        require_smoke=True,
        commit_sha="abc1234",
    )
    assert rep_full["pass"] is True

    state["results"]["1"] = {"status": "SKIP"}
    (run_dir / "attestation_state.json").write_text(json.dumps(state), encoding="utf-8")
    rep_bad_skip = rr.reconcile(
        run_dir, strict_live=True, require_full_suite=True, commit_sha="abc1234"
    )
    assert rep_bad_skip["pass"] is False


def test_parse_only_selection_grammar() -> None:
    import pytest
    import uat_v2_catalogue as cat

    assert cat.parse_only_selection("cli") == [it.slug for it in cat.ordered_catalogue() if it.group == "cli"]
    assert cat.parse_only_selection("cli.tiers_general_and_engine,delivery.tg_attach_explicit") == [
        "cli.tiers_general_and_engine",
        "delivery.tg_attach_explicit",
    ]
    core = cat.parse_only_selection("core")
    assert "cli.tiers_general_and_engine" in core
    assert "cleanup.quota_gate_optional" not in core
    assert len(cat.parse_only_selection("1,3-4")) == 3
    with pytest.raises(ValueError):
        cat.parse_only_selection("nonexistent_slug")


def test_cli_gates_reject_invalid_flags_and_partial_candidate_merge() -> None:
    import subprocess

    launcher = Path(__file__).resolve().parent / "attest_playbook.sh"
    res = subprocess.run(["bash", str(launcher), "--candidate-merge", "--only", "cli"], capture_output=True, text=True)
    assert res.returncode == 2
    assert "full UAT suite" in res.stderr

    res_bad = subprocess.run(["bash", str(launcher), "--only", "bogus_group"], capture_output=True, text=True)
    assert res_bad.returncode != 0


def test_catalogue_slugs_unique_and_formatting_respects_hanging_indent() -> None:
    import uat_v2_catalogue as cat

    items = cat.ordered_catalogue()
    slugs = [it.slug for it in items]
    assert len(slugs) == len(set(slugs))
    assert len(items) >= 24
    rendered = items[0].render_for_terminal(1, len(items), ts_token="1234", width=80)
    assert "1. DO:      " in rendered
    assert "2. EXPECT:  " in rendered
    assert "3. PASS IF: " in rendered


def test_interactive_v2_single_enter_carry_forward_and_two_file_compaction(tmp_path: Path, monkeypatch) -> None:
    import yaml
    import attest_playbook as ap
    import reconcile_rehearsal as rr

    run1 = tmp_path / "run1"
    answers = iter(["x", "p", "looks fast", "z", "f", "broken formatting", "q"])
    monkeypatch.setattr("builtins.input", lambda _p="": next(answers))

    rc = ap.main(
        [
            "--run-dir",
            str(run1),
            "--only",
            "cli.tiers_general_and_engine,delivery.tg_attach_explicit,delivery.long_markdown_code_fences",
            "--skip-preflight",
        ]
    )
    assert rc == 0
    yaml1 = run1 / "UAT_decompose_pre_merge_v2.yaml"
    assert yaml1.is_file()
    state1 = yaml.safe_load(yaml1.read_text(encoding="utf-8"))
    assert state1["items"]["cli.tiers_general_and_engine"]["status"] == "PASS"
    assert state1["items"]["delivery.tg_attach_explicit"]["status"] == "FAIL"
    assert state1["items"]["delivery.long_markdown_code_fences"]["status"] == "PENDING"

    # Carry-forward run2: PASS auto-skips, FAIL re-prompts, manual SKIP auto-skips
    state1["items"]["delivery.long_markdown_code_fences"]["status"] = "SKIP"
    state1["items"]["delivery.long_markdown_code_fences"]["skip_reason"] = "deferred manually"
    yaml1.write_text(yaml.safe_dump(state1, sort_keys=False), encoding="utf-8")

    run2 = tmp_path / "run2"
    answers2 = iter(["p", "fixed now", ""])
    monkeypatch.setattr("builtins.input", lambda _p="": next(answers2))
    rc2 = ap.main(
        [
            "--run-dir",
            str(run2),
            "--only",
            "cli.tiers_general_and_engine,delivery.tg_attach_explicit,delivery.long_markdown_code_fences",
            "--carry-forward",
            str(yaml1),
            "--skip-preflight",
        ]
    )
    assert rc2 == 0

    # Add minimal wire file + log and run --compact-campaign -> strictly 2 files remain
    _write_wire(
        run2 / "tg_wire.jsonl",
        [{"ts": 1.0, "method": "sendMessage", "status": 200, "request": {"text": "ok"}, "response": {"ok": True, "result": {"message_id": 1}}}],
    )
    (run2 / "arouter-fleet.log").write_text("info startup ok\n", encoding="utf-8")
    rec_rc = rr.main(
        [
            str(run2),
            "--strict-live",
            "--compact-campaign",
            "UAT_decompose_pre_merge_v2",
        ]
    )
    assert rec_rc == 0
    remaining = sorted(f.name for f in run2.iterdir() if f.is_file())
    assert remaining == ["UAT_REPORT.md", "UAT_decompose_pre_merge_v2.yaml"]
    rep_txt = (run2 / "UAT_REPORT.md").read_text(encoding="utf-8")
    assert "UAT_decompose_pre_merge_v2" in rep_txt
    assert "deferred manually" in rep_txt
