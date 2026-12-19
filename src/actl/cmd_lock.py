"""CLI: actl lock --sprint <tag>."""
from __future__ import annotations
import argparse
import json
from actl.layout import Layout
from actl.qualify import lock_oracle
def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("lock", help="Lock a qualified oracle and mint a contract")
    parser.add_argument("--sprint", required=True)
    parser.add_argument("--json", action="store_true")
    parser.set_defaults(func=handler)
def handler(args: argparse.Namespace, layout: Layout) -> int:
    doc = lock_oracle(layout, args.sprint)
    print(json.dumps(doc, sort_keys=True) if args.json else (f"locked oracle={doc['oracle']} contract={doc['contract']['id']}" if doc.get("locked") else f"locked=false route={doc.get('route')}"))
    return 0
