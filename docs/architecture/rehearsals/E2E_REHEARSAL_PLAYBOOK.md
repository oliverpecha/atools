# atools End-to-End Rehearsal Playbook (Living Document)

**Status:** Active Blueprint (v2.0)  
**Scope:** Full-stack verification across `arouter` (L0 → L1 → L2), `goose` (`gemini`, `nvidia`) and `cursor` (free-tier) engines, `afleet` daemon, and Telegram transport.  
**Core Rule:** **Zero screenshots.** Every rehearsal must automatically reconcile 4 independent streams (Router, L0/L1/L2 Pods, Fleet Daemon, and Exact Telegram Wire) before it can pass.

---

## 1. 4-Stream Reconciliation Architecture

Each rehearsal run writes a timestamped artifact folder (`<YYYYMMDD>T<HHMM>Z_<rehearsal_id>/`) attested by `SHA256SUMS.txt` containing four correlated streams:

| Stream | Source | Required Evidence |
| :--- | :--- | :--- |
| **1. Router Stream** | `arouter` / `router.process` / `router.hooks` | Active `/root/.atools/arouter/config.json` snapshot, spawn command, `ATOOLS_CANONICAL_ID` + `parent_id` chain (`L0 -> L1 -> L2`), lifecycle hook emissions (`session_started`, `user_turn`, `session_finished`, `empty_turn_exhausted`), exit codes. |
| **2. Agent / Pod Stream** | L0, L1, L2 runner & verifier logs | Pod allowlists, `snapshot.json` SHA-256 baselines, Gate 1 / Gate 2 digests, turn counts, token usage, `VERIFIER_EXIT_CODE`. |
| **3. Fleet Daemon Stream** | `arouter-fleet.log` + state files | Hook receipts, `topics.json` mutations, `.tg_msgs` snapshots, ephemeral schedule snapshots, attachment validation outcomes, `afleet` tracking state. |
| **4. Exact Telegram Wire Stream** | `ATOOLS_TELEGRAM_AUDIT_LOG` (`tg_wire.jsonl`) + `telegram_transcript.md` | Every outbound HTTP call (`sendMessage`, `editMessageText`, `sendDocument`, `deleteMessage`, `createForumTopic`, `deleteForumTopic`, `answerCallbackQuery`) with exact JSON payload, `chat_id`, `message_thread_id`, inline keyboard `callback_data`, and Telegram's exact HTTP status/response. |

### Automated Reconciliation Invariants (`reconcile_rehearsal.py`)
A rehearsal passes **only** if all invariants hold:
1. **Lineage Integrity:** Every L2 `parent_id` traces to an L1, and every L1 `parent_id` traces to the L0 spawned by `arouter`.
2. **Event-to-Wire Parity:** Every Router lifecycle emission maps 1:1 to a Fleet log entry and an exact Telegram API call in `tg_wire.jsonl` (or is explicitly suppressed when `ATOOLS_NOTIFY_DISABLE=1`).
3. **Topic & Message State Parity:** Every `message_id` returned by Telegram is tracked in `.tg_msgs` (and ephemeral schedule if ephemeral); after `/clear` or topic purge, **only** individually confirmed IDs are removed.
4. **Zero Secret Leakage:** Canary secrets injected into L2 stdout/stderr must not appear in digests, canonical transcripts, Fleet logs, or `tg_wire.jsonl`.

---

## 2. Mandatory Pre-Flight Gates

No rehearsal block starts until all applicable gates pass and are recorded in `preflight_manifest.json`:

1. **Cursor Free-Tier Probe (Required before Cursor runs):**  
   Cursor subscription is inactive; `agent models` lists all catalog models regardless of billing status. Before running any Cursor rehearsal, execute a 1-turn probe (`agent --trust --model <model> "reply ok"`) against candidate free-tier models (e.g., `auto`, `composer-2.5`, `cursor-grok-4.6-*`, `gemini-3.8-flash-low`) and record which models succeed. Paid-only models are explicitly marked `SKIP (subscription inactive)`.
2. **`arouter` Config Sync & Snapshot:**  
   Always update `/root/.atools/arouter/config.json` *before* switching engines (`goose` ↔ `cursor`) or providers (`gemini` ↔ `nvidia`), then dump and archive the active config in the rehearsal folder.
3. **Goose Quick-Model Check:**  
   Verify fast/low-latency models respond cleanly for both:
   - **`goose/gemini`:** `gemini-3.8-flash` (or current fast Gemini model in `config.json`)
   - **`goose/nvidia`:** `nvidia:mistralai/mistral-large-4-1t-a52b` (or fastest verified `nvidia:` model via `NVIDIA_API_KEY`)
4. **Manual Quota-Limit Gate (Required before `R19`):**  
   The harness **must pause and prompt the operator** to manually set a low spend/quota cap on the target provider key before running `R19` (API Limit Spent), and resume only after explicit confirmation.

---

## 3. Engine × Provider × Tier Coverage Matrix

Core lifecycle rehearsals run across all three engine/provider blocks. Note: `src/router/config.py` (`supports_auto_tier`) supports `auto` natively on `cursor`; on `goose`, verify that `auto` either resolves cleanly when configured or fails fast with the expected `ValueError`.

| Engine | Provider | Tiers Tested | Config Switch Required Before Block |
| :--- | :--- | :--- | :--- |
| **`goose`** | **`gemini`** (quick) | `cheap`, `balanced`, `smart`, `direct`, `auto` | Set `default_engine="goose"`, map tiers to `gemini-3.8-flash` |
| **`goose`** | **`nvidia`** (quick) | `cheap`, `balanced`, `smart`, `direct`, `auto` | Set `default_engine="goose"`, map tiers to `nvidia:<quick_model>` |
| **`cursor`** | **Free tier** (probed) | `cheap`, `balanced`, `smart`, `direct`, `auto` | Set `default_engine="cursor"`, map tiers to verified free-tier models |

---

## 4. Rehearsal Catalog (`R10`–`R31`)

*(Baseline pod mechanics `R1`–`R9` remain archived in `docs/architecture/l1-l2-orchestration-rehearsals/REHEARSAL_INVENTORY.md`.)*

### Suite A — Engine, Provider & Tier Routing (`R10`–`R12`)
| ID | Scenario | Verification & Reconciliation Criteria |
| :--- | :--- | :--- |
| **R10** | **Engine × Provider × Tier Smoke Matrix** | Run a deterministic micro-task through every `(engine, provider, tier)` cell (`cheap`, `balanced`, `smart`, `direct`, `auto`). Verify resolved model in Router log, L0→L1→L2 lineage, and Telegram topic delivery. |
| **R11** | **Config-Switch Isolation** | Switch `/root/.atools/arouter/config.json` sequentially (`goose/gemini` → `goose/nvidia` → `cursor/free`) between consecutive spawns. Verify zero stale model/provider env bleed. |
| **R12** | **`auto` Tier Behavior** | Verify `cursor` `auto` resolves and executes cleanly, and `goose` `auto` behaves strictly per `supports_auto_tier()` contract. |

### Suite B — Core Lifecycle, Resume, Feedback, Approvals & Timeouts (`R13`–`R17`)
| ID | Scenario | Verification & Reconciliation Criteria |
| :--- | :--- | :--- |
| **R13** | **Clean Task Completion (L0 → L1 → L2)** | Router spawns L0 → L0 spawns L1 → L1 dispatches L2 → Gate 1 pass. Reconcile `session_started`, `user_turn`, `session_finished`, topic creation, and final digest across all 4 streams. |
| **R14** | **Session Resume (Warm & History)** | Pause/finish a session, then resume via `arouter resume` and via Telegram `reopen:` / topic reply. Verify warm workspace continuation without token bloat and same-topic routing. |
| **R15** | **Request User Feedback (Human-in-the-Loop)** | Agent pauses and asks a clarifying question in its Telegram topic. User reply resumes the exact session; verify `user_turn` event, prompt delivery, and task completion. |
| **R16** | **Approval Gate (Approve & Reject)** | Agent requests approval for a guarded action (`appr:`). Test both **Approve** (executes and completes) and **Reject** (halts cleanly with zero side effects); verify idempotency on double-tap. |
| **R17** | **Clean Timeout & Teardown** | Force a task past `ATOOLS_MAX_TURNS` and wall-clock watchdog. Verify graceful cgroup/process teardown, 0 orphaned children, clean timeout status, and accurate Telegram alert. |

### Suite C — Quota & Rate-Limit Resilience (`R18`–`R19`)
| ID | Scenario | Verification & Reconciliation Criteria |
| :--- | :--- | :--- |
| **R18** | **API Rate Limit Hit (`429`)** | Trigger provider `429` (live burst or proxy injection with `Retry-After`). Verify bounded backoff/retry, no crash-loop, and clear status in Fleet log + Telegram. |
| **R19** | **API Limit Spent (Manual Quota Gate)** | **Requires manual operator quota cap before launch.** Exhaust capped key; verify clean failure classification (distinct from transient `429`), zero infinite retry burn, and actionable Telegram alert. |

### Suite D — Telegram Transport, Follow-Up Buttons & Fleet Topic Governance (`R20`–`R31`)
| ID | Scenario | Verification & Reconciliation Criteria |
| :--- | :--- | :--- |
| **R20** | **Launch Session from Telegram + `afleet` Tracking** | Launch a new session directly from Telegram. Verify dedicated forum topic is created, registered in `topics.json`, and tracked by `afleet` reconciler. |
| **R21** | **`assessions` from General Topic** | Run `assessions` (`sessions:all` / `sessions:`) from the General topic. Verify accurate live/recent session list, topic links, and clean formatting in `tg_wire.jsonl`. |
| **R22** | **Bidirectional Topic Replies** | Reply in two concurrent session topics. Verify each reply routes strictly to its own session with zero cross-topic bleed. |
| **R23** | **Follow-Up Inline Buttons** | Exercise all follow-up callbacks (`toggle_star`, `let_go_session`, `keep:`, `reopen:`, `log:`, `screen:`, `diff:`, `tools:`, `kill:`, `deltopic:`, `maxturns:`). Verify every callback triggers its real backend action and `answerCallbackQuery` in `tg_wire.jsonl`. |
| **R24** | **All Topics Tracked by `afleet`** | Spawn sessions from CLI (`arouter`), L0/L1, and Telegram concurrently. Verify `afleet` tracks 100% of active topics with zero lost records under `fcntl.LOCK_EX`. |
| **R25** | **Clear General Topic History** | Run `/clear` (`cls`) in General topic. Verify previous General messages and ephemeral entries are deleted while topic-owned messages in other sessions remain untouched. |
| **R26** | **Single-Command Delete All Topics** | Run `/delete_all_topics` (`nuke_topics` / `cleartopics`) from Telegram. Verify all forum topics are deleted on Telegram and purged from `topics.json` only after confirmed deletion. |
| **R27** | **Per-ID Delete Confirmation & Ephemeral Retention** | Inject a partial delete failure where batch returns `ok=true` but 1 ID fails. Verify unconfirmed ID stays in both `.tg_msgs` and ephemeral schedule until confirmed on retry. |
| **R28** | **Attachment Delivery & Security Rejection** | L2 emits one valid `.tg_attach` artifact and one symlink-escape / root-swap attack. Verify valid `sendDocument` (matching SHA-256) and hard rejection of the attack. |
| **R29** | **Long-Output Chunking & Markdown Safety** | Emit >4,096-char output with nested code fences and special Markdown chars. Verify clean multi-message chunking with zero Telegram HTTP `400` drops. |
| **R30** | **Telegram `429` Flood Backoff & Progress Heartbeat** | Trigger outbound burst (`retry_after`) and long-running L2 task. Verify flood backoff without losing `.tg_msgs` state and edit-in-place progress updates (`editMessageText`). |
| **R31** | **Daemon Restart Mid-Flight & `empty_turn_exhausted`** | (a) Restart `arouter-fleet.service` mid-flight: verify 0 `RuntimeWarning` and no missed completion alerts. (b) Trigger `empty_turn_guard` exhaustion wired vs. standalone (`ATOOLS_NOTIFY_DISABLE=1`). |

---

## 5. Living Run Ledger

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

---

## 6. Learnings & Regressions Log

Record every defect uncovered during live rehearsals and link it to its permanent fix and regression test:

| Date (UTC) | Rehearsal ID | Symptom / Root Cause | Fix Commit (`WI-TOOLS-*`) | Permanent Regression Test |
| :--- | :--- | :--- | :--- | :--- |
| 2026-11-23 | `R13` / `R33` | `model_resolver.py` `__main__` guard sat above `resolve_reasoning_effort()`, causing `NameError` swallowed by `2>/dev/null` in `bin/arouter` | *(uncommitted)* | `test/router/test_reasoning_effort.py` |
| 2026-11-23 | `R30` | `send_telegram()` treated HTTP `429` like Markdown parse error (stripping markup & retrying immediately) instead of sleeping `retry_after` | *(uncommitted)* | `test/fleet/test_buttons_options_and_params.py` |
| 2026-11-23 | `R33` | `notify_session_finished()` `turn_stamp` dedup only checked `exit_code in (None, 0)`, causing `SIGTERM` (`143`) to re-post the last turn | *(uncommitted)* | `test/fleet/` |
| 2026-11-23 | `R20` | `handle_slash()` posted a duplicate `👤 <arg>` card after `announce_session_started()` already posted Params + launch card | *(uncommitted)* | `test/fleet/` |

### R32 — File Attachments (Implicit vs. Explicit Sidecar)
* **Goal:** Verify explicit `.tg_attach` sidecar files are delivered via `sendDocument` while implicit file paths mentioned in assistant text are **not** auto-attached.
* **Pass Criteria:** Wiretap shows `sendDocument` for the staged sidecar file and zero `sendDocument` calls for unrequested path mentions.

### R33 — Thinking Mode (`--thinking`) & Role Defaults
* **Goal:** Verify `L1=medium`, `L2=low` defaults, `--thinking high`, `--thinking off` floor clamping (`low` on `goose/nvidia` without HTTP 400), and fail-open behavior on engines without thinking support (`cursor/auto`).
* **Pass Criteria:** `meta.json` and Telegram Params cards show the exact resolved `reasoning_effort` (`medium`, `low`, `high`, or `n/a`).
