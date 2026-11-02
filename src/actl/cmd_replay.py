"""CLI: actl replay (S2-R8)."""
from __future__ import annotations

import argparse
import json

from actl.errors import UsageError
from actl.layout import Layout
from actl.replay import replay_turn


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("replay", help="Re-evaluate a turn in scratch")
    p.add_argument("turn_id")
    p.add_argument("--sprint", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=handler)


def handler(args: argparse.Namespace, layout: Layout) -> int:
    try:
        doc = replay_turn(layout, args.turn_id, tag=args.sprint)
    except FileNotFoundError as e:
        raise UsageError(str(e)) from e
    except ValueError as e:
        raise UsageError(str(e)) from e
    if args.json:
        print(json.dumps(doc))
    else:
        status = "match" if doc["match"] else "MISMATCH"
        print(f"{status} turn={doc['turn_id']} diffs={len(doc['diffs'])}")
        for d in doc["diffs"]:
            print(f"  - {d}")
    return 0 if doc["match"] else 1
