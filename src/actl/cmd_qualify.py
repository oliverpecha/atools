"""CLI: actl qualify --sprint <tag>."""
from __future__ import annotations
import argparse
import json
from actl.layout import Layout
from actl.qualify import qualify_oracle
def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("qualify", help="Qualify the active oracle draft")
    parser.add_argument("--sprint", required=True)
    parser.add_argument("--json", action="store_true")
    parser.set_defaults(func=handler)
def handler(args: argparse.Namespace, layout: Layout) -> int:
    doc = qualify_oracle(layout, args.sprint)
    print(json.dumps(doc, sort_keys=True) if args.json else f"qualification {doc['id']} diagnostic_case={doc['diagnostic_case']}")
    return 0
