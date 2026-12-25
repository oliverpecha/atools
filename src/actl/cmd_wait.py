"""actl wait subcommand (S1-R11 / S1-R14)."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil

from actl.errors import EnvError, UsageError
from actl.ids import parse_seq_from_name
from actl.layout import Layout
from actl.seq import read_state, update_state
from actl.session import archive_session_log, compute_wait_timeout, wait_session
from actl.sprint import load_sprint_toml

_SESSION_SEQ_RE = re.compile(r"-([0-9]{3,})\Z")


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("wait", help="Wait for an implementer tmux session")
    p.add_argument("session_name")
    p.add_argument("--sprint", default=None)
    p.add_argument("--timeout", type=float, default=None)
    p.add_argument("--poll-interval", type=float, default=1.0)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=handler)


def _seq_from_session_name(session_name: str) -> int | None:
    seq = parse_seq_from_name(session_name)
    if seq is not None:
        return seq
    match = _SESSION_SEQ_RE.search(session_name or "")
    if match:
        return int(match.group(1))
    return None


def handler(args: argparse.Namespace, layout: Layout) -> int:
    # Environment probe first so missing tmux maps to exit 4 even without --sprint (P-S1-28).
    if shutil.which("tmux") is None:
        raise EnvError("tmux not found")

    bound_session_dir = False
    had_session_dir = "ATOOLS_SESSION_DIR" in os.environ
    prev_session_dir = os.environ.get("ATOOLS_SESSION_DIR")
    try:
        if args.sprint and not str(os.environ.get("ATOOLS_SESSION_DIR") or "").strip():
            ledger = layout.runs_dir(args.sprint).parent / "runs-sessions" / "implementer"
            os.environ["ATOOLS_SESSION_DIR"] = str(ledger)
            bound_session_dir = True
        try:
            if args.timeout is None:
                if not args.sprint:
                    raise UsageError("--sprint is required when --timeout is omitted")
                sprint = load_sprint_toml(layout, args.sprint)
                timeout_s = compute_wait_timeout(sprint)
            else:
                timeout_s = int(args.timeout)
            info = wait_session(
                args.session_name,
                timeout_s=timeout_s,
                poll_interval_s=float(args.poll_interval),
            )
        except ValueError as exc:
            raise UsageError(str(exc)) from exc
        except RuntimeError as exc:
            raise EnvError(str(exc)) from exc

        if args.sprint and layout.state_file(args.sprint).is_file():
            seq = _seq_from_session_name(args.session_name)
            if seq is not None:
                archive_session_log(layout, args.sprint, seq, args.session_name)
            state = read_state(layout, args.sprint)
            sessions = [s for s in (state.get("tmux_sessions") or []) if s != args.session_name]
            update_state(layout, args.sprint, {"tmux_sessions": sessions})

        if args.json:
            print(json.dumps(info, indent=2))
        return 0
    finally:
        if bound_session_dir:
            if had_session_dir:
                os.environ["ATOOLS_SESSION_DIR"] = prev_session_dir or ""
            else:
                os.environ.pop("ATOOLS_SESSION_DIR", None)
