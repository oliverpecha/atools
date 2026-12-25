"""actl verify-impl subcommand (S1-R11)."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from actl.errors import UsageError
from actl.layout import Layout
from actl.verify import verify_impl

_EXIT_CODE_RE = re.compile(r"[0-9]+\Z")


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("verify-impl", help="Run Stage 1 offline verification")
    p.add_argument("--sprint", required=True)
    p.add_argument("--closure", default=None)
    p.add_argument("--worktree", default=None)
    p.add_argument("--no-fail-fast", action="store_true")
    p.add_argument("--strict-tripwire", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=handler)


def _router_session_api():
    # Single lazy import site: black-box allowlist permits only this tuple.
    from router.process import list_active_tmux_sessions, read_exit_code

    return list_active_tmux_sessions, read_exit_code


def _ledger_exit_code(layout: Layout, tag: str, session_name: str) -> int | None:
    path = layout.runs_dir(tag).parent / "runs-sessions" / "implementer" / f"{session_name}.exit"
    try:
        text = path.read_text(encoding="utf-8").strip()
    except Exception:
        return None
    if _EXIT_CODE_RE.fullmatch(text):
        return int(text)
    return None


def _session_info_from_state(layout: Layout, tag: str) -> dict | None:
    try:
        from actl.seq import read_state

        list_active_tmux_sessions, read_exit_code = _router_session_api()

        st = read_state(layout, tag)
        sessions = list(st.get("tmux_sessions") or [])
        if not sessions:
            return None
        s = sessions[-1]
        active = list_active_tmux_sessions()
        if s in active:
            return None
        ec = read_exit_code(s)
        if ec is None:
            ec = _ledger_exit_code(layout, tag, s)
        if ec is None:
            return {
                "name": s,
                "exit_code": None,
                "hard_cap": False,
                "lost": True,
                "log_sha256": None,
            }
        if ec in (124, 137):
            return {
                "name": s,
                "exit_code": ec,
                "hard_cap": True,
                "lost": False,
                "log_sha256": None,
            }
    except Exception:
        return None
    return None


def _pop_inactive_tmux_sessions(layout: Layout, tag: str) -> None:
    from actl.seq import read_state, update_state

    list_active_tmux_sessions, _read_exit_code = _router_session_api()
    active = list_active_tmux_sessions()
    state = read_state(layout, tag)
    sessions = list(state.get("tmux_sessions") or [])
    kept = [s for s in sessions if s in active]
    if kept != sessions:
        update_state(layout, tag, {"tmux_sessions": kept})


def handler(args: argparse.Namespace, layout: Layout) -> int:
    closure = Path(args.closure) if args.closure else None
    if closure is not None and not closure.is_file():
        raise UsageError(f"closure path does not exist or is not a file: {closure}")
    worktree = Path(args.worktree) if args.worktree else None
    session_info = _session_info_from_state(layout, args.sprint)
    try:
        ver = verify_impl(
            layout,
            args.sprint,
            closure_path=closure,
            worktree=worktree,
            fail_fast=not bool(args.no_fail_fast),
            session_info=session_info,
            strict_tripwire=bool(args.strict_tripwire),
        )
    except FileNotFoundError as exc:
        raise UsageError(str(exc)) from exc
    except ValueError as exc:
        raise UsageError(str(exc)) from exc

    if layout.state_file(args.sprint).is_file():
        _pop_inactive_tmux_sessions(layout, args.sprint)

    if args.json:
        print(json.dumps(ver, indent=2))

    if ver.get("halt") is not None:
        return 3
    ec = ver.get("exit_code")
    if ec == 0:
        return 0
    if ec == 1:
        return 1
    return 3
