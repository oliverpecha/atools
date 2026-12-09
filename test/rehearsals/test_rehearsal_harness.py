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
    cat_ids = [it["id"] for it in ap.PLAYBOOK_ITEMS]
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
    assert ap.parse_only_selection("") == list(range(1, 13))
    assert ap.parse_only_selection("core") == [1, 2, 3, 4, 5]
    assert ap.parse_only_selection("CORE") == [1, 2, 3, 4, 5]
    assert ap.parse_only_selection("5") == [5]
    assert ap.parse_only_selection("5, 1, 3") == [1, 3, 5]
    for invalid in ("R20", "r1", "UAT-05", "uat5", "0", "-1", "13", "1,,3", "3,3", "core,5", "1-3"):
        with pytest.raises(ValueError):
            ap.parse_only_selection(invalid)


def test_cli_gates_reject_invalid_flags_and_partial_candidate_merge() -> None:
    for script in ("run_live_rehearsals.sh", "run_live_telegram_rehearsal.sh"):
        res = subprocess.run(
            ["bash", str(REHEARSALS_DIR / script), "--branch", "main", "--worktree", "/tmp"],
            capture_output=True,
            text=True,
        )
        assert res.returncode == 2
        assert "not both" in res.stderr

    res_cm = subprocess.run(
        ["bash", str(REHEARSALS_DIR / "attest_playbook.sh"), "--candidate-merge", "--only", "core"],
        capture_output=True,
        text=True,
    )
    assert res_cm.returncode == 2
    assert "requires the full UAT suite" in res_cm.stderr

    res_legacy = subprocess.run(
        ["bash", str(REHEARSALS_DIR / "attest_playbook.sh"), "--only", "R20"],
        capture_output=True,
        text=True,
    )
    assert res_legacy.returncode != 0
    assert "retired" in res_legacy.stderr


def test_cli_dry_gate_skips_without_live_env() -> None:
    res = subprocess.run(
        ["bash", str(REHEARSALS_DIR / "run_live_telegram_rehearsal.sh")],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "ATOOLS_LIVE_REHEARSAL": "0"},
    )
    assert res.returncode == 0
    assert "SKIPPED" in res.stdout


def test_all_uat_journeys_match_playbook_and_have_operator_instructions() -> None:
    assert len(ap.PLAYBOOK_ITEMS) == 12
    for idx, item in enumerate(ap.PLAYBOOK_ITEMS, 1):
        assert item["num"] == idx
        assert item["id"] == str(idx)
        assert len(str(item.get("title") or "").strip()) >= 10
        for field in ("why", "action", "expected", "check"):
            val = str(item.get(field) or "").strip()
            assert len(val) >= 25, f"UAT {item['id']} missing detailed {field}"

    pb_md = REHEARSALS_DIR.parents[1] / "docs/architecture/rehearsals/E2E_REHEARSAL_PLAYBOOK.md"
    pb_txt = pb_md.read_text(encoding="utf-8")
    for idx in range(1, 13):
        assert f"### Journey {idx}" in pb_txt
    for hist in ("R35", "R39", "R42", "R43", "R46"):
        assert hist in pb_txt


def test_observed_status_and_open_ux_observations_sink_render_in_report() -> None:
    state = {
        "plan_version": ap.UAT_PLAN_VERSION,
        "candidate_ref": "10-branch-candidate",
        "candidate_sha": "abc1234",
        "owner": "root",
        "only_raw": "1,4",
        "resolved_ids": ["1", "4"],
        "open_ux_observations": ["Picker button spacing feels tight on mobile."],
        "results": {
            "1": {
                "status": "OBSERVED",
                "comment": "Guide pinned cleanly.\nLatency was 3.8s on first turn.",
                "observation": "Guide pinned cleanly.\nLatency was 3.8s on first turn.",
            },
            "4": {
                "status": "PASS",
                "comment": "Clean.",
                "observation": "Clean.",
            },
        },
    }
    report = ap._render_report(state)
    assert "1 PASS" in report
    assert "1 OBSERVED" in report
    assert "--only 1,4" in report and "1,4" in report
    assert "## Detailed Written Observations & Notes" in report
    assert "### UAT 1 —" in report
    assert "## Open UX Observations" in report
    assert "Picker button spacing feels tight on mobile." in report


def test_interactive_prompt_choices_and_closing_comments(tmp_path: Path, monkeypatch) -> None:
    # Covers: y (optional note), w (single write prompt -> OBSERVED), s (true skip, no note prompt),
    # and end-of-run overall comments appended to ## Open UX Observations.
    answers = iter([
        "y",
        "",                         # optional note skipped on y
        "w",
        "Observed minor spacing.",  # single write prompt on w
        "",                         # terminate multiline note
        "s",                        # skip immediately (no note prompt!)
        "Overall run felt smooth.", # closing overall comment
        "",                         # terminate closing comment
    ])
    prompts = []

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", fake_input)
    rc = ap.main([
        "--run-dir", str(tmp_path),
        "--repo-root", str(tmp_path),
        "--candidate-ref", "test-ref",
        "--candidate-sha", "abc1234",
        "--owner", "tester",
        "--only", "1,2,11",
    ])
    assert rc == 0
    state = json.loads((tmp_path / "attestation_state.json").read_text(encoding="utf-8"))
    assert state["results"]["1"]["status"] == "PASS"
    assert state["results"]["1"]["comment"] == ""
    assert state["results"]["2"]["status"] == "OBSERVED"
    assert state["results"]["2"]["comment"] == "Observed minor spacing."
    assert state["results"]["11"]["status"] == "SKIP"
    assert state["results"]["11"]["comment"] == ""
    assert state["open_ux_observations"] == ["Overall run felt smooth."]
    assert any("[(y)es / (n)o / (w)rite / (s)kip / (q)uit]" in p for p in prompts)


def test_interactive_quit_exits_without_closing_comments(tmp_path: Path, monkeypatch) -> None:
    answers = iter(["q"])
    monkeypatch.setattr("builtins.input", lambda _p="": next(answers))
    rc = ap.main([
        "--run-dir", str(tmp_path),
        "--repo-root", str(tmp_path),
        "--candidate-ref", "test-ref",
        "--candidate-sha", "abc1234",
        "--owner", "tester",
        "--only", "1,2",
    ])
    assert rc == 0
    state = json.loads((tmp_path / "attestation_state.json").read_text(encoding="utf-8"))
    assert state["results"] == {}
    assert state["open_ux_observations"] == []
