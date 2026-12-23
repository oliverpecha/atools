# Authored-by: Grok (Cursor Auto), T1 R11, Reviewed-by: pending
"""Killing tests for R11 wave-2 r1i (verify.py slices, parents[N], exit codes, timeouts)."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import types
from pathlib import Path

import pytest

TAG = "2026-11-02_gap9-r1i"
EMPTY_SHA = hashlib.sha256(b"").hexdigest()
_BLOB = (b"TAIL" * 800)  # 3200 bytes, longer than the 2000-byte output_tail window


def _mod_proxy(mod: object, **overrides: object) -> types.SimpleNamespace:
    payload = {k: v for k, v in vars(mod).items() if not k.startswith("__")}
    payload.update(overrides)
    return types.SimpleNamespace(**payload)


def _ok_step(sid: str, code: int = 0) -> object:
    from actl.schemas import StepResult

    return StepResult(id=sid, cmd="x", exit_code=code, output_sha256=EMPTY_SHA)


class _Proc:
    pid = 4242

    def __init__(self, out: bytes = b"ok\n", returncode: int = 0) -> None:
        self._out = out
        self.returncode = returncode

    def communicate(self, timeout: object = None) -> tuple[bytes, bytes]:
        return self._out, b""

    def kill(self) -> None:
        return None


def _install_proc(
    monkeypatch: pytest.MonkeyPatch,
    verify_mod: object,
    popen: object,
) -> None:
    monkeypatch.setattr(
        verify_mod,
        "subprocess",
        _mod_proxy(
            subprocess,
            Popen=popen,
        ),
    )
    monkeypatch.setattr(
        verify_mod,
        "os",
        _mod_proxy(os, killpg=lambda *a, **k: None),
    )


def _oracle_and_wt(tmp_path: Path) -> tuple[Path, Path]:
    oracle = tmp_path / "oracle"
    (oracle / "proofs").mkdir(parents=True)
    (oracle / "proofs" / "01.sh").write_text("#!/bin/bash\necho ok\n", encoding="utf-8")
    worktree = tmp_path / "wt"
    worktree.mkdir()
    return oracle, worktree


def _git_env() -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_AUTHOR_NAME": "Gap9",
        "GIT_AUTHOR_EMAIL": "gap9@example.test",
        "GIT_COMMITTER_NAME": "Gap9",
        "GIT_COMMITTER_EMAIL": "gap9@example.test",
        "GIT_AUTHOR_DATE": "2026-11-02T00:00:00+0000",
        "GIT_COMMITTER_DATE": "2026-11-02T00:00:00+0000",
        "LC_ALL": "C",
    }


def _init_git(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "init", "-q", str(path)],
        env=_git_env(),
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
            "config",
            "user.name",
            "Gap9",
        ],
        env=_git_env(),
        check=True,
        capture_output=True,
    )
    (path / "README").write_text("base\n", encoding="utf-8")
    subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "core.hooksPath=/dev/null",
            "add",
            "README",
        ],
        env=_git_env(),
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-q",
            "-m",
            "init",
        ],
        env=_git_env(),
        check=True,
        capture_output=True,
    )
    sha = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        env=_git_env(),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return sha


def _sprint(tmp_path: Path, *, closures: int = 2, base_sha: str = "0" * 40) -> tuple[object, Path]:
    from actl.layout import Layout

    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    oracle = layout.sprint_dir(TAG) / "oracle-001"
    oracle.mkdir(parents=True, exist_ok=True)
    (oracle / "coverage.md").write_text("R1 -> proofs/01_ok.sh\n", encoding="utf-8")
    contract = {
        "base_sha": base_sha,
        "scope": {"path": "scope.txt"},
        "oracle": {"manifest_sha256": "ab" * 32},
    }
    sprint = layout.sprint_dir(TAG)
    (sprint / "contract-001.json").write_text(json.dumps(contract), encoding="utf-8")
    (sprint / "scope.txt").write_text("ALLOW: src/**\nFROZEN: test/**\n", encoding="utf-8")
    layout.sprint_toml(TAG).write_text(
        'repo = "target-repo"\n'
        "min_attempts_before_block = 2\n"
        'solution_key_exposure = "full"\n',
        encoding="utf-8",
    )
    state = {
        "run_id": "run-gap9-r1i",
        "sprint_tag": TAG,
        "repo": "target-repo",
        "seq": 1,
        "epoch": 1,
        "status": "running",
        "active_stage": "implementer",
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
    wt = tmp_path / "impl-wt"
    sha = _init_git(wt)
    doc = json.loads((sprint / "contract-001.json").read_text(encoding="utf-8"))
    doc["base_sha"] = sha
    (sprint / "contract-001.json").write_text(json.dumps(doc), encoding="utf-8")
    return layout, wt


def _stub_green_pipeline(monkeypatch: pytest.MonkeyPatch, verify_mod: object, *, g2_closure: dict) -> None:
    monkeypatch.setattr(
        verify_mod,
        "run_selftests",
        lambda: [_ok_step(f"selftest:G{i}") for i in range(1, 7)],
    )
    monkeypatch.setattr(verify_mod, "run_g1", lambda *a, **k: _ok_step("G1"))

    def _g2(*a, **k):
        return _ok_step("G2"), dict(g2_closure)

    monkeypatch.setattr(verify_mod, "run_g2_precheck", _g2)
    monkeypatch.setattr(verify_mod, "run_g3", lambda *a, **k: _ok_step("G3"))
    monkeypatch.setattr(verify_mod, "run_g4", lambda *a, **k: _ok_step("G4"))
    monkeypatch.setattr(verify_mod, "run_g5", lambda *a, **k: _ok_step("G5"))
    monkeypatch.setattr(verify_mod, "run_g6", lambda *a, **k: _ok_step("G6"))
    monkeypatch.setattr(verify_mod, "run_o1", lambda *a, **k: [_ok_step("O1:01.sh")])
    monkeypatch.setattr(verify_mod, "run_o2", lambda *a, **k: [_ok_step("O2")])


def test_discover_repo_root_fallback_uses_parents_2(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import actl.verify as verify_mod

    real_path = verify_mod.Path

    class _NoOverlayPath(real_path):  # type: ignore[misc]
        def resolve(self, strict: bool = False):  # type: ignore[override]
            if real_path(str(self)).name in ("verify.py", "sanitization.py", "__init__.py"):
                return real_path(str(self)).resolve()
            raise OSError("skip sys.path overlay")

    monkeypatch.setattr(verify_mod, "Path", _NoOverlayPath)
    found = verify_mod._discover_repo_root()
    expected = real_path(verify_mod.__file__).resolve().parents[3]
    assert found == expected
    assert (found / "config" / "secrets.toml").is_file()
    results = verify_mod.run_selftests()
    assert all(r.exit_code == 0 for r in results)


def test_failing_line_from_output_uses_last_fail_line() -> None:
    from actl.verify import _failing_line_from_output, sanitize_failing_line

    raw = b"FAIL first unique marker AAA\nnoise\nFAIL last unique marker ZZZ\n"
    got = _failing_line_from_output(raw, "01.sh")
    assert got == sanitize_failing_line("FAIL last unique marker ZZZ")
    assert "ZZZ" in (got or "")
    assert "AAA" not in (got or "")


def test_run_o1_default_timeout_is_60s(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import actl.verify as verify_mod

    oracle, worktree = _oracle_and_wt(tmp_path)
    seen: list[object] = []

    class _TimeoutProc(_Proc):
        def communicate(self, timeout: object = None) -> tuple[bytes, bytes]:
            seen.append(timeout)
            raise subprocess.TimeoutExpired(cmd=["bash"], timeout=timeout or 0)

    _install_proc(monkeypatch, verify_mod, lambda *a, **k: _TimeoutProc())
    results = verify_mod.run_o1(oracle, worktree)
    assert seen[0] == 60
    assert results[0].exit_code == 124
    assert "timed out after 60s" in (results[0].failing_line or "")


def test_run_o1_timeout_drain_communicate_timeout_is_5(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    oracle, worktree = _oracle_and_wt(tmp_path)
    marker = b"O1_DRAIN_UNIQUE_PAYLOAD\n"

    class _DrainProc(_Proc):
        def __init__(self) -> None:
            super().__init__()
            self._n = 0

        def communicate(self, timeout: object = None) -> tuple[bytes, bytes]:
            self._n += 1
            if self._n == 1:
                raise subprocess.TimeoutExpired(cmd=["bash"], timeout=timeout or 0)
            if timeout == 5:
                raise subprocess.TimeoutExpired(cmd=["bash"], timeout=5)
            return marker, b""

    _install_proc(monkeypatch, verify_mod, lambda *a, **k: _DrainProc())
    results = verify_mod.run_o1(oracle, worktree)
    assert results[0].exit_code == 124
    assert results[0].output_sha256 == hashlib.sha256(b"").hexdigest()
    assert results[0].output_tail == ""


def test_run_o1_timeout_records_exit_code_124(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    oracle, worktree = _oracle_and_wt(tmp_path)

    class _TimeoutProc(_Proc):
        def communicate(self, timeout: object = None) -> tuple[bytes, bytes]:
            raise subprocess.TimeoutExpired(cmd=["bash"], timeout=timeout or 0)

    _install_proc(monkeypatch, verify_mod, lambda *a, **k: _TimeoutProc())
    results = verify_mod.run_o1(oracle, worktree, timeout_s=1)
    assert len(results) == 1
    assert results[0].exit_code == 124
    assert results[0].id == "O1:01.sh"


def test_run_o1_timeout_output_tail_last_2000_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    oracle, worktree = _oracle_and_wt(tmp_path)

    class _DrainProc(_Proc):
        def __init__(self) -> None:
            super().__init__()
            self._n = 0

        def communicate(self, timeout: object = None) -> tuple[bytes, bytes]:
            self._n += 1
            if self._n == 1:
                raise subprocess.TimeoutExpired(cmd=["bash"], timeout=timeout or 0)
            return _BLOB, b""

    _install_proc(monkeypatch, verify_mod, lambda *a, **k: _DrainProc())
    results = verify_mod.run_o1(oracle, worktree, timeout_s=1)
    want = _BLOB[-2000:].decode("utf-8", errors="replace")
    assert results[0].output_tail == want
    assert len(results[0].output_tail.encode("utf-8")) == 2000


def test_run_o1_spawn_oserror_exit_code_is_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    oracle, worktree = _oracle_and_wt(tmp_path)

    def _popen(*a, **k):
        raise FileNotFoundError("bash")

    _install_proc(monkeypatch, verify_mod, _popen)
    results = verify_mod.run_o1(oracle, worktree)
    assert len(results) == 1
    assert results[0].exit_code == 1
    assert results[0].id == "O1:01.sh"


def test_run_o1_success_output_tail_last_2000_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    oracle, worktree = _oracle_and_wt(tmp_path)
    _install_proc(monkeypatch, verify_mod, lambda *a, **k: _Proc(out=_BLOB, returncode=0))
    results = verify_mod.run_o1(oracle, worktree)
    want = _BLOB[-2000:].decode("utf-8", errors="replace")
    assert results[0].exit_code == 0
    assert results[0].output_tail == want
    assert len(results[0].output_tail.encode("utf-8")) == 2000


def test_run_o2_accepts_python3_as_argv0(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import actl.verify as verify_mod

    wt = tmp_path / "wt"
    wt.mkdir()
    _install_proc(monkeypatch, verify_mod, lambda *a, **k: _Proc(out=b"", returncode=0))
    results = verify_mod.run_o2(wt, repo_test_cmd="python3 -m pytest test")
    assert len(results) == 1
    assert results[0].exit_code == 0
    assert results[0].id == "O2"


def test_run_o2_invalid_single_token_argv0_raises_valueerror(tmp_path: Path) -> None:
    """S1-R6.2: argv[0] not in (python3, pytest) raises ValueError (not IndexError)."""
    from actl.verify import run_o2

    wt = tmp_path / "wt"
    wt.mkdir()
    with pytest.raises(ValueError):
        run_o2(wt, repo_test_cmd="node")


def test_run_o2_accepts_python3_m_pytest_three_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    wt = tmp_path / "wt"
    wt.mkdir()
    _install_proc(monkeypatch, verify_mod, lambda *a, **k: _Proc(out=b"", returncode=0))
    results = verify_mod.run_o2(wt, repo_test_cmd="python3 -m pytest")
    assert len(results) == 1
    assert results[0].exit_code == 0


def test_run_o2_default_timeout_is_120s(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import actl.verify as verify_mod

    wt = tmp_path / "wt"
    wt.mkdir()
    seen: list[object] = []

    class _TimeoutProc(_Proc):
        def communicate(self, timeout: object = None) -> tuple[bytes, bytes]:
            seen.append(timeout)
            raise subprocess.TimeoutExpired(cmd=["python3"], timeout=timeout or 0)

    _install_proc(monkeypatch, verify_mod, lambda *a, **k: _TimeoutProc())
    results = verify_mod.run_o2(wt)
    assert seen[0] == 120
    assert results[0].exit_code == 124
    assert results[0].id == "O2"


def test_run_o2_timeout_drain_communicate_timeout_is_5(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    wt = tmp_path / "wt"
    wt.mkdir()
    marker = b"O2_DRAIN_UNIQUE_PAYLOAD\n"

    class _DrainProc(_Proc):
        def __init__(self) -> None:
            super().__init__()
            self._n = 0

        def communicate(self, timeout: object = None) -> tuple[bytes, bytes]:
            self._n += 1
            if self._n == 1:
                raise subprocess.TimeoutExpired(cmd=["python3"], timeout=timeout or 0)
            if timeout == 5:
                raise subprocess.TimeoutExpired(cmd=["python3"], timeout=5)
            return marker, b""

    _install_proc(monkeypatch, verify_mod, lambda *a, **k: _DrainProc())
    results = verify_mod.run_o2(wt, timeout_s=1)
    assert results[0].exit_code == 124
    assert results[0].output_sha256 == hashlib.sha256(b"").hexdigest()
    assert results[0].output_tail == ""


def test_run_o2_timeout_records_exit_code_124(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    wt = tmp_path / "wt"
    wt.mkdir()

    class _TimeoutProc(_Proc):
        def communicate(self, timeout: object = None) -> tuple[bytes, bytes]:
            raise subprocess.TimeoutExpired(cmd=["python3"], timeout=timeout or 0)

    _install_proc(monkeypatch, verify_mod, lambda *a, **k: _TimeoutProc())
    results = verify_mod.run_o2(wt, timeout_s=1)
    assert results[0].exit_code == 124
    assert results[0].id == "O2"


def test_run_o2_spawn_oserror_exit_code_is_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    wt = tmp_path / "wt"
    wt.mkdir()

    def _popen(*a, **k):
        raise FileNotFoundError("python3")

    _install_proc(monkeypatch, verify_mod, _popen)
    results = verify_mod.run_o2(wt, repo_test_cmd="python3 -m pytest test")
    assert len(results) == 1
    assert results[0].exit_code == 1
    assert results[0].id == "O2"


def test_run_o2_fail_output_tail_last_2000_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    wt = tmp_path / "wt"
    wt.mkdir()
    _install_proc(monkeypatch, verify_mod, lambda *a, **k: _Proc(out=_BLOB, returncode=1))
    results = verify_mod.run_o2(wt, repo_test_cmd="python3 -m pytest test")
    want = _BLOB[-2000:].decode("utf-8", errors="replace")
    assert results[0].exit_code == 1
    assert results[0].output_tail == want
    assert len(results[0].output_tail.encode("utf-8")) == 2000


def test_junit_stem_fallback_is_last_dotted_segment() -> None:
    from actl.verify import _junit_stem

    assert _junit_stem("pkg.suite") == "suite"
    assert _junit_stem("suite") == "suite"


def test_selftest_missing_config_uses_exit_code_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    empty = tmp_path / "noconfig"
    empty.mkdir()
    monkeypatch.setattr(verify_mod, "_discover_repo_root", lambda: empty)
    results = verify_mod.run_selftests()
    g5 = next(r for r in results if r.id == "selftest:G5")
    g6 = next(r for r in results if r.id == "selftest:G6")
    assert g5.exit_code == 3
    assert g6.exit_code == 3


def test_blocked_confirmed_verification_exit_code_is_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=2)
    closure = {
        "reason": "blocked",
        "blocking_step": "O1:01.sh",
        "notes": ["cannot proceed"],
        "backlog": ["need spec"],
        "solution_key_divergence": None,
    }
    _stub_green_pipeline(monkeypatch, verify_mod, g2_closure=closure)
    monkeypatch.setattr(
        verify_mod,
        "run_o1",
        lambda *a, **k: [_ok_step("O1:01.sh", 1)],
    )
    monkeypatch.setattr(
        verify_mod,
        "run_g2_blocked_postcheck",
        lambda *a, **k: _ok_step("G2"),
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")
    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt)
    assert res["exit_code"] == 1
    assert res["stage"] == "blocked_check"
    assert res["failing_step"] == "O1:01.sh"


def test_strict_tripwire_on_green_forces_exit_code_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": ["ok"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    _stub_green_pipeline(monkeypatch, verify_mod, g2_closure=closure)
    monkeypatch.setattr(
        session_mod,
        "scan_tripwires",
        lambda *a, **k: [
            {
                "source": "log",
                "line_no": 1,
                "pattern": "oracle-",
                "excerpt": "cat oracle-001/proofs/01.sh",
            }
        ],
    )
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")
    res = verify_mod.verify_impl(
        layout, TAG, closure_path=cpath, worktree=wt, strict_tripwire=True
    )
    assert res["exit_code"] == 1
    assert res["failing_step"] == "tripwire"
    assert res["failing_line"] == "Tripwire pattern detected in transcript or log"
