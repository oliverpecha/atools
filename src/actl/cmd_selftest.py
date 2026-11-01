"""actl selftest subcommand (S1-R11.3)."""
from __future__ import annotations

import argparse
import json

from actl.layout import Layout
from actl.verify import run_selftests


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("selftest", help="Run Stage 1 guard self-tests")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=handler)


def handler(args: argparse.Namespace, layout: Layout) -> int:
    steps = run_selftests()
    ok = all(s.exit_code == 0 for s in steps)
    exit_code = 0 if ok else 3
    if args.json:
        print(
            json.dumps(
                {
                    "ok": ok,
                    "exit_code": exit_code,
                    "steps": [
                        {
                            "id": s.id,
                            "cmd": s.cmd,
                            "exit_code": s.exit_code,
                            "output_sha256": s.output_sha256,
                            "failing_line": s.failing_line,
                        }
                        for s in steps
                    ],
                },
                indent=2,
            )
        )
    return exit_code
