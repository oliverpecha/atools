# Authored-by: Grok (Cursor Auto), T1 R12, Reviewed-by: pending
"""Killing tests for actl/verify.py gap9 survivors (r2a seed 20261102)."""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest

import actl.verify as vmod
from actl.layout import Layout


def _full_mod_proxy(mod: object, **overrides: object) -> SimpleNamespace:
    """Module-local proxy from the full module dict."""
    ns = SimpleNamespace(**dict(vars(mod)))
    for key, val in overrides.items():
        setattr(ns, key, val)
    return ns


class _FakeProc:
    def __init__(self, out: bytes = b"", rc: int = 0) -> None:
        self._out = out
        self.returncode = rc
        self.pid = 4321

    def communicate(self, timeout: float | None = None) -> tuple[bytes, bytes]:
        return self._out, b""

    def kill(self) -> None:
        pass


def test_discover_repo_root_and_swap_kills_or(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 54: cand/config is_dir AND (secrets exists OR forbidden exists).

    Mutant changes AND to OR: cand/config is_dir OR (secrets exists OR forbidden exists).
    When cand/config is a regular directory WITHOUT secrets.toml or forbidden.toml,
    original does not match; mutant matches if cand/config is_dir.
    """
    bogus = tmp_path / "bogus"
    (bogus / "config").mkdir(parents=True)
    real_repo = tmp_path / "real_repo"
    (real_repo / "config").mkdir(parents=True)
    (real_repo / "config" / "secrets.toml").write_text("# secrets\n")

    monkeypatch.setattr(sys, "path", [str(real_repo), str(bogus)])

    res = vmod._discover_repo_root()
    assert res == real_repo


def test_scrub_secrets_for_rule_in_cfg_rules_kills_and_empty_list() -> None:
    """Line 78: for rule in cfg.get('rules') or []:

    Mutant changes or to and: for rule in cfg.get('rules') and []:
    Mutant always iterates over [] so it never redacts anything even if rules exist.
    """
    fake_g5 = SimpleNamespace(
        load_secrets_config=lambda: {
            "rules": [{"pattern": r"SECRET_[0-9]+"}]
        }
    )
    import actl.guards.g5_secrets as g5_mod
    orig_load = getattr(g5_mod, "load_secrets_config", None)
    try:
        g5_mod.load_secrets_config = fake_g5.load_secrets_config
        text = "This is a SECRET_12345 value"
        redacted = vmod._scrub_secrets(text)
        assert "[REDACTED]" in redacted
        assert "SECRET_12345" not in redacted
    finally:
        if orig_load is not None:
            g5_mod.load_secrets_config = orig_load


def test_scrub_secrets_not_pat_kills_if_pat() -> None:
    """Line 80: if not pat: continue.

    Mutant changes 'if not pat:' to 'if  pat:'.
    With mutant, valid pattern is skipped, and empty pattern raises re.error.
    """
    fake_g5 = SimpleNamespace(
        load_secrets_config=lambda: {
            "rules": [{"pattern": r"FOOBAR_\d+"}]
        }
    )
    import actl.guards.g5_secrets as g5_mod
    orig_load = getattr(g5_mod, "load_secrets_config", None)
    try:
        g5_mod.load_secrets_config = fake_g5.load_secrets_config
        text = "Value FOOBAR_999 is here"
        redacted = vmod._scrub_secrets(text)
        assert "[REDACTED]" in redacted
        assert "FOOBAR_999" not in redacted
    finally:
        if orig_load is not None:
            g5_mod.load_secrets_config = orig_load


def test_run_o1_timeout_sha_bytes_kills_and(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 193: output_sha256=_sha_bytes(out or b"") on timeout.

    Mutant changes 'out or b""' to 'out and b""'.
    When proc.communicate() on timeout raises TimeoutExpired with output b"partial_output",
    original computes sha of b"partial_output", mutant computes sha of b"".
    """
    proofs_dir = tmp_path / "proofs"
    proofs_dir.mkdir()
    script = proofs_dir / "01_test.sh"
    script.write_text("#!/bin/sh\nexit 0\n")

    class _TimeoutProc:
        pid = 1234
        returncode = None
        _call_count = 0

        def communicate(self, timeout: float | None = None) -> tuple[bytes, bytes]:
            self._call_count += 1
            if self._call_count == 1:
                raise subprocess.TimeoutExpired(cmd=["/bin/sh"], timeout=1.0)
            return b"some_partial_output", b""

        def kill(self) -> None:
            pass

    fake_subp = _full_mod_proxy(subprocess, Popen=lambda *args, **kwargs: _TimeoutProc())
    monkeypatch.setattr(vmod, "subprocess", fake_subp)

    results = vmod.run_o1(tmp_path, tmp_path, timeout_s=1)
    assert len(results) == 1
    expected_sha = hashlib.sha256(b"some_partial_output").hexdigest()
    assert results[0].output_sha256 == expected_sha
    assert results[0].exit_code == 124


def test_run_o1_rc_equals_zero_kills_rc_equals_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 213: fl = None if rc == 0 else _failing_line_from_output(...)

    Mutant site 1 (0 -> 1): fl = None if rc == 1 else ...
    When rc == 0, original sets fl = None, mutant calls _failing_line_from_output.
    """
    proofs_dir = tmp_path / "proofs"
    proofs_dir.mkdir()
    script = proofs_dir / "01_test.sh"
    script.write_text("#!/bin/sh\nexit 0\n")

    fake_proc = _FakeProc(out=b"Line 1\nFAIL: test_something failed\n", rc=0)
    fake_subp = _full_mod_proxy(subprocess, Popen=lambda *args, **kwargs: fake_proc)
    monkeypatch.setattr(vmod, "subprocess", fake_subp)

    results = vmod.run_o1(tmp_path, tmp_path, timeout_s=5)
    assert len(results) == 1
    assert results[0].exit_code == 0
    assert results[0].failing_line is None


def test_run_o1_rc_comparison_flip_kills_not_equal_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 213: fl = None if rc == 0 else _failing_line_from_output(...)

    Mutant site 2 (== -> !=): fl = None if rc != 0 else ...
    When rc == 1, original sets fl to non-None failing line, mutant sets fl = None.
    """
    proofs_dir = tmp_path / "proofs"
    proofs_dir.mkdir()
    script = proofs_dir / "01_test.sh"
    script.write_text("#!/bin/sh\nexit 1\n")

    fake_proc = _FakeProc(out=b"line 1\nFAILED: test_bad\n", rc=1)
    fake_subp = _full_mod_proxy(subprocess, Popen=lambda *args, **kwargs: fake_proc)
    monkeypatch.setattr(vmod, "subprocess", fake_subp)

    results = vmod.run_o1(tmp_path, tmp_path, timeout_s=5)
    assert len(results) == 1
    assert results[0].exit_code == 1
    assert results[0].failing_line is not None
    assert results[0].failing_line == "FAILED: test_bad"


def test_run_o1_output_or_empty_bytes_kills_and(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 213: fl = None if rc == 0 else _failing_line_from_output(out or b"", script.name)

    Mutant site 3 (or -> and): out and b""
    When rc != 0 and out is nonempty bytes (e.g. b"ERROR: assertion failed"),
    mutant passes b"" into _failing_line_from_output, losing the extracted failure line.
    """
    proofs_dir = tmp_path / "proofs"
    proofs_dir.mkdir()
    script = proofs_dir / "01_test.sh"
    script.write_text("#!/bin/sh\nexit 1\n")

    fake_proc = _FakeProc(out=b"AssertionError: custom_failure_token\n", rc=1)
    fake_subp = _full_mod_proxy(subprocess, Popen=lambda *args, **kwargs: fake_proc)
    monkeypatch.setattr(vmod, "subprocess", fake_subp)

    results = vmod.run_o1(tmp_path, tmp_path, timeout_s=5)
    assert len(results) == 1
    assert results[0].exit_code == 1
    assert results[0].failing_line is not None
    assert "custom_failure_token" in results[0].failing_line


def test_validate_o2_cmd_len_argv_kills_and() -> None:
    """Line 240: if len(argv) < 3 or argv[1:3] != ["-m", "pytest"]:

    Mutant changes or to and: if len(argv) < 3 and argv[1:3] != ["-m", "pytest"]:
    When repo_test_cmd is "python3 test_something.py extra_arg" (len is 3 >= 3),
    mutant evaluates len(argv) < 3 as False, so (False and ...) is False, and mutant does NOT raise!
    Original raises ValueError because argv[1:3] != ["-m", "pytest"].
    """
    with pytest.raises(ValueError, match="python3 repo_test_cmd must be python3 -m pytest"):
        vmod._validate_o2_cmd("python3 test_something.py extra_arg")


def test_run_o2_junit_classname_or_empty_kills_and(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 344: classname = case.attrib.get("classname", "") or ""

    Mutant changes 'or ""' to 'and ""'.
    Mutant always makes classname = "".
    Then _junit_stem(classname) is _junit_stem("") -> "unknown".
    With original, classname "test_foo.py" yields stem "test_foo.py".
    """
    worktree = tmp_path / "wt"
    worktree.mkdir()
    (worktree / "tests").mkdir()
    (worktree / "tests" / "test_a.py").write_text("def test_one(): pass\n")

    xml_content = """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" errors="0" failures="1" skipped="0" tests="1">
    <testcase classname="test_my_module" name="test_failing" time="0.01">
      <failure message="assertion error">Traceback</failure>
    </testcase>
  </testsuite>
</testsuites>
"""

    def fake_popen(cmd, *args, **kwargs):
        for arg in cmd:
            if arg.startswith("--junitxml="):
                jp = Path(arg.split("=", 1)[1])
                jp.write_text(xml_content)
        proc = _FakeProc(out=b"FAILED test_failing\n", rc=1)
        return proc

    fake_subp = _full_mod_proxy(subprocess, Popen=fake_popen)
    monkeypatch.setattr(vmod, "subprocess", fake_subp)

    results = vmod.run_o2(worktree, "pytest tests/test_a.py")
    assert len(results) == 1
    # step_id: O2:{stem}::{name}
    assert results[0].id == "O2:test_my_module::test_failing"
    assert "test_my_module::test_failing" in (results[0].failing_line or "")


def test_run_o2_junit_msg_site1_message_or_empty_kills_and(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 348 site 1: (child.attrib.get("message") or "") -> and ""

    When message attribute exists and child.text is None:
    child.attrib.get("message") is "Custom assertion message".
    Original: msg = ("Custom assertion message" or "") or ("" or "") -> "Custom assertion message".
    Mutant: msg = ("Custom assertion message" and "") or ("" or "") -> "".
    """
    worktree = tmp_path / "wt"
    worktree.mkdir()
    (worktree / "tests").mkdir()
    (worktree / "tests" / "test_a.py").write_text("def test_one(): pass\n")

    xml_content = """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" errors="0" failures="1" skipped="0" tests="1">
    <testcase classname="test_pkg" name="test_fail" time="0.01">
      <failure message="UniqueFailureMessageText"></failure>
    </testcase>
  </testsuite>
</testsuites>
"""

    def fake_popen(cmd, *args, **kwargs):
        for arg in cmd:
            if arg.startswith("--junitxml="):
                Path(arg.split("=", 1)[1]).write_text(xml_content)
        return _FakeProc(out=b"FAILED\n", rc=1)

    fake_subp = _full_mod_proxy(subprocess, Popen=fake_popen)
    monkeypatch.setattr(vmod, "subprocess", fake_subp)

    results = vmod.run_o2(worktree, "pytest tests/test_a.py")
    assert len(results) == 1
    assert "UniqueFailureMessageText" in (results[0].failing_line or "")


def test_run_o2_junit_msg_site3_text_or_empty_kills_and(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 348 site 3: child.text or "" -> child.text and ""

    When failure element has NO message attribute (child.attrib.get('message') is None or empty),
    but child.text has "TextFailureReason":
    Original: msg = ("" or "") or ("TextFailureReason" or "") -> "TextFailureReason".
    Mutant: msg = ("" or "") or ("TextFailureReason" and "") -> "".
    """
    worktree = tmp_path / "wt"
    worktree.mkdir()
    (worktree / "tests").mkdir()
    (worktree / "tests" / "test_a.py").write_text("def test_one(): pass\n")

    xml_content = """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" errors="0" failures="1" skipped="0" tests="1">
    <testcase classname="test_pkg" name="test_fail" time="0.01">
      <failure>TextFailureReason
Traceback line 2</failure>
    </testcase>
  </testsuite>
</testsuites>
"""

    def fake_popen(cmd, *args, **kwargs):
        for arg in cmd:
            if arg.startswith("--junitxml="):
                Path(arg.split("=", 1)[1]).write_text(xml_content)
        return _FakeProc(out=b"FAILED\n", rc=1)

    fake_subp = _full_mod_proxy(subprocess, Popen=fake_popen)
    monkeypatch.setattr(vmod, "subprocess", fake_subp)

    results = vmod.run_o2(worktree, "pytest tests/test_a.py")
    assert len(results) == 1
    assert "TextFailureReason" in (results[0].failing_line or "")


def test_run_o2_output_or_empty_bytes_kills_and(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 355: fl = _failing_line_from_output(out or b"")

    Mutant changes or to and: out and b""
    When junit xml is missing or has no failures (fl remains None after junit parse),
    original extracts failing line from output stdout bytes.
    Mutant passes b"", returning a generic fallback failing line.
    """
    worktree = tmp_path / "wt"
    worktree.mkdir()

    def fake_popen(cmd, *args, **kwargs):
        return _FakeProc(
            out=b"FAILED tests/test_mod.py::test_bar - ValueError: specific_error_marker\n",
            rc=1,
        )

    fake_subp = _full_mod_proxy(subprocess, Popen=fake_popen)
    monkeypatch.setattr(vmod, "subprocess", fake_subp)

    results = vmod.run_o2(worktree, "pytest tests/test_mod.py")
    assert len(results) == 1
    assert results[0].failing_line is not None
    assert "specific_error_marker" in results[0].failing_line


def test_check_guards_fail_fast_default_true_kills_false(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 392: fail_fast: bool = True.

    Mutant changes default to fail_fast: bool = False.
    Calling check_guards(layout, tag, worktree, closure_path=None) with DEFAULT fail_fast:
    When G2 precheck returns exit_code=1,
    Original (fail_fast=True): stops immediately and returns [g1, g2].
    Mutant (fail_fast=False): continues loop and runs g3, g4, g5, g6!
    """
    layout = Layout(tmp_path / "atools")
    tag = "2026-11-02_test"
    worktree = tmp_path / "wt"
    worktree.mkdir()

    g1_step = vmod.StepResult(id="G1", cmd="g1", exit_code=0, output_sha256="", duration_ms=10)
    g2_step = vmod.StepResult(id="G2", cmd="g2", exit_code=1, output_sha256="", duration_ms=10)
    g3_step = vmod.StepResult(id="G3", cmd="g3", exit_code=0, output_sha256="", duration_ms=10)

    monkeypatch.setattr(vmod, "run_g1", lambda l, t: g1_step)
    monkeypatch.setattr(vmod, "run_g2_precheck", lambda l, t, closure_path=None, require_closure=False: (g2_step, None))
    monkeypatch.setattr(vmod, "run_g3", lambda l, t, w: g3_step)
    monkeypatch.setattr(vmod, "run_g4", lambda l, t, w: g3_step)
    monkeypatch.setattr(vmod, "run_g5", lambda l, t, w, c: g3_step)
    monkeypatch.setattr(vmod, "run_g6", lambda l, t, w: g3_step)

    # Call with default fail_fast argument
    steps = vmod.check_guards(layout, tag, worktree)
    # Original: len(steps) == 2 (stops after G2)
    # Mutant: len(steps) > 2
    assert len(steps) == 2
    assert [s.id for s in steps] == ["G1", "G2"]


def test_check_guards_g2_exit_code_3_kills_4(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 409: if g2.exit_code != 0 and (fail_fast or g2.exit_code == 3):

    Mutant site 1 (3 -> 4): g2.exit_code == 4.
    When fail_fast is explicitly False and g2.exit_code == 3 (G2 internal error / crash),
    original halts guards execution and returns [g1, g2].
    Mutant continues into subsequent guards because fail_fast is False and g2.exit_code != 4!
    """
    layout = Layout(tmp_path / "atools")
    tag = "2026-11-02_test"
    worktree = tmp_path / "wt"
    worktree.mkdir()

    g1_step = vmod.StepResult(id="G1", cmd="g1", exit_code=0, output_sha256="", duration_ms=10)
    g2_step = vmod.StepResult(id="G2", cmd="g2", exit_code=3, output_sha256="", duration_ms=10)
    g3_step = vmod.StepResult(id="G3", cmd="g3", exit_code=0, output_sha256="", duration_ms=10)

    monkeypatch.setattr(vmod, "run_g1", lambda l, t: g1_step)
    monkeypatch.setattr(vmod, "run_g2_precheck", lambda l, t, closure_path=None, require_closure=False: (g2_step, None))
    monkeypatch.setattr(vmod, "run_g3", lambda l, t, w: g3_step)
    monkeypatch.setattr(vmod, "run_g4", lambda l, t, w: g3_step)
    monkeypatch.setattr(vmod, "run_g5", lambda l, t, w, c: g3_step)
    monkeypatch.setattr(vmod, "run_g6", lambda l, t, w: g3_step)

    # Call with fail_fast=False
    steps = vmod.check_guards(layout, tag, worktree, fail_fast=False)
    # Original: g2.exit_code == 3 triggers return steps -> len(steps) == 2
    # Mutant: g2.exit_code == 3 does not equal 4 -> continues loop, len(steps) > 2
    assert len(steps) == 2
    assert [s.id for s in steps] == ["G1", "G2"]


def test_check_guards_g2_exit_code_comparison_kills_not_equal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 409: if g2.exit_code != 0 and (fail_fast or g2.exit_code == 3):

    Mutant site 1 (== -> !=): g2.exit_code != 3.
    When fail_fast=False and g2.exit_code == 1 (not 3),
    Original: (False or 1 == 3) is False -> continues loop and executes g3..g6 (len == 6).
    Mutant: (False or 1 != 3) is True -> stops early and returns [g1, g2] (len == 2).
    """
    layout = Layout(tmp_path / "atools")
    tag = "2026-11-02_test"
    worktree = tmp_path / "wt"
    worktree.mkdir()

    g1_step = vmod.StepResult(id="G1", cmd="g1", exit_code=0, output_sha256="", duration_ms=10)
    g2_step = vmod.StepResult(id="G2", cmd="g2", exit_code=1, output_sha256="", duration_ms=10)
    g3_step = vmod.StepResult(id="G3", cmd="g3", exit_code=0, output_sha256="", duration_ms=10)

    monkeypatch.setattr(vmod, "run_g1", lambda l, t: g1_step)
    monkeypatch.setattr(vmod, "run_g2_precheck", lambda l, t, closure_path=None, require_closure=False: (g2_step, None))
    monkeypatch.setattr(vmod, "run_g3", lambda l, t, w: g3_step)
    monkeypatch.setattr(vmod, "run_g4", lambda l, t, w: g3_step)
    monkeypatch.setattr(vmod, "run_g5", lambda l, t, w, c: g3_step)
    monkeypatch.setattr(vmod, "run_g6", lambda l, t, w: g3_step)

    steps = vmod.check_guards(layout, tag, worktree, fail_fast=False)
    assert len(steps) == 6


def test_check_guards_g2_exit_code_or_kills_and(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 409: if g2.exit_code != 0 and (fail_fast or g2.exit_code == 3):

    Mutant site 1 (or -> and): (fail_fast and g2.exit_code == 3).
    When fail_fast=True and g2.exit_code == 1,
    Original: (True or 1 == 3) is True -> stops early and returns [g1, g2] (len == 2).
    Mutant: (True and 1 == 3) is False -> continues loop and executes g3..g6 (len == 6).
    """
    layout = Layout(tmp_path / "atools")
    tag = "2026-11-02_test"
    worktree = tmp_path / "wt"
    worktree.mkdir()

    g1_step = vmod.StepResult(id="G1", cmd="g1", exit_code=0, output_sha256="", duration_ms=10)
    g2_step = vmod.StepResult(id="G2", cmd="g2", exit_code=1, output_sha256="", duration_ms=10)
    g3_step = vmod.StepResult(id="G3", cmd="g3", exit_code=0, output_sha256="", duration_ms=10)

    monkeypatch.setattr(vmod, "run_g1", lambda l, t: g1_step)
    monkeypatch.setattr(vmod, "run_g2_precheck", lambda l, t, closure_path=None, require_closure=False: (g2_step, None))
    monkeypatch.setattr(vmod, "run_g3", lambda l, t, w: g3_step)
    monkeypatch.setattr(vmod, "run_g4", lambda l, t, w: g3_step)
    monkeypatch.setattr(vmod, "run_g5", lambda l, t, w, c: g3_step)
    monkeypatch.setattr(vmod, "run_g6", lambda l, t, w: g3_step)

    steps = vmod.check_guards(layout, tag, worktree, fail_fast=True)
    assert len(steps) == 2


def test_check_guards_closure_blocked_reason_comparison_kills_not_equal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 413: if closure and closure.get("reason") == "blocked":

    Mutant site 1 (== -> !=): closure.get("reason") != "blocked".
    When closure={"reason": "blocked"} and fail_fast=True:
    Original: effective_ff becomes False. A non-fatal failure in G3 does not halt early; g4..g6 execute (len == 6).
    Mutant: != "blocked" is False -> effective_ff remains True. Failure in G3 halts early (len == 3).
    """
    layout = Layout(tmp_path / "atools")
    tag = "2026-11-02_test"
    worktree = tmp_path / "wt"
    worktree.mkdir()

    g1_step = vmod.StepResult(id="G1", cmd="g1", exit_code=0, output_sha256="", duration_ms=10)
    g2_step = vmod.StepResult(id="G2", cmd="g2", exit_code=0, output_sha256="", duration_ms=10)
    g3_step = vmod.StepResult(id="G3", cmd="g3", exit_code=1, output_sha256="", duration_ms=10)
    g_other = vmod.StepResult(id="GX", cmd="gx", exit_code=0, output_sha256="", duration_ms=10)

    closure = {"reason": "blocked"}
    monkeypatch.setattr(vmod, "run_g1", lambda l, t: g1_step)
    monkeypatch.setattr(vmod, "run_g2_precheck", lambda l, t, closure_path=None, require_closure=False: (g2_step, closure))
    monkeypatch.setattr(vmod, "run_g3", lambda l, t, w: g3_step)
    monkeypatch.setattr(vmod, "run_g4", lambda l, t, w: g_other)
    monkeypatch.setattr(vmod, "run_g5", lambda l, t, w, c: g_other)
    monkeypatch.setattr(vmod, "run_g6", lambda l, t, w: g_other)

    steps = vmod.check_guards(layout, tag, worktree, fail_fast=True)
    assert len(steps) == 6


def test_check_guards_closure_blocked_effective_ff_kills_true(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 414: effective_ff = False

    Mutant site 1 (False -> True): effective_ff = True.
    When fail_fast=False and closure={"reason": "blocked"}:
    Original: effective_ff is False. A non-fatal failure in G3 does not halt early; g4..g6 execute (len == 6).
    Mutant: effective_ff is overwritten to True. Failure in G3 halts early (len == 3).
    """
    layout = Layout(tmp_path / "atools")
    tag = "2026-11-02_test"
    worktree = tmp_path / "wt"
    worktree.mkdir()

    g1_step = vmod.StepResult(id="G1", cmd="g1", exit_code=0, output_sha256="", duration_ms=10)
    g2_step = vmod.StepResult(id="G2", cmd="g2", exit_code=0, output_sha256="", duration_ms=10)
    g3_step = vmod.StepResult(id="G3", cmd="g3", exit_code=1, output_sha256="", duration_ms=10)
    g_other = vmod.StepResult(id="GX", cmd="gx", exit_code=0, output_sha256="", duration_ms=10)

    closure = {"reason": "blocked"}
    monkeypatch.setattr(vmod, "run_g1", lambda l, t: g1_step)
    monkeypatch.setattr(vmod, "run_g2_precheck", lambda l, t, closure_path=None, require_closure=False: (g2_step, closure))
    monkeypatch.setattr(vmod, "run_g3", lambda l, t, w: g3_step)
    monkeypatch.setattr(vmod, "run_g4", lambda l, t, w: g_other)
    monkeypatch.setattr(vmod, "run_g5", lambda l, t, w, c: g_other)
    monkeypatch.setattr(vmod, "run_g6", lambda l, t, w: g_other)

    steps = vmod.check_guards(layout, tag, worktree, fail_fast=False)
    assert len(steps) == 6


def test_check_guards_step_exit_code_3_kills_4(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 424: if step.exit_code == 3: return steps

    Mutant site 1 (3 -> 4): step.exit_code == 4.
    When fail_fast=False and step G3 returns exit_code=3:
    Original: returns steps immediately after G3 (len == 3).
    Mutant: continues loop and runs g4..g6 (len == 6).
    """
    layout = Layout(tmp_path / "atools")
    tag = "2026-11-02_test"
    worktree = tmp_path / "wt"
    worktree.mkdir()

    g1_step = vmod.StepResult(id="G1", cmd="g1", exit_code=0, output_sha256="", duration_ms=10)
    g2_step = vmod.StepResult(id="G2", cmd="g2", exit_code=0, output_sha256="", duration_ms=10)
    g3_step = vmod.StepResult(id="G3", cmd="g3", exit_code=3, output_sha256="", duration_ms=10)
    g_other = vmod.StepResult(id="GX", cmd="gx", exit_code=0, output_sha256="", duration_ms=10)

    monkeypatch.setattr(vmod, "run_g1", lambda l, t: g1_step)
    monkeypatch.setattr(vmod, "run_g2_precheck", lambda l, t, closure_path=None, require_closure=False: (g2_step, None))
    monkeypatch.setattr(vmod, "run_g3", lambda l, t, w: g3_step)
    monkeypatch.setattr(vmod, "run_g4", lambda l, t, w: g_other)
    monkeypatch.setattr(vmod, "run_g5", lambda l, t, w, c: g_other)
    monkeypatch.setattr(vmod, "run_g6", lambda l, t, w: g_other)

    steps = vmod.check_guards(layout, tag, worktree, fail_fast=False)
    assert len(steps) == 3


def test_run_selftests_secrets_not_file_kills_secrets_ok_true(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 463: if not secrets.is_file(): secrets_ok = False

    Mutant site 1 (False -> True): secrets_ok = True.
    When secrets.toml is missing:
    Original: secrets_ok is False -> G5 step reports failing_line starting with 'secrets.toml missing/corrupt:'.
    Mutant: secrets_ok is True -> assert secrets_cfg is not None raises AssertionError -> failing_line is ''.
    """
    root = tmp_path / "repo"
    (root / "config").mkdir(parents=True)
    monkeypatch.setattr(vmod, "_discover_repo_root", lambda: root)

    results = vmod.run_selftests()
    g5 = next(r for r in results if r.id == "selftest:G5")
    assert g5.exit_code == 3
    assert g5.failing_line is not None and "secrets.toml missing/corrupt" in g5.failing_line


def test_run_selftests_secrets_corrupt_kills_secrets_ok_true(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 467: except Exception as exc: secrets_ok = False

    Mutant site 1 (False -> True): secrets_ok = True.
    When secrets.toml has invalid TOML syntax:
    Original: secrets_ok is False -> G5 reports failing_line starting with 'secrets.toml missing/corrupt:'.
    Mutant: secrets_ok is True -> assert secrets_cfg is not None raises AssertionError -> failing_line is ''.
    """
    root = tmp_path / "repo"
    cfg = root / "config"
    cfg.mkdir(parents=True)
    (cfg / "secrets.toml").write_text("invalid [ toml syntax", encoding="utf-8")
    monkeypatch.setattr(vmod, "_discover_repo_root", lambda: root)

    results = vmod.run_selftests()
    g5 = next(r for r in results if r.id == "selftest:G5")
    assert g5.exit_code == 3
    assert g5.failing_line is not None and "secrets.toml missing/corrupt" in g5.failing_line


def test_run_selftests_forbidden_not_file_kills_forbidden_ok_true(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 474: if not forbidden.is_file(): forbidden_ok = False

    Mutant site 1 (False -> True): forbidden_ok = True.
    When forbidden.toml is missing:
    Original: forbidden_ok is False -> G6 step reports failing_line starting with 'forbidden.toml missing/corrupt:'.
    Mutant: forbidden_ok is True -> assert forbidden_cfg is not None raises AssertionError -> failing_line is ''.
    """
    root = tmp_path / "repo"
    (root / "config").mkdir(parents=True)
    monkeypatch.setattr(vmod, "_discover_repo_root", lambda: root)

    results = vmod.run_selftests()
    g6 = next(r for r in results if r.id == "selftest:G6")
    assert g6.exit_code == 3
    assert g6.failing_line is not None and "forbidden.toml missing/corrupt" in g6.failing_line


def test_run_selftests_forbidden_corrupt_kills_forbidden_ok_true(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 478: except Exception as exc: forbidden_ok = False

    Mutant site 1 (False -> True): forbidden_ok = True.
    When forbidden.toml has invalid TOML syntax:
    Original: forbidden_ok is False -> G6 reports failing_line starting with 'forbidden.toml missing/corrupt:'.
    Mutant: forbidden_ok is True -> assert forbidden_cfg is not None raises AssertionError -> failing_line is ''.
    """
    root = tmp_path / "repo"
    cfg = root / "config"
    cfg.mkdir(parents=True)
    (cfg / "forbidden.toml").write_text("invalid [ toml syntax", encoding="utf-8")
    monkeypatch.setattr(vmod, "_discover_repo_root", lambda: root)

    results = vmod.run_selftests()
    g6 = next(r for r in results if r.id == "selftest:G6")
    assert g6.exit_code == 3
    assert g6.failing_line is not None and "forbidden.toml missing/corrupt" in g6.failing_line


def test_run_selftests_g1_digest_logic_or_kills_and(monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 488: if a != b or a == c:

    Mutant site 1 (or -> and): if a != b and a == c:
    When hashlib.sha256 is intercepted so that sha256(tamper) produces the same digest as sha256(oracle),
    a == c evaluates to True while a != b is False.
    Original: (False or True) is True -> G1 reports failure (exit_code=3).
    Mutant: (False and True) is False -> G1 reports success (exit_code=0).
    """
    real_sha256 = hashlib.sha256

    class _MockHashlib:
        @staticmethod
        def sha256(data: bytes = b""):
            if data == b"tamper":
                return real_sha256(b"oracle")
            return real_sha256(data)

    monkeypatch.setattr(vmod, "hashlib", _MockHashlib)
    results = vmod.run_selftests()
    g1 = next(r for r in results if r.id == "selftest:G1")
    assert g1.exit_code == 3
    assert g1.failing_line == "selftest G1 digest logic failed"


def test_run_selftests_g2_schema_logic_or_kills_and(monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 505: if validate("closure", good) or not validate("closure", bad):

    Mutant site 1 (or -> and): if validate("closure", good) and not validate("closure", bad):
    When validate("closure", good) returns a schema error (truthy) and validate("closure", bad)
    also returns an error (truthy, so not validate is False):
    Original: (True or False) is True -> G2 reports failure (exit_code=3).
    Mutant: (True and False) is False -> G2 reports success (exit_code=0).
    """
    def _mock_validate(kind: str, data: dict):
        # Good has reason='done', bad has no reason
        if data.get("reason") == "done":
            return [{"message": "mocked good error"}]
        return [{"message": "mocked bad error"}]

    monkeypatch.setattr(vmod, "validate", _mock_validate)
    results = vmod.run_selftests()
    g2 = next(r for r in results if r.id == "selftest:G2")
    assert g2.exit_code == 3
    assert g2.failing_line == "selftest G2 schema logic failed"


def test_run_selftests_g3_scope_logic_or_kills_and(monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 517: if match(rules, "api/x.py") != "allowed" or match(rules, "test/t.py") != "frozen":

    Mutant site 1 (or -> and): if match(rules, "api/x.py") != "allowed" and match(rules, "test/t.py") != "frozen":
    When actl.scope.match returns "denied" for "api/x.py" (mismatch: != "allowed" is True)
    and returns "frozen" for "test/t.py" (match: != "frozen" is False):
    Original: (True or False) is True -> G3 reports failure (exit_code=3).
    Mutant: (True and False) is False -> G3 reports success (exit_code=0).
    """
    import actl.scope as scope_mod
    orig_match = scope_mod.match

    def _mock_match(rules: list, path: str):
        if path == "api/x.py":
            return "denied"
        return orig_match(rules, path)

    monkeypatch.setattr(scope_mod, "match", _mock_match)
    results = vmod.run_selftests()
    g3 = next(r for r in results if r.id == "selftest:G3")
    assert g3.exit_code == 3
    assert g3.failing_line == "selftest G3 scope logic failed"


def test_run_selftests_g4_hollow_logic_or_kills_and(monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 531: if not _is_hollow(_collect_test_fns(hollow)[0]) or _is_hollow(_collect_test_fns(real)[0]):

    Mutant site 1 (or -> and): if not _is_hollow(...) and _is_hollow(...):
    When _is_hollow is intercepted to return False for all functions:
    Hollow fn returns False -> not _is_hollow is True.
    Real fn returns False -> _is_hollow is False.
    Original: (True or False) is True -> G4 reports failure (exit_code=3).
    Mutant: (True and False) is False -> G4 reports success (exit_code=0).
    """
    import actl.guards.g4_tests as g4_mod
    monkeypatch.setattr(g4_mod, "_is_hollow", lambda fn: False)

    results = vmod.run_selftests()
    g4 = next(r for r in results if r.id == "selftest:G4")
    assert g4.exit_code == 3
    assert g4.failing_line == "selftest G4 hollow detection failed"


def test_run_selftests_g5_pattern_logic_or_kills_and(monkeypatch: pytest.MonkeyPatch) -> None:
    """Line 548: if not re.search(s001["pattern"], pos) or re.search(s001["pattern"], neg):

    Mutant site 1 (or -> and): if not re.search(...) and re.search(...):
    When re.search in actl.verify is intercepted to return None for both positive and negative:
    Positive returns None -> not re.search is True.
    Negative returns None -> re.search is False.
    Original: (True or False) is True -> G5 reports failure (exit_code=3).
    Mutant: (True and False) is False -> G5 reports success (exit_code=0).
    """
    monkeypatch.setattr(vmod.re, "search", lambda pat, string: None)

    results = vmod.run_selftests()
    g5 = next(r for r in results if r.id == "selftest:G5")
    assert g5.exit_code == 3
    assert g5.failing_line == "selftest G5 pattern logic failed"


def test_run_selftests_g6_rules_kind_comparison_kills_not_equal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Line 561: rules = [r for r in (forbidden_cfg.get("rules") or []) if r.get("kind") == "regex" and r["id"] == "F001"]

    Mutant site 1 (== -> !=): r.get("kind") != "regex".
    When forbidden_cfg contains only a regex rule for F001 (no ast_call rule for F001):
    Original: matches kind == 'regex', finds F001 -> G6 passes (exit_code=0).
    Mutant: kind != 'regex' is False -> rules is empty -> G6 fails with 'F001 regex rule missing' (exit_code=3).
    """
    root = tmp_path / "repo"
    cfg_dir = root / "config"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "secrets.toml").write_text('rules = [{"id": "S001", "pattern": "AKIA"}]\n', encoding="utf-8")
    (cfg_dir / "forbidden.toml").write_text(
        '[[rules]]\n'
        'id = "F001"\n'
        'kind = "regex"\n'
        'pattern = "(^|[^A-Za-z0-9_.])(eval|exec)\\\\s*\\\\("\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(vmod, "_discover_repo_root", lambda: root)

    results = vmod.run_selftests()
    g6 = next(r for r in results if r.id == "selftest:G6")
    assert g6.exit_code == 0
    assert g6.failing_line is None


def test_run_selftests_g6_rules_id_comparison_kills_not_equal() -> None:
    """Line 561: rules = [r for r in (forbidden_cfg.get("rules") or []) if r.get("kind") == "regex" and r["id"] == "F001"]

    Mutant site 2 (== -> !=): r["id"] != "F001".
    In config/forbidden.toml, other regex rules exist (e.g. F002).
    Original: r["id"] == "F001" selects F001, pattern checks eval(1) -> G6 passes (exit_code=0).
    Mutant: r["id"] != "F001" selects F002 (os.system), pattern fails to match eval(1) -> G6 reports failure (exit_code=3).
    """
    results = vmod.run_selftests()
    g6 = next(r for r in results if r.id == "selftest:G6")
    assert g6.exit_code == 0
    assert g6.failing_line is None
