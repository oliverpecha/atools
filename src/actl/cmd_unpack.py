"""CLI: actl unpack (S2-R4)."""
from __future__ import annotations

import argparse
import json

from actl.errors import UsageError
from actl.layout import Layout
from actl.unpack import unpack


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("unpack", help="Unpack a persona response into outbox")
    p.add_argument("purpose")
    p.add_argument("--sprint", required=True)
    p.add_argument("-f", "--file", dest="file_path", default=None)
    p.add_argument("--paste", action="store_true")
    p.add_argument("--drawer", default=None)
    p.add_argument("--turn", dest="turn_id", default=None)
    p.add_argument("--amend", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=handler)


def handler(args: argparse.Namespace, layout: Layout) -> int:
    purpose = args.purpose
    if purpose not in ("architect-intake", "challenger", "architect-review"):
        raise UsageError(f"Unknown purpose: {purpose!r}")
    try:
        doc = unpack(
            layout,
            args.sprint,
            purpose,
            turn_id=args.turn_id,
            file_path=args.file_path,
            paste=bool(args.paste),
            drawer=args.drawer,
            amend=bool(args.amend),
        )
    except FileNotFoundError as e:
        raise UsageError(str(e)) from e
    except ValueError as e:
        raise UsageError(str(e)) from e
    except OSError:
        # Atomic-swap disk failure after rollback: re-raise so callers/tests see
        # OSError. cli.main maps uncaught Exception → exit 3 (known blocker).
        raise
    if args.json:
        print(json.dumps(doc))
    else:
        if doc["ok"]:
            print(f"ok turn={doc['turn_id']} outputs={len(doc['outputs'])}")
        else:
            err = doc["errors"][0] if doc["errors"] else {}
            print(
                f"FAIL turn={doc['turn_id']} code={err.get('code')} "
                f"repair={doc.get('repair_path')}",
                file=__import__("sys").stderr,
            )
    return 0 if doc["ok"] else 2
