# Authored-by: Grok (Cursor Auto), R7/R8, Reviewed-by: GPT-6 (changes below applied)
"""Hermetic tests that pass on the unmutated merged tree and fail under listed T2 mutants."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pytest

_SAVED_PATH = list(sys.path)
_SRC = str(Path(__file__).resolve().parents[2] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from actl import cmd_selftest, cmd_verify_impl, cmd_wait, envelope  # noqa: E402
from actl.layout import Layout  # noqa: E402
from actl.schemas import StepResult  # noqa: E402
import actl.seq as seq  # noqa: E402
import router.process as process  # noqa: E402

sys.path[:] = _SAVED_PATH


def _step(exit_code: int, sid: str = "selftest:G1") -> StepResult:
    return StepResult(
        id=sid,
        cmd="selftest",
        exit_code=exit_code,
        output_sha256="0" * 64,
        failing_line=None,
    )


def _selftest(monkeypatch, codes, *, json_mode=False):
    steps = [_step(c, sid=f"selftest:G{i}") for i, c in enumerate(codes, start=1)]
    monkeypatch.setattr(cmd_selftest, "run_selftests", lambda: steps)
    args = argparse.Namespace(json=json_mode)
    rc = cmd_selftest.handler(args, Layout("/nonexistent-actl-root"))
    return rc, steps


def test_gap7_selftest_ok_uses_eq_zero_not_neq(monkeypatch, capsys):
    rc, _ = _selftest(monkeypatch, [2, 2], json_mode=True)
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is False
    assert rc == 3


def test_gap7_selftest_ok_compares_exit_code_to_zero_not_one(monkeypatch, capsys):
    rc, _ = _selftest(monkeypatch, [0, 0], json_mode=True)
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is True
    assert rc == 0


def test_gap7_selftest_success_exit_code_is_zero_not_one(monkeypatch):
    rc, _ = _selftest(monkeypatch, [0], json_mode=False)
    assert rc == 0


def test_gap7_selftest_failure_exit_code_is_three_not_four(monkeypatch):
    rc, _ = _selftest(monkeypatch, [2], json_mode=False)
    assert rc == 3


def test_gap7_selftest_json_uses_two_space_indent(monkeypatch, capsys):
    _selftest(monkeypatch, [0], json_mode=True)
    out = capsys.readouterr().out
    assert '\n  "' in out
    assert '\n   "' not in out


def _patch_session(monkeypatch, sessions, exit_by_name, active=None):
    monkeypatch.setattr(seq, "read_state", lambda layout, tag: {"tmux_sessions": sessions})
    monkeypatch.setattr(process, "list_active_tmux_sessions", lambda: active if active is not None else {})
    monkeypatch.setattr(process, "read_exit_code", lambda name: exit_by_name.get(name, exit_by_name.get("*")))


def test_gap7_session_info_or_empty_keeps_nonzero_tmux_sessions(tmp_path, monkeypatch):
    lay = Layout(tmp_path / "actl_root")
    _patch_session(
        monkeypatch,
        ["impl-first", "impl-last"],
        {"impl-first": None, "impl-last": None},
    )
    info = cmd_verify_impl._session_info_from_state(lay, "2026-01-02_sess")
    assert info is not None
    assert info["lost"] is True


def test_gap7_session_info_selects_last_session_minus_one(tmp_path, monkeypatch):
    lay = Layout(tmp_path / "actl_root")
    _patch_session(
        monkeypatch,
        ["impl-first", "impl-last"],
        {"impl-first": None, "impl-last": None},
    )
    info = cmd_verify_impl._session_info_from_state(lay, "2026-01-02_sess")
    assert info is not None
    assert info["name"] == "impl-last"


def test_gap7_session_info_hard_cap_includes_exit_124(tmp_path, monkeypatch):
    lay = Layout(tmp_path / "actl_root")
    _patch_session(
        monkeypatch,
        ["impl-first", "impl-last"],
        {"impl-first": 124, "impl-last": 124},
    )
    info = cmd_verify_impl._session_info_from_state(lay, "2026-01-02_sess")
    assert info is not None
    assert info["exit_code"] == 124
    assert info["hard_cap"] is True


def test_gap7_session_info_hard_cap_includes_exit_137(tmp_path, monkeypatch):
    lay = Layout(tmp_path / "actl_root")
    _patch_session(
        monkeypatch,
        ["impl-first", "impl-last"],
        {"impl-first": 137, "impl-last": 137},
    )
    info = cmd_verify_impl._session_info_from_state(lay, "2026-01-02_sess")
    assert info is not None
    assert info["exit_code"] == 137
    assert info["hard_cap"] is True


def test_gap7_verify_impl_fail_fast_defaults_to_not_no_fail_fast(tmp_path, monkeypatch):
    lay = Layout(tmp_path / "actl_root")
    captured = {}

    def fake_verify(*_a, **kw):
        captured.update(kw)
        return {"halt": None, "exit_code": 0}

    monkeypatch.setattr(cmd_verify_impl, "_session_info_from_state", lambda *_a, **_k: None)
    monkeypatch.setattr(cmd_verify_impl, "verify_impl", fake_verify)
    args = argparse.Namespace(
        sprint="2026-01-02_ff",
        closure=None,
        worktree=None,
        no_fail_fast=False,
        strict_tripwire=False,
        json=False,
    )
    assert cmd_verify_impl.handler(args, lay) == 0
    assert captured.get("fail_fast") is True


def test_gap7_verify_impl_json_uses_two_space_indent(tmp_path, monkeypatch, capsys):
    lay = Layout(tmp_path / "actl_root")
    ver = {"halt": None, "exit_code": 0, "ok": True}

    monkeypatch.setattr(cmd_verify_impl, "_session_info_from_state", lambda *_a, **_k: None)
    monkeypatch.setattr(cmd_verify_impl, "verify_impl", lambda *_a, **_k: ver)
    args = argparse.Namespace(
        sprint="2026-01-02_json",
        closure=None,
        worktree=None,
        no_fail_fast=False,
        strict_tripwire=False,
        json=True,
    )
    assert cmd_verify_impl.handler(args, lay) == 0
    out = capsys.readouterr().out
    assert out == json.dumps(ver, indent=2) + "\n"
    assert '\n  "' in out
    assert '\n   "' not in out


def test_gap7_wait_omitted_timeout_uses_sprint_when_present(tmp_path, monkeypatch):
    lay = Layout(tmp_path / "actl_root")
    monkeypatch.setattr(cmd_wait.shutil, "which", lambda _n: "/bin/tmux")
    monkeypatch.setattr(cmd_wait, "load_sprint_toml", lambda _lay, tag: {"tag": tag})
    monkeypatch.setattr(cmd_wait, "compute_wait_timeout", lambda _sprint: 42)
    seen = {}

    def fake_wait(name, timeout_s=None, poll_interval_s=1.0):
        seen["name"] = name
        seen["timeout_s"] = timeout_s
        return {"name": name, "exit_code": 0, "hard_cap": False, "lost": False, "log_sha256": None}

    monkeypatch.setattr(cmd_wait, "wait_session", fake_wait)
    args = argparse.Namespace(
        session_name="impl-wait",
        sprint="2026-01-02_wait",
        timeout=None,
        poll_interval=0.5,
        json=False,
    )
    cmd_wait.handler(args, lay)
    assert seen["timeout_s"] == 42
    assert seen["name"] == "impl-wait"


def test_gap7_wait_json_uses_two_space_indent(tmp_path, monkeypatch, capsys):
    lay = Layout(tmp_path / "actl_root")
    info = {"name": "impl-wait", "exit_code": 0, "hard_cap": False, "lost": False, "log_sha256": None}
    monkeypatch.setattr(cmd_wait.shutil, "which", lambda _n: "/bin/tmux")
    monkeypatch.setattr(cmd_wait, "wait_session", lambda *_a, **_k: info)
    args = argparse.Namespace(
        session_name="impl-wait",
        sprint=None,
        timeout=5,
        poll_interval=1.0,
        json=True,
    )
    cmd_wait.handler(args, lay)
    out = capsys.readouterr().out
    assert out == json.dumps(info, indent=2) + "\n"
    assert '\n  "' in out
    assert '\n   "' not in out


def test_gap7_wait_success_returns_zero_not_one(tmp_path, monkeypatch):
    lay = Layout(tmp_path / "actl_root")
    monkeypatch.setattr(cmd_wait.shutil, "which", lambda _n: "/bin/tmux")
    monkeypatch.setattr(
        cmd_wait,
        "wait_session",
        lambda *_a, **_k: {"name": "impl-wait", "exit_code": 0, "hard_cap": False, "lost": False, "log_sha256": None},
    )
    args = argparse.Namespace(
        session_name="impl-wait",
        sprint=None,
        timeout=5,
        poll_interval=1.0,
        json=False,
    )
    assert cmd_wait.handler(args, lay) == 0


def test_gap7_normalize_outer_fence_and_not_or():
    raw = b"```\n<<<FILE path=\"spec-draft.md\">>>\nbody\n<<<END_FILE>>>\nnot-close\n"
    text = envelope.normalize_response(raw)
    lines = text.split("\n")
    assert lines[0].startswith("```")
    assert "not-close" in lines


def test_gap7_parse_file_fence_mismatch_advances_i_by_one():
    text = (
        '<<<FILE path="spec-draft.md" fence="9">>>\n'
        '<<<FILE path="solution_key.patch">>>\n'
        "hello\n"
        "<<<END_FILE>>>\n"
        '<<<END_RESPONSE bundle="aabbccdd">>>\n'
    )
    result = envelope.parse_response(
        text, purpose="architect-intake", expected_bundle_prefix="aabbccdd"
    )
    paths = [b.path for b in result.blocks if isinstance(b, envelope.FileBlock)]
    assert "solution_key.patch" in paths
    assert result.errors
    assert result.errors[0].code == "E_SYNTAX_MARKER"
    assert "fence N out of range or mismatch" in result.errors[0].message


def test_gap7_parse_patch_attrs_require_out_or_file_missing():
    text = (
        '<<<PATCH file="src/ok.py">>>\n'
        "<<<END_PATCH>>>\n"
        '<<<END_RESPONSE bundle="aabbccdd">>>\n'
    )
    result = envelope.parse_response(
        text, purpose="architect-intake", expected_bundle_prefix="aabbccdd"
    )
    assert result.errors
    assert result.errors[0].code == "E_SYNTAX_MARKER"
    assert "malformed PATCH attributes" in result.errors[0].message
