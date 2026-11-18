# Authored-by: Grok (Cursor Auto), T1 R12, Reviewed-by: pending
"""Killing tests for unpack.py CENSUS rows assigned to r2f part 1 (seed 20261102)."""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from actl.envelope import EnvelopeError, FileBlock, PatchBlock
from actl.layout import Layout
from actl.seq import reconstruct
from actl.unpack import (
    MAX_OUTPUT_BYTES,
    _atomic_swap,
    _postparse,
    evaluate_parts,
    unpack,
)


TAG = "2026-11-02_r2f"


def _sprint(tmp_path: Path) -> tuple[Layout, str]:
    layout = Layout(tmp_path / "actl-root")
    layout.ensure_sprint_tree(TAG)
    reconstruct(layout, TAG)
    return layout, TAG


def _bundle_doc(purpose: str, turn_id: str, prefix: str = "abcd1234") -> dict[str, Any]:
    return {
        "turn_id": turn_id,
        "role": "architect" if purpose.startswith("architect") else "challenger",
        "purpose": purpose,
        "base_sha": "0" * 40,
        "solution_key_sha256": None,
        "files": [],
        "bundle_sha256": prefix + ("0" * 56),
        "created": "1970-01-01T00:00:00+00:00",
        "model_hint": "unknown",
    }


def _make_part(files: dict[str, str], prefix: str = "abcd1234") -> bytes:
    chunks: list[str] = []
    for path, body in files.items():
        chunks.append(f'<<<FILE path="{path}">>>\n{body}\n<<<END_FILE>>>\n')
    chunks.append(f'<<<END_RESPONSE bundle="{prefix}">>>\n')
    return "".join(chunks).encode("utf-8")


def test_postparse_len_data_gt_max_output_bytes(tmp_path: Path) -> None:
    """Line 523 > to >=: data size exactly MAX_OUTPUT_BYTES must not fail E_SIZE."""
    layout, tag = _sprint(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "big.txt").write_bytes(b"a" * MAX_OUTPUT_BYTES)

    errs, _warnings = _postparse("challenger", staging, layout, tag)
    size_errs = [e for e in errs if e.code == "E_SIZE"]
    assert len(size_errs) == 0


def test_postparse_len_data_or_nul(tmp_path: Path) -> None:
    """Line 523 or to and: small file with NUL must fail E_SIZE."""
    layout, tag = _sprint(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "nul.txt").write_bytes(b"hello\x00world")

    errs, _warnings = _postparse("challenger", staging, layout, tag)
    size_errs = [e for e in errs if e.code == "E_SIZE"]
    assert len(size_errs) == 1
    assert size_errs[0].path == "nul.txt"


def test_postparse_oracle_decision_non_review_and_swap(tmp_path: Path) -> None:
    """Line 567 or to and: purpose != 'architect-review' with oracle-decision.json still validates."""
    layout, tag = _sprint(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "oracle-decision.json").write_text("invalid json {", encoding="utf-8")

    errs, _warnings = _postparse("challenger", staging, layout, tag)
    json_errs = [e for e in errs if e.code == "E_JSON"]
    assert len(json_errs) == 1
    assert json_errs[0].path == "oracle-decision.json"


def test_atomic_swap_and_to_or_restoration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 684 and to or: when prev does not exist but outbox does not exist, do not attempt restore."""
    layout, tag = _sprint(tmp_path)
    mailboxes = layout.mailboxes(tag)
    role = "challenger"
    outbox = layout.outbox(tag, role)
    if outbox.exists():
        shutil.rmtree(outbox)
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "out.txt").write_text("ok", encoding="utf-8")

    orig_rename = os.rename
    def fake_rename(src: Any, dst: Any) -> None:
        if Path(src) == staging and Path(dst) == outbox:
            raise OSError("simulated rename failure")
        orig_rename(src, dst)

    monkeypatch.setattr(os, "rename", fake_rename)

    prev = mailboxes / f".{role}-outbox.prev"
    assert not prev.exists()
    assert not outbox.exists()

    with pytest.raises(OSError) as excinfo:
        _atomic_swap(layout, tag, role, staging)
    assert "simulated rename failure" in str(excinfo.value)


def test_evaluate_parts_rank_equal_always_keep(tmp_path: Path) -> None:
    """Line 743 < to <=: err with same rank as primary_err does not overwrite earlier err."""
    layout, tag = _sprint(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()

    p1 = b'<<<END_RESPONSE bundle="bad1bad1">>>\n'
    p2 = b'<<<END_RESPONSE bundle="bad2bad2">>>\n'
    res = evaluate_parts(
        layout,
        tag,
        "challenger",
        expected_prefix="abcd1234",
        base_sha="0" * 40,
        solution_key_sha256=None,
        parts=[p1, p2],
        staging=staging,
    )
    assert len(res["errors"]) == 1
    assert "bad1bad1" in res["errors"][0]["message"]


def test_evaluate_parts_len_parts_equal_one_kills_two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 747 1 to 2: 2 parts where part 1 has superseded patch error."""
    import actl.unpack as unpack_mod
    monkeypatch.setattr(unpack_mod, "synthesize", lambda **kwargs: [])
    monkeypatch.setattr(unpack_mod, "_postparse", lambda *args: ([], []))

    layout, tag = _sprint(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()

    p1 = (
        b'<<<PATCH file="../invalid" out="oracle-draft/mutants/m1.patch" new="true">>>\n'
        b'new file content\n'
        b'<<<END_PATCH>>>\n'
        b'<<<END_RESPONSE bundle="abcd1234">>>\n'
    )
    p2 = (
        b'<<<FILE path="oracle-draft/mutants/m1.patch">>>\n'
        b'valid\n'
        b'<<<END_FILE>>>\n'
        b'<<<END_RESPONSE bundle="abcd1234">>>\n'
    )
    res = evaluate_parts(
        layout,
        tag,
        "challenger",
        expected_prefix="abcd1234",
        base_sha="0" * 40,
        solution_key_sha256=None,
        parts=[p1, p2],
        staging=staging,
    )
    assert len(res["errors"]) == 0


def test_evaluate_parts_len_parts_eq_kills_ne(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 747 == to !=: 2 parts where part 1 has superseded patch error."""
    import actl.unpack as unpack_mod
    monkeypatch.setattr(unpack_mod, "synthesize", lambda **kwargs: [])
    monkeypatch.setattr(unpack_mod, "_postparse", lambda *args: ([], []))

    layout, tag = _sprint(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()

    p1 = (
        b'<<<PATCH file="../invalid" out="oracle-draft/mutants/m1.patch" new="true">>>\n'
        b'new file content\n'
        b'<<<END_PATCH>>>\n'
        b'<<<END_RESPONSE bundle="abcd1234">>>\n'
    )
    p2 = (
        b'<<<FILE path="oracle-draft/mutants/m1.patch">>>\n'
        b'valid\n'
        b'<<<END_FILE>>>\n'
        b'<<<END_RESPONSE bundle="abcd1234">>>\n'
    )
    res = evaluate_parts(
        layout,
        tag,
        "challenger",
        expected_prefix="abcd1234",
        base_sha="0" * 40,
        solution_key_sha256=None,
        parts=[p1, p2],
        staging=staging,
    )
    assert len(res["errors"]) == 0


def test_evaluate_parts_file_block_len_raw_b_gt_max_output_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 772 > to >=: file block body length exactly MAX_OUTPUT_BYTES does not trigger E_SIZE."""
    import actl.unpack as unpack_mod
    monkeypatch.setattr(unpack_mod, "synthesize", lambda **kwargs: [])
    monkeypatch.setattr(unpack_mod, "_postparse", lambda *args: ([], []))

    layout, tag = _sprint(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()

    body = "a" * (MAX_OUTPUT_BYTES - 1)
    part = f'<<<FILE path="oracle-draft/scope.txt">>>\n{body}\n<<<END_FILE>>>\n<<<END_RESPONSE bundle="abcd1234">>>\n'.encode("utf-8")
    res = evaluate_parts(
        layout,
        tag,
        "challenger",
        expected_prefix="abcd1234",
        base_sha="0" * 40,
        solution_key_sha256=None,
        parts=[part],
        staging=staging,
    )
    size_errs = [e for e in res["errors"] if e["code"] == "E_SIZE"]
    assert len(size_errs) == 0


def test_evaluate_parts_file_block_len_raw_b_or_nul(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 772 or to and: file block body containing NUL in multi-part response triggers E_SIZE."""
    import actl.unpack as unpack_mod
    monkeypatch.setattr(unpack_mod, "synthesize", lambda **kwargs: [])
    monkeypatch.setattr(unpack_mod, "_postparse", lambda *args: ([], []))

    layout, tag = _sprint(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()

    p1 = b'<<<FILE path="oracle-draft/scope.txt">>>\nhello\x00world\n<<<END_FILE>>>\n<<<END_RESPONSE bundle="abcd1234">>>\n'
    p2 = b'<<<END_RESPONSE bundle="abcd1234">>>\n'
    res = evaluate_parts(
        layout,
        tag,
        "challenger",
        expected_prefix="abcd1234",
        base_sha="0" * 40,
        solution_key_sha256=None,
        parts=[p1, p2],
        staging=staging,
    )
    size_errs = [e for e in res["errors"] if e["code"] == "E_SIZE"]
    assert len(size_errs) == 1
    assert size_errs[0]["path"] == "oracle-draft/scope.txt"


def test_evaluate_parts_union_err_rank_lt_primary_err(tmp_path: Path) -> None:
    """Line 786 < to <=: union_err with same rank as primary_err does not overwrite primary_err."""
    layout, tag = _sprint(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()

    p1 = (
        b'<<<FILE path="oracle-draft/foo.txt">>>\n1\n<<<END_FILE>>>\n'
        b'<<<FILE path="oracle-draft/foo.txt">>>\n2\n<<<END_FILE>>>\n'
        b'<<<END_RESPONSE bundle="abcd1234">>>\n'
    )
    p2 = (
        b'<<<FILE path="oracle-draft/bar.txt">>>\n1\n<<<END_FILE>>>\n'
        b'<<<FILE path="oracle-draft/BAR.TXT">>>\n2\n<<<END_FILE>>>\n'
        b'<<<END_RESPONSE bundle="abcd1234">>>\n'
    )
    res = evaluate_parts(
        layout,
        tag,
        "challenger",
        expected_prefix="abcd1234",
        base_sha="0" * 40,
        solution_key_sha256=None,
        parts=[p1, p2],
        staging=staging,
    )
    assert len(res["errors"]) == 1
    assert res["errors"][0]["path"] == "oracle-draft/foo.txt"


def test_evaluate_parts_union_err_or_and(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 786 or to and: union_err when primary_err is None."""
    import actl.unpack as unpack_mod
    monkeypatch.setattr(unpack_mod, "synthesize", lambda **kwargs: [])
    monkeypatch.setattr(unpack_mod, "_postparse", lambda *args: ([], []))

    layout, tag = _sprint(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()

    p1 = b'<<<FILE path="oracle-draft/scope.txt">>>\nhello\x00world\n<<<END_FILE>>>\n<<<END_RESPONSE bundle="abcd1234">>>\n'
    p2 = b'<<<END_RESPONSE bundle="abcd1234">>>\n'
    res = evaluate_parts(
        layout,
        tag,
        "challenger",
        expected_prefix="abcd1234",
        base_sha="0" * 40,
        solution_key_sha256=None,
        parts=[p1, p2],
        staging=staging,
    )
    assert len(res["errors"]) == 1
    assert res["errors"][0]["code"] == "E_SIZE"


def test_evaluate_parts_purpose_eq_architect_intake(tmp_path: Path) -> None:
    """Line 793 == to !=: duplicate sprint policy files flagged under architect-intake."""
    layout, tag = _sprint(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()
    p1 = (
        b'<<<FILE path="sprint.toml">>>\n[sprint]\n<<<END_FILE>>>\n'
        b'<<<END_RESPONSE bundle="abcd1234">>>\n'
    )
    p2 = (
        b'<<<FILE path="sprint-proposal.toml">>>\n[proposal]\n<<<END_FILE>>>\n'
        b'<<<END_RESPONSE bundle="abcd1234">>>\n'
    )
    res = evaluate_parts(
        layout,
        tag,
        "architect-intake",
        expected_prefix="abcd1234",
        base_sha="0" * 40,
        solution_key_sha256=None,
        parts=[p1, p2],
        staging=staging,
    )
    assert len(res["errors"]) == 1
    assert res["errors"][0]["code"] == "E_DUPLICATE"
    assert res["errors"][0]["message"] == "both policy filenames present"


def test_evaluate_parts_and_or_swap_intake_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 793 and to or: duplicate sprint policy check applies only when purpose == 'architect-intake'."""
    import actl.unpack as unpack_mod
    monkeypatch.setattr(unpack_mod, "synthesize", lambda **kwargs: [])
    monkeypatch.setattr(unpack_mod, "_postparse", lambda *args: ([], []))

    layout, tag = _sprint(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()
    p1 = (
        b'<<<FILE path="sprint.toml">>>\n[sprint]\n<<<END_FILE>>>\n'
        b'<<<END_RESPONSE bundle="abcd1234">>>\n'
    )
    p2 = (
        b'<<<FILE path="sprint-proposal.toml">>>\n[proposal]\n<<<END_FILE>>>\n'
        b'<<<END_RESPONSE bundle="abcd1234">>>\n'
    )
    res = evaluate_parts(
        layout,
        tag,
        "challenger",
        expected_prefix="abcd1234",
        base_sha="0" * 40,
        solution_key_sha256=None,
        parts=[p1, p2],
        staging=staging,
    )
    dup_errs = [e for e in res["errors"] if e["code"] == "E_DUPLICATE"]
    assert len(dup_errs) == 0


def test_evaluate_parts_or_and_dup_primary_err_none(tmp_path: Path) -> None:
    """Line 801 or to and: dup error replaces primary_err when primary_err is None."""
    layout, tag = _sprint(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()
    p1 = (
        b'<<<FILE path="sprint.toml">>>\n[sprint]\n<<<END_FILE>>>\n'
        b'<<<END_RESPONSE bundle="abcd1234">>>\n'
    )
    p2 = (
        b'<<<FILE path="sprint-proposal.toml">>>\n[proposal]\n<<<END_FILE>>>\n'
        b'<<<END_RESPONSE bundle="abcd1234">>>\n'
    )
    res = evaluate_parts(
        layout,
        tag,
        "architect-intake",
        expected_prefix="abcd1234",
        base_sha="0" * 40,
        solution_key_sha256=None,
        parts=[p1, p2],
        staging=staging,
    )
    assert len(res["errors"]) == 1
    assert res["errors"][0]["code"] == "E_DUPLICATE"


def test_unpack_turn_amend_default_false(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 852 False to True: default value of amend keyword is False."""
    import actl.unpack as unpack_mod
    monkeypatch.setattr(unpack_mod, "read_input_bytes", lambda **kw: (b'<<<END_RESPONSE bundle="abcd1234">>>\n', None))
    monkeypatch.setattr(unpack_mod, "evaluate_parts", lambda *a, **kw: {"ok": False, "errors": [], "outputs": [], "warnings": []})

    layout, tag = _sprint(tmp_path)
    tid = "t1"
    turn_dir = layout.turns_dir(tag) / tid
    turn_dir.mkdir(parents=True, exist_ok=True)
    meta = _bundle_doc("architect-intake", tid)
    (turn_dir / "bundle.json").write_text(json.dumps(meta), encoding="utf-8")

    doc = unpack_mod.unpack(layout, tag, "architect-intake", turn_id=tid)
    assert (turn_dir / "response.txt").is_file()
    assert not (turn_dir / "amend-1.txt").is_file()
    assert doc["amended"] is False


def test_unpack_turn_candidate_exists_not_deleted_site1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 862 not to '': when candidate is dir and bundle.json exists, _ensure_turn_bundle is skipped."""
    import actl.unpack as unpack_mod
    called = []
    monkeypatch.setattr(unpack_mod, "_ensure_turn_bundle", lambda *a, **kw: called.append(True))
    monkeypatch.setattr(unpack_mod, "read_input_bytes", lambda **kw: (b'<<<END_RESPONSE bundle="abcd1234">>>\n', None))
    monkeypatch.setattr(unpack_mod, "evaluate_parts", lambda *a, **kw: {"ok": False, "errors": [], "outputs": [], "warnings": []})

    layout, tag = _sprint(tmp_path)
    tid = "t1"
    turn_dir = layout.turns_dir(tag) / tid
    turn_dir.mkdir(parents=True, exist_ok=True)
    meta = _bundle_doc("architect-intake", tid)
    (turn_dir / "bundle.json").write_text(json.dumps(meta), encoding="utf-8")

    unpack_mod.unpack(layout, tag, "architect-intake", turn_id=tid)
    assert len(called) == 0


def test_unpack_turn_bundle_exists_not_deleted_site2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 862 not to '': when candidate is dir and bundle.json exists, _ensure_turn_bundle is skipped."""
    import actl.unpack as unpack_mod
    called = []
    monkeypatch.setattr(unpack_mod, "_ensure_turn_bundle", lambda *a, **kw: called.append(True))
    monkeypatch.setattr(unpack_mod, "read_input_bytes", lambda **kw: (b'<<<END_RESPONSE bundle="abcd1234">>>\n', None))
    monkeypatch.setattr(unpack_mod, "evaluate_parts", lambda *a, **kw: {"ok": False, "errors": [], "outputs": [], "warnings": []})

    layout, tag = _sprint(tmp_path)
    tid = "t1"
    turn_dir = layout.turns_dir(tag) / tid
    turn_dir.mkdir(parents=True, exist_ok=True)
    meta = _bundle_doc("architect-intake", tid)
    (turn_dir / "bundle.json").write_text(json.dumps(meta), encoding="utf-8")

    unpack_mod.unpack(layout, tag, "architect-intake", turn_id=tid)
    assert len(called) == 0


def test_unpack_turn_missing_bundle_or_to_and(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 862 or to and: when candidate is dir but bundle.json is missing, ensure bundle is called."""
    import actl.unpack as unpack_mod
    called = []
    def fake_ensure(layout: Any, tag: str, purpose: str, turn_id: str, raw: bytes) -> None:
        called.append(True)
        td = layout.turns_dir(tag) / turn_id
        meta = _bundle_doc(purpose, turn_id)
        (td / "bundle.json").write_text(json.dumps(meta), encoding="utf-8")

    monkeypatch.setattr(unpack_mod, "_ensure_turn_bundle", fake_ensure)
    monkeypatch.setattr(unpack_mod, "read_input_bytes", lambda **kw: (b'<<<END_RESPONSE bundle="abcd1234">>>\n', None))
    monkeypatch.setattr(unpack_mod, "evaluate_parts", lambda *a, **kw: {"ok": False, "errors": [], "outputs": [], "warnings": []})

    layout, tag = _sprint(tmp_path)
    tid = "t1"
    turn_dir = layout.turns_dir(tag) / tid
    turn_dir.mkdir(parents=True, exist_ok=True)

    unpack_mod.unpack(layout, tag, "architect-intake", turn_id=tid)
    assert len(called) == 1


def test_unpack_turn_not_deleted_site2_amends_preserved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 887 not to '': when amend is False but prior amends exist, parts includes response and amends."""
    import actl.unpack as unpack_mod
    seen_parts = []
    def fake_eval(layout: Any, tag: str, purpose: str, **kw: Any) -> dict[str, Any]:
        seen_parts.extend(kw.get("parts", []))
        return {"ok": False, "errors": [], "outputs": [], "warnings": []}

    monkeypatch.setattr(unpack_mod, "evaluate_parts", fake_eval)
    monkeypatch.setattr(unpack_mod, "read_input_bytes", lambda **kw: (b"raw_response", None))

    layout, tag = _sprint(tmp_path)
    tid = "t1"
    turn_dir = layout.turns_dir(tag) / tid
    turn_dir.mkdir(parents=True, exist_ok=True)
    meta = _bundle_doc("architect-intake", tid)
    (turn_dir / "bundle.json").write_text(json.dumps(meta), encoding="utf-8")
    (turn_dir / "amend-1.txt").write_bytes(b"amend1_content")

    unpack_mod.unpack(layout, tag, "architect-intake", turn_id=tid, amend=False)
    assert seen_parts == [b"raw_response", b"amend1_content"]


def test_cli_main_system_exit_2_clean_return(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Line 1028 2 to 3: SystemExit(2) returns 2 cleanly without being swallowed into error json/stderr."""
    import actl.cli as cli_mod
    from actl.unpack import _install_cli_oserror_propagation

    _install_cli_oserror_propagation()

    class FakeArgs:
        def func(self, args: Any, layout: Any) -> None:
            raise SystemExit(2)

    monkeypatch.setattr("argparse.ArgumentParser.parse_args", lambda self, argv: FakeArgs())

    rc = cli_mod.main(["doctor"])
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.err == ""
    assert captured.out == ""


def test_cli_main_use_json_default_false_on_error(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Line 1034 False to True: default args without json flag outputs error to stderr."""
    import actl.cli as cli_mod
    from actl.errors import UsageError
    from actl.unpack import _install_cli_oserror_propagation

    _install_cli_oserror_propagation()

    class FakeArgsWithoutJsonAttr:
        def func(self, args: Any, layout: Any) -> None:
            raise UsageError("bad arguments")

    monkeypatch.setattr("argparse.ArgumentParser.parse_args", lambda self, argv: FakeArgsWithoutJsonAttr())

    rc = cli_mod.main(["doctor"])
    captured = capsys.readouterr()
    assert rc == 2
    assert "ERROR: bad arguments" in captured.err
    assert captured.out == ""


def test_cli_main_use_json_argv_flag_with_unrelated_args(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Line 1034 or to and: --json in argv enables JSON error formatting even if args.json is absent/False."""
    import actl.cli as cli_mod
    from actl.errors import UsageError
    from actl.unpack import _install_cli_oserror_propagation

    _install_cli_oserror_propagation()

    class FakeArgsWithoutJsonAttr:
        def func(self, args: Any, layout: Any) -> None:
            raise UsageError("failed with json flag")

    monkeypatch.setattr("argparse.ArgumentParser.parse_args", lambda self, argv: FakeArgsWithoutJsonAttr())

    rc = cli_mod.main(["doctor", "--json"])
    captured = capsys.readouterr()
    assert rc == 2
    data = json.loads(captured.out)
    assert data["ok"] is False
    assert data["error"] == "failed with json flag"
    assert captured.err == ""


def test_install_cli_oserror_propagation_flag_set() -> None:
    """Line 1043 True to False: _s2_oserror_propagation flag is set to True."""
    import actl.cli as cli_mod
    from actl.unpack import _install_cli_oserror_propagation

    _install_cli_oserror_propagation()
    assert getattr(cli_mod, "_s2_oserror_propagation", False) is True


def test_evaluate_parts_and_or_implementer_both_policy_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 793 and to or: implementer purpose with both sprint.toml and sprint-proposal.toml passes."""
    import actl.envelope as env_mod
    import actl.unpack as unpack_mod

    monkeypatch.setattr(env_mod, "validate_output_path", lambda path, purpose: None)
    monkeypatch.setattr(unpack_mod, "synthesize", lambda **kwargs: [])
    monkeypatch.setattr(unpack_mod, "_postparse", lambda *args: ([], []))

    layout, tag = _sprint(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()
    p1 = (
        b'<<<FILE path="sprint.toml">>>\n[sprint]\n<<<END_FILE>>>\n'
        b'<<<END_RESPONSE bundle="abcd1234">>>\n'
    )
    p2 = (
        b'<<<FILE path="sprint-proposal.toml">>>\n[proposal]\n<<<END_FILE>>>\n'
        b'<<<END_RESPONSE bundle="abcd1234">>>\n'
    )
    res = evaluate_parts(
        layout,
        tag,
        "implementer",
        expected_prefix="abcd1234",
        base_sha="0" * 40,
        solution_key_sha256=None,
        parts=[p1, p2],
        staging=staging,
    )
    dup_errs = [e for e in res["errors"] if e["code"] == "E_DUPLICATE" and e["message"] == "both policy filenames present"]
    assert len(dup_errs) == 0







def test_evaluate_parts_implementer_both_sprint_policies_no_duplicate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 793 and->or site 1: evaluate_parts with purpose='implementer' does not emit E_DUPLICATE when both sprint policy files present."""
    import actl.envelope as env_mod
    import actl.unpack as unpack_mod
    monkeypatch.setattr(unpack_mod, "synthesize", lambda **kwargs: [])
    monkeypatch.setattr(unpack_mod, "_postparse", lambda *args: ([], []))
    monkeypatch.setattr(env_mod, "validate_output_path", lambda *args, **kwargs: None)

    layout, tag = _sprint(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()
    p1 = (
        b'<<<FILE path="sprint.toml">>>\n[sprint]\n<<<END_FILE>>>\n'
        b'<<<END_RESPONSE bundle="abcd1234">>>\n'
    )
    p2 = (
        b'<<<FILE path="sprint-proposal.toml">>>\n[proposal]\n<<<END_FILE>>>\n'
        b'<<<END_RESPONSE bundle="abcd1234">>>\n'
    )
    res = evaluate_parts(
        layout,
        tag,
        "implementer",
        expected_prefix="abcd1234",
        base_sha="0" * 40,
        solution_key_sha256=None,
        parts=[p1, p2],
        staging=staging,
    )
    dup_errs = [e for e in res["errors"] if e["code"] == "E_DUPLICATE"]
    assert len(dup_errs) == 0
