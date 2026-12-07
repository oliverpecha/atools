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

### Operational Quirks (Confirmed)
* **Long-flags-only CLI:** Always use `--label`, `--timeout`, `--follow`, `--engine`, `--model`, `--thinking` (short flags `-l`, `-t`, `-f` exit `2`).
* **Daemon Wiretap Propagation:** `arouter-fleet.service` does not inherit shell env. Enable via `systemctl --user set-environment ATOOLS_TELEGRAM_AUDIT_LOG=<path>` + `systemctl --user restart arouter-fleet.service`, and always `unset ATOOLS_TELEGRAM_AUDIT_LOG` before running `pytest`.
* **NVIDIA Mistral Thinking Floor:** `goose/nvidia` (`mistralai/mistral-large-4-1t-a52b`) rejects `reasoning_effort=none`; `--thinking off` must clamp cleanly to `low` without HTTP 400.

## 3. Engine × Provider × Tier Coverage Matrix

Core lifecycle rehearsals run across all three engine/provider blocks. Note: `src/router/config.py` (`supports_auto_tier`) supports `auto` natively on `cursor`; on `goose`, verify that `auto` either resolves cleanly when configured or fails fast with the expected `ValueError`.

| Engine | Provider | Tiers Tested | Config Switch Required Before Block |
| :--- | :--- | :--- | :--- |
| **`goose`** | **`gemini`** (quick) | `cheap`, `balanced`, `smart`, `direct`, `auto` | Set `default_engine="goose"`, map tiers to `gemini-3.8-flash` |
| **`goose`** | **`nvidia`** (quick) | `cheap`, `balanced`, `smart`, `direct`, `auto` | Set `default_engine="goose"`, map tiers to `nvidia:<quick_model>` |
| **`cursor`** | **Free tier** (probed) | `cheap`, `balanced`, `smart`, `direct`, `auto` | Set `default_engine="cursor"`, map tiers to verified free-tier models |

---

## 4. Rehearsal Catalog (`R10`–`R33`)

*(Baseline pod mechanics `R1`–`R9` remain archived in `docs/architecture/l1-l2-orchestration-rehearsals/REHEARSAL_INVENTORY.md`.)*

## Self-Contained Operator Execution Guide (R1–R33)

Every scenario below matches `test/rehearsals/attest_playbook.py` verbatim so operators can execute `bash test/rehearsals/attest_playbook.sh` without cross-referencing external files.

#### R1 — Two-wave RateLimiter L1->L2 resume (Baseline Pods)
- **Exact Action / Command:** Press [a] in attester to auto-run R1-R9 via pytest, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r1
- **Expected Observable Behavior:** Wave 2 resumes on the warm L2 pod via `arouter resume` without duplicating prior SQLite chat history.
- **Pass / Fail Criteria:** Contract test exits 0; warm pod reused with 0 SQLite chat history duplication.

#### R2 — Warm pod workspace continuation on L2 resume (Baseline Pods)
- **Exact Action / Command:** Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r2
- **Expected Observable Behavior:** Gate 2 max-turns handoff resumes inside the existing warm pod workspace and reaches Gate 1 publish.
- **Pass / Fail Criteria:** Contract test exits 0; uncommitted pod workspace edits survive across resume and publish cleanly.

#### R3 — Active label flock exit 73 & verifier fallback (Baseline Pods)
- **Exact Action / Command:** Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r3
- **Expected Observable Behavior:** Concurrent spawn with an active label fails fast with exit 73 (`flock`); verifier failure downgrades Gate 1 to Gate 2.
- **Pass / Fail Criteria:** Contract test exits 0; exit code 73 enforced and Gate 2 fallback recorded.

#### R4 — Single-turn L1 wait loop & parent_id provenance (Baseline Pods)
- **Exact Action / Command:** Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r4
- **Expected Observable Behavior:** L1 single-turn wait loop spawns child L2 with a fresh `canonical_id` and `parent_id` pointing to L1.
- **Pass / Fail Criteria:** Contract test exits 0; `meta.json` parent->child lineage is intact.

#### R5 — 16k head+tail log windowing & multi-line DETAILS (Baseline Pods)
- **Exact Action / Command:** Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r5
- **Expected Observable Behavior:** `digest_tool redact` windows oversized transcripts to 16 KB head+tail while preserving multi-line `DETAILS` blocks.
- **Pass / Fail Criteria:** Contract test exits 0; head, tail, and multi-line `DETAILS` remain intact after redaction.

#### R6 — 3-pod fan-out, exit 75 slot saturation & STATUS split (Baseline Pods)
- **Exact Action / Command:** Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r6
- **Expected Observable Behavior:** 3 concurrent pods fill the pool; a 4th pod exits 75 (slot saturation); concatenated `EXIT_CODE:0STATUS` splits cleanly.
- **Pass / Fail Criteria:** Contract test exits 0; exit 75 slot cap and digest status parser verified.

#### R7 — Asymmetric wave selective warm resume & env forwarding (Baseline Pods)
- **Exact Action / Command:** Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r7
- **Expected Observable Behavior:** Runner selectively resumes only targeted warm pods and forwards `ATOOLS_MAX_TURNS`, `ATOOLS_MAX_ACTIONS`, `ATOOLS_MAX_PODS`, and `ATOOLS_MODEL`.
- **Pass / Fail Criteria:** Contract test exits 0; selective warm resume preserves all four `ATOOLS_*` overrides.

#### R8 — Mid-flight host SHA-256 drift TOCTOU guard (Baseline Pods)
- **Exact Action / Command:** Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r8
- **Expected Observable Behavior:** Mutating the target host file mid-flight causes `pod_fs` publish to abort with a SHA-256 drift conflict.
- **Pass / Fail Criteria:** Contract test exits 0; host file is never clobbered when baseline SHA-256 drifts.

#### R9 — 250KB log flood, secret scrubbing & cgroup reap (Baseline Pods)
- **Exact Action / Command:** Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r9
- **Expected Observable Behavior:** 250 KB output + canary tokens are scrubbed of secrets and any detached `setsid` child processes are reaped on pod exit.
- **Pass / Fail Criteria:** Contract test exits 0; 0 canary secret strings in logs/digests and 0 surviving orphan PIDs.

#### R10 — Engine x Provider x Tier Smoke Matrix (Suite A (Routing))
- **Exact Action / Command:** Run 1-turn detached probes across active tiers/engines, e.g.: `arouter --detach --turns 1 --engine goose --label r10-cheap cheap 'Name one planet.'` (repeat for balanced, smart, direct, and cursor auto).
- **Expected Observable Behavior:** Each session resolves its configured provider/model in `/var/log/atools/sessions/<id>/meta.json`, opens a forum topic, and posts its completion card.
- **Pass / Fail Criteria:** Every active `(engine, provider, tier)` cell exits 0, records expected model in `meta.json`, and emits HTTP 200 Telegram wire events.

#### R11 — Config-Switch Isolation (Suite A (Routing))
- **Exact Action / Command:** Sequentially switch `/root/.atools/arouter-config.json` across 2+ provider/engine profiles and run `arouter --detach --turns 1 --label r11-<n> cheap 'Reply PONG.'` after each switch (restore config afterward).
- **Expected Observable Behavior:** Each spawn picks up only the newly active config with zero cached credentials or model bleed from the prior profile.
- **Pass / Fail Criteria:** `meta.json` `engine` and `model` fields match the exact config active at spawn time for every run.

#### R12 — auto Tier Behavior (Suite A (Routing))
- **Exact Action / Command:** Run `arouter --detach --turns 1 --engine cursor --label r12-cur auto 'Reply OK.'` and `arouter --detach --turns 1 --engine goose --label r12-goose auto 'Reply OK.'`.
- **Expected Observable Behavior:** `cursor` `auto` completes cleanly; `goose` `auto` either routes per `supports_auto_tier()` or fails fast with a clear `ValueError` validation message.
- **Pass / Fail Criteria:** Observed CLI exit code and error/completion match `src/router/config.py:supports_auto_tier()`.

#### R13 — Clean Task Completion (L0 -> L1 -> L2) (Suite B (Lifecycle))
- **Exact Action / Command:** Spawn an L1 orchestrator that runs one L2 sub-pod: `arouter --detach --label r13-l1 balanced 'Spawn one L2 cheap pod to echo 42, wait for it, and report its answer.'`
- **Expected Observable Behavior:** L1 opens a Telegram topic and posts start + completion cards; L2 (`*-L2`) runs silently without opening a noisy Telegram topic; `parent_id` links L2 to L1.
- **Pass / Fail Criteria:** L1 topic shows final answer `42`; no stray `*-L2` topic in Telegram; `parent_id` verified in L2 `meta.json`.

#### R14 — Session Resume (Warm & History) (Suite B (Lifecycle))
- **Exact Action / Command:** 1) Run `arouter resume r10-cheap 'Now name a second planet.'` from CLI. 2) Once finished, reply directly inside that same Telegram topic (or tap `▶️ resume`) with `'And a third planet?'`.
- **Expected Observable Behavior:** Both CLI and Telegram resumes reuse the existing `thread_id`, display `🔄 Reopened` / `launch: resumed`, and retain prior turn context.
- **Pass / Fail Criteria:** No duplicate topic created; agent answers reference prior turns; `tg_wire.jsonl` shows HTTP 200 on the same `message_thread_id`.

#### R15 — Request User Feedback (Human-in-the-Loop) (Suite B (Lifecycle))
- **Exact Action / Command:** Run `arouter --detach --label r15-hitl cheap 'Ask me for a secret fruit codeword and wait; once received, repeat it in uppercase.'` When prompted in Telegram, reply `MANGO` inside the topic.
- **Expected Observable Behavior:** Session transitions to ready/waiting after posting its question; your Telegram topic reply injects a `user_turn` and the agent replies `MANGO`.
- **Pass / Fail Criteria:** Bidirectional turn completes cleanly with `MANGO` in the topic and `user_turn` recorded in session logs.

#### R16 — Approval Gate (Approve & Reject) (Suite B (Lifecycle))
- **Exact Action / Command:** Trigger two approval cards (`appr:`): tap Approve on the first, tap Reject on the second, then tap an already-resolved approval button a second time.
- **Expected Observable Behavior:** Approve allows the gated action to proceed; Reject aborts cleanly with zero side effects; the second tap on a resolved card is a harmless idempotent no-op.
- **Pass / Fail Criteria:** All `answerCallbackQuery` calls return HTTP 200; rejected action does not execute; double-tap produces 0 errors.

#### R17 — Clean Timeout & Teardown (Suite B (Lifecycle))
- **Exact Action / Command:** Run `arouter --detach --label r17-timeout --timeout 12s cheap 'Run bash: sleep 60'` and wait ~15 seconds.
- **Expected Observable Behavior:** Watchdog terminates the session at ~12s, reaps the `sleep 60` child tree and tmux pane, and posts a timeout status card in Telegram.
- **Pass / Fail Criteria:** `pgrep -af 'sleep 60'` and `tmux ls` show 0 leftover processes for `r17-timeout`; timeout card delivered in Telegram.

#### R18 — API Rate Limit Hit (429) (Suite C (Quota))
- **Exact Action / Command:** Trigger an upstream HTTP 429 (via retry proxy fault injection or concurrent burst) and inspect Router/Fleet logs + Telegram topic.
- **Expected Observable Behavior:** Proxy/engine performs bounded exponential backoff honoring `Retry-After` without crash-looping the daemon, surfacing a clear rate-limit notice if exhausted.
- **Pass / Fail Criteria:** 0 unhandled Python tracebacks; bounded retry timestamps visible in logs.

#### R19 — API Limit Spent (Manual Quota Gate) (Suite C (Quota))
- **Exact Action / Command:** MANUAL OPERATOR GATE: Point a test run at a $0/spent-quota API key (or capped OpenRouter sub-key) and run `arouter --detach --turns 1 --label r19-quota cheap 'Ping'`.
- **Expected Observable Behavior:** System classifies insufficient quota/credits distinctly from transient 429s, skips useless retry loops, and posts an actionable quota-exhausted alert to Telegram.
- **Pass / Fail Criteria:** Immediate fail-fast exit (0 wasted backoff loops) and clear quota/credit alert card in Telegram.

#### R20 — Launch Session from Telegram + afleet Tracking (Suite D (Telegram))
- **Exact Action / Command:** In Telegram #General, tap `⚡ new session` on the Guide (or send `/cheap Name two moons of Jupiter`) and run `afleet` (or `/sessions`) while/after it runs.
- **Expected Observable Behavior:** Slash message is cleaned up, a new forum topic opens with an open-topic banner, `arouter-fleet.topics.json` registers it, and `afleet` tracks its lifecycle.
- **Pass / Fail Criteria:** New topic `thread_id` appears in `arouter-fleet.topics.json` and `telegram_topics_ledger.jsonl` with HTTP 200 wire status.

#### R21 — asessions from General Topic (Suite D (Telegram))
- **Exact Action / Command:** In Telegram #General, tap `📋 show sessions` (or send `/sessions`), test pagination/refresh if shown, and let the 30s countdown finish.
- **Expected Observable Behavior:** Renders Sessions History (and Active Sessions when live) with valid topic deep links and a live countdown bar that auto-deletes at 0s without 400s.
- **Pass / Fail Criteria:** Panel renders cleanly, countdown edits return HTTP 200, and final `deleteMessage` unregisters the ephemeral entry with 0 trailing 400s.

#### R22 — Bidirectional Topic Replies (Suite D (Telegram))
- **Exact Action / Command:** With 2 distinct session topics open (e.g. Topic A and Topic B), send `'Reply ALPHA'` in Topic A and `'Reply BETA'` in Topic B simultaneously.
- **Expected Observable Behavior:** Topic A receives ALPHA and Topic B receives BETA with strict per-`thread_id` routing.
- **Pass / Fail Criteria:** 0 cross-topic message bleed in Telegram or `/var/log/atools/sessions/*/console.log`.

#### R23 — Follow-Up Inline Buttons (Suite D (Telegram))
- **Exact Action / Command:** Inside a session topic, tap `⚙️ options` and exercise inline controls: `⭐ star` / `☆ unstar`, `📜 log`, live screen/diff, and `💨 let go` / `🛑 kill` (or `✋ abort` mid-turn).
- **Expected Observable Behavior:** Star toggles `keep` in `topics.json` (updating tab icon `⭐️`), log/screen views render cleanly, and close/kill updates session & topic state.
- **Pass / Fail Criteria:** Every button tap receives `answerCallbackQuery` HTTP 200 and performs its state transition with 0 HTTP 400 wire errors.

#### R24 — All Topics Tracked by afleet (Suite D (Telegram))
- **Exact Action / Command:** Launch 1 session from CLI (`arouter --detach --turns 1 --label r24-cli cheap 'Hi'`) and 1 from Telegram (`/cheap Hi`) back-to-back, then check `arouter-fleet.topics.json`.
- **Expected Observable Behavior:** Both `r24-cli` and `tg-cheap-*` are persisted in `arouter-fleet.topics.json` without `fcntl.LOCK_EX` clobbering.
- **Pass / Fail Criteria:** Both sessions have valid non-zero `thread_id` entries in `arouter-fleet.topics.json`.

#### R25 — Clear General Topic History (Suite D (Telegram))
- **Exact Action / Command:** In Telegram #General, tap `⚙️ options` -> `🧽 clear General` -> `⚠️ confirm` (or send `/clear`).
- **Expected Observable Behavior:** Tracked bot/command messages in #General are deleted, a fresh Fleet Guide is posted & pinned, and dedicated session topics remain untouched.
- **Pass / Fail Criteria:** #General contains only the fresh pinned Guide; other open topics are unaffected; 0 `editMessageText` 400s on the deleted confirm card.

#### R26 — Single-Command Delete All Topics (Suite D (Telegram))
- **Exact Action / Command:** In Telegram #General, tap `⚙️ options` -> `🗑 remove all topics` -> `⚠️ confirm remove all` (also verify `🧹 remove inactive topics` skips `⭐️` starred topics first if desired).
- **Expected Observable Behavior:** All non-purged exited topics (including starred ones on remove all) are deleted on Telegram, already-purged historical topics are skipped, and a `🗑️ All N topic(s) have been removed.` recap card is posted.
- **Pass / Fail Criteria:** 0 open session topics left in Telegram sidebar; 0 historical `TOPIC_ID_INVALID` storm; 0 `editMessageText` 400s after confirm.

#### R27 — Per-ID Delete Confirmation & Ephemeral Retention (Suite D (Telegram))
- **Exact Action / Command:** Run `env -u ATOOLS_TELEGRAM_AUDIT_LOG PYTHONPATH=src pytest -q test/fleet/test_v3_1_closure.py test/fleet/test_pr4a_state_consistency.py`.
- **Expected Observable Behavior:** Unconfirmed message deletes remain retained in `.tg_msgs` for retry, while confirmed `delete_telegram_message` calls immediately unregister ephemeral countdown bars.
- **Pass / Fail Criteria:** Both test modules pass 100%.

#### R28 — Attachment Delivery & Security Rejection (Suite D (Telegram))
- **Exact Action / Command:** Run a session that writes a workspace artifact path AND an unauthorized `/etc/shadow` or symlink-escape path into its `.tg_attach` sidecar (or run attachment security tests + live `.tg_attach` smoke).
- **Expected Observable Behavior:** In-workspace file is delivered to the topic via `sendDocument` with matching SHA-256; outside/symlink-escape path is blocked and logged.
- **Pass / Fail Criteria:** Valid `sendDocument` returns HTTP 200; escape path is rejected with 0 data exfiltration.

#### R29 — Long-Output Chunking & Markdown Safety (Suite D (Telegram))
- **Exact Action / Command:** Run `arouter --detach --turns 1 --label r29-chunk cheap 'Write a 5000-character response containing 3 fenced python code blocks and < > & symbols.'`
- **Expected Observable Behavior:** Long output splits cleanly into multiple sequential Telegram messages <=4096 chars with balanced HTML/code tags.
- **Pass / Fail Criteria:** All `sendMessage` chunks return HTTP 200 in `tg_wire.jsonl` (0 HTML parse fallback 400s).

#### R30 — Telegram 429 Flood Backoff & Progress Heartbeat (Suite D (Telegram))
- **Exact Action / Command:** Run a multi-tool turn (~15-30s) to observe live in-place progress card edits (`editMessageText`) and verify 429 `retry_after` backoff coverage.
- **Expected Observable Behavior:** Progress heartbeat updates edit cleanly in place (ignoring `message is not modified` without plain-text 400 retries); 429s sleep `retry_after` safely.
- **Pass / Fail Criteria:** Live heartbeat `editMessageText` calls succeed with 0 plain-text retry 400s.

#### R31 — Daemon Restart Mid-Flight & empty_turn_exhausted (Suite D (Telegram))
- **Exact Action / Command:** While a detached session is mid-turn, run `systemctl restart arouter-fleet.service` and wait for the session to finish.
- **Expected Observable Behavior:** Daemon restarts cleanly with 0 `RuntimeWarning` on startup and still delivers the session's final completion card; `empty_turn_exhausted` sessions emit a clear warning card.
- **Pass / Fail Criteria:** `journalctl -u arouter-fleet.service` has 0 tracebacks/warnings and completion card arrives in the topic.

#### R32 — File Attachments (Implicit vs. Explicit Sidecar) (Suite D (Telegram))
- **Exact Action / Command:** Run a session that mentions `/etc/hostname` in prose (implicit mention) while registering only `/tmp/.../report.txt` inside `.tg_attach` (explicit sidecar).
- **Expected Observable Behavior:** Only the explicit `.tg_attach` artifact is uploaded via `sendDocument`; mentioning file paths in prose never auto-uploads host files.
- **Pass / Fail Criteria:** Exactly 1 `sendDocument` call in `tg_wire.jsonl` for the explicit sidecar file.

#### R33 — Post-Rehearsal Clean State & Wire Parity (Suite D (Telegram))
- **Exact Action / Command:** Finish/quit (`q` or complete R33) so `attest_playbook.sh` executes `reconcile_rehearsal.py --strict-live` against the captured rehearsal directory.
- **Expected Observable Behavior:** 4-stream reconciler verifies 0 daemon tracebacks, 0 secret leaks, 0 unexpected HTTP 400/500 responses in `tg_wire.jsonl`, and restores `/root/atools` systemd state.
- **Pass / Fail Criteria:** `reconcile_rehearsal.py --strict-live` exits 0 with clean wire parity.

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
| **R26** | **Single-Command Delete All Topics** | Run `/remove_all_topics` (formerly `/delete_all_topics`, `nuke_topics` / `cleartopics`; see `R40`) from Telegram. Verify all forum topics are deleted on Telegram and purged from `topics.json` only after confirmed deletion. |
| **R27** | **Per-ID Delete Confirmation & Ephemeral Retention** | Inject a partial delete failure where batch returns `ok=true` but 1 ID fails. Verify unconfirmed ID stays in both `.tg_msgs` and ephemeral schedule until confirmed on retry. |
| **R28** | **Attachment Delivery & Security Rejection** | L2 emits one valid `.tg_attach` artifact and one symlink-escape / root-swap attack. Verify valid `sendDocument` (matching SHA-256) and hard rejection of the attack. |
| **R29** | **Long-Output Chunking & Markdown Safety** | Emit >4,096-char output with nested code fences and special Markdown chars. Verify clean multi-message chunking with zero Telegram HTTP `400` drops. |
| **R30** | **Telegram `429` Flood Backoff & Progress Heartbeat** | Trigger outbound burst (`retry_after`) and long-running L2 task. Verify flood backoff without losing `.tg_msgs` state and edit-in-place progress updates (`editMessageText`). |
| **R31** | **Daemon Restart Mid-Flight & `empty_turn_exhausted`** | (a) Restart `arouter-fleet.service` mid-flight: verify 0 `RuntimeWarning` and no missed completion alerts. (b) Trigger `empty_turn_guard` exhaustion wired vs. standalone (`ATOOLS_NOTIFY_DISABLE=1`). |

---


### R32 — File Attachments (Implicit vs. Explicit Sidecar)
* **Goal:** Verify explicit `.tg_attach` sidecar files are delivered via `sendDocument` while implicit file paths mentioned in assistant text are **not** auto-attached.
* **Pass Criteria:** Wiretap shows `sendDocument` for the staged sidecar file and zero `sendDocument` calls for unrequested path mentions.

### R33 — Thinking Mode (`--thinking`) & Role Defaults
* **Goal:** Verify `L1=medium`, `L2=low` defaults, `--thinking high`, `--thinking off` floor clamping (`low` on `goose/nvidia` without HTTP 400), and fail-open behavior on engines without thinking support (`cursor/auto`).
* **Pass Criteria:** `meta.json` and Telegram Params cards show the exact resolved `reasoning_effort` (`medium`, `low`, `high`, or `n/a`).

### R34 — Two-Panel `/sessions` Split, Delete-Before-Regenerate & 30s TTL
* **Goal:** Verify `/sessions` posts Panel 1 (`📜 Sessions History`) first and Panel 2 (`🟢 Active Sessions and Active Subsessions`) when active sessions exist, deletes prior panels immediately on `prev`/`refresh`/`next`, and auto-deletes panels via `tg_ephemeral.json` after 30s TTL.
* **Pass Criteria:** Wiretap shows two-panel output, immediate `deleteMessage` for prior panel IDs before pagination posts, and `tg_ephemeral.json` draining to `[]` after TTL expiry.

### R35 — `let go 💨` 8s Countdown, `✋ abort` & General Summary Recap
* **Goal:** Verify clicking `let go 💨` posts the 8s `💨 Letting go in 8s` countdown card with `[✋ abort]`, deletes the topic after 8s unless aborted, and posts the General recap card (`👤 last request`, `✅ last ready` or `☑️ no last ready`, `[▶️ resume]`, `[📜 log]`, `[📋 all sessions]`).
* **Pass Criteria:** Wiretap confirms countdown card, `deleteForumTopic` after 8s, and General summary card with accurate request/ready excerpts and action buttons.

### R36 — Forced Short-TTL Inactivity Reaping, `/remove_inactive_topics` (formerly `/delete_unactive_topics`) & Killed-Session Card
* **Goal:** Verify (a) inactive topics aged past TTL are reaped with a General summary card (`🧹 <label> • closed after Xh inactivity`, `☑️ no last ready` when killed mid-turn), (b) `/delete_unactive_topics` is registered in `setMyCommands` and sweeps inactive topics while keeping active sessions intact, and (c) killed sessions render `🛑 <label> was killed.`.
* **Pass Criteria:** Wiretap confirms `setMyCommands` registration, inactivity summary card, `/delete_unactive_topics` count, and killed-session card formatting.

### R37 — Manual Reopen/Attach of Active `-l2` Subsession
* **Goal:** Verify that while `-l2` / `>L1` sessions are suppressed from Telegram by default, manually tapping a live `-l2` subsession in `/sessions` sets `manual_attach=True` and opens its topic cleanly.
* **Pass Criteria:** Auto-spawned `-l2` emits zero Telegram calls; manual `go:` pick creates/opens the topic and allows bidirectional messaging.

### R38 — Purged-Topic `log:` Routes to General (No Topic Recreation)
* **Goal:** Verify clicking `📜 log` from General (or on a removed/purged topic's General summary card) delivers the `.md` log file directly to General (`arouter-fleet`) without calling `createForumTopic` or leaving the session in `vibing`.
* **Pass Criteria:** Wiretap confirms `sendDocument` targets General (no `message_thread_id`) and zero `createForumTopic` calls occur for the purged session.

### R39 — Chained `purge → log: → reopen:` Clean Recap & `🔄 Reopened` Status
* **Goal:** Verify chaining topic removal (inactivity or `let go 💨`) → `📜 log` → `▶️ resume` (`reopen:`) creates the topic directly in `🔄 Reopened` status (never `vibing`) and posts a clean `👤 last request` + `✅ last ready` / `☑️ no last ready` recap with zero raw `console.log` TUI spinner frames (`◒`, `◐`, `◓`, `(Ctrl+C to interrupt)`). Also verify two-line removal headers, two-button layout (`▶️ resume`, `📜 log`), balanced `[middle truncated]` Markdown, and zero `deleteForumTopic` HTTP 400 retry storms.
* **Pass Criteria:** Wiretap confirms `createForumTopic` uses `Reopened`, recap body contains no raw TUI chrome/spinners, General removal cards render cleanly with HTTP 200 (zero 400 fallback), and already-deleted topics are marked `purged` on first HTTP 400.

### R40 — Standardized Removal Headers, `/remove_inactive_topics` Recap & `▶️ Resumed` Shortcut
* **Goal:** Verify `/remove_inactive_topics` and `/remove_all_topics` replace legacy `delete_*` commands in `setMyCommands`, all removal cards (inactivity, let go, killed) share the 2-line `<label> • / removed after <reason> <emoji>` header, `/remove_inactive_topics` posts a rich per-topic recap (`👤 last request` + `✅ last ready` / `☑️ no last ready`), and resuming via `reopen:` or `go:` posts `▶️ Resumed <label>` with `[↗️ open <label>]` in General.
* **Pass Criteria:** Wiretap confirms `setMyCommands` HTTP 200, rich multi-topic General recap HTTP 200, and `▶️ Resumed <label>` shortcut cards with deep-link buttons.

### R41 — `#General` README Card (`/clear` Pin), Interactive Param Picker & Killed Countdown TTL
* **Goal:** Verify `/clear` in `#General` posts and pins the `🧭 Fleet Guide (#General)` README card (`▶️ start session`, `📋 show sessions`, `⚙️ options`), `start session` steps interactively through Engine → Tier → Prompt capture, `options` opens/closes cleanly, and `kill:` schedules the 8s countdown card (`ttl_s=8.0`) via `notify.send_telegram()` before deleting the topic and posting the standardized `removed after killed 🛑` General recap.
* **Pass Criteria:** Wiretap confirms `pinChatMessage` on the README card, `editMessageText` through picker steps, `deleteForumTopic`, and `removed after killed 🛑` General recap (all HTTP 200).

### R42 — `#General` README Non-Destructive Actions & Full Interactive Picker Launch
* **Goal:** Verify the pinned `#General` README layout (row 1: full-width `⚡ new session`; row 2: `📋 show sessions` + `⚙️ options`), confirm tapping `📋 show sessions` (`sessions:open`) or a spoofed `sessions:all` never deletes the README card, and complete a full Step 1 (Engine) → Step 2 (Tier) → Step 3 (real `#General` prompt) session launch.
* **Pass Criteria:** Wiretap confirms zero `deleteMessage` calls targeting the README `message_id`, `arouter` spawns with `--engine <eng> <tier>`, and the picker + prompt messages clean up cleanly.

### R43 — Starred (`keep=True`) Preservation Across Timeout, Sweeps & Dynamic `unstar ☆`
* **Goal:** Verify starring a `ready` topic posts footer-less `` ⭐ `<label>` won't be removed ``, flips `options` to `unstar ☆`, preserves `⭐️ starred` on watchdog timeout (`exit_code` 124/137 with zero `Hijacked` cards), skips `/remove_inactive_topics` and TTL reaping, and unstarring posts `` ☆ `<label>` is subject to timed removal `` and restores normal sweep eligibility.
* **Pass Criteria:** Wiretap confirms footer-less star/unstar cards, `editMessageReplyMarkup` toggling `unstar ☆` ↔ `star ⭐️`, zero `Hijacked` cards on timeout, and sweep skip/removal parity.

### R44 — 7-Category Taxonomy Enforcement & Ephemeral Policy Parity
* **Goal:** Verify `src/fleet/transports/telegram/taxonomy.py` enforces valid categories/modes (strict `ValueError` on invalid explicit category + static AST audit across `src/fleet/`), `category="session_panel"` auto-schedules 30s TTL via `notify.send_telegram()`, and `kill:`/`letgo:` countdowns (`ttl_s=8.0`, `kind="countdown"`) drain via `tg_ephemeral.json`.
* **Pass Criteria:** Static AST test passes, `setMyCommands` fires once (3 scopes) on startup, and ephemeral countdown/panel entries drain cleanly.

### R45 — Multi-Topic `/remove_inactive_topics` Chunking & Two-Step `/remove_all_topics`
* **Goal:** Verify `/remove_inactive_topics` splits 4+ inactive topics cleanly on topic boundaries with balanced Markdown (`format_removed_inactive_summary_chunks()`) and zero HTTP 400 fallbacks, and `#General` `⚙️ options` → `🗑 remove all topics` → `⚠️ confirm remove all` (and `/remove_all_topics`) emits `🧹 Removed N forum topic(s).`.
* **Pass Criteria:** Wiretap/unit tests confirm multi-chunk balanced Markdown delivery and two-step confirmation.

### R46 — `abench` Multi-Engine Live Suite (`direct_openai_sse`, `litellm`, `arouter_goose`, `cursor_cli`, Auto-404 & Auto-Resume)
* **Goal:** Verify the zero-orchestrator-token `abench` CLI end-to-end across all 4 built-in adapters (`direct_openai_sse`, `litellm` with `reasoning_effort=low` + `allowed_openai_params`, `arouter_goose --single-shot`, and `cursor_cli -p --mode ask --output-format json`), automatic `404` catalog-drift pre-filtering (`gemma-3-12b-it` via `router.model_resolver`), detached `tmux` execution, instant auto-resume `SKIP (already PASS)`, token-usage normalization in `abench index`, and zero secret leakage.
* **Runner:** `ATOOLS_LIVE_REHEARSAL=1 bash test/rehearsals/run_r46_abench_rehearsal.sh` (or `ATOOLS_LIVE_REHEARSAL=1 bash test/rehearsals/run_live_rehearsals.sh --scenario r46`).
* **Pass Criteria:** `abench validate` + `abench probe --ping` succeed, all 4 live engines return `PASS` matching pinned fixture SHA-256 and rubric regexes, `gemma-3-12b-it` emits a `404` stub with 0s latency, second run skips all 4 `PASS` reports in <=5s, `r46_index.md` captures token usage for SSE/LiteLLM/Cursor, zero secret prefixes leak into archived artifacts, and `SHA256SUMS.txt` attests the run folder.

> **Prompt Diversity Rule for Rehearsal Batches:** For all new rehearsal runs, use varied, colorful, domain-specific prompts (e.g., short trivia, mini code fixes, Barcelona/astronomy/history questions, haikus, quick shell inspections) instead of repeating `"Reply with exactly: ..."`. Distinct prompts and answers make topics, General recap cards, and wiretap transcripts immediately distinguishable.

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

## 6. Learnings & Regressions Log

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
