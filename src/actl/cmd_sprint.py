"""actl sprint subcommand."""
from __future__ import annotations

import argparse
import json

from actl.errors import StateIntegrityError, UsageError
from actl.layout import Layout
from actl.sprint import close_sprint, create_sprint, load_sprint_toml


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("sprint", help="Sprint management")
    sp = p.add_subparsers(dest="sprint_cmd", required=True)
    new_p = sp.add_parser("new", help="Create a new sprint")
    new_p.add_argument("slug")
    new_p.add_argument("--spec")
    new_p.add_argument("--json", action="store_true")
    new_p.set_defaults(func=handler_new)
    close_p = sp.add_parser("close", help="Close a sprint")
    close_p.add_argument("sprint_tag")
    close_p.add_argument("--force", action="store_true")
    close_p.add_argument("--prune-workspaces", action="store_true")
    close_p.add_argument("--json", action="store_true")
    close_p.set_defaults(func=handler_close)
    amend_p = sp.add_parser("amend", help="Amend sprint.toml")
    amend_p.add_argument("sprint_tag")
    amend_p.add_argument("--set", dest="sets", action="append", default=[])
    amend_p.add_argument("--json", action="store_true")
    amend_p.set_defaults(func=handler_amend)


def handler_new(args: argparse.Namespace, layout: Layout) -> int:
    try:
        result = create_sprint(layout, args.slug, spec_path=args.spec)
    except (ValueError, FileNotFoundError) as e:
        raise UsageError(str(e)) from e
    except OSError as e:
        raise StateIntegrityError(str(e)) from e
    if args.json:
        print(json.dumps(result))
    else:
        print(f"created sprint {result['sprint_tag']}")
    return 0


def handler_close(args: argparse.Namespace, layout: Layout) -> int:
    try:
        result = close_sprint(
            layout,
            args.sprint_tag,
            force=args.force,
            prune_workspaces=args.prune_workspaces,
        )
    except (ValueError, FileNotFoundError) as e:
        raise UsageError(str(e)) from e
    except OSError as e:
        raise StateIntegrityError(str(e)) from e
    if args.json:
        print(json.dumps(result))
    else:
        print(f"closed sprint {args.sprint_tag}")
    return 0


def handler_amend(args: argparse.Namespace, layout: Layout) -> int:
    from actl.escalation import frozen_amend_allowed
    from actl.promote import _write_sprint_toml

    tag = args.sprint_tag
    try:
        sprint = load_sprint_toml(layout, tag)
    except (ValueError, FileNotFoundError) as e:
        raise UsageError(str(e)) from e
    status = str(sprint.get("status") or "")
    if status == "frozen" and not frozen_amend_allowed(layout, tag):
        raise StateIntegrityError(
            "actl sprint amend rejected: sprint.status == frozen without a new-epoch contract mint"
        )
    for item in args.sets or []:
        if "=" not in str(item):
            raise UsageError(f"invalid --set {item!r}")
        key, raw = str(item).split("=", 1)
        if raw.isdigit():
            sprint[key] = int(raw)
        else:
            sprint[key] = raw
    try:
        _write_sprint_toml(layout.sprint_toml(tag), sprint)
    except OSError as e:
        raise StateIntegrityError(str(e)) from e
    if args.json:
        print(json.dumps({"ok": True, "sprint_tag": tag, "status": sprint.get("status")}))
    else:
        print(f"amended sprint {tag}")
    return 0
