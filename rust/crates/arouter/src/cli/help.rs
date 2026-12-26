//! Operator help text for `arouter --help`.
// STIGMERGY [doc-coupling: arouter-cli-options]:
// CLI flags here are coupled to bin/arouter and docs/guide/arouter_guide.md.

use crate::config::resolve_runtime_defaults;

fn json_text(value: &serde_json::Value, key: &str, fallback: &str) -> String {
    value
        .get(key)
        .and_then(|item| item.as_str())
        .unwrap_or(fallback)
        .to_string()
}

pub fn help_text() -> String {
    let defs = resolve_runtime_defaults();
    let engine = json_text(&defs, "default_engine", "grok");
    let tier = json_text(&defs, "default_tier", "auto");
    let timeout = json_text(&defs, "default_timeout", "30m");
    let turns = defs.get("default_turns").and_then(|v| v.as_i64()).unwrap_or(50);
    format!(
        r#"AGENT ROUTER (arouter) - Help & Reference
======================================================================
The agent router launches multi-engine runs (goose, grok, and other adapters),
routing prompts through tier, model, turn, and watchdog defaults.

ACTIVE RUNTIME DEFAULTS:
  default_engine={engine}
  default_tier={tier}
  default_turns={turns}
  default_timeout={timeout}
  Code fallback when config.json does not override a key: default_engine=grok,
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
  arouter sandbox-argv    Print the canonical systemd-run sandbox argv (one arg per line)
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
  --one-shot              Run pure 1-turn tool-free full-context pass (Goose)
  --single-shot           Alias of --one-shot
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
  arouter --help          Display this help overview
  arouter guide | --guide   Operator / LLM usage guide
  arouter readme | --readme Maintainer extension contract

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
======================================================================"#
    )
}

pub fn print_help() -> i32 {
    crate::io_util::writeln_stdout(&help_text())
}
