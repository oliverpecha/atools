# Authored-by: Grok (Cursor Auto), T1 R12, Reviewed-by: pending
"""Killing tests for unpack.py CENSUS rows assigned to r2e (seed 20261102)."""
from __future__ import annotations

import io
import json
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from actl.errors import UsageError
from actl.layout import Layout
from actl.seq import reconstruct
from actl.envelope import FileBlock, PatchBlock
from actl.unpack import (
    _ensure_turn_bundle,
    _fold_blocks,
    _next_amend_k,
    _read_paste_stdin,
    _required_error,
    _save_raw,
    _spec_optional,
    read_input_bytes,
    resolve_unpack_turn,
)


@pytest.fixture(autouse=True)
def _hard_timeout():
    """Hard 8 s wall-clock limit per test (SIGALRM): a mutant that makes _read_paste_stdin loop forever (unpack.py:206, `not` deleted) fails fast."""

    def _on_alarm(signum, frame):
        raise TimeoutError("hard timeout: test did not finish within 8 s")

    old = signal.signal(signal.SIGALRM, _on_alarm)
    signal.alarm(8)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)

TAG = "2026-11-02_r2e"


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


def test_ensure_turn_bundle_mkdir_exist_ok_true_kills_exist_ok_false(tmp_path: Path) -> None:
    """Line 83 site 2: exist_ok=True allows existing turn_dir without bundle.json."""
    layout, tag = _sprint(tmp_path)
    turn_dir = layout.turns_dir(tag) / "architect-9"
    turn_dir.mkdir(parents=True, exist_ok=True)
    raw = b'<<<END_RESPONSE bundle="00000000">>>\n'
    res = _ensure_turn_bundle(layout, tag, "architect-intake", "architect-9", raw)
    assert res == turn_dir
    assert (turn_dir / "bundle.json").is_file()


def test_ensure_turn_bundle_base_sha_length_40_kills_41(tmp_path: Path) -> None:
    """Line 94: base_sha fallback must be exactly 40 chars '0'*40, not 41."""
    layout, tag = _sprint(tmp_path)
    raw = b'<<<END_RESPONSE bundle="00000000">>>\n'
    turn_dir = _ensure_turn_bundle(layout, tag, "architect-intake", "architect-9", raw)
    doc = json.loads((turn_dir / "bundle.json").read_text(encoding="utf-8"))
    assert doc["base_sha"] == "0" * 40
    assert len(doc["base_sha"]) == 40


def test_ensure_turn_bundle_sha256_length_64_kills_56_to_57(tmp_path: Path) -> None:
    """Line 102: bundle_sha256 suffix must be 56 zeros (total len 64), not 57."""
    layout, tag = _sprint(tmp_path)
    raw = b'<<<END_RESPONSE bundle="12345678">>>\n'
    turn_dir = _ensure_turn_bundle(layout, tag, "architect-intake", "architect-9", raw)
    doc = json.loads((turn_dir / "bundle.json").read_text(encoding="utf-8"))
    assert doc["bundle_sha256"] == "12345678" + ("0" * 56)
    assert len(doc["bundle_sha256"]) == 64


def test_ensure_turn_bundle_json_indent_2_kills_3(tmp_path: Path) -> None:
    """Line 106 site 1: json.dumps indent must be 2, not 3."""
    layout, tag = _sprint(tmp_path)
    raw = b'<<<END_RESPONSE bundle="12345678">>>\n'
    turn_dir = _ensure_turn_bundle(layout, tag, "architect-intake", "architect-9", raw)
    text = (turn_dir / "bundle.json").read_text(encoding="utf-8")
    assert "\n  \"base_sha\":" in text
    assert "\n   \"base_sha\":" not in text


def test_ensure_turn_bundle_sort_keys_true_kills_false(tmp_path: Path) -> None:
    """Line 106 site 2: sort_keys=True ensures base_sha appears before turn_id."""
    layout, tag = _sprint(tmp_path)
    raw = b'<<<END_RESPONSE bundle="12345678">>>\n'
    turn_dir = _ensure_turn_bundle(layout, tag, "architect-intake", "architect-9", raw)
    text = (turn_dir / "bundle.json").read_text(encoding="utf-8")
    base_idx = text.index('"base_sha"')
    turn_idx = text.index('"turn_id"')
    assert base_idx < turn_idx


def test_resolve_unpack_turn_raises_when_dir_exists_but_bundle_missing(tmp_path: Path) -> None:
    """Line 117 or->and: must raise FileNotFoundError if turn_dir exists but bundle.json missing."""
    layout, tag = _sprint(tmp_path)
    turn_dir = layout.turns_dir(tag) / "architect-1"
    turn_dir.mkdir(parents=True, exist_ok=True)
    with pytest.raises(FileNotFoundError) as exc_info:
        resolve_unpack_turn(layout, tag, "architect-intake", "architect-1")
    assert exc_info.value.args[0] == "Turn directory not found: architect-1"


def test_resolve_unpack_turn_ignores_non_prefixed_numbered_dirs(tmp_path: Path) -> None:
    """Line 133 or->and: entries not starting with prefix must be skipped even if matching suffix."""
    layout, tag = _sprint(tmp_path)
    turns = layout.turns_dir(tag)
    # Prefix for architect-intake is "architect-". Length is 10.
    # Name "challenger1" has len >= 10, "challenger1"[10:] is "1" which matches [1-9][0-9]*.
    other_dir = turns / "challenger1"
    other_dir.mkdir(parents=True, exist_ok=True)
    doc = _bundle_doc("architect-intake", "challenger1")
    (other_dir / "bundle.json").write_text(json.dumps(doc), encoding="utf-8")

    with pytest.raises(UsageError) as exc_info:
        resolve_unpack_turn(layout, tag, "architect-intake", None)
    assert "No turn with purpose" in str(exc_info.value)


def test_read_input_bytes_rejects_modes_greater_than_one(tmp_path: Path) -> None:
    """Line 159: if modes > 1 raises UsageError when two modes are provided."""
    dummy_file = tmp_path / "input.txt"
    dummy_file.write_bytes(b"hello")
    with pytest.raises(UsageError) as exc_info:
        read_input_bytes(file_path=str(dummy_file), paste=True, drawer=None)
    assert "Use only one of -f / --paste / --drawer" in str(exc_info.value)


def test_read_paste_stdin_depth_initial_zero_stops_at_top_level_sentinel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Line 181: depth must start at 0 so top-level sentinel stops reading immediately."""
    content = "first line\n<<<END_RESPONSE bundle=\"00000000\">>>\nsecond line\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO(content))
    out = _read_paste_stdin()
    assert b"second line" not in out
    assert b"first line\n<<<END_RESPONSE" in out


def test_read_paste_stdin_buffer_readline_reads_data(monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 189: if not line_b returns empty only on EOF; with data it must read content."""
    class FakeBuffer:
        def __init__(self, data: list[bytes]) -> None:
            self.lines = list(data)
        def readline(self) -> bytes:
            if self.lines:
                return self.lines.pop(0)
            return b""

    fake_stdin = SimpleNamespace(
        buffer=FakeBuffer([
            b"hello line\n",
            b'<<<END_RESPONSE bundle="00000000">>>\n',
            b"extra\n",
        ])
    )
    monkeypatch.setattr(sys, "stdin", fake_stdin)
    out = _read_paste_stdin()
    assert b"hello line" in out


def test_read_paste_stdin_fallback_eof_breaks_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 197: when stdin buffer is None, readline returning None must return empty line without crashing."""
    class FakeTextStdin:
        calls = 0

        def readline(self) -> Any:
            type(self).calls += 1
            if type(self).calls > 1000:
                raise AssertionError("readline called more than 1000 times: _read_paste_stdin did not stop at EOF (unpack.py:206)")
            return None

    monkeypatch.setattr(sys, "stdin", FakeTextStdin())
    out = _read_paste_stdin()
    assert out == b""


# Line 211 0->1
def test_read_paste_stdin_depth_zero_kills_depth_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 211: depth == 0 kills depth == 1."""
    content = "<<<FILE path.txt\n<<<END_RESPONSE bundle=\"00000000\">>>\n<<<END_FILE>>>\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO(content))
    out = _read_paste_stdin()
    assert b"<<<END_FILE>>>" in out


# Line 211 == -> !=
def test_read_paste_stdin_depth_eq_zero_kills_ne_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 211: depth == 0 kills depth != 0."""
    content = "<<<FILE path.txt\n<<<END_RESPONSE bundle=\"00000000\">>>\n<<<END_FILE>>>\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO(content))
    out = _read_paste_stdin()
    assert b"<<<END_FILE>>>" in out


# Line 221 and -> or
def test_read_paste_stdin_depth_and_sentinel_swap_kills_or(monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 221: depth == 0 and sentinel kills depth == 0 or sentinel."""
    content = "regular line 1\nregular line 2\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO(content))
    out = _read_paste_stdin()
    assert b"regular line 1\nregular line 2\n" == out


# Line 231 1 -> 2
def test_next_amend_k_match_group_one_kills_two(tmp_path: Path) -> None:
    """Line 231: int(m.group(1)) kills int(m.group(2))."""
    turn_dir = tmp_path / "turn"
    turn_dir.mkdir()
    (turn_dir / "amend-5.txt").write_text("dummy", encoding="utf-8")
    assert _next_amend_k(turn_dir) == 6


# Line 241 True -> False
def test_save_raw_amend_flag_true_kills_false(tmp_path: Path) -> None:
    """Line 241: return path, True kills return path, False."""
    turn_dir = tmp_path / "turn"
    turn_dir.mkdir()
    path, amended = _save_raw(turn_dir, b"raw data", amend=True)
    assert amended is True


# Line 249 False -> True
def test_save_raw_non_amend_flag_false_kills_true(tmp_path: Path) -> None:
    """Line 249: return resp, False kills return resp, True."""
    turn_dir = tmp_path / "turn"
    turn_dir.mkdir()
    path, amended = _save_raw(turn_dir, b"raw data", amend=False)
    assert amended is False


# Line 265 and -> or
def test_fold_blocks_mutants_dir_and_extension_swap_kills_or() -> None:
    """Line 265: startswith('oracle-draft/mutants/') and endswith('.patch') kills or."""
    fb = FileBlock(path="other.patch", body="file content")
    pb = PatchBlock(out="other.patch", file="foo.py", body="patch content")
    files, patches = _fold_blocks([[pb], [fb]])
    assert len(patches) == 1


# Line 289 and -> or
def test_spec_optional_spec_source_imported_and_active_spec_kills_or(tmp_path: Path) -> None:
    """Line 289: st.get('spec_source') == 'imported' and state.get('active_spec') is not None kills or."""
    layout, tag = _sprint(tmp_path)
    layout.sprint_toml(tag).write_text('spec_source = "inline"\n', encoding="utf-8")
    state = {"repo": layout.repo, "active_spec": "spec-draft.md"}
    layout.state_file(tag).write_text(json.dumps(state), encoding="utf-8")
    assert _spec_optional(layout, tag) is False


# Line 477 == -> !=
def test_required_error_challenger_purpose_eq_kills_ne(tmp_path: Path) -> None:
    """Line 477: if purpose == 'challenger' kills purpose != 'challenger'."""
    layout, tag = _sprint(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()
    err = _required_error("challenger", staging, layout, tag)
    assert err is not None
    assert err.path == "oracle-draft/probe.sh"


# Line 487 and -> or
def test_required_error_proofs_prefix_and_suffix_swap_kills_or(tmp_path: Path) -> None:
    """Line 487: n.startswith('oracle-draft/proofs/') and n.endswith('.sh') kills or."""
    layout, tag = _sprint(tmp_path)
    staging = tmp_path / "staging"
    draft = staging / "oracle-draft"
    draft.mkdir(parents=True)
    (draft / "probe.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    (draft / "scope.txt").write_text("scope\n", encoding="utf-8")
    (draft / "coverage.md").write_text("# coverage\n", encoding="utf-8")
    (draft / "oracle-critique.md").write_text("# critique\n", encoding="utf-8")
    mutants = draft / "mutants"
    mutants.mkdir()
    (mutants / "m1.patch").write_text("diff\n", encoding="utf-8")
    proofs = draft / "proofs"
    proofs.mkdir()
    (proofs / "p1.txt").write_text("not a sh\n", encoding="utf-8")
    err = _required_error("challenger", staging, layout, tag)
    assert err is not None
    assert err.path == "oracle-draft/proofs/"


# Line 491 and -> or
def test_required_error_mutants_prefix_and_suffix_swap_kills_or(tmp_path: Path) -> None:
    """Line 491: n.startswith('oracle-draft/mutants/') and n.endswith('.patch') kills or."""
    layout, tag = _sprint(tmp_path)
    staging = tmp_path / "staging"
    draft = staging / "oracle-draft"
    draft.mkdir(parents=True)
    (draft / "probe.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    (draft / "scope.txt").write_text("scope\n", encoding="utf-8")
    (draft / "coverage.md").write_text("# coverage\n", encoding="utf-8")
    (draft / "oracle-critique.md").write_text("# critique\n", encoding="utf-8")
    proofs = draft / "proofs"
    proofs.mkdir()
    (proofs / "p1.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    (staging / "root.patch").write_text("diff\n", encoding="utf-8")
    err = _required_error("challenger", staging, layout, tag)
    assert err is not None
    assert err.path == "oracle-draft/mutants/"
