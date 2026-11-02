# Authored-by: Grok (Cursor Auto), T1 R9, Reviewed-by: pending (independent GPT/Claude review required)
"""T1 R9 shard b: killing tests for g6_forbidden / session / stage survivors."""
from __future__ import annotations

import ast
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from actl.guards import g6_forbidden as g6mod
from actl.guards.g6_forbidden import _ast_match_rule, _repo_root, run_g6
from actl.hashing import canonical_json
from actl.layout import Layout
from actl.session import compute_wait_timeout, scan_tripwires, start_session, wait_session
from actl.stage import cleanup_stage, stage_oracle_proofs

TAG = "2026-11-02_s0gap8b"
GIT_ENV = {
    "PATH": "/usr/bin:/bin",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "t@example.test",
    "GIT_AUTHOR_DATE": "2026-11-02T00:00:00+0000",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "t@example.test",
    "GIT_COMMITTER_DATE": "2026-11-02T00:00:00+0000",
}


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd), "-c", "core.hooksPath=/dev/null", *args],
        env=GIT_ENV,
        check=True,
        capture_output=True,
    )


def _init_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], env=GIT_ENV, check=True, capture_output=True)
    _git(path, "config", "user.name", "Test")
    _git(path, "config", "user.email", "t@example.test")
    _git(path, "config", "commit.gpgsign", "false")
    (path / "README").write_text("base\n", encoding="utf-8")
    _git(path, "add", "README")
    _git(path, "commit", "-q", "-m", "init")


def _tmux_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}" if name == "tmux" else None)


# --- g6_forbidden._repo_root ---


def test_repo_root_skips_empty_sys_path_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "config").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", [""])
    fallback = Path(g6mod.__file__).resolve().parents[3]
    # Empty entries must be skipped; otherwise cwd (which has config/) wins.
    assert _repo_root() == fallback
    assert fallback != tmp_path.resolve()


def test_repo_root_uses_parent_when_sys_path_entry_is_named_src(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (tmp_path / "config").mkdir()
    monkeypatch.setattr(sys, "path", [str(src)])
    assert _repo_root() == tmp_path.resolve()


# --- g6_forbidden._ast_match_rule ---


def test_ast_match_rule_f002_accepts_os_exec_prefix_beyond_named_targets() -> None:
    assert _ast_match_rule("os.execxyz", "F002") is True
    assert _ast_match_rule("os.execxyz", "F001") is False


# --- g6_forbidden.run_g6 lineno span `end or lineno` ---


def test_run_g6_ast_call_with_missing_end_lineno_still_flags_aliased_os_system(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Import is on the base revision so the added line is only `system("ls")`,
    # which misses F002 regex but still matches AST via the import alias.
    graph = tmp_path / "graph"
    wt = tmp_path / "wt"
    layout = Layout(graph)
    layout.ensure_sprint_tree(TAG)
    _init_repo(wt)
    src = wt / "src"
    src.mkdir()
    (src / "mod.py").write_text("from os import system\n", encoding="utf-8")
    _git(wt, "add", "src/mod.py")
    _git(wt, "commit", "-q", "-m", "import only")
    base_sha = subprocess.check_output(
        ["git", "-C", str(wt), "rev-parse", "HEAD"], env=GIT_ENV, text=True
    ).strip()
    (src / "mod.py").write_text("from os import system\nsystem('ls')\n", encoding="utf-8")
    _git(wt, "add", "src/mod.py")
    _git(wt, "commit", "-q", "-m", "add call")
    sprint = layout.sprint_dir(TAG)
    (sprint / "scope.txt").write_text("ALLOW: src/**\n", encoding="utf-8")
    (sprint / "contract-001.json").write_text(
        json.dumps({"base_sha": base_sha, "scope": {"path": "scope.txt"}}),
        encoding="utf-8",
    )
    state = {
        "active_contract": "contract-001.json",
        "repo": "target-repo",
        "sprint_tag": TAG,
        "seq": 1,
        "run_id": "run-gap8b000001",
        "epoch": 1,
        "status": "running",
        "active_stage": "implementer",
        "active_spec": None,
        "active_solution_key": None,
        "active_oracle_draft": None,
        "active_oracle": None,
        "attempts": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "closures_submitted": 0,
        "hard_caps_tripped": 0,
        "grants": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "tmux_sessions": [],
    }
    layout.state_file(TAG).write_bytes(canonical_json(state) + b"\n")

    real_walk = ast.walk

    def walk_none_end(tree):
        for node in real_walk(tree):
            if isinstance(node, ast.Call):
                node.end_lineno = None
            yield node

    monkeypatch.setattr("actl.guards.g6_forbidden.ast.walk", walk_none_end)
    result = run_g6(layout, TAG, wt)
    assert result.exit_code == 1
    assert result.failing_line is not None and "F002" in result.failing_line


# --- session.compute_wait_timeout ---


def test_compute_wait_timeout_reads_implementer_wall_clock_when_hard_cap_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ATOOLS_KILL_GRACE", raising=False)
    got = compute_wait_timeout({"hard_cap": {"implementer": {"wall_clock": "10s"}}})
    assert got == 43  # 10 + default grace 3 + 30


# --- session.start_session ---


def test_start_session_rejects_instruction_json_size_equal_to_100000(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    instruction = "a" * 99998
    assert len(json.dumps(instruction)) == 100000
    monkeypatch.setattr("actl.session.shutil.which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(
        "actl.session.subprocess.run",
        lambda *a, **k: subprocess.CompletedProcess(a[0], 0, stdout="", stderr=""),
    )
    with pytest.raises(ValueError, match="100000"):
        start_session("impl-gap8-001", tmp_path, instruction)


def test_start_session_passes_capture_output_true_to_subprocess(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def fake_run(*args, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(args[0], 0, stdout="", stderr="")

    monkeypatch.setattr("actl.session.shutil.which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr("actl.session.subprocess.run", fake_run)
    rc = start_session("impl-gap8-001", tmp_path, "implement the feature")
    assert rc == 0
    assert seen.get("capture_output") is True


# --- session.wait_session ---


def test_wait_session_none_timeout_uses_2700_seconds_on_fake_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    _tmux_ok(monkeypatch)
    n = {"i": 0}

    def fake_mono() -> float:
        n["i"] += 1
        if n["i"] == 1:
            return 0.0
        return 2700.5

    monkeypatch.setattr("actl.session.time.monotonic", fake_mono)
    monkeypatch.setattr("actl.session.time.sleep", lambda _s: None)
    monkeypatch.setattr("router.process.list_active_tmux_sessions", lambda: {})
    monkeypatch.setattr("router.process.kill_session", lambda _n: 0)
    monkeypatch.setattr("router.process.read_exit_code", lambda _n: 0)
    monkeypatch.setattr("router.process.get_log_path", lambda _n: Path("/no-such-log"))
    res = wait_session("impl-gap8-001", timeout_s=None, poll_interval_s=0.01)
    # 2700.5s elapsed with timeout_s=None uses the 2700s default -> watchdog else-branch.
    assert res["hard_cap"] is True


def test_wait_session_breaks_when_session_name_is_not_in_active(monkeypatch: pytest.MonkeyPatch) -> None:
    _tmux_ok(monkeypatch)
    monkeypatch.setattr("router.process.list_active_tmux_sessions", lambda: {})
    monkeypatch.setattr("router.process.read_exit_code", lambda _n: 0)
    monkeypatch.setattr("router.process.get_log_path", lambda _n: Path("/no-such-log"))
    monkeypatch.setattr("actl.session.time.sleep", lambda _s: None)
    res = wait_session("impl-gap8-001", timeout_s=2, poll_interval_s=0.01)
    assert res["hard_cap"] is False
    assert res["lost"] is False
    assert res["exit_code"] == 0


def test_wait_session_marks_hard_cap_for_exit_code_137(monkeypatch: pytest.MonkeyPatch) -> None:
    _tmux_ok(monkeypatch)
    monkeypatch.setattr("router.process.list_active_tmux_sessions", lambda: {})
    monkeypatch.setattr("router.process.read_exit_code", lambda _n: 137)
    monkeypatch.setattr("router.process.get_log_path", lambda _n: Path("/no-such-log"))
    monkeypatch.setattr("actl.session.time.sleep", lambda _s: None)
    res = wait_session("impl-gap8-001", timeout_s=2, poll_interval_s=0.01)
    assert res["exit_code"] == 137
    assert res["hard_cap"] is True
    assert res["lost"] is False


# --- session.scan_tripwires ---


def test_scan_tripwires_transcript_line_numbers_are_one_based(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = tmp_path / "graph"
    layout = Layout(graph)
    layout.ensure_sprint_tree(TAG)
    cursor_home = tmp_path / "cursor"
    cursor_home.mkdir()
    (cursor_home / "t.jsonl").write_text("records/gap8-unique-oracle-path\n", encoding="utf-8")
    monkeypatch.setenv("ATOOLS_CURSOR_HOME", str(cursor_home))
    hits = scan_tripwires(layout, TAG, 1, log_path=tmp_path / "missing.log")
    transcript = [h for h in hits if h["source"] == "transcript"]
    assert transcript, hits
    assert transcript[0]["line_no"] == 1
    assert transcript[0]["pattern"] == "records/"


# --- stage_oracle_proofs modes and rmtree ---


def test_stage_oracle_proofs_ignore_errors_lets_mkdir_run_when_leftover_is_a_file(
    tmp_path: Path,
) -> None:
    worktree = tmp_path / "wt"
    worktree.mkdir()
    oracle = tmp_path / "oracle"
    oracle.mkdir()
    leftover = worktree.parent / f"{worktree.name}.oracle-stage"
    leftover.write_text("not-a-directory", encoding="utf-8")
    with pytest.raises(FileExistsError):
        stage_oracle_proofs(oracle, worktree)


def test_stage_oracle_proofs_sets_stage_dir_mode_0750(tmp_path: Path) -> None:
    worktree = tmp_path / "wt"
    worktree.mkdir()
    oracle = tmp_path / "oracle"
    oracle.mkdir()
    stage_dir = stage_oracle_proofs(oracle, worktree)
    assert stat.S_IMODE(os.stat(stage_dir).st_mode) == 0o750


def test_stage_oracle_proofs_sets_proofs_dir_mode_0750(tmp_path: Path) -> None:
    worktree = tmp_path / "wt"
    worktree.mkdir()
    oracle = tmp_path / "oracle"
    oracle.mkdir()
    stage_dir = stage_oracle_proofs(oracle, worktree)
    assert stat.S_IMODE(os.stat(stage_dir / "proofs").st_mode) == 0o750


def test_stage_oracle_proofs_sets_copied_proof_script_mode_0550(tmp_path: Path) -> None:
    worktree = tmp_path / "wt"
    worktree.mkdir()
    oracle = tmp_path / "oracle"
    proofs = oracle / "proofs"
    proofs.mkdir(parents=True)
    script = proofs / "01_public.sh"
    script.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    stage_dir = stage_oracle_proofs(oracle, worktree)
    dest = stage_dir / "proofs" / "01_public.sh"
    assert dest.is_file()
    assert stat.S_IMODE(os.stat(dest).st_mode) == 0o550


def test_stage_oracle_proofs_sets_copied_probe_mode_0550(tmp_path: Path) -> None:
    worktree = tmp_path / "wt"
    worktree.mkdir()
    oracle = tmp_path / "oracle"
    oracle.mkdir()
    (oracle / "probe.sh").write_text("#!/bin/sh\necho probe\n", encoding="utf-8")
    stage_dir = stage_oracle_proofs(oracle, worktree)
    dest = stage_dir / "probe.sh"
    assert dest.is_file()
    assert stat.S_IMODE(os.stat(dest).st_mode) == 0o550


def test_cleanup_stage_removes_stage_dir_when_not_none(tmp_path: Path) -> None:
    stage_dir = tmp_path / "stage"
    stage_dir.mkdir()
    (stage_dir / "f").write_text("x", encoding="utf-8")
    cleanup_stage(stage_dir)
    assert not stage_dir.exists()


def test_cleanup_stage_removes_extra_dirs_when_not_none(tmp_path: Path) -> None:
    extra = tmp_path / "home"
    extra.mkdir()
    (extra / "f").write_text("x", encoding="utf-8")
    cleanup_stage(None, extra)
    assert not extra.exists()
