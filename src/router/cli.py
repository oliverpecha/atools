import sys
import os
from router.config import load_tier_config, TIER_MAP
from router.menu import display_interactive_menu
from router.process import (
    print_sessions,
    attach_session,
    tail_logs,
    kill_session,
    resume_tracked_session,
)

def print_help() -> None:
    help_text = """
CURSOR AGENT ROUTER (arouter) - Help & Reference
======================================================================
The agent router manages dynamic model tiers for Cursor CLI on your VPS,
routing prompts to appropriate models without requiring manual flags.

AVAILABLE TIERS:
  acheap    : Fast, high-efficiency model for quick queries & inspection.
              Invoked via: acheap "your prompt"
  abalanced : Standard workhorse for daily coding, testing, and debugging.
              Invoked via: abalanced "your prompt"
  asmart    : Frontier reasoning for multi-file refactoring and architecture.
              Invoked via: asmart "your prompt"

PROCESS MANAGEMENT & PERSISTENCE:
  arouter ps | list       List running background agent sessions
  arouter attach <label>  Attach live Cursor Agent (tmux PTY). --stream for
                          log proxy (Ctrl+C → shell / resume / kill / asessions)
  arouter logs <label> [--follow] View or follow session log output
  arouter kill <label>    Terminate an active session and clean process tree
  arouter resume <id|label> Resume a finished/timed-out chat (default watchdog 8h)
  arouter fleet [start|stop|status|run]
                          Manage the turn-watcher + Telegram control fleet
                          (default: status; run = foreground loop)
  arouter notify test [msg]
                          Probe Bark / Telegram / ntfy push channels

EXECUTION OPTIONS:
  --detach                Launch detached (new run or resume)
  --label <tag>           arouter label (tmux/metadata; default: arun-<tier>-<ts>)
                          Alias: --name. Cursor chat title is NAME, not label.
  --timeout <dur>         Watchdog (e.g. 5s, 30m, 1h, 8h, off; new runs default 30m, resume 8h)
  --model <spec>          Target a specific model or <provider>:<model> directly
  --thinking <level>      Thinking level (none, minimal, low, medium, high; clamped per model)
  --actions <n>           Max turn/action budget (alias: --max-actions)

COMMAND USAGE:
  arouter                 Launch interactive TUI to reassign model tiers
  arouter --show          Display all active tier assignments
  arouter --show <tier>   Display single tier (e.g. 'arouter --show cheap')
  arouter --help          Display this help overview
  arouter guide | --guide   Operator / LLM usage guide
  arouter readme | --readme Maintainer extension contract

IDENTITY:
  NAME    Cursor chat title (semantic)
  LABEL   arouter tag for attach/kill/resume/sweep of ephemeral jobs
  TIER    cheap|balanced|smart|auto, or agent (live), or none (resumed agent)

DEVICE NOTIFICATIONS:
  When a run writes ~/.atools/arouter/sessions/<name>.exit, arouter can POST the
  title plus the final agent excerpt to a phone/desktop topic:
    export ATOOLS_NOTIFY_URL=https://ntfy.sh/<your-secret-topic>
    # or set "notify": {"url": "https://ntfy.sh/<topic>"} in arouter-config.json
  Per-turn Bark + Telegram (fleet watcher / swipe-reply):
    export ATOOLS_BARK_URL=https://api.day.app/<device_key>
    export ATOOLS_TG_BOT_TOKEN=<bot-token>
    export ATOOLS_TG_CHAT_ID=<chat-id>
    # or notify.bark / notify.telegram in arouter-config.json
  Probe channels:  arouter notify test [msg]
  Fleet daemon:    arouter fleet start|stop|status|run

SHELL WRAPPERS & STDIN PIPING:
  All tier commands accept direct arguments or piped content via stdin:
    cat file.py | acheap "Explain this module"
    cat requirements.txt | abalanced "What dependencies are missing?"
    git diff | asmart "Review staged changes for regressions"
======================================================================
"""
    print(help_text.strip())

def print_active_tiers(tier_filter: str = None, raw: bool = False) -> None:
    cfg = load_tier_config()
    if tier_filter:
        norm = TIER_MAP.get(tier_filter.lower())
        if not norm:
            print(f"⚠️ Invalid tier '{tier_filter}'. Available: cheap, balanced, smart")
            sys.exit(1)
        model = cfg.get(norm, 'auto')
        if raw:
            print(model)
            return
        print(f"  [a{norm:<8}] -> {model:<28}")
        return

    print()
    print("======================================================================")
    print("  CURRENT ACTIVE CURSOR TIERS")
    print("======================================================================")
    for t in ('cheap', 'balanced', 'smart'):
        model = cfg.get(t, 'auto')
        print(f"  [a{t:<8}] -> {model:<28}")
    print("======================================================================")
    print()

def _reject_short_flag(flag: str, long_flag: str) -> int:
    print(f"🚨 [ERROR] Short flag '{flag}' is not supported. Use {long_flag} instead of {flag}.", file=sys.stderr)
    return 2


def main() -> None:
    if len(sys.argv) > 1:
        raw_arg = sys.argv[1]
        arg = raw_arg.lower()
        if raw_arg == '-h':
            sys.exit(_reject_short_flag('-h', '--help'))
        if raw_arg == '-s':
            sys.exit(_reject_short_flag('-s', '--show'))
        if arg in ('--help', 'help'):
            print_help()
            sys.exit(0)
        elif arg in ('--guide', 'guide'):
            from core.docs import print_tool_doc
            sys.exit(print_tool_doc("arouter", "guide"))
        elif arg in ('--readme', 'readme'):
            from core.docs import print_tool_doc
            sys.exit(print_tool_doc("arouter", "readme"))
        elif arg in ('ps', 'list'):
            sys.exit(print_sessions())
        elif arg == 'attach':
            # Default: real Cursor Agent tmux pane. --stream = log proxy.
            force_tmux = None
            for a in sys.argv[2:]:
                if a == "-S":
                    sys.exit(_reject_short_flag("-S", "--stream"))
                if a == "-t":
                    sys.exit(_reject_short_flag("-t", "--tmux"))
            if "--stream" in sys.argv[2:]:
                force_tmux = False
            if "--tmux" in sys.argv[2:]:
                force_tmux = True
            targets = [a for a in sys.argv[2:] if not a.startswith('-')]
            session = targets[0] if targets else ""
            if not session:
                print("Usage: arouter attach <session> [--stream] [--tmux]", file=sys.stderr)
                sys.exit(1)
            _wire_optional_fleet_hooks()
            sys.exit(
                attach_session(
                    session,
                    force_tmux=force_tmux,
                    start_at_end=force_tmux is False,
                    wait_followup=False,
                )
            )
        elif arg == 'logs':
            if len(sys.argv) < 3:
                print("Usage: arouter logs <session> [--follow]", file=sys.stderr)
                sys.exit(1)
            if '-f' in sys.argv[2:]:
                sys.exit(_reject_short_flag('-f', '--follow'))
            session = sys.argv[2]
            follow = '--follow' in sys.argv[3:]
            sys.exit(tail_logs(session, follow=follow))
        elif arg == 'kill':
            session = sys.argv[2] if len(sys.argv) > 2 else ""
            if not session:
                print("Usage: arouter kill <session>", file=sys.stderr)
                sys.exit(1)
            sys.exit(kill_session(session))
        elif arg == 'resume':
            sys.exit(_cmd_resume(sys.argv[2:]))
        elif arg == 'notify':
            sys.exit(_cmd_notify(sys.argv[2:]))
        elif arg == 'fleet':
            sys.exit(_cmd_fleet(sys.argv[2:]))
        elif arg in ('config', '--config'):
            from router.config import configure_interactive
            eng = None
            rest = sys.argv[2:]
            for idx_a, tok in enumerate(rest):
                if tok == '-e' or tok.startswith('-e='):
                    sys.exit(_reject_short_flag('-e', '--engine'))
                if tok == '--engine' and idx_a + 1 < len(rest):
                    eng = rest[idx_a + 1]
                elif tok.startswith('--engine='):
                    eng = tok.split('=', 1)[1]
                elif not tok.startswith('-') and eng is None:
                    eng = tok
            configure_interactive(eng)
            sys.exit(0)
        elif arg in ('--show', 'show'):
            tier_target = None
            is_raw = '--raw' in sys.argv
            for token in sys.argv[2:]:
                if token != '--raw':
                    tier_target = token
                    break
            print_active_tiers(tier_target, raw=is_raw)
            sys.exit(0)
        elif arg == '--get' and len(sys.argv) > 2:
            print_active_tiers(sys.argv[2].lower(), raw=True)
            sys.exit(0)

    _wire_optional_fleet_hooks()
    display_interactive_menu()


def _wire_optional_fleet_hooks() -> None:
    """Register fleet notification hooks in the CLI process when notifications are enabled."""
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return
    try:
        from fleet.daemon import register_fleet_hooks
        register_fleet_hooks()
    except ModuleNotFoundError as exc:
        if exc.name == "fleet":
            pass
        else:
            print(f"warning: register_fleet_hooks failed: {exc}", file=sys.stderr)
    except Exception as exc:
        print(f"warning: register_fleet_hooks failed: {exc}", file=sys.stderr)


def _cmd_resume(args: list) -> int:
    """arouter resume <id|label> [--detach] [--timeout dur] [--engine engine]"""
    _wire_optional_fleet_hooks()
    from core.duration import parse_duration
    from router.process import RESUME_WATCHDOG_DEFAULT

    detach = False
    watchdog = RESUME_WATCHDOG_DEFAULT
    name_only = False
    engine = None
    positionals = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "-d":
            return _reject_short_flag("-d", "--detach")
        if a == "-e" or a.startswith("-e="):
            return _reject_short_flag("-e", "--engine")
        if a == "-t" or a.startswith("-t="):
            return _reject_short_flag("-t", "--timeout")
        if a == "-l" or a.startswith("-l="):
            return _reject_short_flag("-l", "--label")
        if a == "-n" or a.startswith("-n="):
            return _reject_short_flag("-n", "--name (or --label)")
        if a == "--detach":
            detach = True
            i += 1
            continue
        if a == "--engine":
            if i + 1 >= len(args):
                print("Usage: arouter resume <id|label> [--detach] [--timeout dur] [--engine engine]", file=sys.stderr)
                return 1
            engine = args[i + 1]
            i += 2
            continue
        if a.startswith("--engine="):
            engine = a.split("=", 1)[1]
            i += 1
            continue
        if a == "--timeout":
            if i + 1 >= len(args):
                print("Usage: arouter resume <id|label> [--detach] [--timeout dur]", file=sys.stderr)
                return 1
            watchdog = parse_duration(args[i + 1])
            i += 2
            continue
        if a.startswith("--timeout="):
            watchdog = parse_duration(a.split("=", 1)[1])
            i += 1
            continue
        if a in ("--label", "--name"):
            if i + 1 >= len(args):
                print("Usage: arouter resume --label <label> [--detach] [--timeout dur]", file=sys.stderr)
                return 1
            name_only = True
            positionals.append(args[i + 1])
            i += 2
            continue
        if a.startswith("--label=") or a.startswith("--name="):
            name_only = True
            positionals.append(a.split("=", 1)[1])
            i += 1
            continue
        if a.startswith("-"):
            print("Usage: arouter resume <id|label> [--detach] [--timeout dur]", file=sys.stderr)
            return 1
        positionals.append(a)
        i += 1
    if not positionals:
        print("Usage: arouter resume <id|label> [--detach] [--timeout dur]", file=sys.stderr)
        return 1
    return resume_tracked_session(
        positionals[0],
        followup=" ".join(positionals[1:]),
        watchdog=watchdog,
        detach=detach,
        name_only=name_only,
        engine=engine,
    )


def _cmd_notify(args: list) -> int:
    """arouter notify test [msg] — probe configured push channels."""
    if not args or args[0].lower() != 'test':
        print("Usage: arouter notify test [msg]", file=sys.stderr)
        return 1

    from fleet.notify import (
        _configured,
        send_bark,
        send_push,
        send_telegram,
    )

    msg = " ".join(args[1:]).strip() if len(args) > 1 else "notify test"
    title = "arouter notify test"

    bark_ok = send_bark(title, msg)
    tg_ok = send_telegram("notify-test", "-", msg)
    push_ok = send_push(title, msg)

    print(f"bark: {'ok' if bark_ok else 'fail'}")
    print(f"telegram: {'ok' if tg_ok else 'fail'}")
    print(f"push: {'ok' if push_ok else 'fail'}")

    if bark_ok or tg_ok or push_ok:
        return 0
    if not _configured():
        print("unconfigured")
        return 0
    return 1


def _cmd_fleet(args: list) -> int:
    """arouter fleet [start|stop|status|run] — manage arouter fleet daemon."""
    from fleet import (
        fleet_status,
        run_fleet,
        start_fleet,
        stop_fleet,
    )

    action = (args[0].lower() if args else "status")
    if action == "start":
        ok = start_fleet()
        print("started" if ok else "start failed")
        return 0 if ok else 1
    if action == "stop":
        ok = stop_fleet()
        print("stopped" if ok else "stop failed")
        return 0 if ok else 1
    if action == "status":
        running = fleet_status()
        print("running" if running else "stopped")
        return 0 if running else 1
    if action == "run":
        run_fleet()
        return 0
    if action in ("delete-all-topics", "delete_all_topics", "cleartopics", "nuke-topics"):
        from fleet.notify import delete_all_forum_topics
        deleted = delete_all_forum_topics(include_kept=True)
        print(f"Deleted {len(deleted)} forum topic(s): {deleted}")
        return 0
    if action in ("clear", "clear-general"):
        from fleet.notify import clear_forum_topic_messages
        count = clear_forum_topic_messages("arouter-fleet")
        print(f"Cleared {count} message(s) in General.")
        return 0
    if action in ("ledger", "topics-ledger"):
        from fleet.notify import cross_check_ledger_sessions
        rows = cross_check_ledger_sessions()
        print(f"Unclosed ledger topics: {len(rows)}")
        for r in rows:
            print(
                f"  tid={r['thread_id']:<6} session={r['session']:<24} "
                f"cid={r['canonical_id']:<32} engine={r.get('engine','-'):<7} "
                f"tier={r.get('tier','-'):<8} model={r.get('model','-'):<18} "
                f"status={r['status']} created={r['created']}"
            )
        return 0

    print("Usage: arouter fleet [start|stop|status|run|ledger|clear|delete-all-topics]", file=sys.stderr)
    return 1

if __name__ == "__main__":
    main()
