"""CLI: actl promote (S2-R9)."""
from __future__ import annotations

import argparse
import json

from actl.errors import UsageError
from actl.layout import Layout
from actl.promote import promote_role


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("promote", help="Promote role outbox into records/")
    p.add_argument("role")
    p.add_argument("--sprint", required=True)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=handler)


def handler(args: argparse.Namespace, layout: Layout) -> int:
    try:
        doc = promote_role(layout, args.sprint, args.role)
    except (ValueError, FileNotFoundError) as e:
        raise UsageError(str(e)) from e
    if args.json:
        print(json.dumps(doc))
    else:
        print(
            f"ok role={doc['role']} promoted={len(doc['promoted'])} "
            f"staged_to={doc['staged_to']}"
        )
    return 0
