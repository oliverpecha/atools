import sys
import os
from pathlib import Path
from typing import List, Optional
from router.config import load_tier_config, resolve_runtime_defaults, TIER_MAP
from router.menu import display_interactive_menu
from router.process import (
    print_sessions,
    attach_session,
    tail_logs,
    kill_session,
    resume_tracked_session,
)
from sessions.storage.primitives import get_sessions_root, get_telegram_audit_log_path

# STIGMERGY [doc-coupling: arouter-cli-options]:
# CLI flags and defaults rendered here are mechanically checked against
# bin/arouter and docs/guide/arouter_guide.md by test/router/test_doc_parity.py.
def print_help() -> None:
    defs = resolve_runtime_defaults()
    help_text = f"""
AGENT ROUTER (arouter) - Help & Reference
======================================================================
The agent router launches multi-engine runs (goose, grok, and other adapters),
routing prompts through tier, model, turn, and watchdog defaults.

ACTIVE RUNTIME DEFAULTS:
  default_engine={defs['default_engine']}
  default_tier={defs['default_tier']}
  default_turns={defs['default_turns']}
  default_timeout={defs['default_timeout']}
  Code fallback when config.json does not override a key: default_engine=goose,
  default_tier=auto, default_turns=50, default_timeout=30m. A live
  ~/.atools/arouter/config.json value (for example "default_timeout": "1h")
  overrides that code fallback and is what this block shows. Resume keeps its
  own default of 8h unless --timeout is passed explicitly.

AVAILABLE TIERS:
  acheap    : Fast, high-efficiency model for quick queries & inspection.
              Invoked via: acheap "your prompt"
  abalanced : Standard workhorse for daily coding, testing, and debugging.
              Invoked via: abalanced "your prompt"
  asmart    : Frontier reasoning for multi-file refactoring and architecture.
              Invoked via: asmart "your prompt"

PROCESS MANAGEMENT & PERSISTENCE:
  arouter ps | list       List running background agent sessions
  arouter attach <label>  Attach live Grok / Goose Agent (tmux PTY). --stream for
                          log proxy (Ctrl+C → shell / resume / kill / asessions)
  arouter logs <session>
  arouter logs <session> --follow
  arouter logs <session> --wiretap [--raw] [--md] [--limit N]
  arouter kill <label>    Terminate an active session and clean process tree
  arouter resume <id|label> Resume a finished/timed-out chat (default watchdog 8h)
  arouter fleet [start|stop|status|run|wiretap]
                          Manage the turn-watcher + Telegram control fleet
                          (default: status; run = foreground loop)
  arouter notify test [msg]
                          Probe Bark / Telegram / ntfy push channels

EXECUTION OPTIONS:
  --detach                Launch detached (new run or resume)
  --worktree-mode         Git worktree cwd (export ATOOLS_WORKTREE_MODE=1; skip Goose pod_fs)
  --sandbox-deny <PATH>   Hide PATH behind TemporaryFileSystem=<PATH>:ro (repeatable)
  --sandbox-ro <PATH>     Bind-mount PATH read-only (repeatable)
  --sandbox-rw <PATH>     Bind-mount PATH read-write (repeatable)
  --profile-home <PATH>   Persistent role HOME bound read-write
  --label <tag>           arouter label (tmux/metadata; default: arun-<tier>-<ts>)
                          Alias: --name. Engine session title is NAME, not label.
  --role <name>           Semantic role metadata (architect, challenger, implementer, curator, worker, subworker)
  --timeout <dur>         Watchdog (e.g. 5s, 30m, 1h, 8h, off; new runs default 30m, resume 8h)
  --engine <adapter>      Engine adapter (goose, grok, codex, claude, agy, aider, vibe)
  --model <spec>          Target a specific model or <provider>:<model> directly
  --tier <name>           cheap|balanced|smart|auto (alias for positional tier)
  --thinking <level>      Thinking level (none, minimal, low, medium, high; clamped per model)
  --turns <n>             Max agent turns or 0|unlimited (alias: --max-turns)
  --actions <n>           Max turn/action budget or 0|unlimited (alias: --max-actions)
  --single-shot           Run pure 1-turn tool-free full-context pass (Goose)
  --instructions <path>   Prompt/instructions file path for large payloads (bypasses ARG_MAX)

COMMAND USAGE:
  arouter                 Launch interactive TUI to reassign model tiers
  arouter config | --config
                          Interactive engine, tier, turn, and timeout configuration
  arouter --set-default <key> <value>
                          Set default_engine, default_tier, default_turns, or default_timeout
                          Also accepts --set-default <key>=<value>
  arouter --show          Display all active tier assignments
  arouter --show <tier>   Display single tier (e.g. 'arouter --show cheap')
  arouter --get <tier>    Print the model mapped to a tier
  arouter --set <tier> <model>
                          Map a tier to a model
  arouter guide | --guide   Operator / LLM usage guide
  arouter readme | --readme Maintainer extension contract
  arouter --help          Display this help overview

IDENTITY:
  NAME    Engine session title (semantic)
  LABEL   arouter tag for attach/kill/resume/sweep of ephemeral jobs
  TIER    cheap|balanced|smart|auto, or agent (live), or none (resumed agent)

DEVICE NOTIFICATIONS:
  When a run writes ~/.atools/arouter/sessions/<name>.exit, arouter can POST the
  title plus the final agent excerpt to a phone/desktop topic:
    export ATOOLS_NOTIFY_URL=https://ntfy.sh/<your-secret-topic>
    # or set "notify": {{"url": "https://ntfy.sh/<topic>"}} in arouter-config.json
  Per-turn Bark + Telegram (fleet watcher / swipe-reply):
    export ATOOLS_BARK_URL=https://api.day.app/<device_key>
    export ATOOLS_TG_BOT_TOKEN=<bot-token>
    export ATOOLS_TG_CHAT_ID=<chat-id>
    # or notify.bark / notify.telegram in arouter-config.json
  Probe channels:  arouter notify test [msg]
  Fleet daemon:    arouter fleet start|stop|status|run|wiretap <id|label>

SHELL WRAPPERS & STDIN PIPING:
  All tier commands accept direct arguments or piped content via stdin:
    cat file.py | acheap "Explain this module"
    cat requirements.txt | abalanced "What dependencies are missing?"
    git diff | asmart "Review staged changes for regressions"

Short flags -d/-l/-m/-t/-e/-h/-s are unsupported. Use long flags
(--detach, --worktree-mode, --sandbox-deny, --sandbox-ro, --sandbox-rw, --profile-home, --label, --role, --model, --timeout, --engine, --help, --show).
======================================================================
"""
    print(help_text.strip())

def _load_router_config_dict() -> tuple[Path, dict]:
    import json as _json
    from router.config import get_config_path
    cfg_path = get_config_path()
    data = {}
    if cfg_path.is_file():
        try:
            loaded = _json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
    return cfg_path, data


def print_active_tiers(tier_filter: str = None, raw: bool = False, engine: str = None) -> None:
    _, full_cfg = _load_router_config_dict()
    active_eng = (engine or full_cfg.get("default_engine") or "goose").strip().lower()
    engines_map = full_cfg.get("engines") if isinstance(full_cfg.get("engines"), dict) else {}
    eng_map = engines_map.get(active_eng) if isinstance(engines_map, dict) else None
    if isinstance(eng_map, dict) and eng_map:
        cfg = dict(eng_map)
    elif engine:
        cfg = {}
    else:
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
    print(f"  CURRENT ACTIVE {active_eng.upper()} TIERS")
    print("======================================================================")
    for t in ('cheap', 'balanced', 'smart'):
        model = cfg.get(t, 'auto')
        print(f"  [a{t:<8}] -> {model:<28}")
    print("======================================================================")
    print()


def set_active_tier(tier_name: str, model: str, engine: str = None) -> None:
    norm = TIER_MAP.get((tier_name or "").strip().lower())
    if not norm:
        print(f"⚠️ Invalid tier '{tier_name}'. Available: cheap, balanced, smart", file=sys.stderr)
        sys.exit(1)
    import json as _json
    cfg_path, data = _load_router_config_dict()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    if not isinstance(data, dict):
        data = {}
    default_eng = str(data.get("default_engine") or "goose").strip().lower()
    target_eng = (engine or default_eng).strip().lower()
    engines = data.setdefault("engines", {})
    if not isinstance(engines, dict):
        engines = {}
        data["engines"] = engines
    eng_cfg = engines.setdefault(target_eng, {})
    if not isinstance(eng_cfg, dict):
        eng_cfg = {}
        engines[target_eng] = eng_cfg
    eng_cfg[norm] = model
    if target_eng == default_eng:
        data[norm] = model
    cfg_path.write_text(_json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"✅ [{target_eng}] Tier '{norm}' mapped to '{model}'")

def _reject_short_flag(flag: str, long_flag: str) -> int:
    print(f"🚨 [ERROR] Short flag '{flag}' is not supported. Use {long_flag} instead of {flag}.", file=sys.stderr)
    return 2


def consume_launch_flags(argv: Optional[List[str]] = None) -> List[str]:
    """Strip launch-only flags (worktree/single-shot/instructions) and export env."""
    src = list(sys.argv if argv is None else argv)
    if not src:
        return src
    out = [src[0]]
    i = 1
    keep_sandbox_flags = "sandbox-argv" in src
    while i < len(src):
        tok = src[i]
        if tok == "--worktree-mode":
            os.environ["ATOOLS_WORKTREE_MODE"] = "1"
            i += 1
            continue
        sandbox_key = None
        sandbox_inline = None
        if tok in ("--sandbox-deny", "--sandbox-ro", "--sandbox-rw", "--profile-home"):
            sandbox_key = tok
        elif tok.startswith("--sandbox-deny=") or tok.startswith("--sandbox-ro=") or tok.startswith("--sandbox-rw=") or tok.startswith("--profile-home="):
            sandbox_key, sandbox_inline = tok.split("=", 1)
        if sandbox_key and keep_sandbox_flags:
            out.append(tok)
            i += 1
            continue
        if sandbox_key:
            env_map = {"--sandbox-deny": "ATOOLS_SANDBOX_DENY", "--sandbox-ro": "ATOOLS_SANDBOX_RO", "--sandbox-rw": "ATOOLS_SANDBOX_RW", "--profile-home": "ATOOLS_PROFILE_HOME"}
            if sandbox_inline is None:
                if i + 1 >= len(src):
                    print(f"🚨 [ERROR] Missing value for {sandbox_key}.", file=sys.stderr)
                    sys.exit(2)
                val = src[i + 1]
                i += 2
            else:
                val = sandbox_inline
                i += 1
            env_name = env_map[sandbox_key]
            if sandbox_key == "--profile-home":
                os.environ[env_name] = val
            else:
                prev = os.environ.get(env_name, "")
                os.environ[env_name] = (prev + "\n" + val) if prev else val
            continue
        if tok in ("--one-shot", "--single-shot"):
            os.environ["ATOOLS_SINGLE_SHOT"] = "1"
            i += 1
            continue
        if tok == "--instructions":
            if i + 1 >= len(src):
                print("🚨 [ERROR] Missing value for --instructions.", file=sys.stderr)
                sys.exit(2)
            os.environ["ATOOLS_INSTRUCTIONS_FILE"] = src[i + 1]
            i += 2
            continue
        if tok.startswith("--instructions="):
            os.environ["ATOOLS_INSTRUCTIONS_FILE"] = tok.split("=", 1)[1]
            i += 1
            continue
        out.append(tok)
        i += 1
    if argv is None:
        sys.argv = out
    return out


def main() -> None:
    consume_launch_flags()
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
            # Default: real Grok / Goose Agent tmux pane. --stream = log proxy.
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
            log_args = sys.argv[2:]
            if '-f' in log_args:
                sys.exit(_reject_short_flag('-f', '--follow'))
            if '--wiretap' in log_args:
                wt_args = [a for a in log_args if a != '--wiretap']
                if not wt_args or all(a.startswith('-') for a in wt_args):
                    print("Usage: arouter logs <session> --wiretap [--raw] [--limit N]", file=sys.stderr)
                    sys.exit(1)
                sys.exit(_cmd_fleet_wiretap(wt_args))
            if not log_args:
                print("Usage: arouter logs <session> [--follow] | arouter logs <session> --wiretap [--raw] [--limit N]", file=sys.stderr)
                sys.exit(1)
            session = log_args[0]
            follow = '--follow' in log_args[1:]
            sys.exit(tail_logs(session, follow=follow))
        elif arg == 'kill':
            session = sys.argv[2] if len(sys.argv) > 2 else ""
            if not session:
                print("Usage: arouter kill <session>", file=sys.stderr)
                sys.exit(1)
            sys.exit(kill_session(session))
        elif arg == 'resume':
            sys.exit(_cmd_resume(sys.argv[2:]))
        elif arg == 'write-session-meta':
            sys.exit(_cmd_write_session_meta(sys.argv[2:]))
        elif arg == 'sandbox-argv':
            rust_bin = os.environ.get("ATOOLS_AROUTER_BIN") or "/usr/local/libexec/atools/arouter"
            if not os.path.isfile(rust_bin) or not os.access(rust_bin, os.X_OK):
                print("🚨 [ERROR] Rust arouter sandbox-argv is required for --sandbox-* isolation.", file=sys.stderr)
                sys.exit(2)
            os.execv(rust_bin, [rust_bin, "sandbox-argv", *sys.argv[2:]])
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
            eng_target = None
            is_raw = '--raw' in sys.argv
            rest = sys.argv[2:]
            i = 0
            while i < len(rest):
                tok = rest[i]
                if tok == '--raw':
                    i += 1
                elif tok == '--engine' and i + 1 < len(rest):
                    eng_target = rest[i + 1]
                    i += 2
                elif tok.startswith('--engine='):
                    eng_target = tok.split('=', 1)[1]
                    i += 1
                elif not tok.startswith('-') and tier_target is None:
                    tier_target = tok
                    i += 1
                else:
                    i += 1
            print_active_tiers(tier_target, raw=is_raw, engine=eng_target)
            sys.exit(0)
        elif arg == '--set':
            eng_target = None
            pos = []
            rest = sys.argv[2:]
            i = 0
            while i < len(rest):
                tok = rest[i]
                if tok == '--engine' and i + 1 < len(rest):
                    eng_target = rest[i + 1]
                    i += 2
                elif tok.startswith('--engine='):
                    eng_target = tok.split('=', 1)[1]
                    i += 1
                else:
                    pos.append(tok)
                    i += 1
            if len(pos) < 2:
                print("Usage: arouter [--engine <adapter>] --set <tier> <model>", file=sys.stderr)
                sys.exit(1)
            set_active_tier(pos[0], pos[1], engine=eng_target)
            sys.exit(0)
        elif arg == '--set-default':
            from router.config import dispatch_set_default
            sys.exit(dispatch_set_default(sys.argv[2:]))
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


def _cmd_write_session_meta(args: list) -> int:
    """Foreground run_supervised seam: persist D-61 fields to <session>.json."""
    usage = "Usage: arouter write-session-meta --session-name <s> --tier <t> --model <m> --engine <e>"
    session_name = ""
    tier = ""
    model = ""
    engine = ""
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("--") and "=" in a:
            key, val = a.split("=", 1)
            i += 1
        else:
            key, val = a, None
            if key in ("--session-name", "--session", "--label", "--tier", "--model", "--engine"):
                if i + 1 >= len(args):
                    print(usage, file=sys.stderr)
                    return 2
                val = args[i + 1]
                i += 2
            else:
                print(f"🚨 [ERROR] Unrecognized argument '{a}'.", file=sys.stderr)
                return 2
        if key in ("--session-name", "--session", "--label"):
            session_name = val or ""
        elif key == "--tier":
            tier = val or ""
        elif key == "--model":
            model = val or ""
        elif key == "--engine":
            engine = val or ""
        else:
            print(f"🚨 [ERROR] Unrecognized argument '{a}'.", file=sys.stderr)
            return 2
    if not session_name or not engine:
        print(usage, file=sys.stderr)
        return 2
    from router.process.metadata import write_foreground_session_audit
    write_foreground_session_audit(session_name, tier, model, engine)
    return 0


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
    if action == "wiretap":
        return _cmd_fleet_wiretap(args[1:])

    print("Usage: arouter fleet [start|stop|status|run|ledger|clear|delete-all-topics|wiretap]", file=sys.stderr)
    return 1


def _resolve_session_identity(target: str) -> tuple[str, str]:
    """Return (label, canonical_id) for <id|sha|label> via sessions.storage / meta.json."""
    import json
    from pathlib import Path

    raw = (target or "").strip()
    if not raw:
        return ("", "")
    label = raw
    canonical_id = ""

    def _matches(rec: dict, fallback_id: str = "") -> tuple[bool, str, str]:
        cid = str(rec.get("canonical_id") or rec.get("id") or fallback_id or "").strip()
        esid = str(rec.get("engine_session_id") or rec.get("chat_id") or rec.get("session_id") or "").strip()
        lbl = str(rec.get("label") or rec.get("session_name") or rec.get("session") or rec.get("name") or "").strip()
        cands = [x for x in (lbl, cid, esid, fallback_id) if x]
        hit = raw in cands or any(x.startswith(raw) for x in (cid, esid, fallback_id) if x)
        return hit, lbl, cid

    try:
        from sessions.storage import find_canonical_session
        found = find_canonical_session(raw)
        if isinstance(found, dict):
            _, lbl, cid = _matches(found)
            if lbl:
                label = lbl
            if cid:
                canonical_id = cid
    except Exception:
        pass

    try:
        from sessions.storage import list_canonical_sessions
        for rec in (list_canonical_sessions() or []):
            if not isinstance(rec, dict):
                continue
            hit, lbl, cid = _matches(rec)
            if hit:
                label = lbl or label or raw
                canonical_id = cid or canonical_id
                break
    except Exception:
        pass

    meta_dirs: list[Path] = []
    try:
        from fleet.notify import _session_meta_dir
        meta_dirs.append(_session_meta_dir())
    except Exception:
        pass
    default_meta = get_sessions_root()
    if default_meta not in meta_dirs:
        meta_dirs.append(default_meta)

    for meta_dir in meta_dirs:
        if not meta_dir.is_dir():
            continue
        for meta_file in meta_dir.glob("*/meta.json"):
            try:
                m_data = json.loads(meta_file.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(m_data, dict):
                continue
            hit, lbl, cid = _matches(m_data, fallback_id=meta_file.parent.name)
            if hit or (lbl and label == lbl):
                if lbl and (raw == lbl or not label):
                    label = lbl
                if cid and not canonical_id:
                    canonical_id = cid
                if hit:
                    label = lbl or label
                    canonical_id = cid or canonical_id
                    break
    return (label or raw, canonical_id)


def _resolve_session_topic_ids(label: str, canonical_id: str) -> tuple[set[int], set[int]]:
    """Resolve Telegram (topic_ids, msg_ids) from topics.json and <label>.tg_msgs."""
    import json
    from pathlib import Path

    topic_ids: set[int] = set()
    msg_ids: set[int] = set()
    meta_dirs: list[Path] = []
    try:
        from fleet.notify import _session_meta_dir
        meta_dirs.append(_session_meta_dir())
    except Exception:
        pass
    default_meta = get_sessions_root()
    if default_meta not in meta_dirs:
        meta_dirs.append(default_meta)

    keys = {k for k in (label, canonical_id) if k}
    for meta_dir in meta_dirs:
        topics_file = meta_dir / "arouter-fleet.topics.json"
        if topics_file.exists():
            try:
                tdata = json.loads(topics_file.read_text(encoding="utf-8"))
                topics_map = tdata.get("topics") if isinstance(tdata, dict) else {}
                if isinstance(topics_map, dict):
                    for k, val in topics_map.items():
                        k_str = str(k)
                        rec_cid = str(val.get("canonical_id") or "") if isinstance(val, dict) else ""
                        if k_str in keys or (canonical_id and rec_cid == canonical_id):
                            tid = None
                            if isinstance(val, dict):
                                tid = val.get("thread_id") or val.get("topic_id") or val.get("message_thread_id")
                            elif isinstance(val, int):
                                tid = val
                            try:
                                if tid is not None and int(tid) > 0:
                                    topic_ids.add(int(tid))
                            except (TypeError, ValueError):
                                pass
            except Exception:
                pass

        if label:
            msgs_file = meta_dir / f"{label}.tg_msgs"
            if msgs_file.exists():
                try:
                    from fleet.transports.telegram.topic_store import load_topic_message_records
                    for row in load_topic_message_records(label, meta_dir_fn=lambda d=meta_dir: d):
                        th = row.get("thread")
                        mid = row.get("id")
                        if isinstance(th, int) and th > 0:
                            topic_ids.add(th)
                        if isinstance(mid, int) and mid > 0:
                            msg_ids.add(mid)
                except Exception:
                    try:
                        raw_m = json.loads(msgs_file.read_text(encoding="utf-8"))
                        rows = raw_m.get("messages") if isinstance(raw_m, dict) else (raw_m if isinstance(raw_m, list) else [])
                        for r in rows:
                            if isinstance(r, dict):
                                th = r.get("thread") or r.get("message_thread_id")
                                mid = r.get("id") or r.get("message_id")
                                if th is not None and int(th) > 0:
                                    topic_ids.add(int(th))
                                if mid is not None and int(mid) > 0:
                                    msg_ids.add(int(mid))
                    except Exception:
                        pass
    return topic_ids, msg_ids


def _cmd_fleet_wiretap(args: list) -> int:
    """arouter logs <session> --wiretap [--raw] [--md] [--limit N]"""
    import json
    from datetime import datetime, timezone
    from pathlib import Path

    raw_mode = False
    md_mode = False
    limit: int | None = None
    positionals: list[str] = []
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--raw":
            raw_mode = True
            i += 1
        elif tok in ("--md", "--markdown"):
            md_mode = True
            i += 1
        elif tok == "--limit":
            if i + 1 >= len(args):
                print("Usage: arouter logs <session> --wiretap [--raw] [--md] [--limit N]", file=sys.stderr)
                return 1
            try:
                limit = max(0, int(args[i + 1]))
            except ValueError:
                print(f"Invalid --limit value: {args[i + 1]}", file=sys.stderr)
                return 1
            i += 2
        elif tok.startswith("--limit="):
            try:
                limit = max(0, int(tok.split("=", 1)[1]))
            except ValueError:
                print(f"Invalid --limit value: {tok}", file=sys.stderr)
                return 1
            i += 1
        elif tok.startswith("-"):
            print(f"Unknown option for wiretap: {tok}", file=sys.stderr)
            return 1
        else:
            positionals.append(tok)
            i += 1

    if not positionals:
        print("Usage: arouter logs <session> --wiretap [--raw] [--md] [--limit N]", file=sys.stderr)
        return 1

    target = positionals[0]
    label, canonical_id = _resolve_session_identity(target)
    topic_ids, msg_ids = _resolve_session_topic_ids(label, canonical_id)
    needles = {s for s in (label, canonical_id[:8] if canonical_id else "") if s}

    sessions_root = get_sessions_root()
    canonical_wire = (sessions_root / canonical_id / "tg_wire.jsonl") if canonical_id else None
    global_wire = get_telegram_audit_log_path()

    matched_lines: list[tuple[str, dict]] = []
    source_used: Path | None = None

    # 1. Prefer canonical per-session <ATOOLS_SESSIONS_ROOT>/<canonical_id>/tg_wire.jsonl
    if canonical_wire is not None and canonical_wire.is_file():
        source_used = canonical_wire
        try:
            for line in canonical_wire.read_text(encoding="utf-8", errors="replace").splitlines():
                s = line.strip()
                if not s:
                    continue
                try:
                    rec = json.loads(s)
                except Exception:
                    continue
                if isinstance(rec, dict):
                    matched_lines.append((s, rec))
        except Exception as exc:
            print(f"Unable to read wiretap log {canonical_wire}: {exc}")
            return 0
    elif global_wire.is_file():
        # 2. Fallback to global wiretap log for fleet-level or pre-cutover sessions
        source_used = global_wire
        try:
            for line in global_wire.read_text(encoding="utf-8", errors="replace").splitlines():
                s = line.strip()
                if not s:
                    continue
                try:
                    rec = json.loads(s)
                except Exception:
                    continue
                if not isinstance(rec, dict):
                    continue
                req = rec.get("request")
                req_dict = req if isinstance(req, dict) else {}
                thread_id = req_dict.get("message_thread_id")
                thread_match = False
                if thread_id is not None and topic_ids:
                    try:
                        if int(thread_id) in topic_ids:
                            thread_match = True
                    except (TypeError, ValueError):
                        pass
                msg_match = False
                mid_val = req_dict.get("message_id")
                if mid_val is not None and msg_ids:
                    try:
                        if int(mid_val) in msg_ids:
                            msg_match = True
                    except (TypeError, ValueError):
                        pass
                needle_match = False
                if needles:
                    req_blob = json.dumps(req_dict, ensure_ascii=False)
                    if any(n in req_blob for n in needles):
                        needle_match = True
                if thread_match or msg_match or needle_match:
                    matched_lines.append((s, rec))
        except Exception as exc:
            print(f"Unable to read wiretap log {global_wire}: {exc}")
            return 0
    else:
        print(f"No wiretap log found at {canonical_wire or global_wire}")
        return 0

    if not matched_lines:
        print(f"No wiretap entries found for session '{target}' in {source_used}")
        return 0

    if limit is not None:
        matched_lines = matched_lines[-limit:] if limit > 0 else []

    if raw_mode:
        for raw_line, _ in matched_lines:
            print(raw_line)
        return 0

    if md_mode:
        hdr_id = f"{label} (`{canonical_id}`)" if canonical_id and canonical_id != label else (canonical_id or label)
        print(f"# Telegram Wiretap — {hdr_id}")
        print(f"- **Source:** `{source_used}`")
        print(f"- **Events:** {len(matched_lines)}\n")
        for idx, (_, rec) in enumerate(matched_lines, 1):
            ts_val = rec.get("ts")
            try:
                utc_str = datetime.fromtimestamp(float(ts_val), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            except Exception:
                utc_str = str(ts_val or "")
            method = str(rec.get("method") or "")
            status = rec.get("status")
            req = rec.get("request") if isinstance(rec.get("request"), dict) else {}
            tid = req.get("message_thread_id")
            body = str(req.get("text") or req.get("name") or req.get("caption") or "").strip()
            print(f"## {idx}. `{method}` (HTTP {status}) · `{utc_str}`" + (f" · thread `{tid}`" if tid else ""))
            if body:
                print(f"```text\n{body}\n```")
            rm = req.get("reply_markup")
            if isinstance(rm, dict) and rm.get("inline_keyboard"):
                rows_fmt = [
                    " ".join(f"[{btn.get('text', '')} -> {btn.get('callback_data', '')}]" for btn in row if isinstance(btn, dict))
                    for row in rm["inline_keyboard"]
                    if isinstance(row, list)
                ]
                if rows_fmt:
                    print("- **Buttons:** " + " | ".join(rows_fmt))
            print()
        return 0

    for _, rec in matched_lines:
        ts_val = rec.get("ts")
        try:
            dt = datetime.fromtimestamp(float(ts_val), tz=timezone.utc)
            utc_str = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception:
            utc_str = str(ts_val or "")
        method = str(rec.get("method") or "")
        status = rec.get("status")
        req = rec.get("request") if isinstance(rec.get("request"), dict) else {}
        snippet_raw = req.get("text") or req.get("name") or req.get("caption") or ""
        snippet = " ".join(str(snippet_raw).split())
        if len(snippet) > 90:
            snippet = snippet[:87] + "..."
        print(f"[{utc_str}] {method} {status} | {snippet}")
    return 0

if __name__ == "__main__":
    main()
