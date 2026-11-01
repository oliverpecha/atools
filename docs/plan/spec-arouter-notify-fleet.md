# Specification: WI-TOOLS-15 — Ambient Fleet Telemetry, Turn Watcher & 2-Way Telegram/Bark Control

## 1. Objective & UX Principles
Transform `arouter` and `asessions` from passive SSH wrappers into a zero-friction agentic fleet controller:
1. **Dual-Trigger Detection (Turn Idle + Process Exit):** Interactive Cursor Agent runs inside `tmux` do not exit after answering; they wait at the follow-up prompt. We must notify both when an interactive turn finishes (waiting for input) AND when a session process exits (`.exit`).
2. **Multi-Channel Push (Bark + Telegram + ntfy/webhook):** Fan out structured notifications with telemetry badges (session name, 8-char SHA, model, elapsed time, git diffstat excerpt, and clean assistant response).
3. **Single-Bot Multi-Session Telegram Cockpit:** Multiplex all concurrent `arouter` sessions through one Telegram bot:
   - **Swipe-to-Reply to Live Session:** Extracts `[<session> | <sha>]` from the replied-to message and injects the user's text into the active `tmux` pane via `tmux send-keys -t <session> -l <text>` + `tmux send-keys -t <session> -H 0d`.
   - **Swipe-to-Reply to Finished Session:** Automatically spawns a new detached `arouter` session resuming `<full_uuid>` (`agent --auto-review --trust --resume <full_uuid> <reply>`).
   - **Inline Action Buttons:** `[Diff Stat]`, `[Last Tools]`, and `[Kill]` via Telegram `callback_query`.
   - **Slash Commands:** `/ps`, `/cheap <prompt>`, `/balanced <prompt>`, `/smart <prompt>`, `/kill <session>`.

## 2. Hard Invariants & Guardrails
- **DO NOT modify `src/router/process.py` runner/exit logic** (`create_runner_script`, `spawn_detached_session`, `kill_session`, `read_exit_code`). Stage 0 proof suite `proof/run_suite_exit_code.sh` (E1..E10) and D-29 mutation tests protect `src/router/process.py`.
- **Zero external pip dependencies:** Use only Python 3.12 stdlib (`urllib.request`, `json`, `subprocess`, `pathlib`, `hashlib`, `time`).
- **Silent fallback in tests:** When no notify channels are configured (or during `proof/run_suite_exit_code.sh` where `ATOOLS_SESSION_DIR` is a temp dir), `router.notify` must be a fast no-op returning `False` within <50ms.
- **Commit Hook Compliance (`hooks/commit-msg`):** Header must match `feat(router): <action verb summary> (WI-TOOLS-15)` (do not start summary with update/modify/change/clean/patch) and body must include `Why:`, `What changed:` (with `- <file>: <desc>` bullets), and `Result:`.

## 3. Configuration Schema (`~/.cursor/arouter-config.json`)
Extend the `"notify"` block in `~/.cursor/arouter-config.json` (plus env overrides) so multiple channels can fire simultaneously:
  {
    "cheap": "auto",
    "balanced": "cursor-grok-4.6-medium",
    "smart": "grok-4.7-xhigh-fast",
    "notify": {
      "bark": {
        "url": "https://api.day.app/<BARK_DEVICE_KEY>",
        "sound": "glass",
        "group": "arouter",
        "level": "timeSensitive"
      },
      "telegram": {
        "bot_token": "<BOT_TOKEN>",
        "chat_id": "<ALLOWED_CHAT_ID>",
        "topic_id": null
      },
      "url": ""
    }
  }
Also honor env vars: `ATOOLS_BARK_URL`, `ATOOLS_TG_BOT_TOKEN`, `ATOOLS_TG_CHAT_ID`, `ATOOLS_NOTIFY_URL`.

## 4. File-by-File Implementation Plan

### 4.1 `src/sessions/reader.py` — Deduplicate & Add Turn-State Telemetry
1. Remove the duplicate definition of `get_session_completion_and_sha` (currently defined twice at the bottom of `src/sessions/reader.py`).
2. Add `get_session_turn_telemetry(session_name: str) -> Dict[str, Any]` that resolves the transcript file for `session_name` and returns:
   - `sha`: 8-char UUID prefix
   - `full_id`: full transcript directory UUID
   - `model`: resolved model string
   - `duration`: formatted elapsed/duration string
   - `cwd`: workspace path from `meta.json` or `os.getcwd()`
   - `last_role`: role of the last JSONL entry (`'assistant'`, `'user'`, `'tool'`)
   - `assistant_turns`: count of assistant turns
   - `last_msg`: clean uncollapsed text of the latest assistant message
   - `recent_tools`: list of up to 5 formatted tool summary strings from the latest turn (files edited, shell commands run)
   - `mtime`: transcript file `st_mtime` float

### 4.2 `src/router/notify.py` — Multi-Provider Push + Turn & Exit Stamps
1. Support simultaneous delivery to:
   - **Bark (`send_bark`):** POST JSON to `bark.url` (or `https://api.day.app/<key>`) with payload `{"title": title, "subtitle": subtitle, "body": excerpt, "group": group, "sound": sound, "level": level, "copy": f"asessions {sha}", "isArchive": 1}`.
   - **Telegram (`send_telegram`):** POST JSON to `https://api.telegram.org/bot<token>/sendMessage` with:
     - Header line strictly starting with `🟢 [{session_name} | {sha}]` (for finished) or `⏳ [{session_name} | {sha}]` (for turn waiting on input) so swipe-replies can parse the target deterministically.
     - Second line telemetry: `Model: {model} · Elapsed: {duration} · Turn #{assistant_turns}` plus compact git diffstat if available.
     - Body: clean assistant finding (up to 3,500 chars; if longer, truncate cleanly and note `asessions {sha}`).
     - `reply_markup.inline_keyboard`: row of buttons:
       `[{"text": "📊 Diff", "callback_data": f"diff:{session_name}:{sha}"}, {"text": "🛠 Tools", "callback_data": f"tools:{session_name}:{sha}"}, {"text": "🛑 Kill", "callback_data": f"kill:{session_name}"}]`.
   - **Generic Webhook / ntfy (`send_ntfy_or_webhook`):** Preserve existing `ATOOLS_NOTIFY_URL` behavior for backward compatibility.
2. Add `notify_turn_ready(session_name: str, telemetry: Dict[str, Any]) -> bool`:
   - Uses stamp file `~/.cursor/sessions/<session_name>.turn_stamp` storing the SHA256 hash of `f"{telemetry['assistant_turns']}:{telemetry['last_msg'][:200]}"` so each completed assistant turn notifies once.
3. Update `notify_session_finished(session_name: str, exit_code: Optional[int] = None) -> bool`:
   - If `.turn_stamp` already matches the final assistant message and `exit_code == 0`, still mark `.notified` and optionally send a compact exit confirmation or skip duplicate body.

### 4.3 `src/router/tg_daemon.py` — Turn Watcher + 2-Way Telegram Router
Create `src/router/tg_daemon.py` runnable via `python3 -m router.tg_daemon` (and `arouter fleet`):
1. **Background Turn Watcher Loop (runs every 2.0s):**
   - Inspects `list_active_tmux_sessions()`.
   - For each active `arouter` session, calls `get_session_turn_telemetry(session_name)`.
   - Checks if a turn is complete and waiting for user input: `last_role == 'assistant'`, `last_msg` is non-empty, and either:
     - `time.time() - mtime >= 3.0` and `tmux capture-pane -p -t <session>` bottom 6 lines contain `follow-up` or prompt chrome (not `Working` / `Thinking` / `Running`), OR
     - transcript `mtime` + log file `mtime` have both been idle for `>= 4.5s` after an assistant message.
   - Calls `notify_turn_ready(session_name, telemetry)`.
2. **Telegram Long-Polling Loop (`getUpdates` with `timeout=2`, filtered to `allowed_chat_id`):**
   - **Swipe-to-Reply Handler:**
     - Parses `reply_to_message.text` with regex `r"\[([A-Za-z0-9_.-]+)\s*\|\s*([0-9a-f]{8})\]"`.
     - **Case 1 (Session active in tmux):** Sends reply text into tmux via `tmux send-keys -t <session> -l <text>` + `tmux send-keys -t <session> -H 0d`. Sends a compact confirmation: `⚡ Sent follow-up to {session_name}`.
     - **Case 2 (Session no longer active in tmux):** Resolves `full_id` via `resolve_session_path(sha)` and spawns a new detached tmux session named `{session_name}-r{ts}` running `agent --auto-review --trust --resume <full_id> <text>`, then replies: `▶️ Resumed {sha} as {new_session} with your follow-up.`
   - **Callback Button Handler (`callback_query`):**
     - `diff:<session>:<sha>` → runs `git -C <cwd> status -sb` and `git -C <cwd> diff --stat` and replies.
     - `tools:<session>:<sha>` → replies with `recent_tools` from `get_session_turn_telemetry`.
     - `kill:<session>` → calls `kill_session(session)` and updates the message.
   - **Slash Commands:**
     - `/ps` or `/sessions` → lists active sessions + last 5 recent sessions.
     - `/cheap <prompt>`, `/balanced <prompt>`, `/smart <prompt>` → invokes `bin/arouter <tier> -d <prompt>` and replies with the spawned session name.
     - `/kill <session>` → terminates the session.

### 4.4 `src/router/cli.py` — CLI Subcommands for Notifications & Fleet Daemon
Add subcommands to `src/router/cli.py`:
- `arouter notify test [message]` → sends a test notification across all configured channels (Bark, Telegram, Webhook) and prints diagnostic status for each.
- `arouter fleet [start|stop|status|run]` → manages or runs `python3 -m router.tg_daemon` (can install/start a user/system systemd unit `atools-fleet.service` or run in foreground).

## 5. Verification & Proof Requirements
1. Run `bash proof/run_suite_exit_code.sh` — all E1..E10 must pass.
2. Run `bash proof/run_suite_session_persistence.sh` — all P0..P4 must pass.
3. Add unit/integration tests for `router.notify` and `router.tg_daemon` (using a local `http.server` mock in pytest) verifying:
   - Bark payload formatting (`copy`, `group`, `title`, `body`).
   - Telegram payload formatting (`[session | sha]` header + inline buttons).
   - Turn-ready idempotency (`.turn_stamp` prevents duplicate pushes for the same turn, but allows push on Turn #2).
   - Swipe-reply routing to both live tmux sessions and dead historical UUIDs.
