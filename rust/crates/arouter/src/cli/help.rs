//! Operator help text for `arouter --help`.

pub const HELP_TEXT: &str = r#"CURSOR AGENT ROUTER (arouter) - Help & Reference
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
  --label <tag>           arouter label (tmux/metadata; default: arun-<tier>-<ts>)
                          Alias: --name. Cursor chat title is NAME, not label.
  --timeout <dur>         Watchdog (e.g. 5s, 30m, 1h, 8h, off; new runs default 30m, resume 8h)
  --model <spec>          Target a specific model or <provider>:<model> directly
  --tier <name>           cheap|balanced|smart|auto (alias for positional tier)
  --thinking <level>      Thinking level (none, minimal, low, medium, high; clamped per model)
  --turns <n>             Max agent turns or 0|unlimited (alias: --max-turns)
  --actions <n>           Max turn/action budget or 0|unlimited (alias: --max-actions)
  --one-shot              Run pure 1-turn tool-free full-context pass (Goose)
  --single-shot           Alias of --one-shot
  --instructions <path>   Prompt/instructions file path for large payloads (bypasses ARG_MAX)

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
  Fleet daemon:    arouter fleet start|stop|status|run|wiretap <id|label>

SHELL WRAPPERS & STDIN PIPING:
  All tier commands accept direct arguments or piped content via stdin:
    cat file.py | acheap "Explain this module"
    cat requirements.txt | abalanced "What dependencies are missing?"
    git diff | asmart "Review staged changes for regressions"
======================================================================"#;

pub fn print_help() -> i32 {
    crate::io_util::writeln_stdout(HELP_TEXT)
}
