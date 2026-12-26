"""CLI: actl curate — Stage 5 curator staging, Edge 1 verify, apply, closeout."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from actl.curator import curate_sprint
from actl.errors import UsageError
from actl.ids import validate_sprint_tag
from actl.layout import Layout


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("curate", help="Stage 5 curator inputs, Edge 1 checks, apply, closeout")
    p.add_argument("--sprint", required=True)
    p.add_argument("--stage", action="store_true")
    p.add_argument("--verify", action="store_true")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--closeout", action="store_true")
    p.add_argument("--curation-plan", default=None, metavar="DIR")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=handler)


def handler(args: argparse.Namespace, layout: Layout) -> int:
    if not validate_sprint_tag(args.sprint):
        raise UsageError(f"Invalid sprint tag: {args.sprint!r}")
    plan = Path(args.curation_plan) if args.curation_plan else None
    result = curate_sprint(
        layout,
        args.sprint,
        stage=bool(args.stage),
        verify=bool(args.verify),
        apply=bool(args.apply),
        closeout=bool(args.closeout),
        curation_plan=plan,
    )
    if args.json:
        payload = dict(result)
        report = payload.get("report")
        if isinstance(report, dict):
            payload["report"] = {
                k: (
                    {"ok": v.ok, "check_id": v.check_id, "errors": list(v.errors)}
                    if hasattr(v, "ok")
                    else v
                )
                for k, v in report.items()
            }
        print(json.dumps(payload, sort_keys=True, default=str))
    else:
        action = result.get("action") or ("closeout" if args.closeout else "curate")
        print(f"{action}: ok={result.get('ok')}")
    if result.get("ok") is False:
        return 1
    return 0
