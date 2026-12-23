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

    timing_file = tmp_path / "uat_timing_history.jsonl"
    monkeypatch.setattr(ap, "TIMING_HISTORY_PATH", timing_file)

    run1 = tmp_path / "20261211T1300Z_UAT_decompose_pre_merge_v2_abc1234"
    # Block 1 start (''), invalid key 'x', 'p', multiline note + blank terminator,
    # Block 6 start (''), invalid key 'z', 'f', note + blank terminator, 'q'
    answers = iter(["", "x", "p", "looks fast", "second line", "", "", "z", "f", "broken formatting", "", "q"])
    monkeypatch.setattr("builtins.input", lambda _p="": next(answers))

    rc = ap.main(
        [
            "--run-dir",
            str(run1),
            "--candidate-sha",
            "abc1234",
            "--only",
            "cli.tiers_general_and_engine,delivery.tg_attach_explicit,delivery.long_markdown_code_fences",
            "--skip-preflight",
        ]
    )
    assert rc == 0
    yaml1 = run1 / f"{run1.name}.yaml"
    assert yaml1.is_file()
    state1 = yaml.safe_load(yaml1.read_text(encoding="utf-8"))
    assert state1["items"]["cli.tiers_general_and_engine"]["status"] == "PASS"
    assert state1["items"]["cli.tiers_general_and_engine"]["note"] == "looks fast\nsecond line"
    assert isinstance(state1["items"]["cli.tiers_general_and_engine"]["duration_s"], (int, float))
    assert state1["items"]["delivery.tg_attach_explicit"]["status"] == "FAIL"
    assert state1["items"]["delivery.long_markdown_code_fences"]["status"] == "PENDING"
    assert timing_file.is_file()
    t_rows = [json.loads(ln) for ln in timing_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(t_rows) == 2
    assert t_rows[0]["candidate_sha"] == "abc1234"

    # Carry-forward run2: PASS auto-skips, FAIL re-prompts, manual SKIP auto-skips
    state1["items"]["delivery.long_markdown_code_fences"]["status"] = "SKIP"
    state1["items"]["delivery.long_markdown_code_fences"]["skip_reason"] = "deferred manually"
    yaml1.write_text(yaml.safe_dump(state1, sort_keys=False), encoding="utf-8")

    run2 = tmp_path / "20261211T1305Z_UAT_decompose_pre_merge_v2_def5678"
    # Block 1 has 0 pending (no block prompt), Block 6 has 1 pending (start ''), 'p', note, blank, closing blank
    answers2 = iter(["", "p", "fixed now", "", "s", ""])
    monkeypatch.setattr("builtins.input", lambda _p="": next(answers2))
    rc2 = ap.main(
        [
            "--run-dir",
            str(run2),
            "--candidate-sha",
            "def5678",
            "--only",
            "cli.tiers_general_and_engine,delivery.tg_attach_explicit,delivery.long_markdown_code_fences",
            "--carry-forward",
            str(yaml1),
            "--skip-preflight",
        ]
    )
    assert rc2 == 0

    # Add minimal wire file + log and run --compact-campaign -> strictly 2 run-prefixed files remain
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
            run2.name,
        ]
    )
    assert rec_rc == 0
    remaining = sorted(f.name for f in run2.iterdir() if f.is_file())
    assert remaining == [f"{run2.name}.yaml", f"{run2.name}_REPORT.md"]
    rep_txt = (run2 / f"{run2.name}_REPORT.md").read_text(encoding="utf-8")
    assert "UAT_decompose_pre_merge_v2" in rep_txt
    assert "skipped by operator" in rep_txt


def test_block_skip_only_touches_pending_and_ctrl_c_exits_130(tmp_path: Path, monkeypatch) -> None:
    import yaml
    import attest_playbook as ap

    monkeypatch.setattr(ap, "TIMING_HISTORY_PATH", tmp_path / "timing.jsonl")
    run_dir = tmp_path / "20261211T1310Z_UAT_blockskip"
    run_dir.mkdir()
    seed_yaml = run_dir / f"{run_dir.name}.yaml"
    seed_state = ap._build_initial_state(
        campaign="UAT_decompose_pre_merge_v2",
        candidate_ref="HEAD",
        candidate_sha="abc1234",
        owner="root",
        only_raw="cli.tiers_general_and_engine,cli.single_shot_goose,delivery.tg_attach_explicit",
        selected_slugs=["cli.tiers_general_and_engine", "cli.single_shot_goose", "delivery.tg_attach_explicit"],
    )
    seed_state["items"]["cli.tiers_general_and_engine"]["status"] = "PASS"
    ap._save_campaign_yaml(seed_yaml, seed_state)

    seq = iter(["s", "covered by CI", ""])

    def fake_input(_p=""):
        try:
            return next(seq)
        except StopIteration:
            raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", fake_input)
    rc = ap.main(
        [
            "--run-dir",
            str(run_dir),
            "--only",
            "cli.tiers_general_and_engine,cli.single_shot_goose,delivery.tg_attach_explicit",
            "--skip-preflight",
        ]
    )
    assert rc == 130
    saved = yaml.safe_load(seed_yaml.read_text(encoding="utf-8"))
    assert saved["items"]["cli.tiers_general_and_engine"]["status"] == "PASS"
    assert saved["items"]["cli.single_shot_goose"]["status"] == "SKIP"
    assert saved["items"]["cli.single_shot_goose"]["skip_reason"] == "covered by CI"
    assert saved["items"]["delivery.tg_attach_explicit"]["status"] == "PENDING"


def test_wire_http_400_notes_include_telegram_description(tmp_path: Path) -> None:
    import reconcile_rehearsal as rr

    run_dir = tmp_path / "wire_desc"
    run_dir.mkdir()
    _write_wire(
        run_dir / "tg_wire.jsonl",
        [
            {
                "ts": "2026-12-11T00:00:00Z",
                "method": "editForumTopic",
                "status": 400,
                "error": "HTTP Error 400: Bad Request",
                "request": {"chat_id": 1, "message_thread_id": 9},
                "response": {"ok": False, "description": "Bad Request: TOPIC_NOT_MODIFIED"},
            }
        ],
    )
    report = rr.reconcile(run_dir, strict_live=True, commit_sha="abc1234")
    assert report["pass"] is False
    notes = report["invariants"]["wire_http_200_parity"]["notes"]
    assert any("TOPIC_NOT_MODIFIED" in n for n in notes)


def test_catalogue_preserves_shell_command_lines_unwrapped() -> None:
    import sys as _sys
    _rehearsals_dir = str(Path(__file__).resolve().parent)
    if _rehearsals_dir not in _sys.path:
        _sys.path.insert(0, _rehearsals_dir)
    from uat_v2_catalogue import CATALOGUE_BY_SLUG

    item = CATALOGUE_BY_SLUG["seed.daemon_restart_midflight"]
    rendered = item.render_for_terminal(11, 29, ts_token="1229", width=80)
    assert "&& sleep 2 && systemctl --user restart arouter-fleet.service" in rendered


def test_read_result_key_rejects_pasted_sentences(monkeypatch) -> None:
    import attest_playbook as ap

    seq = iter(["some pasted line starting with s", "failed to run", "p"])
    monkeypatch.setattr("builtins.input", lambda _p="": next(seq))
    monkeypatch.setattr(ap.sys.stdin, "isatty", lambda: False)
    assert ap._read_result_key("Result: ") == "p"


def test_read_result_key_instant_single_keypress_on_tty(monkeypatch) -> None:
    import io
    import termios
    import tty
    import attest_playbook as ap

    chars = iter(["x", "p"])

    class FakeStdin:
        def isatty(self) -> bool:
            return True
        def fileno(self) -> int:
            return 0
        def read(self, n: int = 1) -> str:
            return next(chars, "")

    out_buf = io.StringIO()
    monkeypatch.setattr(ap.sys, "stdin", FakeStdin())
    monkeypatch.setattr(ap.sys, "stdout", out_buf)
    monkeypatch.setattr(termios, "tcflush", lambda *a, **k: None)
    monkeypatch.setattr(termios, "tcgetattr", lambda _fd: [0])
    monkeypatch.setattr(termios, "tcsetattr", lambda *a, **k: None)
    monkeypatch.setattr(tty, "setcbreak", lambda _fd: None)

    assert ap._read_result_key("Result: ") == "p"
    assert "-> PASS" in out_buf.getvalue()


def test_carry_forward_resets_non_skippable_skip_to_pending() -> None:
    import attest_playbook as ap

    carry = {
        "items": {
            "cleanup.quota_gate_optional": {"status": "SKIP", "skip_reason": "opt"},
            "cleanup.remove_all_cancel_timeout": {"status": "SKIP", "skip_reason": "skipped"},
            "general.clear_and_guide": {"status": "PASS", "note": ""},
        }
    }
    st = ap._build_initial_state(
        campaign="UAT_decompose_pre_merge_v2",
        candidate_ref="12-branch-candidate",
        candidate_sha="abc1234",
        owner="root",
        only_raw="",
        selected_slugs=[it.slug for it in ap.ordered_catalogue()],
        carry_from=carry,
    )
    assert st["items"]["cleanup.quota_gate_optional"]["status"] == "PENDING"
    assert st["items"]["cleanup.remove_all_cancel_timeout"]["status"] == "PENDING"
    assert st["items"]["general.clear_and_guide"]["status"] == "PASS"


def test_grok_attach_item_stays_pending_on_carry_forward_of_prior_pass(tmp_path: Path) -> None:
    """A new FULL slug is not inherited from an older campaign yaml.

    Carry-forward copies PASS rows by slug. The approved uat-v2.0 run has no
    delivery.tg_attach_implicit_grok row, so the next full pass leaves it PENDING
    and cannot satisfy require_full_suite until that item is attested. Timing
    history is append-only per slug and simply has no average for the new slug.
    """
    import attest_playbook as ap
    from reconcile_rehearsal import check_attestation_completeness
    from uat_v2_catalogue import CATALOGUE, UAT_PLAN_VERSION

    assert len(CATALOGUE) == 34
    assert UAT_PLAN_VERSION == "uat-v2.1-slug34"
    assert "delivery.tg_attach_implicit_grok" in {it.slug for it in CATALOGUE}
    grok_item = next(it for it in CATALOGUE if it.slug == "delivery.tg_attach_implicit_grok")
    goose_item = next(it for it in CATALOGUE if it.slug == "delivery.tg_attach_implicit")
    assert grok_item.scope == "FULL"
    assert grok_item.slug != goose_item.slug
    assert "Goose" in goose_item.tests

    prior_items = {
        it.slug: {"status": "PASS", "note": "", "group": it.group, "title": it.title}
        for it in CATALOGUE
        if it.slug != "delivery.tg_attach_implicit_grok"
    }
    st = ap._build_initial_state(
        campaign="UAT_decompose_pre_merge_v2",
        candidate_ref="12-branch-candidate",
        candidate_sha="054db91",
        owner="root",
        only_raw="",
        selected_slugs=[it.slug for it in ap.ordered_catalogue()],
        carry_from={"plan_version": "uat-v2.0-slug26", "items": prior_items},
    )
    assert st["plan_version"] == "uat-v2.1-slug34"
    assert st["items"]["delivery.tg_attach_implicit"]["status"] == "PASS"
    assert st["items"]["delivery.tg_attach_implicit_grok"]["status"] == "PENDING"
    assert "delivery.tg_attach_implicit_grok" not in (st.get("archived_results") or {})
    assert ap._load_timing_averages(tmp_path / "no-history.jsonl").get("delivery.tg_attach_implicit_grok") is None

    import yaml

    old_dir = tmp_path / "old"
    new_dir = tmp_path / "new"
    old_dir.mkdir()
    new_dir.mkdir()
    old_slugs = [it.slug for it in CATALOGUE if it.slug != "delivery.tg_attach_implicit_grok"]
    (old_dir / "UAT_old.yaml").write_text(
        yaml.safe_dump(
            {
                "only_raw": "",
                "selected_slugs": old_slugs,
                "skippable_slugs": [],
                "items": {slug: {"status": "PASS"} for slug in old_slugs},
            }
        ),
        encoding="utf-8",
    )
    ok_old, notes_old = check_attestation_completeness(old_dir, require_full_suite=True)
    assert ok_old, notes_old
    (new_dir / "UAT_new.yaml").write_text(
        yaml.safe_dump(
            {
                "only_raw": "",
                "selected_slugs": st["selected_slugs"],
                "skippable_slugs": st["skippable_slugs"],
                "items": st["items"],
            }
        ),
        encoding="utf-8",
    )
    ok_new, notes_new = check_attestation_completeness(new_dir, require_full_suite=True)
    assert ok_new is False
    assert any("delivery.tg_attach_implicit_grok" in n and "PENDING" in n for n in notes_new)
    # A new full pass that lists it and leaves it PENDING does not.
