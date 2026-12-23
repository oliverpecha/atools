from __future__ import annotations
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import tempfile
import time
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from actl.guards.g1_oracle_hash import run_g1
from actl.guards.g2_closure import run_g2_blocked_postcheck, run_g2_precheck
from actl.guards.g3_scope import run_g3
from actl.guards.g4_tests import run_g4
from actl.guards.g5_secrets import run_g5
from actl.guards.g6_forbidden import run_g6
from actl.hashing import file_sha256
from actl.ids import format_artifact_filename, parse_seq_from_name
from actl.layout import Layout
from actl.schemas import StepResult, validate
from actl.seq import read_state, reserve, update_state
from actl import stage as oracle_stage
from actl.sprint import load_sprint_toml
import sys

def _verify_facade():
    mod = sys.modules.get("actl.verify")
    if mod is None:
        import actl.verify as mod
    return mod


def run_o1(
    oracle_dir: Path,
    worktree: Path,
    timeout_s: int = 60,
    target_cmd: str | None = None,
) -> list[StepResult]:
    oracle_dir = Path(oracle_dir)
    worktree = Path(worktree)
    if not oracle_dir.is_dir():
        raise FileNotFoundError(str(oracle_dir))
    if not worktree.is_dir():
        raise FileNotFoundError(str(worktree))

    results: list[_verify_facade().StepResult] = []

    class _CatchOracleStageError:
        """Record a failing O1:stage step and suppress OracleStageError."""

        def __enter__(self):
            return None

        def __exit__(self, exc_type, exc, tb):
            if exc_type is None or not issubclass(
                exc_type, _verify_facade().oracle_stage.OracleStageError
            ):
                return False
            t0 = _verify_facade().time.monotonic()
            results.append(
                _verify_facade().StepResult(
                    id="O1:stage",
                    cmd="stage",
                    exit_code=1,
                    output_sha256=_verify_facade()._empty_sha(),
                    duration_ms=int((_verify_facade().time.monotonic() - t0) * 1000),
                    failing_line=_verify_facade().sanitize_failing_line(
                        f"FAIL: oracle staging failed: {exc}"
                    ),
                )
            )
            return True

    with _CatchOracleStageError(), _verify_facade().oracle_stage.staged_oracle(oracle_dir, worktree) as (stage_dir, home, tmp):
        scripts = _verify_facade().oracle_stage.list_staged_scripts(stage_dir)
        env = _verify_facade()._allowlisted_env(home, tmp, target_cmd)
        for script in scripts:
            t0 = _verify_facade().time.monotonic()
            cmd_list = ["bash", str(script)]
            try:
                proc = _verify_facade().subprocess.Popen(
                    cmd_list,
                    cwd=str(worktree),
                    stdin=_verify_facade().subprocess.DEVNULL,
                    stdout=_verify_facade().subprocess.PIPE,
                    stderr=_verify_facade().subprocess.STDOUT,
                    env=env,
                    start_new_session=True,
                )
                try:
                    out, _ = proc.communicate(timeout=timeout_s)
                    rc = int(proc.returncode or 0)
                except _verify_facade().subprocess.TimeoutExpired:
                    try:
                        _verify_facade().os.killpg(proc.pid, _verify_facade().signal.SIGKILL)
                    except (ProcessLookupError, PermissionError, OSError):
                        try:
                            proc.kill()
                        except OSError:
                            pass
                    try:
                        out, _ = proc.communicate(timeout=5)
                    except Exception:
                        out = b""
                    rc = 124
                    fl = _verify_facade().sanitize_failing_line(
                        f"FAIL: {script.name} timed out after {timeout_s}s"
                    )
                    results.append(
                        _verify_facade().StepResult(
                            id=f"O1:{script.name}",
                            cmd=" ".join(cmd_list),
                            exit_code=124,
                            output_sha256=_verify_facade()._sha_bytes(out or b""),
                            output_tail=(out or b"")[-2000:].decode("utf-8", errors="replace"),
                            duration_ms=int((_verify_facade().time.monotonic() - t0) * 1000),
                            failing_line=fl,
                        )
                    )
                    continue
            except OSError as exc:
                results.append(
                    _verify_facade().StepResult(
                        id=f"O1:{script.name}",
                        cmd=" ".join(cmd_list),
                        exit_code=1,
                        output_sha256=_verify_facade()._empty_sha(),
                        duration_ms=int((_verify_facade().time.monotonic() - t0) * 1000),
                        failing_line=_verify_facade().sanitize_failing_line(str(exc)),
                    )
                )
                continue

            fl = None if rc == 0 else _verify_facade()._failing_line_from_output(out or b"", script.name)
            results.append(
                _verify_facade().StepResult(
                    id=f"O1:{script.name}",
                    cmd=" ".join(cmd_list),
                    exit_code=rc,
                    output_sha256=_verify_facade()._sha_bytes(out or b""),
                    output_tail=(out or b"")[-2000:].decode("utf-8", errors="replace"),
                    duration_ms=int((_verify_facade().time.monotonic() - t0) * 1000),
                    failing_line=fl,
                )
            )
    return results

def _validate_o2_cmd(repo_test_cmd: str) -> list[str]:
    if not repo_test_cmd or not str(repo_test_cmd).strip():
        raise ValueError("empty repo_test_cmd")
    for ch in (";", "|", "&", "$", ">", "<", "`"):
        if ch in repo_test_cmd:
            raise ValueError(f"shell metacharacter {ch!r} not allowed in repo_test_cmd")
    argv = _verify_facade().shlex.split(repo_test_cmd)
    if not argv:
        raise ValueError("empty repo_test_cmd")
    if argv[0] not in ("python3", "pytest"):
        raise ValueError(f"argv[0] must be python3 or pytest, got {argv[0]!r}")
    if argv[0] == "python3":
        if len(argv) < 3 or argv[1:3] != ["-m", "pytest"]:
            raise ValueError("python3 repo_test_cmd must be python3 -m pytest ...")
    return argv

def run_o2(
    worktree: Path,
    repo_test_cmd: str | None = None,
    timeout_s: int = 120,
) -> list[StepResult]:
    worktree = Path(worktree)
    if not worktree.is_dir():
        raise FileNotFoundError(str(worktree))
    if repo_test_cmd is None:
        repo_test_cmd = "python3 -m pytest test -q -rf"
    argv = _verify_facade()._validate_o2_cmd(repo_test_cmd)

    home = Path(_verify_facade().tempfile.mkdtemp(prefix="actl-o2-home-"))
    tmp = Path(_verify_facade().tempfile.mkdtemp(prefix="actl-o2-tmp-"))
    # Stable junit path inside worktree for deterministic output hashing (S1-R13.2)
    junit = worktree / ".actl_o2_junit.xml"
    normalized_cmd = f"{repo_test_cmd} --junitxml=<tmp_xml>"
    argv_run = list(argv) + [f"--junitxml={junit}"]
    env = _verify_facade()._allowlisted_env(home, tmp, None)
    t0 = _verify_facade().time.monotonic()
    out = b""
    rc = 1
    try:
        try:
            proc = _verify_facade().subprocess.Popen(
                argv_run,
                cwd=str(worktree),
                stdin=_verify_facade().subprocess.DEVNULL,
                stdout=_verify_facade().subprocess.PIPE,
                stderr=_verify_facade().subprocess.STDOUT,
                env=env,
                start_new_session=True,
            )
            try:
                out, _ = proc.communicate(timeout=timeout_s)
                rc = int(proc.returncode or 0)
            except _verify_facade().subprocess.TimeoutExpired:
                try:
                    _verify_facade().os.killpg(proc.pid, _verify_facade().signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    try:
                        proc.kill()
                    except OSError:
                        pass
                try:
                    out, _ = proc.communicate(timeout=5)
                except Exception:
                    out = b""
                return [
                    _verify_facade().StepResult(
                        id="O2",
                        cmd=normalized_cmd,
                        exit_code=124,
                        output_sha256=_verify_facade()._sha_bytes(b""),
                        output_tail="",
                        duration_ms=int((_verify_facade().time.monotonic() - t0) * 1000),
                        failing_line=_verify_facade().sanitize_failing_line(
                            f"FAIL: O2 timed out after {timeout_s}s"
                        ),
                    )
                ]
        except OSError as exc:
            return [
                _verify_facade().StepResult(
                    id="O2",
                    cmd=normalized_cmd,
                    exit_code=1,
                    output_sha256=_verify_facade()._empty_sha(),
                    duration_ms=int((_verify_facade().time.monotonic() - t0) * 1000),
                    failing_line=_verify_facade().sanitize_failing_line(str(exc)),
                )
            ]

        # Hash only exit code + normalized failing id for determinism (pytest banners vary)
        if rc == 0:
            digest = _verify_facade()._sha_bytes(b"O2:pass")
            return [
                _verify_facade().StepResult(
                    id="O2",
                    cmd=normalized_cmd,
                    exit_code=0,
                    output_sha256=digest,
                    output_tail="",
                    duration_ms=int((_verify_facade().time.monotonic() - t0) * 1000),
                    failing_line=None,
                )
            ]

        step_id = "O2"
        fl: str | None = None
        if junit.is_file():
            try:
                root = _verify_facade().ET.parse(junit).getroot()
                for case in root.iter("testcase"):
                    fail = case.find("failure")
                    err = case.find("error")
                    child = fail if fail is not None else err
                    if child is None:
                        continue
                    classname = case.attrib.get("classname", "") or ""
                    name = case.attrib.get("name", "") or ""
                    stem = _verify_facade()._junit_stem(classname)
                    step_id = f"O2:{stem}::{name}"
                    msg = (child.attrib.get("message") or "") or (child.text or "")
                    first = msg.splitlines()[0] if msg else ""
                    fl = _verify_facade().sanitize_failing_line(f"{stem}::{name} {first}".strip())
                    break
            except _verify_facade().ET.ParseError:
                pass
        if fl is None:
            fl = _verify_facade()._failing_line_from_output(out or b"")
        digest = _verify_facade()._sha_bytes(f"O2:fail:{step_id}:{rc}".encode())
        return [
            _verify_facade().StepResult(
                id=step_id,
                cmd=normalized_cmd,
                exit_code=rc,
                output_sha256=digest,
                output_tail=(out or b"")[-2000:].decode("utf-8", errors="replace"),
                duration_ms=int((_verify_facade().time.monotonic() - t0) * 1000),
                failing_line=fl,
            )
        ]
    finally:
        import shutil as _shutil
        _shutil.rmtree(home, ignore_errors=True)
        _shutil.rmtree(tmp, ignore_errors=True)
        try:
            if junit.is_file():
                junit.unlink()
        except OSError:
            pass

def _junit_stem(classname: str) -> str:
    parts = classname.split(".")
    for p in reversed(parts):
        if p.startswith("test_"):
            return p
    return parts[-1] if parts else "unknown"

def check_guards(
    layout: Layout,
    tag: str,
    worktree: Path,
    closure_path: Path | None = None,
    fail_fast: bool = True,
) -> list[StepResult]:
    worktree = Path(worktree)
    steps: list[_verify_facade().StepResult] = []

    g1 = _verify_facade().run_g1(layout, tag)
    steps.append(g1)
    if g1.exit_code != 0:
        return steps

    g2, closure = _verify_facade().run_g2_precheck(
        layout,
        tag,
        closure_path=closure_path,
        require_closure=False,
    )
    steps.append(g2)
    if g2.exit_code != 0 and (fail_fast or g2.exit_code == 3):
        return steps

    effective_ff = fail_fast
    if closure and closure.get("reason") == "blocked":
        effective_ff = False

    for runner in (
        lambda: _verify_facade().run_g3(layout, tag, worktree),
        lambda: _verify_facade().run_g4(layout, tag, worktree),
        lambda: _verify_facade().run_g5(layout, tag, worktree, closure),
        lambda: _verify_facade().run_g6(layout, tag, worktree),
    ):
        step = runner()
        steps.append(step)
        if step.exit_code == 3:
            return steps
        if step.exit_code != 0 and effective_ff:
            return steps
    return steps

def run_selftests() -> list[StepResult]:
    """Built-in synthetic positive/negative checks for G1..G6."""
    results: list[_verify_facade().StepResult] = []
    root = _verify_facade()._discover_repo_root()
    secrets = root / "config" / "secrets.toml"
    forbidden = root / "config" / "forbidden.toml"

    def _fail(gid: str, reason: str) -> _verify_facade().StepResult:
        return _verify_facade().StepResult(
            id=f"selftest:{gid}",
            cmd="selftest",
            exit_code=3,
            output_sha256=_verify_facade()._empty_sha(),
            failing_line=_verify_facade().sanitize_failing_line(reason),
        )

    def _ok(gid: str) -> _verify_facade().StepResult:
        return _verify_facade().StepResult(
            id=f"selftest:{gid}",
            cmd="selftest",
            exit_code=0,
            output_sha256=_verify_facade()._empty_sha(),
            failing_line=None,
        )

    # Config parse gate applies to G5/G6 primarily but any missing/corrupt fails a step.
    secrets_ok = True
    forbidden_ok = True
    secrets_cfg: dict[str, Any] | None = None
    forbidden_cfg: dict[str, Any] | None = None
    try:
        if not secrets.is_file():
            secrets_ok = False
        else:
            secrets_cfg = _verify_facade().tomllib.loads(secrets.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        secrets_ok = False
        secrets_err = str(exc)
    else:
        secrets_err = ""

    try:
        if not forbidden.is_file():
            forbidden_ok = False
        else:
            forbidden_cfg = _verify_facade().tomllib.loads(forbidden.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        forbidden_ok = False
        forbidden_err = str(exc)
    else:
        forbidden_err = ""

    # G1 selftest: synthetic digest equality / mismatch logic
    try:
        a = _verify_facade().hashlib.sha256(b"oracle").hexdigest()
        b = _verify_facade().hashlib.sha256(b"oracle").hexdigest()
        c = _verify_facade().hashlib.sha256(b"tamper").hexdigest()
        if a != b or a == c:
            results.append(_fail("G1", "selftest G1 digest logic failed"))
        else:
            results.append(_ok("G1"))
    except Exception as exc:  # noqa: BLE001
        results.append(_fail("G1", str(exc)))

    # G2 selftest: schema validate done vs invalid
    try:
        good = {
            "reason": "done",
            "blocking_step": None,
            "notes": ["ok"],
            "backlog": [],
            "solution_key_divergence": None,
        }
        bad = {"notes": []}
        if _verify_facade().validate("closure", good) or not _verify_facade().validate("closure", bad):
            results.append(_fail("G2", "selftest G2 schema logic failed"))
        else:
            results.append(_ok("G2"))
    except Exception as exc:  # noqa: BLE001
        results.append(_fail("G2", str(exc)))

    # G3 selftest: scope parse/match smoke
    try:
        from actl.scope import match, parse

        rules = parse("ALLOW: api/**\nFROZEN: test/**\n")
        if match(rules, "api/x.py") != "allowed" or match(rules, "test/t.py") != "frozen":
            results.append(_fail("G3", "selftest G3 scope logic failed"))
        else:
            results.append(_ok("G3"))
    except Exception as exc:  # noqa: BLE001
        results.append(_fail("G3", str(exc)))

    # G4 selftest: hollow vs real
    try:
        from actl.guards.g4_tests import _collect_test_fns, _is_hollow
        import ast as _ast

        hollow = _ast.parse("def test_a():\n    assert True\n")
        real = _ast.parse("def test_a():\n    assert 1 + 1 == 2\n")
        if not _is_hollow(_collect_test_fns(hollow)[0]) or _is_hollow(_collect_test_fns(real)[0]):
            results.append(_fail("G4", "selftest G4 hollow detection failed"))
        else:
            results.append(_ok("G4"))
    except Exception as exc:  # noqa: BLE001
        results.append(_fail("G4", str(exc)))

    # G5 selftest: positive AKIA match + negative clean; require valid config
    if not secrets_ok:
        results.append(_fail("G5", f"secrets.toml missing/corrupt: {secrets_err}"))
    else:
        try:
            assert secrets_cfg is not None
            rules = secrets_cfg.get("rules") or []
            s001 = next(r for r in rules if r["id"] == "S001")
            pos = "key = AKIAIOSFODNN7EXAMPLE"
            neg = "key = not_a_secret"
            if not _verify_facade().re.search(s001["pattern"], pos) or _verify_facade().re.search(s001["pattern"], neg):
                results.append(_fail("G5", "selftest G5 pattern logic failed"))
            else:
                results.append(_ok("G5"))
        except Exception as exc:  # noqa: BLE001
            results.append(_fail("G5", str(exc)))

    # G6 selftest: eval( positive, retrieval negative; require valid config
    if not forbidden_ok:
        results.append(_fail("G6", f"forbidden.toml missing/corrupt: {forbidden_err}"))
    else:
        try:
            assert forbidden_cfg is not None
            rules = [r for r in (forbidden_cfg.get("rules") or []) if r.get("kind") == "regex" and r["id"] == "F001"]
            if not rules:
                results.append(_fail("G6", "F001 regex rule missing"))
            else:
                pat = rules[0]["pattern"]
                if not _verify_facade().re.search(pat, "x = eval(1)") or _verify_facade().re.search(pat, "retrieval = 1"):
                    results.append(_fail("G6", "selftest G6 pattern logic failed"))
                else:
                    results.append(_ok("G6"))
        except Exception as exc:  # noqa: BLE001
            results.append(_fail("G6", str(exc)))

    return results
