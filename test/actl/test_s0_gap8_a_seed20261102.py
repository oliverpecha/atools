# Authored-by: Grok (Cursor Auto), T1 R10, Reviewed-by: pending (R10 delta review)
"""Killing tests for T1 shard-a survivors (seed 20261102010000)."""
from __future__ import annotations

import ast
import hashlib
import json
import subprocess
import types
from pathlib import Path

import pytest

TAG = "2026-11-02_gap8-a"
EMPTY_SHA = hashlib.sha256(b"").hexdigest()
AWS = "AKIAIOSFODNN7EXAMPLE"


def _git_env() -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_AUTHOR_NAME": "Gap8",
        "GIT_AUTHOR_EMAIL": "gap8@example.test",
        "GIT_COMMITTER_NAME": "Gap8",
        "GIT_COMMITTER_EMAIL": "gap8@example.test",
        "GIT_AUTHOR_DATE": "2026-11-02T00:00:00+0000",
        "GIT_COMMITTER_DATE": "2026-11-02T00:00:00+0000",
        "LC_ALL": "C",
    }


def _git(wt: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "git",
            "-C",
            str(wt),
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        env=_git_env(),
        check=check,
        capture_output=True,
        text=True,
    )


def _init_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "init", "-q", str(path)],
        env=_git_env(),
        check=True,
        capture_output=True,
    )
    _git(path, "config", "user.name", "Gap8")
    _git(path, "config", "user.email", "gap8@example.test")
    (path / "README").write_text("base\n", encoding="utf-8")
    _git(path, "add", "README")
    _git(path, "commit", "-q", "-m", "init")
    return _git(path, "rev-parse", "HEAD").stdout.strip()


def _commit_all(wt: Path, msg: str) -> None:
    _git(wt, "add", "-A")
    _git(wt, "commit", "-q", "-m", msg)


def _patch_mono(monkeypatch: pytest.MonkeyPatch, mod: object) -> None:
    n = {"c": 0}

    def monotonic() -> float:
        n["c"] += 1
        return 0.0 if n["c"] == 1 else 1.5

    monkeypatch.setattr(mod, "time", types.SimpleNamespace(monotonic=monotonic))


def _layout(
    tmp_path: Path,
    *,
    coverage: str = "R1 -> proofs/01_ok.sh\n",
    scope: str = "ALLOW: src/**\nFROZEN: test/**\n",
    closures: int = 2,
    oracle_ok: bool = True,
    base_sha: str = "0" * 40,
) -> object:
    from actl.hashing import manifest_sha256
    from actl.layout import Layout

    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    oracle = layout.sprint_dir(TAG) / "oracle-001"
    oracle.mkdir(parents=True, exist_ok=True)
    (oracle / "coverage.md").write_text(coverage, encoding="utf-8")
    digest = manifest_sha256(oracle)
    expected = digest if oracle_ok else "ab" * 32
    contract = {
        "base_sha": base_sha,
        "scope": {"path": "scope.txt"},
        "oracle": {"manifest_sha256": expected},
    }
    sprint = layout.sprint_dir(TAG)
    (sprint / "contract-001.json").write_text(json.dumps(contract), encoding="utf-8")
    (sprint / "scope.txt").write_text(scope, encoding="utf-8")
    layout.sprint_toml(TAG).write_text(
        'repo = "target-repo"\n'
        "min_attempts_before_block = 2\n"
        'solution_key_exposure = "full"\n',
        encoding="utf-8",
    )
    state = {
        "run_id": "run-gap8a",
        "sprint_tag": TAG,
        "repo": "target-repo",
        "seq": 1,
        "epoch": 1,
        "status": "draft",
        "active_stage": None,
        "active_spec": None,
        "active_solution_key": None,
        "active_oracle_draft": None,
        "active_oracle": "oracle-001",
        "active_contract": "contract-001.json",
        "attempts": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "closures_submitted": closures,
        "hard_caps_tripped": 0,
        "grants": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "tmux_sessions": [],
    }
    layout.state_file(TAG).write_text(json.dumps(state) + "\n", encoding="utf-8")
    return layout


def _sr(sid: str, code: int) -> object:
    from actl.schemas import StepResult

    return StepResult(id=sid, cmd="x", exit_code=code, output_sha256=EMPTY_SHA)


def _blocked_steps(*, blocking: str, extra: list | None = None) -> list:
    steps = [
        _sr("G3", 0 if blocking != "G3" else 1),
        _sr("G4", 0),
        _sr("G5", 0),
        _sr("G6", 0),
        _sr("O2", 0),
        _sr(blocking, 1),
    ]
    if extra:
        steps.extend(extra)
    return steps


# --- G1 ---


def test_g1_duration_ms_uses_times_1000_not_1001_on_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g1_oracle_hash as g1

    layout = _layout(tmp_path, oracle_ok=False)
    _patch_mono(monkeypatch, g1)
    res = g1.run_g1(layout, TAG)
    assert res.duration_ms == 1500
    assert res.exit_code == 3


# --- G2 ---


def test_g2_session_lost_exit_code_is_1_not_2(tmp_path: Path) -> None:
    from actl.guards.g2_closure import run_g2_precheck
    from actl.layout import Layout

    step, obj = run_g2_precheck(Layout(tmp_path / "graph"), TAG, session_info={"lost": True})
    assert obj is None
    assert step.exit_code == 1
    assert "lost" in (step.failing_line or "").lower()


def test_g2_output_tail_keeps_failing_line_via_or_empty_str(tmp_path: Path) -> None:
    from actl.guards.g2_closure import run_g2_precheck
    from actl.layout import Layout

    step, obj = run_g2_precheck(Layout(tmp_path / "graph"), TAG, session_info={"lost": True})
    assert obj is None
    assert step.exit_code == 1
    assert step.failing_line == "Session lost or terminated unexpectedly"
    assert step.output_tail == step.failing_line
    assert isinstance(step.output_tail, str)


def test_g2_blocked_missing_notes_duration_ms_uses_times_1000(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from actl.guards import g2_closure as g2
    from actl.layout import Layout

    p = tmp_path / "closure.json"
    p.write_text(
        json.dumps(
            {
                "reason": "blocked",
                "blocking_step": None,
                "notes": [],
                "backlog": [],
                "solution_key_divergence": None,
            }
        ),
        encoding="utf-8",
    )
    _patch_mono(monkeypatch, g2)
    step, _obj = g2.run_g2_precheck(Layout(tmp_path / "graph"), TAG, closure_path=p)
    assert step.exit_code == 1
    assert "blocking_step" in (step.failing_line or "")
    assert step.duration_ms == 1500


def test_g2_non_dict_json_closure_duration_ms_uses_times_1000(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from actl.guards import g2_closure as g2
    from actl.layout import Layout

    p = tmp_path / "closure.json"
    p.write_text(json.dumps(["not", "an", "object"]), encoding="utf-8")
    _patch_mono(monkeypatch, g2)
    step, obj = g2.run_g2_precheck(Layout(tmp_path / "graph"), TAG, closure_path=p)
    assert obj is None
    assert step.exit_code == 1
    assert step.failing_line == "Closure must be a JSON object"
    assert step.duration_ms == 1500


def test_g2_o2_steps_include_exact_o2_id_via_or_not_and(tmp_path: Path) -> None:
    from actl.guards.g2_closure import run_g2_blocked_postcheck

    layout = _layout(tmp_path)
    closure = {
        "reason": "blocked",
        "blocking_step": "G3",
        "notes": ["blocked on G3"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    steps = [
        _sr("G3", 1),
        _sr("G4", 0),
        _sr("G5", 0),
        _sr("G6", 0),
        _sr("O2", 1),
    ]
    res = run_g2_blocked_postcheck(layout, TAG, closure, steps)
    assert res.exit_code == 1
    assert "O2 did not pass" in (res.failing_line or "")


def test_g2_coverage_unrelated_lhs_does_not_count_as_match(tmp_path: Path) -> None:
    from actl.guards.g2_closure import run_g2_blocked_postcheck

    layout = _layout(tmp_path, coverage="R2 -> proofs/02.sh\nzzz|yyy\n")
    closure = {
        "reason": "blocked",
        "blocking_step": "O1:01_x.sh",
        "notes": ["blocked"],
        "backlog": [],
        "solution_key_divergence": {"requirement_id": "R1", "rationale": "missing on LHS"},
    }
    steps = _blocked_steps(blocking="O1:01_x.sh")
    res = run_g2_blocked_postcheck(layout, TAG, closure, steps)
    assert res.exit_code == 1
    assert "not on coverage.md LHS" in (res.failing_line or "")


def test_g2_o1_missing_coverage_exit_code_is_1_not_2(tmp_path: Path) -> None:
    from actl.guards.g2_closure import run_g2_blocked_postcheck

    layout = _layout(tmp_path)
    (layout.sprint_dir(TAG) / "oracle-001" / "coverage.md").unlink()
    closure = {
        "reason": "blocked",
        "blocking_step": "O1:01_x.sh",
        "notes": ["blocked"],
        "backlog": [],
        "solution_key_divergence": {"requirement_id": "R1", "rationale": "missing coverage"},
    }
    res = run_g2_blocked_postcheck(layout, TAG, closure, _blocked_steps(blocking="O1:01_x.sh"))
    assert res.exit_code == 1
    assert "coverage.md missing" in (res.failing_line or "")


def test_g2_o2_prefix_blocking_recognizes_aggregate_o2_exit_1(tmp_path: Path) -> None:
    from actl.guards.g2_closure import run_g2_blocked_postcheck

    layout = _layout(tmp_path)
    closure = {
        "reason": "blocked",
        "blocking_step": "O2:01_case.sh",
        "notes": ["blocked on O2 case"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    steps = [
        _sr("G3", 0),
        _sr("G4", 0),
        _sr("G5", 0),
        _sr("G6", 0),
        _sr("O2", 1),
    ]
    res = run_g2_blocked_postcheck(layout, TAG, closure, steps)
    assert res.exit_code == 0
    assert res.failing_line is None


# --- G3 ---


def _raw_entry(path: str, mode: str = "100644") -> bytes:
    return (
        b":100644 "
        + mode.encode()
        + b" "
        + b"0" * 40
        + b" "
        + b"1" * 40
        + b" M\x00"
        + path.encode()
        + b"\x00"
    )


def test_g3_diff_raw_invokes_git_with_capture_output_true(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from actl.guards import g3_scope as g3

    seen: dict[str, object] = {}

    class _Proc:
        stdout = b""

    def spy(*_a, **kwargs):
        seen["capture_output"] = kwargs.get("capture_output")
        return _Proc()

    monkeypatch.setattr(g3, "subprocess", types.SimpleNamespace(run=spy))
    g3._diff_raw_paths(tmp_path, "deadbeef")
    assert seen.get("capture_output") is True


def test_g3_not_raw_guard_does_not_drop_nul_prefixed_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from actl.guards import g3_scope as g3

    class _Proc:
        stdout = b"\x00" + _raw_entry("kept.txt")

    monkeypatch.setattr(g3, "subprocess", types.SimpleNamespace(run=lambda *a, **k: _Proc()))
    out = g3._diff_raw_paths(tmp_path, "deadbeef")
    assert out == [("M", "100644", "kept.txt")]


def test_g3_diff_raw_parser_starts_at_i_equals_0_not_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from actl.guards import g3_scope as g3

    class _Proc:
        stdout = _raw_entry("first.txt") + _raw_entry("second.txt")

    monkeypatch.setattr(g3, "subprocess", types.SimpleNamespace(run=lambda *a, **k: _Proc()))
    out = g3._diff_raw_paths(tmp_path, "deadbeef")
    assert [p for _s, _m, p in out] == ["first.txt", "second.txt"]


def test_g3_truncated_raw_meta_uses_ge_not_gt_to_avoid_indexerror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from actl.guards import g3_scope as g3

    class _Proc:
        stdout = b":100644 120000 " + b"a" * 40 + b" " + b"b" * 40 + b" T"

    monkeypatch.setattr(g3, "subprocess", types.SimpleNamespace(run=lambda *a, **k: _Proc()))
    assert g3._diff_raw_paths(tmp_path, "deadbeef") == []


def test_g3_disallowed_mode_duration_ms_uses_times_1000(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g3_scope as g3

    wt = tmp_path / "wt"
    sha = _init_repo(wt)
    (wt / "src").mkdir()
    (wt / "src" / "link").symlink_to("README")
    _commit_all(wt, "symlink")
    layout = _layout(tmp_path, base_sha=sha)
    _patch_mono(monkeypatch, g3)
    res = g3.run_g3(layout, TAG, wt)
    assert res.exit_code == 1
    assert "disallowed mode" in (res.failing_line or "")
    assert res.duration_ms == 1500


def test_g3_invalid_scope_ruleset_exit_code_is_1_not_2(tmp_path: Path) -> None:
    from actl.guards.g3_scope import run_g3

    wt = tmp_path / "wt"
    sha = _init_repo(wt)
    (wt / "src").mkdir()
    (wt / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    _commit_all(wt, "src")
    layout = _layout(tmp_path, base_sha=sha, scope="ALLOW: src/**\n")
    res = run_g3(layout, TAG, wt)
    assert res.exit_code == 1
    assert "src/app.py" in (res.failing_line or "")


def test_g3_allowed_success_duration_ms_uses_times_1000(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from actl.guards import g3_scope as g3

    wt = tmp_path / "wt"
    sha = _init_repo(wt)
    (wt / "src").mkdir()
    (wt / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    _commit_all(wt, "src")
    layout = _layout(tmp_path, base_sha=sha)
    _patch_mono(monkeypatch, g3)
    res = g3.run_g3(layout, TAG, wt)
    assert res.exit_code == 0
    assert res.failing_line is None
    assert res.duration_ms == 1500


def test_g3_frozen_path_duration_ms_uses_times_1000_not_disallowed_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from actl.guards import g3_scope as g3

    wt = tmp_path / "wt"
    sha = _init_repo(wt)
    (wt / "test").mkdir()
    (wt / "test" / "frozen.py").write_text("x = 1\n", encoding="utf-8")
    _commit_all(wt, "frozen")
    layout = _layout(tmp_path, base_sha=sha)
    _patch_mono(monkeypatch, g3)
    res = g3.run_g3(layout, TAG, wt)
    assert res.exit_code == 1
    assert "frozen" in (res.failing_line or "")
    assert "disallowed mode" not in (res.failing_line or "")
    assert res.duration_ms == 1500


# --- G4 ---


def test_g4_is_hollow_docstring_check_indexes_body0_not_body1() -> None:
    from actl.guards.g4_tests import _is_hollow

    fn = ast.parse("def test_k():\n    '''only docstring'''\n").body[0]
    assert _is_hollow(fn) is True


def test_g4_touched_test_py_uses_or_so_test_slash_prefix_is_enough(tmp_path: Path) -> None:
    from actl.guards.g4_tests import run_g4

    wt = tmp_path / "wt"
    _init_repo(wt)
    (wt / "test").mkdir()
    (wt / "test" / "test_keep.py").write_text("def test_ok():\n    assert 1 == 1\n", encoding="utf-8")
    _commit_all(wt, "add test")
    sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
    (wt / "test" / "test_keep.py").unlink()
    _commit_all(wt, "delete test")
    layout = _layout(
        tmp_path,
        base_sha=sha,
        scope="ALLOW: test/test_keep.py\nFROZEN: test/**\n",
    )
    res = run_g4(layout, TAG, wt)
    assert res.exit_code == 1
    assert "deleted or missing" in (res.failing_line or "")


def test_g4_syntax_error_duration_ms_uses_times_1000(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g4_tests as g4

    wt = tmp_path / "wt"
    sha = _init_repo(wt)
    (wt / "test").mkdir()
    (wt / "test" / "test_bad.py").write_text("def test_ok(:\n", encoding="utf-8")
    _commit_all(wt, "syntax")
    layout = _layout(
        tmp_path,
        base_sha=sha,
        scope="ALLOW: test/test_bad.py\nFROZEN: test/**\n",
    )
    _patch_mono(monkeypatch, g4)
    res = g4.run_g4(layout, TAG, wt)
    assert res.exit_code == 1
    assert "syntax error" in (res.failing_line or "")
    assert res.duration_ms == 1500


def test_g4_test_count_decrease_duration_ms_uses_times_1000(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from actl.guards import g4_tests as g4

    wt = tmp_path / "wt"
    sha = _init_repo(wt)
    (wt / "test").mkdir()
    (wt / "test" / "test_n.py").write_text(
        "def test_a():\n    assert 1 == 1\n\ndef test_b():\n    assert 2 == 2\n",
        encoding="utf-8",
    )
    _commit_all(wt, "two tests")
    sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
    (wt / "test" / "test_n.py").write_text("def test_a():\n    assert 1 == 1\n", encoding="utf-8")
    _commit_all(wt, "drop one")
    layout = _layout(
        tmp_path,
        base_sha=sha,
        scope="ALLOW: test/test_n.py\nFROZEN: test/**\n",
    )
    _patch_mono(monkeypatch, g4)
    res = g4.run_g4(layout, TAG, wt)
    assert res.exit_code == 1
    assert "count decreased" in (res.failing_line or "")
    assert res.duration_ms == 1500


# --- G5 ---


def test_g5_repo_root_uses_parent_when_path_name_equals_src(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    from actl.guards import g5_secrets as g5

    root = tmp_path / "probe-root"
    src = root / "src"
    src.mkdir(parents=True)
    (root / "config").mkdir()
    (root / "config" / "secrets.toml").write_text("[[rules]]\n", encoding="utf-8")
    monkeypatch.setattr(sys, "path", list(sys.path) + [str(src)])
    assert g5._repo_root() == root.resolve()


def test_g5_relaxed_toml_repairs_invalid_basic_string_escape() -> None:
    from actl.guards.g5_secrets import _loads_toml_relaxed

    assert _loads_toml_relaxed('x = "a\\qb"\n') == {"x": "a\\qb"}


def test_g5_relaxed_toml_escape_handler_first_and_not_or() -> None:
    from actl.guards.g5_secrets import _loads_toml_relaxed

    assert _loads_toml_relaxed('k = "foo\\zbar"\n') == {"k": "foo\\zbar"}


def test_g5_relaxed_toml_backslash_scan_uses_eq_not_ne_on_two_invalid_escapes() -> None:
    from actl.guards.g5_secrets import _loads_toml_relaxed

    assert _loads_toml_relaxed('x = "a\\qb"\n y = "d\\ze"\n') == {"x": "a\\qb", "y": "d\\ze"}


def test_g5_relaxed_toml_j_decrement_by_1_not_2_keeps_escaped_slash_and_invalid() -> None:
    from actl.guards.g5_secrets import _loads_toml_relaxed

    assert _loads_toml_relaxed('x = "a\\\\"\ny = "d\\ze"\n') == {"x": "a\\", "y": "d\\ze"}


def test_g5_secret_hit_source_uses_path_or_diff_placeholder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from actl.guards import g5_secrets as g5

    wt = tmp_path / "wt"
    sha = _init_repo(wt)
    (wt / "src").mkdir()
    (wt / "src" / "leak.py").write_text(f"k = '{AWS}'\n", encoding="utf-8")
    _commit_all(wt, "leak")
    layout = _layout(tmp_path, base_sha=sha)
    monkeypatch.setattr(g5, "load_secrets_config", lambda *a, **k: g5._loads_toml_relaxed(
        Path(__file__).resolve().parents[2].joinpath("config", "secrets.toml").read_text(encoding="utf-8")
    ))
    res = g5.run_g5(layout, TAG, wt)
    assert res.exit_code == 1
    assert "src/leak.py" in (res.failing_line or "")
    assert "<diff>" not in (res.failing_line or "")


def test_g5_scans_closure_backlog_via_or_empty_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from actl.guards import g5_secrets as g5

    wt = tmp_path / "wt"
    sha = _init_repo(wt)
    layout = _layout(tmp_path, base_sha=sha)
    monkeypatch.setattr(g5, "load_secrets_config", lambda *a, **k: g5._loads_toml_relaxed(
        Path(__file__).resolve().parents[2].joinpath("config", "secrets.toml").read_text(encoding="utf-8")
    ))
    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": [],
        "backlog": [AWS],
        "solution_key_divergence": None,
    }
    res = g5.run_g5(layout, TAG, wt, closure=closure)
    assert res.exit_code == 1
    assert "closure.backlog" in (res.failing_line or "")
