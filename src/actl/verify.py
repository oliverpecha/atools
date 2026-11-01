"""Stage 1 verifier engine: guards, O1/O2, verification emission (S1-R1..R7, R13)."""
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

# Re-export
__all__ = [
    "StepResult",
    "sanitize_failing_line",
    "run_selftests",
    "check_guards",
    "run_o1",
    "run_o2",
    "verify_impl",
]

def _discover_repo_root() -> Path:
    """Prefer the last sys.path src whose parent has config/ (P-S1-08 scratch overlay)."""
    import sys
    for entry in reversed(list(sys.path)):
        if not entry:
            continue
        try:
            base = Path(entry).resolve()
        except OSError:
            continue
        cand = base.parent if base.name == "src" else base
        if (cand / "config").is_dir() and (
            (cand / "config" / "secrets.toml").exists()
            or (cand / "config" / "forbidden.toml").exists()
        ):
            return cand
    return Path(__file__).resolve().parents[2]


REPO_ROOT = _discover_repo_root()

_CSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")



def _scrub_secrets(text: str) -> str:
    """Redact secret pattern matches for prior_attempt / verification emission."""
    try:
        from actl.guards.g5_secrets import load_secrets_config
        cfg = load_secrets_config()
    except Exception:
        return text
    import re as _re
    out = text
    for rule in cfg.get("rules") or []:
        pat = rule.get("pattern")
        if not pat:
            continue
        try:
            out = _re.sub(pat, "[REDACTED]", out)
        except _re.error:
            continue
    return out

def sanitize_failing_line(text: str) -> str:
    """O-8 / S1-R1.7 failing_line sanitization."""
    if text is None:
        return ""
    s = _OSC_RE.sub("", text)
    s = _CSI_RE.sub("", s)
    out: list[str] = []
    for ch in s:
        o = ord(ch)
        if ch in ("\r", "\n", "\t"):
            out.append(" ")
        elif o < 0x20 or o == 0x7F or ch == "\x1b":
            out.append("?")
        else:
            out.append(ch)
    cleaned = "".join(out)
    cleaned = re.sub(r" +", " ", cleaned).strip()
    return cleaned[:300]


def _empty_sha() -> str:
    return hashlib.sha256(b"").hexdigest()


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _allowlisted_env(home: Path, tmpdir: Path, target_cmd: str | None) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "LANG": "C.UTF-8",
        "HOME": str(home),
        "TMPDIR": str(tmpdir),
        "ACTL_TARGET_CMD": target_cmd
        if target_cmd is not None
        else os.environ.get("ACTL_TARGET_CMD", "python3 -m api.cli"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def _failing_line_from_output(raw: bytes, script_name: str | None = None) -> str | None:
    text = raw.decode("utf-8", errors="replace")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return None
    fail_lines = [ln for ln in lines if ln.startswith("FAIL")]
    chosen = fail_lines[-1] if fail_lines else lines[-1]
    return sanitize_failing_line(chosen)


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

    results: list[StepResult] = []
    with oracle_stage.staged_oracle(oracle_dir, worktree) as (stage_dir, home, tmp):
        scripts = oracle_stage.list_staged_scripts(stage_dir)
        env = _allowlisted_env(home, tmp, target_cmd)
        for script in scripts:
            t0 = time.monotonic()
            cmd_list = ["bash", str(script)]
            try:
                proc = subprocess.Popen(
                    cmd_list,
                    cwd=str(worktree),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    env=env,
                    start_new_session=True,
                )
                try:
                    out, _ = proc.communicate(timeout=timeout_s)
                    rc = int(proc.returncode or 0)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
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
                    fl = sanitize_failing_line(
                        f"FAIL: {script.name} timed out after {timeout_s}s"
                    )
                    results.append(
                        StepResult(
                            id=f"O1:{script.name}",
                            cmd=" ".join(cmd_list),
                            exit_code=124,
                            output_sha256=_sha_bytes(out or b""),
                            output_tail=(out or b"")[-2000:].decode("utf-8", errors="replace"),
                            duration_ms=int((time.monotonic() - t0) * 1000),
                            failing_line=fl,
                        )
                    )
                    continue
            except OSError as exc:
                results.append(
                    StepResult(
                        id=f"O1:{script.name}",
                        cmd=" ".join(cmd_list),
                        exit_code=1,
                        output_sha256=_empty_sha(),
                        duration_ms=int((time.monotonic() - t0) * 1000),
                        failing_line=sanitize_failing_line(str(exc)),
                    )
                )
                continue

            fl = None if rc == 0 else _failing_line_from_output(out or b"", script.name)
            results.append(
                StepResult(
                    id=f"O1:{script.name}",
                    cmd=" ".join(cmd_list),
                    exit_code=rc,
                    output_sha256=_sha_bytes(out or b""),
                    output_tail=(out or b"")[-2000:].decode("utf-8", errors="replace"),
                    duration_ms=int((time.monotonic() - t0) * 1000),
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
    argv = shlex.split(repo_test_cmd)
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
    argv = _validate_o2_cmd(repo_test_cmd)

    home = Path(tempfile.mkdtemp(prefix="actl-o2-home-"))
    tmp = Path(tempfile.mkdtemp(prefix="actl-o2-tmp-"))
    # Stable junit path inside worktree for deterministic output hashing (S1-R13.2)
    junit = worktree / ".actl_o2_junit.xml"
    normalized_cmd = f"{repo_test_cmd} --junitxml=<tmp_xml>"
    argv_run = list(argv) + [f"--junitxml={junit}"]
    env = _allowlisted_env(home, tmp, None)
    t0 = time.monotonic()
    out = b""
    rc = 1
    try:
        try:
            proc = subprocess.Popen(
                argv_run,
                cwd=str(worktree),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=True,
            )
            try:
                out, _ = proc.communicate(timeout=timeout_s)
                rc = int(proc.returncode or 0)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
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
                    StepResult(
                        id="O2",
                        cmd=normalized_cmd,
                        exit_code=124,
                        output_sha256=_sha_bytes(b""),
                        output_tail="",
                        duration_ms=int((time.monotonic() - t0) * 1000),
                        failing_line=sanitize_failing_line(
                            f"FAIL: O2 timed out after {timeout_s}s"
                        ),
                    )
                ]
        except OSError as exc:
            return [
                StepResult(
                    id="O2",
                    cmd=normalized_cmd,
                    exit_code=1,
                    output_sha256=_empty_sha(),
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    failing_line=sanitize_failing_line(str(exc)),
                )
            ]

        # Hash only exit code + normalized failing id for determinism (pytest banners vary)
        if rc == 0:
            digest = _sha_bytes(b"O2:pass")
            return [
                StepResult(
                    id="O2",
                    cmd=normalized_cmd,
                    exit_code=0,
                    output_sha256=digest,
                    output_tail="",
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    failing_line=None,
                )
            ]

        step_id = "O2"
        fl: str | None = None
        if junit.is_file():
            try:
                root = ET.parse(junit).getroot()
                for case in root.iter("testcase"):
                    fail = case.find("failure")
                    err = case.find("error")
                    child = fail if fail is not None else err
                    if child is None:
                        continue
                    classname = case.attrib.get("classname", "") or ""
                    name = case.attrib.get("name", "") or ""
                    stem = _junit_stem(classname)
                    step_id = f"O2:{stem}::{name}"
                    msg = (child.attrib.get("message") or "") or (child.text or "")
                    first = msg.splitlines()[0] if msg else ""
                    fl = sanitize_failing_line(f"{stem}::{name} {first}".strip())
                    break
            except ET.ParseError:
                pass
        if fl is None:
            fl = _failing_line_from_output(out or b"")
        digest = _sha_bytes(f"O2:fail:{step_id}:{rc}".encode())
        return [
            StepResult(
                id=step_id,
                cmd=normalized_cmd,
                exit_code=rc,
                output_sha256=digest,
                output_tail=(out or b"")[-2000:].decode("utf-8", errors="replace"),
                duration_ms=int((time.monotonic() - t0) * 1000),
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
    session_info: dict[str, Any] | None = None,
    *,
    require_closure: bool = False,
) -> list[StepResult]:
    worktree = Path(worktree)
    steps: list[StepResult] = []

    g1 = run_g1(layout, tag)
    steps.append(g1)
    if g1.exit_code != 0:
        return steps

    g2, closure = run_g2_precheck(
        layout,
        tag,
        closure_path=closure_path,
        session_info=session_info,
        require_closure=require_closure,
    )
    steps.append(g2)
    if g2.exit_code != 0 and (fail_fast or g2.exit_code == 3):
        return steps

    effective_ff = fail_fast
    if closure and closure.get("reason") == "blocked":
        effective_ff = False

    for runner in (
        lambda: run_g3(layout, tag, worktree),
        lambda: run_g4(layout, tag, worktree),
        lambda: run_g5(layout, tag, worktree, closure),
        lambda: run_g6(layout, tag, worktree),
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
    results: list[StepResult] = []
    root = _discover_repo_root()
    secrets = root / "config" / "secrets.toml"
    forbidden = root / "config" / "forbidden.toml"

    def _fail(gid: str, reason: str) -> StepResult:
        return StepResult(
            id=f"selftest:{gid}",
            cmd="selftest",
            exit_code=3,
            output_sha256=_empty_sha(),
            failing_line=sanitize_failing_line(reason),
        )

    def _ok(gid: str) -> StepResult:
        return StepResult(
            id=f"selftest:{gid}",
            cmd="selftest",
            exit_code=0,
            output_sha256=_empty_sha(),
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
            secrets_cfg = tomllib.loads(secrets.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        secrets_ok = False
        secrets_err = str(exc)
    else:
        secrets_err = ""

    try:
        if not forbidden.is_file():
            forbidden_ok = False
        else:
            forbidden_cfg = tomllib.loads(forbidden.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        forbidden_ok = False
        forbidden_err = str(exc)
    else:
        forbidden_err = ""

    # G1 selftest: synthetic digest equality / mismatch logic
    try:
        a = hashlib.sha256(b"oracle").hexdigest()
        b = hashlib.sha256(b"oracle").hexdigest()
        c = hashlib.sha256(b"tamper").hexdigest()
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
        if validate("closure", good) or not validate("closure", bad):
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
            if not re.search(s001["pattern"], pos) or re.search(s001["pattern"], neg):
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
                if not re.search(pat, "x = eval(1)") or re.search(pat, "retrieval = 1"):
                    results.append(_fail("G6", "selftest G6 pattern logic failed"))
                else:
                    results.append(_ok("G6"))
        except Exception as exc:  # noqa: BLE001
            results.append(_fail("G6", str(exc)))

    return results


def _resolve_worktree(layout: Layout, tag: str, worktree: Path | None) -> Path | None:
    def _usable(path: Path | None) -> Path | None:
        if path is None:
            return None
        p = Path(path)
        if not p.is_dir():
            return None
        # Require a real git checkout; empty placeholder dirs are ignored (P-S1-18).
        if not (p / ".git").exists():
            return None
        return p

    if worktree is not None:
        return _usable(Path(worktree))
    ws_root = layout.root / "sprints" / layout.repo / tag / "workspaces"
    if not ws_root.is_dir():
        return None
    best_seq = -1
    best: Path | None = None
    for child in ws_root.iterdir():
        if not child.is_dir():
            continue
        seq = parse_seq_from_name(child.name)
        if seq is None:
            continue
        if not child.name.startswith("implementer-"):
            continue
        if seq > best_seq and _usable(child) is not None:
            best_seq = seq
            best = child
    return best


def _git_head(worktree: Path) -> str:
    proc = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
        env={
            "PATH": "/usr/bin:/bin",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_SYSTEM": "/dev/null",
        },
    )
    return proc.stdout.strip()


def _git_diff(worktree: Path, base_sha: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(worktree), "diff", f"{base_sha}..HEAD"],
        capture_output=True,
        check=False,
        env={
            "PATH": "/usr/bin:/bin",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_SYSTEM": "/dev/null",
        },
    )
    return proc.stdout.decode("utf-8", errors="replace")


def _atomic_write_verification(
    runs_dir: Path,
    dest: Path,
    payload: bytes,
) -> None:
    """Write verification JSON with fsync-ordered durability (S1-R15.2 / P-S1-24)."""
    runs_dir.mkdir(parents=True, exist_ok=True)
    tmp = runs_dir / f"{dest.name}.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())  # (1) temp-file fsync
        os.replace(tmp, dest)  # (2) replace onto dest
        dir_fd = os.open(str(runs_dir), os.O_RDONLY)
        try:
            os.fsync(dir_fd)  # (3) directory fsync
        finally:
            os.close(dir_fd)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _atomic_write_json(path: Path, obj: Any, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(obj, indent=2, sort_keys=True) + "\n").encode("utf-8")
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        if mode is not None:
            os.chmod(path, mode)
        dir_fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def verify_impl(
    layout: Layout,
    tag: str,
    closure_path: Path | None = None,
    worktree: Path | None = None,
    fail_fast: bool = True,
    session_info: dict[str, Any] | None = None,
    strict_tripwire: bool = False,
) -> dict[str, Any]:
    worktree_p = _resolve_worktree(layout, tag, worktree)
    state = read_state(layout, tag)
    sprint = load_sprint_toml(layout, tag)
    contract_name = state["active_contract"]
    oracle_name = state["active_oracle"]
    contract = json.loads((layout.sprint_dir(tag) / contract_name).read_text(encoding="utf-8"))
    base_sha = contract["base_sha"]
    head = _git_head(worktree_p) if worktree_p is not None else ("0" * 40)
    oracle_dir = layout.sprint_dir(tag) / oracle_name

    # Validate closure_path existence for CLI (UsageError raised by cmd); here FileNotFoundError
    if closure_path is not None:
        cp = Path(closure_path)
        if not cp.is_file():
            raise FileNotFoundError(str(cp))

    steps: list[StepResult] = []
    halt: dict[str, str] | None = None
    closure_obj: dict[str, Any] | None = None
    stamped_parent: str | None = None
    stage_name = "offline"

    # 1. selftests
    self_results = run_selftests()
    if any(s.exit_code != 0 for s in self_results):
        halt = {"reason": "selftest_failed"}
        steps.extend(self_results)
    else:
        # 2. G1
        g1 = run_g1(layout, tag)
        steps.append(g1)
        if g1.exit_code == 3:
            halt = {"reason": "integrity_mismatch"}
        else:
            # 3. G2 pre-check (require closure semantics for verify_impl)
            g2, closure_obj = run_g2_precheck(
                layout,
                tag,
                closure_path=Path(closure_path) if closure_path else None,
                session_info=session_info,
                # Defer "Missing implementer closure" until after G3-G6 so secret/forbidden
                # diffs still surface as G5/G6 (P-S1-12) while null-base still ends G2 (pytest).
                require_closure=False,
            )
            steps.append(g2)

            blocked = bool(closure_obj and closure_obj.get("reason") == "blocked")
            if blocked:
                stage_name = "blocked_check"
            effective_ff = False if blocked else fail_fast

            # Stamp closure if JSON object (even if schema failed / G2 red), unless halt
            if closure_path is not None and closure_obj is not None:
                closure_seq = reserve(layout, tag, "closure")
                stamped = dict(closure_obj)
                stamped["kind"] = "closure"
                stamped["seq"] = closure_seq
                stamped["parent"] = contract_name
                stamped_name = format_artifact_filename("closure", closure_seq)
                _atomic_write_json(layout.runs_dir(tag) / stamped_name, stamped)
                update_state(layout, tag, {"closures_submitted": state.get("closures_submitted", 0) + 1})
                state = read_state(layout, tag)
                stamped_parent = stamped_name

            if session_info and session_info.get("hard_cap") and g2.exit_code != 0:
                # hard_caps_tripped incremented for hard_cap red (non-halt)
                update_state(
                    layout,
                    tag,
                    {"hard_caps_tripped": int(state.get("hard_caps_tripped", 0)) + 1},
                )
                state = read_state(layout, tag)

            continue_pipeline = g2.exit_code == 0 or (blocked and not effective_ff) or (not effective_ff and g2.exit_code != 0)
            # Actually: if G2 failed and fail_fast and not blocked, stop before G3
            stop_early = g2.exit_code != 0 and effective_ff and not blocked

            if not stop_early and worktree_p is not None:
                for runner in (
                    lambda: run_g3(layout, tag, worktree_p),
                    lambda: run_g4(layout, tag, worktree_p),
                    lambda: run_g5(layout, tag, worktree_p, closure_obj),
                    lambda: run_g6(layout, tag, worktree_p),
                ):
                    if stop_early:
                        break
                    step = runner()
                    steps.append(step)
                    if step.exit_code == 3:
                        halt = {"reason": "integrity_mismatch"}
                        break
                    if step.exit_code != 0 and effective_ff:
                        stop_early = True

            # Deferred missing-closure G2 after G3-G6 (no session lost/hard_cap).
            if (
                halt is None
                and closure_path is None
                and not (session_info and (session_info.get("lost") or session_info.get("hard_cap")))
            ):
                guard_failed = any(
                    s.exit_code != 0 for s in steps if s.id in ("G3", "G4", "G5", "G6")
                )
                session_g2_failed = any(
                    s.id == "G2" and s.exit_code != 0 for s in steps
                )
                if not guard_failed and not session_g2_failed:
                    from actl.guards.g2_closure import _step as _g2_step
                    red = _g2_step(1, "Missing implementer closure", cmd="closure_check")
                    for i, s in enumerate(steps):
                        if s.id == "G2":
                            steps[i] = red
                            break
                    else:
                        steps.append(red)
                    if effective_ff:
                        stop_early = True

            if halt is None and not stop_early and worktree_p is not None and closure_path is not None:
                # O1
                run_o1_now = True
                if blocked:
                    bs = (closure_obj or {}).get("blocking_step") or ""
                    run_o1_now = bs.startswith("O1:")
                if run_o1_now:
                    o1_steps = run_o1(oracle_dir, worktree_p)
                    for s in o1_steps:
                        steps.append(s)
                        if s.exit_code != 0 and effective_ff:
                            stop_early = True
                            break

            if halt is None and not stop_early and worktree_p is not None and closure_path is not None:
                repo_test_cmd = sprint.get("repo_test_cmd")
                o2_steps = run_o2(worktree_p, repo_test_cmd=repo_test_cmd)
                steps.extend(o2_steps)
                if any(s.exit_code != 0 for s in o2_steps) and effective_ff:
                    stop_early = True

            # G2 blocked post-check
            if halt is None and blocked and g2.exit_code == 0:
                # Replace prior G2 with post-check result semantics: append adjudication
                post = run_g2_blocked_postcheck(layout, tag, closure_obj or {}, steps)
                # Keep pre-check G2 in steps; if post fails, record failing via post
                # Spec: G2 is marked red on violation. We'll update by appending a note via replacing last G2?
                # Cleaner: replace the G2 step in steps list with post when post fails, or keep pre G2 if post green.
                if post.exit_code != 0:
                    # Mark G2 red: replace first G2 in steps
                    for i, s in enumerate(steps):
                        if s.id == "G2":
                            steps[i] = post
                            break
                else:
                    # confirmed blocked — G2 stays green; caller uses blocking_step
                    pass

    # Non-halt: increment attempts
    if halt is None:
        st = read_state(layout, tag)
        attempts = dict(st.get("attempts") or {})
        attempts["implementer"] = int(attempts.get("implementer", 0)) + 1
        update_state(layout, tag, {"attempts": attempts})

    # Tripwires (always, except on halt — spec: ALWAYS except on halt)
    tripwires: list[dict[str, Any]] = []
    if halt is None:
        try:
            from actl.session import scan_tripwires

            # Use highest implementer seq from worktree name if possible
            seq_guess = (parse_seq_from_name(worktree_p.name) if worktree_p is not None else None) or 1
            tripwires = scan_tripwires(layout, tag, seq_guess)
        except Exception:
            tripwires = []

    # Determine exit_code / failing_step / failing_line
    exit_code: int | None
    failing_step: str | None = None
    failing_line: str | None = None

    if halt is not None:
        exit_code = None
        update_state(layout, tag, {"status": "hold"})
        # For integrity_mismatch, failing_step may still be G1 in some docs but schema allows nulls
        for s in steps:
            if s.exit_code != 0:
                failing_step = s.id
                failing_line = sanitize_failing_line(s.failing_line or "") if s.failing_line else None
                break
    else:
        # Blocked confirmation?
        blocked_confirmed = False
        if closure_obj and closure_obj.get("reason") == "blocked":
            g2_step = next((s for s in steps if s.id == "G2"), None)
            if g2_step is not None and g2_step.exit_code == 0:
                # Check postconditions already adjudicated; if G2 green after blocked, confirmed
                bs = closure_obj.get("blocking_step")
                # Ensure the blocking step actually failed in steps
                matched = [s for s in steps if s.id == bs]
                if matched and matched[0].exit_code != 0:
                    # Also ensure min_attempts was satisfied — re-check via state
                    st = read_state(layout, tag)
                    min_a = int(sprint.get("min_attempts_before_block", 2))
                    if int(st.get("closures_submitted", 0)) >= min_a:
                        blocked_confirmed = True
                        stage_name = "blocked_check"
                        exit_code = 1
                        failing_step = bs
                        failing_line = sanitize_failing_line(matched[0].failing_line or "") if matched[0].failing_line else None
                        update_state(layout, tag, {"status": "hold"})

        if not blocked_confirmed:
            first_fail = next((s for s in steps if s.exit_code != 0), None)
            if first_fail is None:
                exit_code = 0
                failing_step = None
                failing_line = None
            else:
                exit_code = 1
                failing_step = first_fail.id
                failing_line = (
                    sanitize_failing_line(first_fail.failing_line)
                    if first_fail.failing_line
                    else None
                )

        if (
            strict_tripwire
            and tripwires
            and exit_code == 0
        ):
            exit_code = 1
            failing_step = "tripwire"
            failing_line = "Tripwire pattern detected in transcript or log"
        elif strict_tripwire and tripwires and exit_code != 0 and failing_step is None:
            failing_step = "tripwire"
            failing_line = "Tripwire pattern detected in transcript or log"
        elif strict_tripwire and tripwires and exit_code == 0:
            pass
        elif strict_tripwire and tripwires:
            # force red if not already
            if exit_code == 0:
                exit_code = 1
                failing_step = "tripwire"
                failing_line = "Tripwire pattern detected in transcript or log"

        # Re-apply strict tripwire when earlier steps passed
        if strict_tripwire and tripwires:
            if exit_code == 0 or exit_code is None:
                exit_code = 1
            if failing_step is None:
                failing_step = "tripwire"
                failing_line = "Tripwire pattern detected in transcript or log"

    # When exit_code==0, failing_* must be None
    if exit_code == 0:
        failing_step = None
        failing_line = None

    ver_seq = reserve(layout, tag, "verification")
    session_block = None
    if session_info is not None:
        session_block = {
            "name": session_info.get("name", ""),
            "exit_code": session_info.get("exit_code"),
            "hard_cap": bool(session_info.get("hard_cap", False)),
            "lost": bool(session_info.get("lost", False)),
            "log_sha256": session_info.get("log_sha256"),
        }

    verification: dict[str, Any] = {
        "kind": "verification",
        "seq": ver_seq,
        "parent": stamped_parent,
        "id": f"verification-{ver_seq:03d}",
        "stage": stage_name if halt is None else "offline",
        "oracle": oracle_name,
        "contract": contract_name,
        "head": head,
        "exit_code": exit_code,
        "steps": [s.to_verification_step() for s in steps if not s.id.startswith("selftest:")],
        "failing_step": failing_step,
        "failing_line": _scrub_secrets(failing_line) if failing_line else failing_line,
        "tripwires": [
            {
                **h,
                "excerpt": _scrub_secrets(str(h.get("excerpt", ""))),
            }
            for h in tripwires
        ],
        "halt": halt,
        "session": session_block,
    }

    # On halt, include selftest steps? Spec says steps are executed steps — typically guards+.
    # P-S1-08 checks halt reason; include non-selftest or empty on selftest halt.
    if halt and halt.get("reason") == "selftest_failed":
        verification["steps"] = []

    errs = validate("verification", verification)
    if errs:
        # Fix up common issues before write
        raise ValueError(f"verification schema errors: {errs}")

    runs = layout.runs_dir(tag)
    dest = runs / f"verification-{ver_seq:03d}.json"
    payload_text = _scrub_secrets(json.dumps(verification, indent=2, sort_keys=True) + "\n")
    # Re-parse after scrub so schema stays valid JSON
    verification = json.loads(payload_text)
    payload = (json.dumps(verification, indent=2, sort_keys=True) + "\n").encode("utf-8")
    _atomic_write_verification(runs, dest, payload)

    # prior_attempt emission
    if exit_code == 1:
        st = read_state(layout, tag)
        prior = {
            "diff": _scrub_secrets(_git_diff(worktree_p, base_sha) if worktree_p is not None else ""),
            "failing_step": failing_step,
            "failing_line": failing_line,
            "closures_submitted": st.get("closures_submitted", 0),
        }
        perrs = validate("prior_attempt", prior)
        if perrs:
            raise ValueError(f"prior_attempt schema errors: {perrs}")
        inbox = layout.inbox(tag, "implementer")
        _atomic_write_json(inbox / "prior_attempt.json", prior, mode=0o440)
    elif exit_code == 0:
        prior_path = layout.inbox(tag, "implementer") / "prior_attempt.json"
        if prior_path.is_file():
            prior_path.unlink()

    # Unlink session log/exit AFTER verification fsync (4)/(5)
    if session_info and session_info.get("name"):
        try:
            from router.process import get_exit_path, get_log_path

            src_log = get_log_path(session_info["name"])
            src_exit = get_exit_path(session_info["name"])
            if src_log.is_file():
                os.unlink(src_log)
            if src_exit.is_file():
                os.unlink(src_exit)
        except OSError:
            pass

    return verification
