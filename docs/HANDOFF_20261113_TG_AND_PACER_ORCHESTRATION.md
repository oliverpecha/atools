# Engineering Handoff — L1/L2 Pacer Orchestration Optimization & Telegram Topic Cleanup
**Date:** 2026-11-13 UTC  
**Branch:** `wip/arouter_v2`  
**HEAD Commit:** `b5082f9` (`WI-TOOLS-57`)

---

## 1. Completed & Verified Work (`WI-TOOLS-53` .. `WI-TOOLS-57`)

| Commit | Work Item | Summary of Changes | Verification |
| :--- | :--- | :--- | :--- |
| `d1b80a9` | `WI-TOOLS-53` | Aligned rehearsal contract test signatures in `test/router/test_rehearsal_contracts.py` and added `r1_limiter_fix_L2_authoritative.log`. | `68/68` router tests, `17/17` `07_test_harness.sh` |
| `7b8b5c7` | `WI-TOOLS-54` | Unified `arouter config` interactive defaults UI (`default_engine`, `default_tier`, `default_turns`, `default_timeout`), guarded `arouter log` typo (`exit 2`), added Rule 9 to `pacer.yaml` and zero post-pass churn to `runner.yaml`. | `156/156` pytest, `17/17` `07_test_harness.sh` |
| `1856246` | `WI-TOOLS-55` | Added `test_r10_cli_log_typo_guard_and_config_defaults` contract test. | `69/69` router tests |
| `acce47f` | `WI-TOOLS-56` | Rejected unsupported `auto` tier on engines without explicit `auto` support (`goose` exits `2`), collapsed `(Ctrl+C to interrupt)` spinner lines in `arouter logs`, appended `authoritative.log` for L2 pods, and imported `AmbiguousSessionError` in `src/sessions/cli.py`. | `157/157` pytest (`test/router/` + `test/actl/test_notify_fleet.py`) |
| `b5082f9` | `WI-TOOLS-57` | Honored `ATOOLS_NOTIFY_DISABLE=1` in `src/router/notify.py` (`_configured`, `send_telegram`, `send_bark`, `send_push`, `announce_session_started`, `notify_session_finished`), isolated `07_test_harness.sh`, enforced strict 1-to-1 canonical label uniqueness on new detached spawns (`exit 73`), silenced read-only `/opt` `PytestCacheWarning` via `PYTEST_ADDOPTS='-p no:cacheprovider'`, and added `--- DISPATCH PROMPT ---` to `arouter logs`. | `157/157` pytest, `0` leaked test topics in `arouter-fleet.topics.json` |

---

## 2. L1 / L2 Turn & Token Efficiency Gains Achieved
* **L1 Pacer (`pacer.yaml` Rule 9):** Reduced from **9–11 shell tool calls** (`rehearsal-pacer-L1` / `pacer-clean-L1`) down to **2 shell tool calls** (`pacer-multi-v2-L1`: 1 recon command + 1 blocking dispatch/wait loop, zero CLI probing, zero post-digest `git diff` churn).
* **L2 Runner (`runner.yaml` Rule 3):** Eliminated 15KB `git diff` usage dumps in `.git`-less pod workspaces and eliminated post-pass redundant test runs (`9` SQLite messages / `6,053` tokens on Wave 1; `9` SQLite messages / `8,023` tokens on multi-file fix).

---

## 3. Open Issue Handoff: Remaining Orphaned Telegram Forum Topics

### 3.1 Root Cause of the Leak (Resolved for Future Runs in `b5082f9`)
* `test/router/test_canonical_contracts.py` set `ATOOLS_NOTIFY_DISABLE="1"` in its `canonical_env` fixture, but `src/router/notify.py` previously did not check `ATOOLS_NOTIFY_DISABLE=="1"`. Every `pytest` run therefore called live Telegram APIs for test stubs (`fb-test`, `lc-ok`, `prev-sess`, `unreleased-gate`), creating hundreds of Forum Topics in supergroup `chat_id = -1004383139804`.
* Fixed in `b5082f9` (`WI-TOOLS-57`): `notify.py` now honors `ATOOLS_NOTIFY_DISABLE=1` across all entry points, and `07_test_harness.sh` exports `ATOOLS_NOTIFY_DISABLE=1`. Running `pytest` now produces `0` topics in `arouter-fleet.topics.json`.

### 3.2 Why Some Historical Topics Remain Visible in the Telegram UI
1. **Bot API Limitation:** The Telegram Bot API does **not** provide a `getForumTopics` endpoint to list open `message_thread_id`s in a supergroup; `deleteForumTopic` requires knowing the integer `message_thread_id` (the message ID of the `forum_topic_created` service message).
2. **How `tg_daemon` Re-Mints Topics on Startup:** Whenever `arouter fleet start` (`router.tg_daemon`) runs, `watch_turns_once()` / `reconcile_topics()` scans active tmux sessions and un-notified session artifacts in `/root/.atools/arouter/sessions/` and `/var/log/atools/sessions/`. If old session files lack `.notified` / `.exit` stamps, `tg_daemon` calls `get_or_create_forum_topic()` and mints fresh topics above the last scanned `message_thread_id`.
3. **Next Steps to Clear Remaining UI Topics:**
   * **Option A (Fastest — Telegram Client UI):** In Telegram Desktop / Mobile, right-click / long-press the remaining topics (or select multiple topics in Topic View) -> **Delete Topic**, or if the supergroup is dedicated solely to `arouter-fleet`, clear/recreate the Forum group and update `notify.telegram.chat_id` in `/root/.atools/arouter-config.json`.
   * **Option B (Programmatic via `tg_daemon` / Bot Webhook or MTProto):**
     1. Ensure `tg_daemon` is stopped (`arouter fleet stop`) before wiping `arouter-fleet.topics.json`.
     2. Before starting `tg_daemon`, mark all historical sessions in `/var/log/atools/sessions/*/exit.code` and `/root/.atools/arouter/sessions/*.notified` so `tg_daemon` does not re-announce historical runs on startup.
     3. Inspect `src/router/tg_daemon.py`'s `watch_turns_once()` to verify it skips historical sessions that have already exited prior to daemon boot.
