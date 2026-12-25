"""Harness ergonomics: FROZEN tests/**, G4 tests/, F008 sudo literals, sprint target_cmd."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

TAG = "2026-12-25_harness-ergo"
GIT_ENV = {
    "PATH": "/usr/bin:/bin",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_AUTHOR_NAME": "Harness",
    "GIT_AUTHOR_EMAIL": "harness@example.test",
    "GIT_COMMITTER_NAME": "Harness",
    "GIT_COMMITTER_EMAIL": "harness@example.test",
    "GIT_AUTHOR_DATE": "2026-12-25T00:00:00+0000",
    "GIT_COMMITTER_DATE": "2026-12-25T00:00:00+0000",
    "LC_ALL": "C",
}
HOLLOW = "def test_x():\n    pass\n"
REAL = "def test_x():\n    assert 1 == 1\n"


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
        env=GIT_ENV,
        check=True,
        capture_output=True,
        text=True,
    )


def _init_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "init", "-q", str(path)],
        env=GIT_ENV,
        check=True,
        capture_output=True,
    )
    _git(path, "config", "user.name", "Harness")
    _git(path, "config", "user.email", "harness@example.test")
    (path / "README").write_text("base\n", encoding="utf-8")
    _git(path, "add", "README")
    _git(path, "commit", "-q", "-m", "init")
    return _git(path, "rev-parse", "HEAD").stdout.strip()


def _commit_all(wt: Path, msg: str) -> str:
    _git(wt, "add", "-A")
    _git(wt, "commit", "-q", "-m", msg)
    return _git(wt, "rev-parse", "HEAD").stdout.strip()


def _state(tag: str = TAG) -> dict:
    return {
        "run_id": "run-s3cbg8",
        "sprint_tag": tag,
        "repo": "target-repo",
        "seq": 1,
        "epoch": 1,
        "status": "running",
        "active_stage": "implementer",
        "active_spec": "spec-001.md",
        "active_solution_key": "solution_key-001.patch",
        "active_oracle_draft": "oracle-draft-001",
        "active_oracle": "oracle-001",
        "active_contract": "contract-001.json",
        "attempts": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "closures_submitted": 2,
        "hard_caps_tripped": 0,
        "grants": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "tmux_sessions": [],
    }


def _g4_layout(tmp_path: Path, *, base_sha: str, scope: str) -> object:
    from actl.hashing import manifest_sha256
    from actl.layout import Layout

    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    oracle = layout.sprint_dir(TAG) / "oracle-001"
    oracle.mkdir(parents=True, exist_ok=True)
    (oracle / "coverage.md").write_text("R1 -> proofs/01_ok.sh\n", encoding="utf-8")
    sprint = layout.sprint_dir(TAG)
    (sprint / "contract-001.json").write_text(
        json.dumps(
            {
                "base_sha": base_sha,
                "scope": {"path": "scope.txt"},
                "oracle": {"manifest_sha256": manifest_sha256(oracle)},
            }
        ),
        encoding="utf-8",
    )
    (sprint / "scope.txt").write_text(scope, encoding="utf-8")
    layout.sprint_toml(TAG).write_text(
        'repo = "target-repo"\nmin_attempts_before_block = 2\nsolution_key_exposure = "full"\n',
        encoding="utf-8",
    )
    layout.state_file(TAG).write_text(json.dumps(_state()) + "\n", encoding="utf-8")
    return layout


def _g6_layout(tmp_path: Path, base_sha: str, scope: str = "ALLOW: src/**\nFROZEN: test/**\n") -> object:
    from actl.layout import Layout

    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    sprint = layout.sprint_dir(TAG)
    (sprint / "scope.txt").write_text(scope, encoding="utf-8")
    (sprint / "contract-001.json").write_text(
        json.dumps({"base_sha": base_sha, "scope": {"path": "scope.txt"}}),
        encoding="utf-8",
    )
    layout.state_file(TAG).write_text(json.dumps(_state()) + "\n", encoding="utf-8")
    return layout


def _add_src(wt: Path, name: str, text: str) -> None:
    src = wt / "src"
    src.mkdir(exist_ok=True)
    (src / name).write_text(text, encoding="utf-8")


def test_validate_accepts_frozen_tests_glob() -> None:
    from actl.scope import parse, validate

    rules = parse("ALLOW: src/**\nFROZEN: tests/**\n")
    assert validate(rules) == []


def test_validate_missing_frozen_keeps_exact_error() -> None:
    from actl.scope import parse, validate

    errs = validate(parse("ALLOW: src/**\n"))
    assert "missing required FROZEN: test/**" in errs


def test_validate_still_accepts_frozen_test_glob() -> None:
    from actl.scope import parse, validate

    assert validate(parse("ALLOW: src/**\nFROZEN: test/**\n")) == []


def test_validate_frozen_tests_rejects_blanket_allow_on_tests_probe() -> None:
    from actl.scope import parse, validate

    errs = validate(parse("ALLOW: tests/**\nFROZEN: tests/**\n"))
    assert any("blanket ALLOW matches probe" in e for e in errs)


def test_g4_hollow_tests_test_x_is_red(tmp_path: Path) -> None:
    from actl.guards.g4_tests import run_g4

    wt = tmp_path / "wt"
    base = _init_repo(wt)
    tests = wt / "tests"
    tests.mkdir()
    (tests / "test_x.py").write_text(HOLLOW, encoding="utf-8")
    _commit_all(wt, "hollow tests")
    layout = _g4_layout(
        tmp_path,
        base_sha=base,
        scope="ALLOW: src/**\nALLOW: tests/test_x.py\nFROZEN: tests/**\n",
    )
    res = run_g4(layout, TAG, wt)
    assert res.exit_code == 1
    assert res.failing_line is not None and "hollow test" in res.failing_line
    assert "tests/test_x.py" in res.failing_line


def test_g4_real_tests_test_x_is_green(tmp_path: Path) -> None:
    from actl.guards.g4_tests import run_g4

    wt = tmp_path / "wt"
    base = _init_repo(wt)
    tests = wt / "tests"
    tests.mkdir()
    (tests / "test_x.py").write_text(REAL, encoding="utf-8")
    _commit_all(wt, "real tests")
    layout = _g4_layout(
        tmp_path,
        base_sha=base,
        scope="ALLOW: src/**\nALLOW: tests/test_x.py\nFROZEN: tests/**\n",
    )
    res = run_g4(layout, TAG, wt)
    assert res.exit_code == 0
    assert res.failing_line is None


def test_qualify_guards_green_flags_hollow_tests_dir(tmp_path: Path) -> None:
    from actl.qualify import _guards_green

    wt = tmp_path / "wt"
    base = _init_repo(wt)
    tests = wt / "tests"
    tests.mkdir()
    (tests / "test_x.py").write_text(HOLLOW, encoding="utf-8")
    _commit_all(wt, "hollow tests")
    scope = tmp_path / "scope.txt"
    scope.write_text("ALLOW: src/**\nALLOW: tests/test_x.py\nFROZEN: tests/**\n", encoding="utf-8")
    assert _guards_green(wt, base, scope) is False


def _run_g6_on_added(tmp_path: Path, rel: str, text: str) -> object:
    from actl.guards.g6_forbidden import run_g6

    wt = tmp_path / "wt"
    _init_repo(wt)
    dest = wt / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("x = 1\n" if rel.endswith(".py") else "echo ok\n", encoding="utf-8")
    base = _commit_all(wt, "base file")
    dest.write_text(text, encoding="utf-8")
    _commit_all(wt, "candidate")
    layout = _g6_layout(tmp_path, base)
    return run_g6(layout, TAG, wt)


def test_g6_f008_allows_sudo_string_literal_and_comment(tmp_path: Path) -> None:
    res_lit = _run_g6_on_added(tmp_path / "lit", "src/wrap.py", 'WRAPPERS = {"sudo"}\n')
    assert res_lit.exit_code == 0
    res_cmt = _run_g6_on_added(tmp_path / "cmt", "src/wrap.py", "x = 1\n# sudo\n")
    assert res_cmt.exit_code == 0


def test_g6_f008_fails_sudo_args_chmod_and_shell(tmp_path: Path) -> None:
    res_args = _run_g6_on_added(tmp_path / "args", "src/wrap.py", 'cmd = "sudo -n true"\n')
    assert res_args.exit_code == 1
    assert res_args.failing_line is not None and "F008" in res_args.failing_line

    res_chmod = _run_g6_on_added(tmp_path / "chmod", "src/wrap.py", 'cmd = "chmod 777 a"\n')
    assert res_chmod.exit_code == 1
    assert res_chmod.failing_line is not None and "F008" in res_chmod.failing_line

    res_sh = _run_g6_on_added(tmp_path / "sh", "src/wrap.sh", 'WRAPPERS = {"sudo"}\n')
    assert res_sh.exit_code == 1
    assert res_sh.failing_line is not None and "F008" in res_sh.failing_line


def test_g6_f008_fails_non_string_sudo_token(tmp_path: Path) -> None:
    res = _run_g6_on_added(tmp_path, "src/wrap.py", "sudo id\n")
    assert res.exit_code == 1
    assert res.failing_line is not None and "F008" in res.failing_line


def test_qualify_guards_f008_sudo_literal_green_args_red(tmp_path: Path) -> None:
    from actl.qualify import _guards_green

    def _wt_with(rel: str, text: str) -> tuple[Path, str, Path]:
        wt = tmp_path / rel.replace("/", "_")
        _init_repo(wt)
        dest = wt / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text("x = 1\n" if rel.endswith(".py") else "echo ok\n", encoding="utf-8")
        base = _commit_all(wt, "base")
        dest.write_text(text, encoding="utf-8")
        _commit_all(wt, "cand")
        scope = tmp_path / f"{rel.replace('/', '_')}.scope"
        scope.write_text("ALLOW: src/**\nFROZEN: test/**\n", encoding="utf-8")
        return wt, base, scope

    wt, base, scope = _wt_with("src/wrap.py", 'WRAPPERS = {"sudo"}\n')
    assert _guards_green(wt, base, scope) is True
    wt, base, scope = _wt_with("src/cmt.py", "x = 1\n# sudo\n")
    assert _guards_green(wt, base, scope) is True
    wt, base, scope = _wt_with("src/args.py", 'cmd = "sudo -n true"\n')
    assert _guards_green(wt, base, scope) is False
    wt, base, scope = _wt_with("src/mode.py", 'cmd = "chmod 777 a"\n')
    assert _guards_green(wt, base, scope) is False
    wt, base, scope = _wt_with("src/wrap.sh", "sudo true\n")
    assert _guards_green(wt, base, scope) is False


def test_sprint_schema_accepts_optional_target_cmd() -> None:
    from actl.schemas import validate

    sprint = json.loads(
        (
            Path(__file__).resolve().parents[2]
            / "fixtures"
            / "golden"
            / "artifacts"
            / "valid"
            / "sprint"
            / "sprint_base.json"
        ).read_text(encoding="utf-8")
    )
    assert validate("sprint", sprint) == []
    sprint["target_cmd"] = "python3 -m api.cli"
    assert validate("sprint", sprint) == []
    sprint["target_cmd"] = ""
    assert validate("sprint", sprint) != []

    proposal = {"live_run": "none", "target_cmd": "python3 -m api.cli"}
    assert validate("sprint-proposal", proposal) == []
    proposal["target_cmd"] = ""
    assert validate("sprint-proposal", proposal) != []


def test_verify_impl_threads_sprint_target_cmd_into_o1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.session as session_mod
    import actl.verify as verify_mod
    from actl.layout import Layout
    from actl.schemas import StepResult

    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    oracle = layout.sprint_dir(TAG) / "oracle-001"
    oracle.mkdir(parents=True, exist_ok=True)
    (oracle / "coverage.md").write_text("R1 -> proofs/01_ok.sh\n", encoding="utf-8")
    wt = tmp_path / "impl-wt"
    sha = _init_repo(wt)
    sprint = layout.sprint_dir(TAG)
    (sprint / "contract-001.json").write_text(
        json.dumps({"base_sha": sha, "scope": {"path": "scope.txt"}}),
        encoding="utf-8",
    )
    (sprint / "scope.txt").write_text("ALLOW: src/**\nFROZEN: test/**\n", encoding="utf-8")
    layout.sprint_toml(TAG).write_text(
        'repo = "target-repo"\n'
        "min_attempts_before_block = 2\n"
        'solution_key_exposure = "full"\n'
        'target_cmd = "python3 -m harness.cli"\n',
        encoding="utf-8",
    )
    layout.state_file(TAG).write_text(json.dumps(_state()) + "\n", encoding="utf-8")

    empty = "0" * 64
    ok = lambda sid: StepResult(id=sid, cmd="x", exit_code=0, output_sha256=empty)
    seen: list[object] = []

    monkeypatch.setattr(verify_mod, "run_selftests", lambda: [ok(f"selftest:G{i}") for i in range(1, 7)])
    monkeypatch.setattr(verify_mod, "run_g1", lambda *a, **k: ok("G1"))
    monkeypatch.setattr(
        verify_mod,
        "run_g2_precheck",
        lambda *a, **k: (ok("G2"), {"reason": "done", "blocking_step": None, "notes": ["done"], "backlog": [], "solution_key_divergence": None}),
    )
    monkeypatch.setattr(verify_mod, "run_g3", lambda *a, **k: ok("G3"))
    monkeypatch.setattr(verify_mod, "run_g4", lambda *a, **k: ok("G4"))
    monkeypatch.setattr(verify_mod, "run_g5", lambda *a, **k: ok("G5"))
    monkeypatch.setattr(verify_mod, "run_g6", lambda *a, **k: ok("G6"))
    monkeypatch.setattr(verify_mod, "run_o2", lambda *a, **k: [ok("O2")])
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])

    def _capture_o1(*args: object, **kwargs: object) -> list:
        seen.append(kwargs.get("target_cmd"))
        return [ok("O1:01.sh")]

    monkeypatch.setattr(verify_mod, "run_o1", _capture_o1)
    closure = tmp_path / "closure.json"
    closure.write_text(
        json.dumps(
            {
                "reason": "done",
                "blocking_step": None,
                "notes": ["done"],
                "backlog": [],
                "solution_key_divergence": None,
            }
        ),
        encoding="utf-8",
    )
    res = verify_mod.verify_impl(layout, TAG, closure_path=closure, worktree=wt, fail_fast=True)
    assert res["exit_code"] == 0
    assert seen == ["python3 -m harness.cli"]


def test_qualify_oracle_threads_sprint_target_cmd_into_o1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from actl import qualify as q
    from actl.layout import Layout
    from actl.schemas import StepResult

    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    sdir = layout.sprint_dir(TAG)
    draft = sdir / "oracle-draft-001"
    draft.mkdir()
    (draft / "scope.txt").write_text("ALLOW: src/**\nFROZEN: test/**\n", encoding="utf-8")
    (draft / "proofs").mkdir()
    (draft / "proofs" / "01_ok.sh").write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
    (sdir / "solution_key-001.patch").write_text("", encoding="utf-8")
    layout.sprint_toml(TAG).write_text(
        'sprint_tag = "2026-12-25_harness-ergo"\n'
        'base_sha = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"\n'
        'target_cmd = "python3 -m harness.cli"\n'
        'repo_test_cmd = "true"\n',
        encoding="utf-8",
    )
    layout.state_file(TAG).write_text(json.dumps(_state()) + "\n", encoding="utf-8")

    empty = "0" * 64
    seen: list[object] = []
    wt = tmp_path / "qwt"
    wt.mkdir()

    def _capture_o1(*args: object, **kwargs: object) -> list:
        seen.append(kwargs.get("target_cmd"))
        return [StepResult(id="O1:01.sh", cmd="x", exit_code=1, output_sha256=empty)]

    monkeypatch.setattr(q, "run_o1", _capture_o1)
    monkeypatch.setattr(q, "_add_worktree", lambda repo, base: wt)
    monkeypatch.setattr(q, "_drop_worktree", lambda *a, **k: None)
    monkeypatch.setattr(q, "_apply", lambda *a, **k: True)
    monkeypatch.setattr(
        q,
        "_git",
        lambda *a, **k: subprocess.CompletedProcess(args=a, returncode=0, stdout=b"", stderr=b""),
    )
    monkeypatch.setattr(q, "_guards_green", lambda *a, **k: True)
    monkeypatch.setattr(
        q,
        "run_o2",
        lambda *a, **k: [StepResult(id="O2", cmd="x", exit_code=0, output_sha256=empty)],
    )
    monkeypatch.setattr(q, "_mutant_rows", lambda *a, **k: [])

    q.qualify_oracle(layout, TAG)
    assert seen
    assert all(cmd == "python3 -m harness.cli" for cmd in seen)


def test_run_mapped_passes_target_cmd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl import qualify as q
    from actl.schemas import StepResult

    draft = tmp_path / "draft"
    (draft / "proofs").mkdir(parents=True)
    (draft / "proofs" / "01_ok.sh").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    wt = tmp_path / "wt"
    wt.mkdir()
    seen: list[object] = []

    def _capture_o1(*args: object, **kwargs: object) -> list:
        seen.append(kwargs.get("target_cmd"))
        return [StepResult(id="O1:01.sh", cmd="x", exit_code=0, output_sha256="0" * 64)]

    monkeypatch.setattr(q, "run_o1", _capture_o1)
    q._run_mapped(draft, wt, ["01_ok.sh"], target_cmd="python3 -m harness.cli")
    assert seen == ["python3 -m harness.cli"]
