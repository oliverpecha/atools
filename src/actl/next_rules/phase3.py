"""Phase 3 next-rules for implementer stage (S1-R12)."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any, Callable

from actl.ids import parse_seq_from_name
from actl.layout import Layout
from actl.seq import read_state
from actl.sprint import load_sprint_toml

PRIORITY = 30


def _verification_files(layout: Layout, tag: str) -> list[dict[str, Any]]:
    runs = layout.runs_dir(tag)
    docs: list[dict[str, Any]] = []
    if not runs.is_dir():
        return docs
    for p in sorted(runs.glob("verification-*.json")):
        try:
            docs.append(json.loads(p.read_text(encoding="utf-8")))
        except Exception:
            continue
    docs.sort(key=lambda d: int(d.get("seq", 0)))
    return docs


def _last_ws_seq(layout: Layout, tag: str) -> int:
    ws_root = layout.root / "sprints" / layout.repo / tag / "workspaces"
    best = 0
    if not ws_root.is_dir():
        return 0
    for child in ws_root.iterdir():
        if not child.is_dir():
            continue
        if not child.name.startswith("implementer-"):
            continue
        seq = parse_seq_from_name(child.name)
        if seq is not None and seq > best:
            best = seq
    return best


def _session_running(name: str, session_probe: Callable | None) -> bool:
    if session_probe is not None:
        info = session_probe(name)
        if isinstance(info, dict):
            if info.get("lost"):
                return False
            if "running" in info:
                return bool(info["running"])
            if info.get("exit_code") is not None:
                return False
            return True
        return bool(info)
    try:
        proc = subprocess.run(
            ["tmux", "has-session", "-t", name],
            capture_output=True,
            stdin=subprocess.DEVNULL,
        )
        return proc.returncode == 0
    except OSError:
        return False


def _session_lost(name: str, session_probe: Callable | None) -> bool:
    if session_probe is not None:
        info = session_probe(name)
        if isinstance(info, dict):
            return bool(info.get("lost"))
        return False
    from router.process import read_exit_code

    if _session_running(name, None):
        return False
    return read_exit_code(name) is None


def _closure_stamped(layout: Layout, tag: str, last_ver: dict[str, Any] | None) -> bool:
    if last_ver is None:
        return False
    parent = last_ver.get("parent")
    if not parent:
        return False
    return (layout.runs_dir(tag) / parent).is_file()


def evaluate(
    layout: Layout,
    tag: str,
    session_probe: Callable | None = None,
) -> dict[str, str] | None:
    state = read_state(layout, tag)
    if state.get("active_stage") != "implementer":
        return None

    if state.get("status") == "hold":
        return {
            "action": "hold_owner",
            "command": "",
            "reason": "Sprint is on hold for owner review",
        }

    if state.get("status") != "running":
        return None

    outbox_closure = layout.outbox(tag, "implementer") / "closure.json"
    vers = _verification_files(layout, tag)
    # Prefer the highest meaningful verification. Trailing parent=null G2 records
    # from lost-session / missing-outbox CLI probes (S1A-16) must not hide an
    # earlier confirmed blocked_check or planted green/red decision artifact.
    last_ver = None
    for v in reversed(vers):
        if (
            v.get("parent") is None
            and v.get("failing_step") == "G2"
            and v.get("exit_code") == 1
            and v.get("stage") in (None, "offline", "guards")
        ):
            continue
        last_ver = v
        break
    if last_ver is None and vers:
        last_ver = vers[-1]
    last_ws_seq = _last_ws_seq(layout, tag)
    tmux_sessions = list(state.get("tmux_sessions") or [])

    # 1. Active session running
    if tmux_sessions:
        s = tmux_sessions[-1]
        if _session_running(s, session_probe):
            return {
                "action": "wait",
                "command": f"actl wait {s} --sprint {tag}",
                "reason": "Implementer session in progress",
            }
        # 2. Session lost
        if _session_lost(s, session_probe):
            return {
                "action": "verify",
                "command": f"actl verify-impl --sprint {tag}",
                "reason": "Session lost without exit code; record red G2 verification",
            }

    # 3. Unverified closure in outbox
    if outbox_closure.is_file():
        needs = (
            last_ver is None
            or int(last_ver.get("seq", 0)) < last_ws_seq
            or not _closure_stamped(layout, tag, last_ver)
        )
        if needs:
            return {
                "action": "verify",
                "command": f"actl verify-impl --sprint {tag} --closure {outbox_closure}",
                "reason": "Closure submitted for verification",
            }

    # 4. Finished workspace without closure
    if last_ws_seq > 0 and (last_ver is None or int(last_ver.get("seq", 0)) < last_ws_seq) and not outbox_closure.is_file():
        return {
            "action": "verify",
            "command": f"actl verify-impl --sprint {tag}",
            "reason": "Session finished without closure; record red G2 verification",
        }

    # 5. Verified blocked closure confirmed
    if (
        last_ver is not None
        and last_ver.get("stage") == "blocked_check"
        and last_ver.get("failing_step") != "G2"
    ):
        return {
            "action": "hold_owner",
            "command": "",
            "reason": "Implementer blocked with verified rationale",
        }

    # 6. Last verification green
    if last_ver is not None and last_ver.get("exit_code") == 0:
        return {
            "action": "done",
            "command": "",
            "reason": "green: nothing more in Stage 1",
        }

    sprint = load_sprint_toml(layout, tag)
    max_impl = int((sprint.get("max_attempts") or {}).get("implementer", 2))
    attempts = int((state.get("attempts") or {}).get("implementer", 0))
    grants = int((state.get("grants") or {}).get("implementer", 0))

    # 7. Red, budget exhausted
    if last_ver is not None and last_ver.get("exit_code") == 1 and attempts >= max_impl + grants:
        return {
            "action": "escalate_attempts",
            "command": "",
            "reason": "Implementer attempt limit reached",
        }

    # 8. Red, on granted attempts
    if (
        last_ver is not None
        and last_ver.get("exit_code") == 1
        and attempts >= max_impl
        and attempts < max_impl + grants
    ):
        return {
            "action": "dispatch",
            "command": f"actl dispatch-impl --sprint {tag}",
            "reason": "Dispatching granted implementer attempt",
        }

    # 9. Red, attempts remaining
    if last_ver is not None and last_ver.get("exit_code") == 1 and attempts < max_impl:
        return {
            "action": "dispatch",
            "command": f"actl dispatch-impl --sprint {tag}",
            "reason": "Retry implementer attempt after red verification",
        }

    # 10. Initial dispatch
    return {
        "action": "dispatch",
        "command": f"actl dispatch-impl --sprint {tag}",
        "reason": "Initial implementer attempt dispatch",
    }
