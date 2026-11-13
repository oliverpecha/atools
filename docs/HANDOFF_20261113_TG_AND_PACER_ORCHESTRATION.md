# Engineering Handoff & Live Rehearsal Guide — Canonical Unification & Permanent Topic Ledger
**Date:** 2026-11-13 UTC
**Branch:** `wip/arouter_v2`
**Work Items Completed:** `WI-TOOLS-53` .. `WI-TOOLS-59`

---

## 1. Summary of Permanent Controls Added (`WI-TOOLS-58` & `WI-TOOLS-59`)

1. **Single Canonical Session Storage Root (`/var/log/atools/sessions`):**
   - Removed legacy `~/.atools/arouter/sessions`, `~/.atools/sessions`, and `~/.cursor/sessions` fallbacks from `src/router/notify.py`, `src/router/process.py`, and `src/sessions/storage.py`.
   - `_session_meta_dir()` now resolves directly to `get_sessions_root()` (`/var/log/atools/sessions`) unless `ATOOLS_SESSION_DIR` is explicitly set by an isolated unit test.
2. **Append-Only Permanent Topic Ledger (`/var/log/atools/telegram_topics_ledger.jsonl`):**
   - Every `createForumTopic` (`event: created`) and `deleteForumTopic` (`event: deleted` / `invalid`) writes an immutable JSONL entry with `ts`, `epoch`, `chat_id`, `thread_id`, `session`, `title`, `pid`, and `session_dir`.
   - CLI inspection & cleanup:
     - `PYTHONPATH=/root/atools/src python3 -m router.notify --ledger-status`
     - `PYTHONPATH=/root/atools/src python3 -m router.notify --purge-unclosed`
3. **Hard Pytest Live-API Gate (`_is_pytest_running()` in `src/router/notify.py`):**
   - `_post()` blocks any HTTP request to `api.telegram.org` whenever `PYTEST_CURRENT_TEST` or `pytest` is active in `sys.modules` (unless redirected to a local mock server or `ATOOLS_ALLOW_LIVE_TG_IN_PYTEST=1`).
4. **No Topic Minting on Exited Sessions & Automatic Topic Purge on `arouter fleet stop`:**
   - `notify_session_finished()` checks `has_existing_topic` (`dedicated_topic_id(session_name) or get_topic_record(session_name)`) and never calls `createForumTopic` for an already-exited session.
   - `stop_fleet()` deletes all non-starred (`keep=False`) forum topics in `arouter-fleet.topics.json` and runs `purge_unclosed_ledger_topics()`.

---

## 2. Manual Live Rehearsal Checklist (General Topic -> Dedicated Session Topic -> Cleanup)

1. **Verify Clean Baseline Before Rehearsal:**
   - `PYTHONPATH=/root/atools/src python3 -m router.notify --ledger-status` -> `Unclosed ledger topics: 0`
   - `arouter ps` -> no stale sessions.
2. **Step 1 — Spawn Session from Telegram `General` Topic:**
   - In Telegram `aCtl room` -> `General`, send: `/cheap Reply with the single word PONG and nothing else.`
   - **Expected:**
     - Bot creates a single dedicated Forum Topic (`tg-cheap-<epoch> · Phone` -> `✅ ready`).
     - No L2 or background chrome leaks into `General`.
     - `python3 -m router.notify --ledger-status` shows exactly 1 unclosed topic (`tg-cheap-<epoch>`).
3. **Step 2 — Follow-Up Reply Inside the Dedicated Session Topic:**
   - Inside the new `tg-cheap-<epoch>` topic, send: `Now reply with PING2.`
   - **Expected:**
     - Bot pins/reacts `⚡` to your prompt without echoing a duplicate user bubble.
     - Topic icon flips `⏳ Processing` -> `✅ ready` and posts `PING2` in the same topic (no second topic created).
4. **Step 3 — Close / Let Go / Fleet Stop Verification:**
   - Tap `kill` or `let go 💨` on the topic card (or run `arouter fleet stop` on VPS).
   - **Expected:**
     - Topic is deleted from Telegram cleanly.
     - `PYTHONPATH=/root/atools/src python3 -m router.notify --ledger-status` returns `Unclosed ledger topics: 0`.
