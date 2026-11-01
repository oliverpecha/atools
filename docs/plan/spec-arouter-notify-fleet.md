# Specification: notify-fleet (WI-TOOLS-15) — Parallel Agentic Fleet Telemetry, Turn Watcher & 2-Way Telegram/Bark Control

## 1. Branch & Orchestration Model (MANDATORY)
- **Target Branch:** Work strictly on branch `wip/arouter-responsiveness` in `/root/atools`. Verify with `git branch --show-current` before any edits.
- **Orchestrator Role (`notify-fleet`):** The main `notify-fleet` session MUST act strictly as the **Orchestrator & Verifier**. Keep your own context window lean by delegating file implementation and unit-test authoring to parallel `acheap` background workers.
- **Parallel Worker Dispatch Pattern:**
  Spawn parallel workers on disjoint files using:
  `/root/atools/bin/acheap -d -n <worker-name> -t 8m "<scoped prompt>"`
  Monitor worker completion by polling `~/.cursor/sessions/<worker-name>.exit` (and inspecting `asessions -n <worker-name>` or `arouter logs <worker-name>` if non-zero).

### Parallel Workforce Split (Disjoint Files — Zero Merge Conflicts)
1. **Worker 1 (`nf-w1-reader`):** Touches ONLY `src/sessions/reader.py`.
   - Deduplicates `get_session_completion_and_sha` (currently defined twice at the bottom of `src/sessions/reader.py`).
   - Adds `get_session_turn_telemetry(session_name: str) -> Dict[str, Any]` returning `{sha, full_id, model, duration, cwd, last_role, assistant_turns, last_msg, recent_tools, mtime}`.
2. **Worker 2 (`nf-w2-notify`):** Touches ONLY `src/router/notify.py`.
   - Extends `_load_notify_cfg()` to read `notify.bark`, `notify.telegram`, and `notify.url` from `~/.cursor/arouter-config.json` plus env overrides (`ATOOLS_BARK_URL`, `ATOOLS_TG_BOT_TOKEN`, `ATOOLS_TG_CHAT_ID`, `ATOOLS_NOTIFY_URL`).
   - Implements `send_bark()`, `send_telegram()` (with `[session | sha]` header + inline keyboard buttons `diff`, `tools`, `kill`), and `notify_turn_ready(session_name, telemetry)` using `~/.cursor/sessions/<session_name>.turn_stamp` for per-turn idempotency.
3. **Worker 3 (`nf-w3-daemon`):** Creates ONLY `src/router/tg_daemon.py`.
   - Implements the 2.0s active-session turn watcher loop (detecting when `last_role == 'assistant'` and the tmux pane is idle at the follow-up prompt for >=3s, then calling `notify_turn_ready`).
   - Implements the Telegram `getUpdates` long-polling router (locked to `chat_id`):
     * **Swipe-to-Reply to Live Session:** Parses `[<session> | <sha>]` and injects reply via `tmux send-keys -t <session> -l <text>` + `tmux send-keys -t <session> -H 0d`.
     * **Swipe-to-Reply to Exited Session:** Resolves `full_id` from `<sha>` and spawns a detached session running `agent --auto-review --trust --resume <full_id> <text>`.
     * **Inline Callback Queries:** Handles `diff:<session>:<sha>`, `tools:<session>:<sha>`, and `kill:<session>`.
     * **Slash Commands:** Handles `/ps`, `/cheap <prompt>`, `/balanced <prompt>`, `/smart <prompt>`, and `/kill <session>`.
4. **Worker 4 (`nf-w4-cli-tests`):** Runs after Workers 1-3 finish; touches ONLY `src/router/cli.py` and `test/actl/test_notify_fleet.py`.
   - Adds `arouter notify test [msg]` and `arouter fleet [start|stop|status|run]` subcommands to `src/router/cli.py`.
   - Writes comprehensive stdlib `http.server` mock tests in `test/actl/test_notify_fleet.py` covering Bark payloads, Telegram payloads, `.turn_stamp` idempotency, and swipe-reply routing.

## 2. Hard Invariants & Guardrails
- **DO NOT modify `src/router/process.py` runner/exit logic** (`create_runner_script`, `spawn_detached_session`, `kill_session`, `read_exit_code`). Stage 0 proof suite `proof/run_suite_exit_code.sh` (E1..E10) and D-29 mutation tests protect `src/router/process.py`.
- **Zero external pip dependencies:** Python 3.12 stdlib only (`urllib.request`, `json`, `subprocess`, `pathlib`, `hashlib`, `time`).
- **Fast no-op when unconfigured:** When no notify URLs/tokens are set, `router.notify` must return `False` in <50ms without network I/O.

## 3. Orchestrator Verification & Commit Checklist
Once Workers 1–4 exit cleanly, `notify-fleet` (the orchestrator) must:
1. Inspect `git status -sb` and `git diff` across all modified/added files to verify integration.
2. Run `pytest test/actl/test_notify_fleet.py`.
3. Run `bash proof/run_suite_exit_code.sh` (must pass 10/10 E1..E10).
4. Run `bash proof/run_suite_session_persistence.sh` (must pass P0..P4).
5. Commit on `wip/arouter-responsiveness` using a hook-compliant commit message:
   Header: `feat(router): add turn watcher and two-way Telegram/Bark fleet control (WI-TOOLS-15)`
   Body sections: `Why:`, `What changed:` (with `- <file>: <desc>` bullets), and `Result:`.
