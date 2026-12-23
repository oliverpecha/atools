"""CLI: actl bundle (S2-R2)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from actl.bundle import DEFAULT_MAX_CHARS, bundle_turn, emit_helpers
from actl.errors import UsageError
from actl.layout import Layout


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("bundle", help="Assemble a persona prompt bundle")
    p.add_argument("purpose")
    p.add_argument("--sprint", required=True)
    p.add_argument("--out", default=None)
    p.add_argument("--osc52", action="store_true")
    p.add_argument("--clip", action="store_true")
    p.add_argument("--include", action="append", default=[])
    p.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS)
    p.add_argument("--model", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=handler)


def handler(args: argparse.Namespace, layout: Layout) -> int:
    if args.out == "-" and args.json:
        raise UsageError("--out - and --json are mutually exclusive")
    if not args.model:
        print(
            "note: --model omitted; recording model_hint='unknown'",
            file=sys.stderr,
        )
    try:
        doc = bundle_turn(
            layout,
            args.sprint,
            args.purpose,
            includes=list(args.include or []),
            max_chars=int(args.max_chars),
            model=args.model,
        )
    except FileNotFoundError as e:
        raise UsageError(str(e)) from e
    except ValueError as e:
        raise UsageError(str(e)) from e

    bundle_text = doc.pop("bundle_text")
    emit_helpers(bundle_text, osc52=bool(args.osc52), clip=bool(args.clip))

    if args.out:
        if args.out == "-":
            sys.stdout.write(bundle_text)
            if not bundle_text.endswith("\n"):
                sys.stdout.write("\n")
        else:
            Path(args.out).write_text(bundle_text, encoding="utf-8")

    if args.json:
        print(json.dumps(doc))
    elif args.out != "-":
        print(
            f"ok turn={doc['turn_id']} chars={doc['chars']} "
            f"sha256={doc['bundle_sha256'][:12]}…"
        )
    return 0
