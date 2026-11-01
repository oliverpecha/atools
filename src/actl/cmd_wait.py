"""actl wait subcommand (S1-R11 / S1-R14)."""
from __future__ import annotations

import argparse
import json

from actl.errors import EnvError, UsageError
from actl.layout import Layout
from actl.session import compute_wait_timeout, wait_session
from actl.sprint import load_sprint_toml


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("wait", help="Wait for an implementer tmux session")
    p.add_argument("session_name")
    p.add_argument("--sprint", required=True)
    p.add_argument("--timeout", type=float, default=None)
    p.add_argument("--poll-interval", type=float, default=1.0)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=handler)


def handler(args: argparse.Namespace, layout: Layout) -> int:
    try:
        if args.timeout is None:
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

    if args.json:
        print(json.dumps(info, indent=2))
    return 0
