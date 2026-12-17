# atools Release Qualification & Live UAT Protocol (v1.0)

**Plan Version:** `uat-v1.0-int12`  
**Scope:** 3-Layer Qualification across `pytest` offline contracts (Layer 1), `abench` multi-engine live smoke (Layer 2), and Human-in-the-Loop Telegram/CLI UAT Journeys `1`–`12` (Layer 3).  
**Core Rule:** Deterministic mechanics live in `pytest`; live provider connectivity runs via `abench`; Human UAT covers **only** journeys where an operator initiates an action, verifies delivered content, or confirms a gate.

---

## 1. Three-Layer Release Qualification Architecture

| Layer | Runner | Scope & Evidence |
| :--- | :--- | :--- |
| **Layer 1 — CI Contracts** | `pytest` (`test/router`, `test/fleet`, `test/uat_attestations`, `test/bench`) | Pod mechanics, `flock` 73/75, TOCTOU SHA-256 drift, secret scrubbing, config-switch isolation, thinking role defaults/clamping, Telegram 429 backoff, partial batch-delete retention, 7-category taxonomy AST, and 4-stream reconciler invariants. |
| **Layer 2 — Live Multi-Engine Smoke** | `run_r46_abench_rehearsal.sh` (`suites/rehearsal_r46_smoke.yaml`) | Opt-in via `attest_playbook.sh --smoke` and mandatory on `attest_playbook.sh --candidate-merge`. Verifies live `direct_openai_sse`, `litellm`, `arouter_goose`, `cursor_cli`, auto-404 pre-filter, instant auto-resume, and token normalization (`preflight_smoke.json`). |
| **Layer 3 — Human Live UAT (`1`–`12`)** | `attest_playbook.sh` -> `attest_playbook.py` + `reconcile_rehearsal.py --strict-live` | Interactive operator journeys (`--only 1,3,5` or `--only core` for `1..5`), 4-stream wiretap reconciliation (`tg_wire.jsonl` HTTP 200 parity, 0 daemon tracebacks, 0 secret leaks), and `PLAYBOOK_ATTESTATION_REPORT.md` with `## Open UX Observations`. |

### Automated 4-Stream Reconciliation Invariants (`reconcile_rehearsal.py --strict-live`)
1. **Lineage Integrity:** Every child `L2` `parent_id` traces to `L1`, and `L1` traces to `L0`.
2. **Event-to-Wire & HTTP 200 Parity:** Every outbound Telegram API call returns HTTP 200 `ok=true` (allowing only raced `message to delete not found` on `deleteMessage`/`deleteMessages` and already-deleted topic 400s on `deleteForumTopic`).
3. **Per-ID Delete & Ephemeral Retention:** Unconfirmed deletes in singular `deleteMessage` or batch `deleteMessages` remain tracked in `.tg_msgs` and `tg_ephemeral.json`.
4. **Zero Tracebacks & Zero Secret Leakage:** Sliced `arouter-fleet.log` contains zero Python tracebacks and zero leaked API keys (`nvapi-`, `AIzaSy`, `sk-ant-`, `sk-proj-`, or Telegram bot tokens).
5. **Release-Gate Completeness (`--require-full-suite`):** Candidate merges reject partial `--only` filters, `FAIL` or `PENDING` items, and unapproved `SKIP`s (only Journey `11` Manual Quota Gate is skippable).

---

## 2. Launching Live UAT

- **Full Candidate Merge Qualification (10-branch merge + Layer 2 smoke + Journeys `1`–`12`):**
  `bash test/uat_attestations/attest_playbook.sh --candidate-merge`
- **Core Subset (`1`–`5`: 4 Telegram Core + 1 CLI Core):**
  `bash test/uat_attestations/attest_playbook.sh --only core`
- **Targeted Integer Journeys (plain integers only; legacy `R*` / `UAT-*` rejected):**
  `bash test/uat_attestations/attest_playbook.sh --only 1,4,8`

---

## 3. Human Live UAT Catalogue (Journeys `1`–`12`)

### Journey 1 `[CORE]` — #General /clear, Pinned Guide & Interactive Picker Launch
- **Suite:** Telegram Core
- **What This Tests:** Verifies operator onboarding in #General: /clear pins the Fleet Guide, non-destructive buttons preserve the pin, and the 3-step picker launches a live topic.
- **Operator Action:** In Telegram #General, send `/clear`. Tap `📋 show sessions` on the pinned `🧭 Fleet Guide`, then tap `⚡ new session` -> pick Engine -> pick Tier -> send a colorful trivia prompt in #General.
- **Expected Delivery:** `/clear` sweeps old #General clutter and pins the Guide card; `📋 show sessions` does NOT delete the pinned Guide; completing the 3-step prompt cleans up picker messages and spawns a dedicated forum topic.
- **Pass Criteria:** Pinned Guide remains intact in #General; new forum topic opens with Params + Ready answer and HTTP 200 wire parity.

### Journey 2 `[CORE]` — End-to-End L0->L1->L2 Lifecycle & Silent Subsession Delivery
- **Suite:** Telegram Core
- **What This Tests:** Verifies multi-tier orchestration where L1 coordinates a child L2 worker silently and delivers the synthesized result back to the operator's L1 topic.
- **Operator Action:** Spawn an L1 task that delegates to one L2 worker: `arouter --detach --label uat2-l1 balanced 'Spawn one L2 cheap pod to compute 6*7, wait for its digest, and report the result.'`
- **Expected Delivery:** L1 opens/updates its dedicated Telegram topic and `afleet` tracks it; child `*-l2` runs silently with zero stray Telegram topics; L1 delivers the final `42` answer card.
- **Pass Criteria:** L1 topic receives start + final completion card (`42`); zero `*-l2` forum topics appear; `meta.json` records `parent_id` lineage.

### Journey 3 `[CORE]` — Human-in-the-Loop Feedback, Approval Gate (appr:) & Concurrent Replies
- **Suite:** Telegram Core
- **What This Tests:** Verifies operator confirmation gates (Approve, Reject, duplicate/stale tap idempotency) and isolated bidirectional replies across two active topics.
- **Operator Action:** 1) Trigger a clarifying question in Topic A and reply while also replying to a separate Topic B. 2) Trigger a guarded `appr:` action: tap Approve once, then immediately tap Approve a second time; trigger another `appr:` and tap Reject.
- **Expected Delivery:** Replies in Topic A and Topic B stay strictly isolated; first Approve executes once while the duplicate/stale tap safely no-ops without re-running; Reject halts cleanly with zero side effects.
- **Pass Criteria:** Zero cross-topic message bleed; `appr:` executes at most once on double-tap; Reject halts action cleanly.

### Journey 4 `[CORE]` — let go Countdown, abort, General Recap & Purged log: -> resume Chain
- **Suite:** Telegram Core
- **What This Tests:** Verifies reversible topic teardown (`let go` + `abort`) and post-purge recovery from #General (`log:` without topic recreation, followed by `resume` into `Reopened`).
- **Operator Action:** In a completed topic, tap `options` -> `let go 💨`, then tap `✋ abort` within 8s. Tap `let go 💨` again and let the 8s countdown finish. On the #General recap card, tap `📜 log`, then tap `▶️ resume`.
- **Expected Delivery:** `✋ abort` cancels teardown; second `let go 💨` deletes the forum topic and posts a 2-line #General recap; `📜 log` delivers the `.md` file directly in #General (zero topic creation); `▶️ resume` opens the topic in `🔄 Reopened` status with zero TUI spinner garbage.
- **Pass Criteria:** Abort works; #General recap renders cleanly; `📜 log` stays in #General; `▶️ resume` posts `▶️ Resumed` shortcut and clean `🔄 Reopened` recap.

### Journey 5 `[CORE]` — Direct CLI Ergonomics: Single-Shot, Custom --model, Tiers & --thinking
- **Suite:** CLI Core
- **What This Tests:** Verifies direct terminal UX outside Telegram: single-shot output hygiene, explicit `--model` & `--thinking` delivery, tier switching, invalid-model fail-fast, and Ctrl+C teardown.
- **Operator Action:** Run in terminal: 1) `arouter --single-shot cheap 'Write a 2-line haiku about Barcelona.'` 2) `arouter --single-shot --model <verified_model> --thinking low balanced 'Reply PONG.'` 3) `arouter --single-shot --model nonexistent-model-xyz cheap 'hi'` 4) Start a streaming CLI run and press `Ctrl+C` mid-turn.
- **Expected Delivery:** 1 & 2 stream/print clean stdout and exit 0 using the requested tier/model/thinking level (no silent default fallback); 3 exits non-zero immediately with actionable candidate hints on stderr; 4 exits cleanly on SIGINT without orphan engine processes or broken TTY echo.
- **Pass Criteria:** Exit codes (0 vs non-zero), target model/thinking honored in `meta.json`, actionable error on bad model, and clean TTY after `Ctrl+C`.

### Journey 6 — Two-Panel /sessions, Pagination/Refresh & Manual -l2 Subsession Reopen
- **Suite:** Sessions & Subsessions
- **What This Tests:** Verifies session discovery UX: History + Active split panels, delete-before-regenerate pagination, and on-demand operator attach to a normally silent `-l2` subsession.
- **Operator Action:** While an L1 + `-l2` subsession exist, run `/sessions` in #General. Tap `next`/`refresh` on the panels, reopen a closed history item, and tap the active `-l2` entry to manually attach.
- **Expected Delivery:** `/sessions` renders History and Active panels cleanly, deletes old panel messages before posting refreshed pages, reopens closed sessions with `▶️ Resumed`, and opens a dedicated bidirectional topic for the selected `-l2` (`manual_attach=True`).
- **Pass Criteria:** Zero duplicate lingering `/sessions` panels during pagination; manual `-l2` pick opens a working forum topic.

### Journey 7 — Starred (keep=True) Preservation on Sweeps & Dynamic unstar
- **Suite:** Topic Retention
- **What This Tests:** Verifies operator retention control: starring protects an idle/timed-out topic from `/remove_inactive_topics`, and unstarring immediately restores sweep eligibility.
- **Operator Action:** In a finished topic, tap `star ⭐️` (or via `options`). Run `/remove_inactive_topics` in #General. Then open `options` in the starred topic, tap `unstar ☆`, and run `/remove_inactive_topics` again.
- **Expected Delivery:** Starring posts ``⭐ `<label>` won't be removed`` and flips options to `unstar ☆`; first `/remove_inactive_topics` skips the starred topic; unstarring posts ``☆ `<label>` is subject to timed removal`` and second sweep removes it cleanly.
- **Pass Criteria:** Starred topic survives sweep intact; dynamic `unstar ☆` toggles cleanly and allows removal on subsequent sweep.

### Journey 8 — Explicit .tg_attach Delivery & >4096-Char Markdown Boundary Rendering
- **Suite:** Content Delivery
- **What This Tests:** Verifies file delivery security/UX and Telegram's 4096-char message split boundary with fenced code blocks.
- **Operator Action:** Prompt a session to: 1) stage one explicit `.tg_attach` report file while also mentioning `/etc/hostname` in prose, and 2) emit a >4,500-character response containing fenced code blocks and inline backticks.
- **Expected Delivery:** Telegram delivers `sendDocument` ONLY for the explicit `.tg_attach` artifact (ignoring prose file mentions) and splits the >4,500-char Markdown cleanly across 2+ messages with balanced code fences and zero HTTP 400 parse failures.
- **Pass Criteria:** Exact 1 `sendDocument` received with intact content; multi-part long response renders formatted Markdown with zero dropped chunks or buttons.
- **Grok autonomy is a separate catalogue item.** `delivery.tg_attach_implicit` stays the Goose FULL item. `delivery.tg_attach_implicit_grok` is the Grok FULL item: a plain "I want `<file>`" prompt, one `.tg_attach` line, one `sendDocument`, and the session rule absent from the `session.sqlite` user row. It is not part of this journey and not part of `--only core`.

### Journey 9 — Turn-Cap / Watchdog Timeout Card & Kill Countdown Ergonomics
- **Suite:** Lifecycle Controls
- **What This Tests:** Verifies operator-visible notification and teardown controls when an agent hits ATOOLS_MAX_TURNS or watchdog timeout, plus manual `kill:` countdown.
- **Operator Action:** Launch a multi-step prompt capped at `--turns 1` (or `--timeout 15s`), observe the pause/timeout card in Telegram, then trigger `kill:` from `options` on an active/paused topic.
- **Expected Delivery:** Turn-cap / timeout posts an accurate status card (and preserves `⭐️ starred` if starred, never overwriting with Hijacked); `kill:` displays the 8s countdown bar, reaps the session/topic, and posts `removed after killed 🛑` in #General.
- **Pass Criteria:** Clean timeout/turn-cap card delivered; 0 orphan processes; `kill:` countdown animates and posts standardized #General recap.

### Journey 10 — Live Daemon Restart Mid-Flight (systemctl --user restart arouter-fleet.service)
- **Suite:** Daemon Resilience
- **What This Tests:** Verifies that restarting the Fleet daemon while an agent turn is running neither double-launches work nor strands the operator without the final completion card.
- **Operator Action:** Start a ~15-20s agent task in Telegram, run `systemctl --user restart arouter-fleet.service` mid-turn, and watch the topic through completion.
- **Expected Delivery:** Daemon restarts cleanly within startup grace without false premature-finish alerts, picks up the active tmux session, and delivers the completion card once finished with zero Python tracebacks.
- **Pass Criteria:** Topic receives final completion card after daemon restart; zero duplicate launches or tracebacks in `arouter-fleet.log`.

### Journey 11 `[SKIPPABLE]` — Manual Quota Gate (Skippable via [s] When Not Testing Spend Caps)
- **Suite:** Billing & Quota
- **What This Tests:** Verifies that hitting a hard provider billing/quota cap fails fast with an actionable operator alert instead of burning retries like a transient 429.
- **Operator Action:** OPTIONAL GATE: Either press `[s]` to record SKIP, OR set a temporary low spend cap on the active test API key, send a prompt to exhaust it, and restore the cap afterward.
- **Expected Delivery:** When executed, router/fleet classifies quota exhaustion distinctly from transient 429 rate-limits, halts retry loops immediately, and posts an actionable quota-spent alert in Telegram.
- **Pass Criteria:** Actionable quota failure alert delivered with zero infinite retry loop (or explicitly recorded as SKIP via `[s]`).

### Journey 12 — Multi-Topic Inactive Chunking & Two-Step /remove_all_topics (Cancel + Confirm)
- **Suite:** Final Cleanup
- **What This Tests:** Verifies destructive bulk-cleanup safety (step-2 cancellation must not delete topics) and leaves the Telegram forum clean at the end of UAT.
- **Operator Action:** 1) With 3+ inactive topics present, run `/remove_inactive_topics` (or test #General `⚙️ options` -> `🗑 remove all topics` -> tap Cancel at step 2 first!). 2) Re-open `/remove_all_topics` (or `🗑 remove all topics`) and tap `⚠️ confirm remove all`.
- **Expected Delivery:** Cancelling at step 2 deletes ZERO forum topics; confirming step 2 deletes remaining forum topics on Telegram, purges confirmed entries from `topics.json`, and posts `🧹 Removed N forum topic(s).` with balanced Markdown.
- **Pass Criteria:** Step-2 cancel leaves all topics untouched; confirmed wipe removes all non-General topics cleanly with HTTP 200 wire parity.

---

## 4. Historical Run Ledger (Pre-UAT-v1 Rehearsal Archive)

Append one row per rehearsal execution:

| Run Date (UTC) | Commit SHA | Suites Run | Engine / Provider | Result | Artifact Folder | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 2026-11-22 | `c583763` | Suite A (`R10`–`R12`) | `cursor/free`, `goose/nvidia`, `goose/gemini` | PASS | `20261122T1025Z_suite_a`, `20261122T1028Z_r10_live` | 12 live TG wire calls reconciled; `cursor/auto`, `cursor-grok-4.6-medium`, `grok-4.7-medium`, and `goose/nvidia` verified; `goose/gemini` confirmed capped (`R19`) |
| 2026-11-22 | `c583763` | Suite B/C/D (`R13`–`R31`) | `goose/nvidia`, `cursor/free`, `afleet` | PASS | `20261122T1032Z_suite_d`, `20261122T1038Z_suite_bd` | All 11 follow-up callbacks (`R23`), per-ID delete (`R27`), chunking (`R29`), daemon stop/start (`R31a`), `empty_turn_exhausted` (`R31b`), and 83/83 router+fleet tests green |
| 2026-11-23 | `c583763+` | `R13`, `R33` | `goose/nvidia` | PASS | `20261123T1911Z_r13_live_nvidia`, `20261123T1942Z_r13_r33_live_nvidia` | Live L1->L2 Gate 1 Host-Verified PASS; `NVIDIA_API_KEY` propagation, `L1=medium`/`L2=low` `reasoning_effort`, grouped Params card, `/sessions` picker verified |
| 2026-11-23 | `c583763+` | `R11`, `R30`, `R33` | `goose/nvidia`, `cursor/free` | PASS | `20261123T2049Z_r11_r33_live` | Config switch `goose`->`cursor`, `--thinking high`, `--thinking off`->`low` floor clamp, fail-open `cursor/auto`, Telegram `429` backoff patched |
| 2026-11-23 | `c583763+` | `R14`, `R17`, `R32` | `goose/nvidia` | PASS | `20261123T2112Z_r32_r14_r17_live` | Explicit `.tg_attach` (`explicit_report.txt`) delivered via `sendDocument` while implicit path ignored; warm resume (`R14`); 12s watchdog hijack & clean teardown (`R17`) |
| 2026-11-23 | `c583763+` | `R20`, `R22` | `goose/nvidia` | PASS | `20261123T2116Z_r20_r22_live` | Concurrent `/cheap` Telegram launches + isolated bidirectional topic replies with zero cross-topic bleed |
| 2026-11-23 | `c583763+` | `R15`, `R16`, `R23`, `R24` | `goose/nvidia`, `afleet` | PASS | `20261123T2122Z_r15_r23_r24_live`, `20261123T2132Z_r16_r18_r24` | Live HITL codeword flow (`R15`), in-place `opts:` + downloadable `.md` `log:` + `live`/`tools`/`star` (`R23`), approval gate approve/reject/double-tap (`R16`), concurrent CLI+TG tracking (`R24`) |
| 2026-11-23 | `c583763+` | `R10`, `R28`, `R30`, `R32` | `goose/gemini`, `cursor/free` | PASS | `20261123T2138Z_r10_cursor_balanced`, `20261123T2328Z_r28_r32_r30_live` | Live `cursor/balanced` (`R10`), `goose/gemini` (`gemini-3.8-flash`), symlink-escape blocked (`R28`), explicit `deliverable.txt` only (`R32`), live 22-msg `429` burst (`R30`), `/sessions` History restored (40 rows) |
| 2026-11-24 | `c583763+` | `R14`, `R10`, `R21`, `R25` | `goose/nvidia`, `goose/gemini`, `afleet` | PASS | `20261124T0025Z_r14_cold_resume_and_provider` | Cold non-default-provider resume (`r32-attach-test` on `nvidia` while default=`google`, 0 404s), bare `goose/gemini` `provider: google`, silent `/sessions` reopen + 30s TTL + stale-react cap, fast batch `/clear` sweeping General `thread=0` stragglers |
| 2026-11-24 | `c583763+` | `R13` (PASS), `R14` (Partial) | `cursor/free`, `goose/nvidia` | PARTIAL | `20261124T1522Z_live_wiretap_r13_r14_fast` | `R13` lowercase `-l2` (`r13-cursor-1522-l2`) verified `execution_class: L2` with 0 TG wire hits; `R14` Wave 2 interrupted mid-thought before reply (re-run in `20261124T1648Z_slash_delete_and_r14_verify`) |
| 2026-11-24 | `c583763+` | `R14`, `R21`, `R23` | `goose/nvidia`, `afleet` | PASS | `20261124T1648Z_slash_delete_and_r14_verify` | Clean cold resume (`R14_WAVE1_OK` -> `R14_COLD_RESUME_OK`), `launch: new` vs `launch: resumed` in Params card, `🔄 Reopened` preserved, incoming `/action` commands auto-deleted in General, `108/108` tests green |
| 2026-11-24 | `c583763+` | `R34`, `R35`, `R36` | `goose/nvidia`, `afleet` | PASS | `20261124T2020Z_ux_panels_letgo_inactivity` | Two-panel `/sessions` split + delete-before-regenerate + 30s TTL (`7333`/`7334`->`7336`/`7338`->deleted), `let go 💨` 8s countdown (`7339`) + General recap (`7340`), inactivity reap with `☑️ no last ready` (`7372`), `/delete_unactive_topics` (`7376`), `111/111` tests green |
| 2026-11-24 | `c583763+` | `R38`, `R39` | `goose/nvidia`, `afleet` | PASS | `20261124T2248Z_r38_r39_clean` | Chained `let go 💨` (8s -> Topic `7394` deleted -> 2-line General recap `7401` with `[▶️ resume]`/`[📜 log]`) -> `log:` to General (`7402`, 0 topic recreation) -> `reopen:` directly in `🔄 Reopened` (`7403`/`7404`, clean recap, 0 TUI spinners); 0 `deleteForumTopic` 400 retry storms (`21` wire events, `114/114` tests green) |
| 2026-11-25 | `c583763+` | `R37`, `R40` | `goose/nvidia`, `afleet` | PASS | `20261125T0005Z_r37_r40_live` | `R37` `-l2` (`r37-orion-l2`) had 0 pre-attach wire hits, manual `/sessions` attach opened thread `7462` + `▶️ Resumed` shortcut (`7464`); `R40` `setMyCommands` synced `/remove_inactive_topics` & `/remove_all_topics`, rich 3-topic recap (`7466`), and `reopen:` `▶️ Resumed r40-barcelona` shortcut (`7469`); `27` wire events, `114/114` tests green |
| 2026-11-25 | `c583763+` | `R41` | `goose/nvidia`, `afleet` | PASS | `20261125T0055Z_r41_readme_picker_kill_live` | `/clear` posted & pinned `#General` README card, interactive `start session` engine->tier->cancel picker + `options` sheet verified, `kill:` 8s countdown (`ttl_s=8.0` via 2B taxonomy) + `removed after killed 🛑` General recap verified; `125/125` tests green |
| 2026-11-25 | `c583763+` | `R42`, `R43`, `R44` | `goose/nvidia`, `afleet` | PASS | `20261125T0115Z_r42_r43_live` | Startup `setMyCommands` deduplicated to 3 calls; `R42` pinned README (`⚡ new session`) preserved on `sessions:open` (0 deletes) + full 3-step `#General` prompt launch verified; `R43` starred topic preserved on timeout (`124`) & skipped by `/remove_inactive_topics`, dynamic `unstar ☆` toggled & removed on sweep; `130/130` tests green |

| 2026-11-29 | `wip/arouter_v2` | `R46` | `direct_openai_sse`, `litellm`, `arouter_goose`, `cursor_cli` | PASS | `20261129T1640Z_r46_abench_live` | Live 4-engine probe `--ping` + detached queue (`4/4 PASS`, `1` auto-404, `4/4` instant auto-resume SKIP, normalized SSE/LiteLLM/Cursor token usage, 0 secret leaks, `48/48` pytest green) |
---

## 5. Learnings & Permanent CI Regressions Log

Record every defect uncovered during live rehearsals and link it to its permanent fix and regression test:

| Date (UTC) | Rehearsal ID | Symptom / Root Cause | Fix Commit (`WI-TOOLS-*`) | Permanent Regression Test |
| :--- | :--- | :--- | :--- | :--- |
| 2026-11-23 | `R13` / `R33` | `model_resolver.py` `__main__` guard sat above `resolve_reasoning_effort()`, causing `NameError` swallowed by `2>/dev/null` in `bin/arouter` | *(uncommitted)* | `test/router/test_reasoning_effort.py` |
| 2026-11-23 | `R30` | `send_telegram()` treated HTTP `429` like Markdown parse error (stripping markup & retrying immediately) instead of sleeping `retry_after` | *(uncommitted)* | `test/fleet/test_buttons_options_and_params.py` |
| 2026-11-23 | `R33` | `notify_session_finished()` `turn_stamp` dedup only checked `exit_code in (None, 0)`, causing `SIGTERM` (`143`) to re-post the last turn | *(uncommitted)* | `test/fleet/` |
| 2026-11-23 | `R20` | `handle_slash()` posted a duplicate `👤 <arg>` card after `announce_session_started()` already posted Params + launch card | *(uncommitted)* | `test/fleet/` |
| 2026-11-24 | `R14` | Cold resume of non-default provider (`goose/nvidia`) 404'd against Google: `resume_tier_and_model()` returned early for mapped tiers before prepending `provider:` and skipped `reasoning_effort` restore | *(uncommitted)* | `test/router/test_provider_dispatch.py` |
| 2026-11-24 | `R10` | Bare Goose model names (e.g., `gemini-3.8-flash`) wrote `provider: ""` to `meta.json` instead of reading `active_provider` from `~/.config/goose/config.yaml` | *(uncommitted)* | `test/router/test_provider_dispatch.py` |
| 2026-11-24 | `R21` | `/sessions` History returned `0` rows when a single legacy record raised `AmbiguousSessionError` in `get_all_history_records()`; `/sessions` panel TTL never expired because `finalize_ephemeral_messages()` was not called in `run_fleet()` | *(uncommitted)* | `test/fleet/test_sessions_picker.py` |
| 2026-11-24 | `R25` | `/clear` missed fallback messages saved with `thread: 0` in non-`arouter-fleet` `.tg_msgs` files; sequential per-ID delete was slow (upgraded to batch `deleteMessages` with per-ID fallback) | *(uncommitted)* | `test/fleet/test_v3_1_closure.py` |
| 2026-11-24 | `R21` | `_send_telegram()` cast `send_telegram()` return value to `bool`, preventing `send_sessions_card()` from registering integer `message_id` in `tg_ephemeral.json` | *(uncommitted)* | `test/fleet/test_hardening_fixes.py` |
| 2026-11-24 | `R13` | `execution_class_for_label()` / `_LABEL_DEPTH_RE` were case-sensitive (`-L2` only) and ignored `parent_id`, allowing `r13-cursor-l2` to post to Telegram as `L1` | *(uncommitted)* | `test/fleet/test_hardening_fixes.py` |
| 2026-11-24 | `R23` | `letgo:` deleted the topic immediately without the 8s countdown card (`format_let_go_autoclose_card()`) and `✋ abort` button (`cancel_let_go_autoclose()`) | *(uncommitted)* | `test/fleet/test_hardening_fixes.py` |
| 2026-11-24 | `R14` / `R20` | `announce_session_started()` overwrote `🔄 Reopened` with `⏳ vibing` when `resumed_from` was set, and `_busy_tick()` emitted `💭 Thought` before `dedicated_topic_id()` existed | *(uncommitted)* | `test/fleet/test_hardening_fixes.py` |
| 2026-11-24 | `R35` / `R36` | `delete_forum_topic()` only marked `purged` on `TOPIC_ID_INVALID`/`TOPIC_DELETED` strings, causing HTTP 400 retry storms on already-deleted topics | *(uncommitted)* | `test/fleet/test_hardening_fixes.py` |
| 2026-11-24 | `R36` | `_excerpt()` sliced through inline backticks/code fences around `… [middle truncated] …`, causing Telegram HTML HTTP 400 fallback and dropped buttons | *(uncommitted)* | `test/fleet/test_hardening_fixes.py` |
| 2026-11-24 | `R38` / `R39` | `log:` on a removed topic recreated the topic in `vibing` instead of sending to General, and `reopen:` dumped raw `console.log` TUI spinner frames instead of a clean `🔄 Reopened` recap | *(uncommitted)* | `test/fleet/test_hardening_fixes.py` |
| 2026-11-25 | `R40` / `R44` | `TelegramTransport.start()` pushed legacy `delete_all_topics` via `_register_bot_commands()`, and `run_fleet()` also called `sync_bot_commands()`, firing `setMyCommands` 6x on startup | *(uncommitted)* | `test/fleet/test_hardening_fixes.py` |
| 2026-11-25 | `R42` | Tapping `📋 show sessions` on the pinned `#General` README deleted the README card because `handle_callback()` deleted `message_id` unconditionally on `sessions:all` | *(uncommitted)* | `test/fleet/test_general_readme_and_picker.py` |
| 2026-11-25 | `R43` | Starred (`keep=True`) topics were overwritten with `🏴‍☠️ Hijacked` on timeout (`124`/`137`) and swept by `/remove_inactive_topics` | *(uncommitted)* | `test/fleet/test_general_readme_and_picker.py` |
| 2026-11-25 | `R43` | `_LEVEL_DISPLAY_RE` in `notify.py` was case-sensitive (`-L\d+` only), leaving lowercase `-l1`/`-l2` suffixes in display labels | *(uncommitted)* | `test/fleet/test_general_readme_and_picker.py` |
| 2026-11-29 | `R46` | LiteLLM `nvidia_nim` raised `UnsupportedParamsError` on `reasoning_effort` unless `allowed_openai_params=['reasoning_effort']` was forwarded | *(uncommitted)* | `test/bench/test_adapters_and_cli.py` |
| 2026-11-29 | `R46` | Cursor CLI `-p --output-format json` reports camelCase `usage` (`inputTokens`/`outputTokens`/`reasoningTokens`); normalized into `AdapterResult.usage` for `abench index` | *(uncommitted)* | `test/bench/test_adapters_and_cli.py` |
