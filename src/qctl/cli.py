#!/usr/bin/env python3
"""qctl entrypoint. Lease commands stay here; everything else goes to scheduler.main."""
from __future__ import annotations

import argparse
import contextlib
import io
import pathlib
import sys
from typing import List, Optional, Sequence

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from qctl import autopilot, hold_admin, scheduler, tui

_INTERCEPTED = {
    "hold", "resume", "with-hold", "ref-ff", "wt-prune", "defer", "tick", "daemon",
    "config", "submit", "wait", "sync-pin", "stage-stack", "lessons", "recover", "cutover",
}
_EXTRA_HELP = """
lease admin:
  with-hold            Acquire a hold, run a command, always release
  ref-ff               Zero-wait fast-forward of a disjoint ref
  wt-prune             Zero-wait prune of a merged disjoint worktree
  defer                Run a command after a wave completes

autopilot:
  config               Show or set role -> arouter <engine>:<tier> routing
  submit               Validate & submit workload.json or bundle dir (non-root inbox drop)
  wait                 Stream wave phase transitions until WAVE_COMPLETED
  sync-pin             Re-pin launchkit SHA256SUMS into limits.json
  stage-stack          Merge a wave's passing branches into a wip/* ref
  lessons              Print or append stigmergic one-line rules
  recover              Recover helper (disjoint module; clear message if absent)
  cutover              Read-only preview & Owner command for wip/* -> main cutover
"""


def _scheduler_help() -> str:
    buf = io.StringIO()
    argv = sys.argv
    try:
        sys.argv = ["qctl", "--help"]
        with contextlib.redirect_stdout(buf):
            try:
                scheduler.main()
            except SystemExit:
                pass
    finally:
        sys.argv = argv
    return buf.getvalue()


def _print_help() -> None:
    text = _scheduler_help().rstrip()
    print(text)
    print(_EXTRA_HELP.rstrip())


def _hold_parser(prog: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog)
    parser.add_argument("--ttl", default="5m")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--wait-timeout", dest="wait_timeout", type=int, default=None)
    parser.add_argument("--repo", default=None)
    parser.add_argument("--ref", default=None)
    parser.add_argument("--reason", dest="reason_flag", default=None)
    parser.add_argument("--force-ttl", action="store_true")
    parser.add_argument("reason_pos", nargs="*")
    return parser


def _reason(ns: argparse.Namespace) -> str:
    parts: List[str] = []
    if ns.reason_flag:
        parts.append(str(ns.reason_flag))
    if ns.reason_pos:
        parts.append(" ".join(ns.reason_pos))
    return " ".join(parts).strip()


def _bind_hold(ns: argparse.Namespace) -> argparse.Namespace:
    ns.reason = _reason(ns)
    ns.ttl = ns.ttl
    return ns


def _split_command(argv: Sequence[str]) -> tuple:
    items = list(argv)
    if "--" in items:
        index = items.index("--")
        return items[:index], items[index + 1 :]
    return items, []


def _parse(parser: argparse.ArgumentParser, argv: Sequence[str]) -> Optional[argparse.Namespace]:
    try:
        return parser.parse_args(list(argv))
    except SystemExit as exc:
        code = exc.code
        raise SystemExit(0 if code is None else code)


def _cmd_recover(argv: List[str]) -> int:
    try:
        from qctl import recover
    except ImportError:
        print("qctl recover: qctl.recover is not merged yet", file=sys.stderr)
        return 1
    if recover is None:
        print("qctl recover: qctl.recover is not merged yet", file=sys.stderr)
        return 1
    cmd_fn = getattr(recover, "cmd_recover", None)
    if callable(cmd_fn):
        return int(cmd_fn(scheduler.QueueContext(), argv))
    main = getattr(recover, "main", None)
    if not callable(main):
        print("qctl recover: qctl.recover.cmd_recover is missing", file=sys.stderr)
        return 1
    try:
        return int(main(argv))
    except TypeError:
        return int(main())


def _dispatch(cmd: str, argv: List[str]) -> int:
    if cmd == "tick":
        return int(scheduler.main())
    if cmd == "recover":
        return _cmd_recover(argv)
    ctx = scheduler.QueueContext()
    if cmd == "config":
        from qctl import role_config
        return role_config.cmd_config(ctx, _parse(role_config.config_parser(), argv))
    if cmd == "submit":
        return autopilot.cmd_submit(ctx, _parse(autopilot.submit_parser(), argv))
    if cmd == "wait":
        return autopilot.cmd_wait(ctx, _parse(autopilot.wait_parser(), argv))
    if cmd == "sync-pin":
        return autopilot.cmd_sync_pin(ctx, _parse(autopilot.sync_pin_parser(), argv))
    if cmd == "stage-stack":
        return autopilot.cmd_stage_stack(ctx, _parse(autopilot.stage_stack_parser(), argv))
    if cmd == "lessons":
        return autopilot.cmd_lessons(ctx, _parse(autopilot.lessons_parser(), argv))
    if cmd == "cutover":
        return autopilot.cmd_cutover(ctx, argv)
    if cmd == "daemon":
        return hold_admin.cmd_daemon(ctx)
    if cmd == "hold":
        ns = _bind_hold(_parse(_hold_parser("qctl hold"), argv))
        return hold_admin.cmd_hold(ctx, ns)
    if cmd == "resume":
        parser = argparse.ArgumentParser(prog="qctl resume")
        parser.add_argument("--repo", default=None)
        parser.add_argument("--ref", default=None)
        return hold_admin.cmd_resume(ctx, _parse(parser, argv))
    if cmd == "with-hold":
        opt, command = _split_command(argv)
        ns = _bind_hold(_parse(_hold_parser("qctl with-hold"), opt))
        return hold_admin.cmd_with_hold(ctx, ns, command)
    if cmd == "ref-ff":
        parser = argparse.ArgumentParser(prog="qctl ref-ff")
        parser.add_argument("repo")
        parser.add_argument("target_ref")
        parser.add_argument("source_ref")
        return hold_admin.cmd_ref_ff(ctx, _parse(parser, argv))
    if cmd == "wt-prune":
        parser = argparse.ArgumentParser(prog="qctl wt-prune")
        parser.add_argument("--merged-into", dest="merged_into", default="HEAD")
        parser.add_argument("repo")
        parser.add_argument("targets", nargs="+")
        return hold_admin.cmd_wt_prune(ctx, _parse(parser, argv))
    if cmd == "defer":
        opt, command = _split_command(argv)
        parser = argparse.ArgumentParser(prog="qctl defer")
        parser.add_argument("--after-wave", dest="after_wave", default=None)
        parser.add_argument("--id", dest="label", default=None)
        parser.add_argument("--run-on-any-exit", action="store_true")
        parser.add_argument("--list", action="store_true")
        ns = _parse(parser, opt)
        return hold_admin.cmd_defer(ctx, ns, command)
    print(f"FATAL: unhandled command {cmd}", file=sys.stderr)
    return 2


def main(argv: Optional[Sequence[str]] = None) -> int:
    hold_admin.install_lock_wrapper()
    if argv is not None:
        sys.argv = ["qctl", *list(argv)]
    args = list(sys.argv[1:])
    if not args or args[0] in ("-h", "--help"):
        _print_help()
        return 0
    cmd = args[0]
    try:
        if cmd in ("status", "live"):
            rc = tui.cmd_status(scheduler.QueueContext(), args[1:])
            if rc is not None:
                return rc
        if cmd in _INTERCEPTED:
            return _dispatch(cmd, args[1:])
        return int(scheduler.main())
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        return int(code)


if __name__ == "__main__":
    sys.exit(main())
