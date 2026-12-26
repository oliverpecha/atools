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
        seq = _verify_facade().parse_seq_from_name(child.name)
        if seq is None:
            continue
        if not child.name.startswith("implementer-"):
            continue
        if seq > best_seq and _usable(child) is not None:
            best_seq = seq
            best = child
    return best

def _git_head(worktree: Path) -> str:
    proc = _verify_facade().subprocess.run(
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
    proc = _verify_facade().subprocess.run(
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
            _verify_facade().os.fsync(f.fileno())  # (1) temp-file fsync
        _verify_facade().os.replace(tmp, dest)  # (2) replace onto dest
        dir_fd = _verify_facade().os.open(str(runs_dir), _verify_facade().os.O_RDONLY)
        try:
            _verify_facade().os.fsync(dir_fd)  # (3) directory fsync
        finally:
            _verify_facade().os.close(dir_fd)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass

def _atomic_write_json(path: Path, obj: Any, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (_verify_facade().json.dumps(obj, indent=2, sort_keys=True) + "\n").encode("utf-8")
    tmp = path.parent / f".{path.name}.tmp.{_verify_facade().os.getpid()}"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            _verify_facade().os.fsync(f.fileno())
        _verify_facade().os.replace(tmp, path)
        if mode is not None:
            _verify_facade().os.chmod(path, mode)
        dir_fd = _verify_facade().os.open(str(path.parent), _verify_facade().os.O_RDONLY)
        try:
            _verify_facade().os.fsync(dir_fd)
        finally:
            _verify_facade().os.close(dir_fd)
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
    worktree_p = _verify_facade()._resolve_worktree(layout, tag, worktree)
    state = _verify_facade().read_state(layout, tag)
    sprint = _verify_facade().load_sprint_toml(layout, tag)
    contract_name = state["active_contract"]
    oracle_name = state["active_oracle"]
    contract = _verify_facade().json.loads((layout.sprint_dir(tag) / contract_name).read_text(encoding="utf-8"))
    base_sha = contract["base_sha"]
    head = _verify_facade()._git_head(worktree_p) if worktree_p is not None else ("0" * 40)
    oracle_dir = layout.sprint_dir(tag) / oracle_name

    # Validate closure_path existence for CLI (UsageError raised by cmd); here FileNotFoundError
    if closure_path is not None:
        cp = Path(closure_path)
        if not cp.is_file():
            raise FileNotFoundError(str(cp))

    steps: list[_verify_facade().StepResult] = []
    halt: dict[str, str] | None = None
    closure_obj: dict[str, Any] | None = None
    stamped_parent: str | None = None
    stage_name = "offline"

    # 1. selftests
    self_results = _verify_facade().run_selftests()
    if any(s.exit_code != 0 for s in self_results):
        halt = {"reason": "selftest_failed"}
        steps.extend(self_results)
    else:
        # 2. G1
        g1 = _verify_facade().run_g1(layout, tag)
        steps.append(g1)
        if g1.exit_code == 3:
            halt = {"reason": "integrity_mismatch"}
        else:
            # 3. G2 pre-check (require closure semantics for verify_impl)
            g2, closure_obj = _verify_facade().run_g2_precheck(
                layout,
                tag,
                closure_path=Path(closure_path) if closure_path else None,
                session_info=session_info,
                require_closure=True,
            )
            steps.append(g2)

            blocked = bool(closure_obj and closure_obj.get("reason") == "blocked")
            if blocked:
                stage_name = "blocked_check"
            effective_ff = False if blocked else fail_fast

            # Stamp closure if JSON object (even if schema failed / G2 red), unless halt
            if closure_path is not None and closure_obj is not None:
                closure_seq = _verify_facade().reserve(layout, tag, "closure")
                stamped = dict(closure_obj)
                stamped["kind"] = "closure"
                stamped["seq"] = closure_seq
                stamped["parent"] = contract_name
                stamped_name = _verify_facade().format_artifact_filename("closure", closure_seq)
                _verify_facade()._atomic_write_json(layout.runs_dir(tag) / stamped_name, stamped)
                _verify_facade().update_state(layout, tag, {"closures_submitted": state.get("closures_submitted", 0) + 1})
                state = _verify_facade().read_state(layout, tag)
                stamped_parent = stamped_name

            if session_info and session_info.get("hard_cap") and g2.exit_code != 0:
                # hard_caps_tripped incremented for hard_cap red (non-halt)
                _verify_facade().update_state(
                    layout,
                    tag,
                    {"hard_caps_tripped": int(state.get("hard_caps_tripped", 0)) + 1},
                )
                state = _verify_facade().read_state(layout, tag)

            continue_pipeline = g2.exit_code == 0 or (blocked and not effective_ff) or (not effective_ff and g2.exit_code != 0)
            # Actually: if G2 failed and fail_fast and not blocked, stop before G3
            stop_early = g2.exit_code != 0 and effective_ff and not blocked

            if not stop_early and worktree_p is not None:
                for runner in (
                    lambda: _verify_facade().run_g3(layout, tag, worktree_p),
                    lambda: _verify_facade().run_g4(layout, tag, worktree_p),
                    lambda: _verify_facade().run_g5(layout, tag, worktree_p, closure_obj),
                    lambda: _verify_facade().run_g6(layout, tag, worktree_p),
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

            if halt is None and not stop_early and worktree_p is not None and closure_path is not None:
                # O1
                run_o1_now = True
                if blocked:
                    bs = (closure_obj or {}).get("blocking_step") or ""
                    run_o1_now = bs.startswith("O1:")
                if run_o1_now:
                    o1_steps = _verify_facade().run_o1(
                        oracle_dir,
                        worktree_p,
                        target_cmd=sprint.get("target_cmd") or None,
                    )
                    for s in o1_steps:
                        steps.append(s)
                        if s.exit_code != 0 and effective_ff:
                            stop_early = True
                            break

            if halt is None and not stop_early and worktree_p is not None and closure_path is not None:
                repo_test_cmd = sprint.get("repo_test_cmd")
                o2_steps = _verify_facade().run_o2(worktree_p, repo_test_cmd=repo_test_cmd)
                steps.extend(o2_steps)
                if any(s.exit_code != 0 for s in o2_steps) and effective_ff:
                    stop_early = True

            # G2 blocked post-check
            if halt is None and blocked and g2.exit_code == 0:
                # Replace prior G2 with post-check result semantics: append adjudication
                post = _verify_facade().run_g2_blocked_postcheck(layout, tag, closure_obj or {}, steps)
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
        st = _verify_facade().read_state(layout, tag)
        attempts = dict(st.get("attempts") or {})
        attempts["implementer"] = int(attempts.get("implementer", 0)) + 1
        _verify_facade().update_state(layout, tag, {"attempts": attempts})

    # Tripwires (always, except on halt — spec: ALWAYS except on halt)
    tripwires: list[dict[str, Any]] = []
    if halt is None:
        try:
            from actl.session import scan_tripwires

            # Use highest implementer seq from worktree name if possible
            seq_guess = (_verify_facade().parse_seq_from_name(worktree_p.name) if worktree_p is not None else None) or 1
            tripwires = scan_tripwires(layout, tag, seq_guess)
        except Exception:
            tripwires = []

    # Determine exit_code / failing_step / failing_line
    exit_code: int | None
    failing_step: str | None = None
    failing_line: str | None = None

    if halt is not None:
        exit_code = None
        _verify_facade().update_state(layout, tag, {"status": "hold"})
        # For integrity_mismatch, failing_step may still be G1 in some docs but schema allows nulls
        for s in steps:
            if s.exit_code != 0:
                failing_step = s.id
                failing_line = _verify_facade().sanitize_failing_line(s.failing_line or "") if s.failing_line else None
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
                    st = _verify_facade().read_state(layout, tag)
                    min_a = int(sprint.get("min_attempts_before_block", 2))
                    if int(st.get("closures_submitted", 0)) >= min_a:
                        blocked_confirmed = True
                        stage_name = "blocked_check"
                        exit_code = 1
                        failing_step = bs
                        failing_line = _verify_facade().sanitize_failing_line(matched[0].failing_line or "") if matched[0].failing_line else None
                        _verify_facade().update_state(layout, tag, {"status": "hold"})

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
                    _verify_facade().sanitize_failing_line(first_fail.failing_line)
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

    ver_seq = _verify_facade().reserve(layout, tag, "verification")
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
        "failing_line": _verify_facade()._scrub_secrets(failing_line) if failing_line else failing_line,
        "tripwires": [
            {
                **h,
                "excerpt": _verify_facade()._scrub_secrets(str(h.get("excerpt", ""))),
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

    errs = _verify_facade().validate("verification", verification)
    if errs:
        # Fix up common issues before write
        raise ValueError(f"verification schema errors: {errs}")

    runs = layout.runs_dir(tag)
    dest = runs / f"verification-{ver_seq:03d}.json"
    payload_text = _verify_facade()._scrub_secrets(_verify_facade().json.dumps(verification, indent=2, sort_keys=True) + "\n")
    # Re-parse after scrub so schema stays valid JSON
    verification = _verify_facade().json.loads(payload_text)
    payload = (_verify_facade().json.dumps(verification, indent=2, sort_keys=True) + "\n").encode("utf-8")
    _verify_facade()._atomic_write_verification(runs, dest, payload)

    # prior_attempt emission
    if exit_code == 1:
        st = _verify_facade().read_state(layout, tag)
        prior = {
            "diff": _verify_facade()._scrub_secrets(_verify_facade()._git_diff(worktree_p, base_sha) if worktree_p is not None else ""),
            "failing_step": failing_step,
            "failing_line": failing_line,
            "closures_submitted": st.get("closures_submitted", 0),
        }
        perrs = _verify_facade().validate("prior_attempt", prior)
        if perrs:
            raise ValueError(f"prior_attempt schema errors: {perrs}")
        inbox = layout.inbox(tag, "implementer")
        _verify_facade()._atomic_write_json(inbox / "prior_attempt.json", prior, mode=0o440)
    elif exit_code == 0:
        prior_path = layout.inbox(tag, "implementer") / "prior_attempt.json"
        if prior_path.is_file():
            prior_path.unlink()

    # Unlink session log/exit AFTER verification fsync (4)/(5)
    if session_info and session_info.get("name"):
        try:
            from actl.session import session_exit_path, session_log_path

            src_log = session_log_path(session_info["name"])
            src_exit = session_exit_path(session_info["name"])
            if src_log is not None and src_log.is_file():
                _verify_facade().os.unlink(src_log)
            if src_exit is not None and src_exit.is_file():
                _verify_facade().os.unlink(src_exit)
        except OSError:
            pass

    try:
        from actl.escalation import maybe_escalate_after_verify

        maybe_escalate_after_verify(layout, tag, verification, session_info)
    except Exception:
        pass

    if verification.get("exit_code") == 0 and verification.get("halt") is None:
        required = "live" if sprint.get("live_run") == "required" else "offline"
        if verification.get("stage") == required:
            try:
                from actl.curator import maybe_pin_after_verify

                maybe_pin_after_verify(layout, tag, verification, sprint, worktree=worktree_p)
            except Exception:
                pass

    return verification
