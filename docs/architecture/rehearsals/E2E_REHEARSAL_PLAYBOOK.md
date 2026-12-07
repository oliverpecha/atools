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

Every scenario below matches `test/rehearsals/attest_playbook.py` verbatim so operators can execute `bash test/rehearsals/attest_playbook.sh` without cross-referencing external files. For non-binary outcomes, choose `[o]` (`OBSERVED`) to record multi-line written experiment results directly into `PLAYBOOK_ATTESTATION_REPORT.md`.

#### R1 — Two-wave RateLimiter L1->L2 resume (Baseline Pods)
- **What This Tests:** Verifies that resuming an L2 worker pod reuses the warm pod and SQLite session without duplicating prior turns.
- **Exact Action / Command:** Press [a] in attester to auto-run R1-R9 via pytest, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r1
- **Expected Observable Behavior:** Wave 2 resumes on the warm L2 pod via `arouter resume` without duplicating prior SQLite chat history.
- **Pass / Fail Criteria:** Contract test exits 0; warm pod reused with 0 SQLite chat history duplication.

#### R2 — Warm pod workspace continuation on L2 resume (Baseline Pods)
- **What This Tests:** Verifies that uncommitted file edits inside a warm pod survive a max-turns handoff and publish cleanly on resume.
- **Exact Action / Command:** Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r2
- **Expected Observable Behavior:** Gate 2 max-turns handoff resumes inside the existing warm pod workspace and reaches Gate 1 publish.
- **Pass / Fail Criteria:** Contract test exits 0; uncommitted pod workspace edits survive across resume and publish cleanly.

#### R3 — Active label flock exit 73 & verifier fallback (Baseline Pods)
- **What This Tests:** Verifies that concurrent spawns with the same active label fail fast (exit 73) and that a failing verifier safely downgrades Gate 1 to Gate 2.
- **Exact Action / Command:** Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r3
- **Expected Observable Behavior:** Concurrent spawn with an active label fails fast with exit 73 (`flock`); verifier failure downgrades Gate 1 to Gate 2.
- **Pass / Fail Criteria:** Contract test exits 0; exit code 73 enforced and Gate 2 fallback recorded.

#### R4 — Single-turn L1 wait loop & parent_id provenance (Baseline Pods)
- **What This Tests:** Verifies that an L1 orchestrator waiting on a child L2 pod records a valid parent_id -> canonical_id lineage in meta.json.
- **Exact Action / Command:** Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r4
- **Expected Observable Behavior:** L1 single-turn wait loop spawns child L2 with a fresh `canonical_id` and `parent_id` pointing to L1.
- **Pass / Fail Criteria:** Contract test exits 0; `meta.json` parent->child lineage is intact.

#### R5 — 16k head+tail log windowing & multi-line DETAILS (Baseline Pods)
- **What This Tests:** Verifies that oversized pod transcripts are windowed to 16 KB head+tail without truncating multi-line DETAILS blocks.
- **Exact Action / Command:** Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r5
- **Expected Observable Behavior:** `digest_tool redact` windows oversized transcripts to 16 KB head+tail while preserving multi-line `DETAILS` blocks.
- **Pass / Fail Criteria:** Contract test exits 0; head, tail, and multi-line `DETAILS` remain intact after redaction.

#### R6 — 3-pod fan-out, exit 75 slot saturation & STATUS split (Baseline Pods)
- **What This Tests:** Verifies the 3-pod concurrency pool cap (4th pod exits 75) and clean parsing of concatenated EXIT_CODE/STATUS markers.
- **Exact Action / Command:** Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r6
- **Expected Observable Behavior:** 3 concurrent pods fill the pool; a 4th pod exits 75 (slot saturation); concatenated `EXIT_CODE:0STATUS` splits cleanly.
- **Pass / Fail Criteria:** Contract test exits 0; exit 75 slot cap and digest status parser verified.

#### R7 — Asymmetric wave selective warm resume & env forwarding (Baseline Pods)
- **What This Tests:** Verifies that selective warm resume only targets the requested pod and forwards ATOOLS_MAX_TURNS/MAX_ACTIONS/MAX_PODS/MODEL.
- **Exact Action / Command:** Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r7
- **Expected Observable Behavior:** Runner selectively resumes only targeted warm pods and forwards `ATOOLS_MAX_TURNS`, `ATOOLS_MAX_ACTIONS`, `ATOOLS_MAX_PODS`, and `ATOOLS_MODEL`.
- **Pass / Fail Criteria:** Contract test exits 0; selective warm resume preserves all four `ATOOLS_*` overrides.

#### R8 — Mid-flight host SHA-256 drift TOCTOU guard (Baseline Pods)
- **What This Tests:** Verifies the TOCTOU host-file drift guard: if a host file changes mid-flight, pod publish aborts instead of clobbering it.
- **Exact Action / Command:** Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r8
- **Expected Observable Behavior:** Mutating the target host file mid-flight causes `pod_fs` publish to abort with a SHA-256 drift conflict.
- **Pass / Fail Criteria:** Contract test exits 0; host file is never clobbered when baseline SHA-256 drifts.

#### R9 — 250KB log flood, secret scrubbing & cgroup reap (Baseline Pods)
- **What This Tests:** Verifies that 250 KB log floods + canary secrets are scrubbed from all logs/digests and detached child processes are reaped.
- **Exact Action / Command:** Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r9
- **Expected Observable Behavior:** 250 KB output + canary tokens are scrubbed of secrets and any detached `setsid` child processes are reaped on pod exit.
- **Pass / Fail Criteria:** Contract test exits 0; 0 canary secret strings in logs/digests and 0 surviving orphan PIDs.

#### R10 — Engine x Provider x Tier Smoke Matrix (Suite A (Routing))
- **What This Tests:** Verifies end-to-end routing across active (engine, provider, tier) combinations from CLI spawn to Telegram topic completion.
- **Exact Action / Command:** Run 1-turn detached probes across active tiers/engines, e.g.: `arouter --detach --turns 1 --engine goose --label r10-cheap cheap 'Name one planet.'` (repeat for balanced, smart, direct, and cursor auto).
- **Expected Observable Behavior:** Each session resolves its configured provider/model in `/var/log/atools/sessions/<id>/meta.json`, opens a forum topic, and posts its completion card.
- **Pass / Fail Criteria:** Every active `(engine, provider, tier)` cell exits 0, records expected model in `meta.json`, and emits HTTP 200 Telegram wire events.

#### R11 — Config-Switch Isolation (Suite A (Routing))
- **What This Tests:** Verifies that switching /root/.atools/arouter-config.json takes effect immediately on the next spawn with zero stale credential/model bleed.
- **Exact Action / Command:** Sequentially switch `/root/.atools/arouter-config.json` across 2+ provider/engine profiles and run `arouter --detach --turns 1 --label r11-<n> cheap 'Reply PONG.'` after each switch (restore config afterward).
- **Expected Observable Behavior:** Each spawn picks up only the newly active config with zero cached credentials or model bleed from the prior profile.
- **Pass / Fail Criteria:** `meta.json` `engine` and `model` fields match the exact config active at spawn time for every run.

#### R12 — auto Tier Behavior (Suite A (Routing))
- **What This Tests:** Verifies that the 'auto' tier succeeds on cursor and either routes or fails fast with a clear ValueError on goose per supports_auto_tier().
- **Exact Action / Command:** Run `arouter --detach --turns 1 --engine cursor --label r12-cur auto 'Reply OK.'` and `arouter --detach --turns 1 --engine goose --label r12-goose auto 'Reply OK.'`.
- **Expected Observable Behavior:** `cursor` `auto` completes cleanly; `goose` `auto` either routes per `supports_auto_tier()` or fails fast with a clear `ValueError` validation message.
- **Pass / Fail Criteria:** Observed CLI exit code and error/completion match `src/router/config.py:supports_auto_tier()`.

#### R13 — Clean Task Completion (L0 -> L1 -> L2) (Suite B (Lifecycle))
- **What This Tests:** Verifies full L0 -> L1 -> L2 orchestration: L1 gets a Telegram topic while child L2 runs silently and reports back via parent_id.
- **Exact Action / Command:** Spawn an L1 orchestrator that runs one L2 sub-pod: `arouter --detach --label r13-l1 balanced 'Spawn one L2 cheap pod to echo 42, wait for it, and report its answer.'`
- **Expected Observable Behavior:** L1 opens a Telegram topic and posts start + completion cards; L2 (`*-L2`) runs silently without opening a noisy Telegram topic; `parent_id` links L2 to L1.
- **Pass / Fail Criteria:** L1 topic shows final answer `42`; no stray `*-L2` topic in Telegram; `parent_id` verified in L2 `meta.json`.

#### R14 — Session Resume (Warm & History) (Suite B (Lifecycle))
- **What This Tests:** Verifies that resuming a finished session from CLI or by replying in Telegram reuses the same topic and keeps conversation context.
- **Exact Action / Command:** 1) Run `arouter resume r10-cheap 'Now name a second planet.'` from CLI. 2) Once finished, reply directly inside that same Telegram topic (or tap `▶️ resume`) with `'And a third planet?'`.
- **Expected Observable Behavior:** Both CLI and Telegram resumes reuse the existing `thread_id`, display `🔄 Reopened` / `launch: resumed`, and retain prior turn context.
- **Pass / Fail Criteria:** No duplicate topic created; agent answers reference prior turns; `tg_wire.jsonl` shows HTTP 200 on the same `message_thread_id`.

#### R15 — Request User Feedback (Human-in-the-Loop) (Suite B (Lifecycle))
- **What This Tests:** Verifies human-in-the-loop (HITL): a session pauses to ask a question in Telegram and resumes cleanly when you reply in the topic.
- **Exact Action / Command:** Run `arouter --detach --label r15-hitl cheap 'Ask me for a secret fruit codeword and wait; once received, repeat it in uppercase.'` When prompted in Telegram, reply `MANGO` inside the topic.
- **Expected Observable Behavior:** Session transitions to ready/waiting after posting its question; your Telegram topic reply injects a `user_turn` and the agent replies `MANGO`.
- **Pass / Fail Criteria:** Bidirectional turn completes cleanly with `MANGO` in the topic and `user_turn` recorded in session logs.

#### R16 — Approval Gate (Approve & Reject) (Suite B (Lifecycle))
- **What This Tests:** Verifies interactive approval cards: Approve proceeds, Reject blocks with zero side effects, and double-tapping a resolved button is a safe no-op.
- **Exact Action / Command:** Trigger two approval cards (`appr:`): tap Approve on the first, tap Reject on the second, then tap an already-resolved approval button a second time.
- **Expected Observable Behavior:** Approve allows the gated action to proceed; Reject aborts cleanly with zero side effects; the second tap on a resolved card is a harmless idempotent no-op.
- **Pass / Fail Criteria:** All `answerCallbackQuery` calls return HTTP 200; rejected action does not execute; double-tap produces 0 errors.

#### R17 — Clean Timeout & Teardown (Suite B (Lifecycle))
- **What This Tests:** Verifies that --timeout kills runaway child processes and tmux panes cleanly and posts a timeout card in Telegram.
- **Exact Action / Command:** Run `arouter --detach --label r17-timeout --timeout 12s cheap 'Run bash: sleep 60'` and wait ~15 seconds.
- **Expected Observable Behavior:** Watchdog terminates the session at ~12s, reaps the `sleep 60` child tree and tmux pane, and posts a timeout status card in Telegram.
- **Pass / Fail Criteria:** `pgrep -af 'sleep 60'` and `tmux ls` show 0 leftover processes for `r17-timeout`; timeout card delivered in Telegram.

#### R18 — API Rate Limit Hit (429) (Suite C (Quota))
- **What This Tests:** Verifies that upstream HTTP 429 rate limits trigger bounded Retry-After backoff without crashing the daemon or losing the topic.
- **Exact Action / Command:** Trigger an upstream HTTP 429 (via retry proxy fault injection or concurrent burst) and inspect Router/Fleet logs + Telegram topic.
- **Expected Observable Behavior:** Proxy/engine performs bounded exponential backoff honoring `Retry-After` without crash-looping the daemon, surfacing a clear rate-limit notice if exhausted.
- **Pass / Fail Criteria:** 0 unhandled Python tracebacks; bounded retry timestamps visible in logs.

#### R19 — API Limit Spent (Manual Quota Gate) (Suite C (Quota))
- **What This Tests:** Verifies that a spent/zero-balance API key fails fast with a clear quota alert instead of burning retries in a 429 loop.
- **Exact Action / Command:** MANUAL OPERATOR GATE: Point a test run at a $0/spent-quota API key (or capped OpenRouter sub-key) and run `arouter --detach --turns 1 --label r19-quota cheap 'Ping'`.
- **Expected Observable Behavior:** System classifies insufficient quota/credits distinctly from transient 429s, skips useless retry loops, and posts an actionable quota-exhausted alert to Telegram.
- **Pass / Fail Criteria:** Immediate fail-fast exit (0 wasted backoff loops) and clear quota/credit alert card in Telegram.

#### R20 — Launch Session from Telegram + afleet Tracking (Suite D (Telegram))
- **What This Tests:** Verifies launching a new session directly from Telegram #General (button or slash command) and tracking it in afleet and topics.json.
- **Exact Action / Command:** In Telegram #General, tap `⚡ new session` on the Guide (or send `/cheap Name two moons of Jupiter`) and run `afleet` (or `/sessions`) while/after it runs.
- **Expected Observable Behavior:** Slash message is cleaned up, a new forum topic opens with an open-topic banner, `arouter-fleet.topics.json` registers it, and `afleet` tracks its lifecycle.
- **Pass / Fail Criteria:** New topic `thread_id` appears in `arouter-fleet.topics.json` and `telegram_topics_ledger.jsonl` with HTTP 200 wire status.

#### R21 — asessions from General Topic (Suite D (Telegram))
- **What This Tests:** Verifies the #General sessions panel: renders history/active links, ticks down cleanly, and auto-deletes at 0s with zero trailing HTTP 400s.
- **Exact Action / Command:** In Telegram #General, tap `📋 show sessions` (or send `/sessions`), test pagination/refresh if shown, and let the 30s countdown finish.
- **Expected Observable Behavior:** Renders Sessions History (and Active Sessions when live) with valid topic deep links and a live countdown bar that auto-deletes at 0s without 400s.
- **Pass / Fail Criteria:** Panel renders cleanly, countdown edits return HTTP 200, and final `deleteMessage` unregisters the ephemeral entry with 0 trailing 400s.

#### R22 — Bidirectional Topic Replies (Suite D (Telegram))
- **What This Tests:** Verifies strict topic isolation: simultaneous replies in two different Telegram topics never bleed across sessions.
- **Exact Action / Command:** With 2 distinct session topics open (e.g. Topic A and Topic B), send `'Reply ALPHA'` in Topic A and `'Reply BETA'` in Topic B simultaneously.
- **Expected Observable Behavior:** Topic A receives ALPHA and Topic B receives BETA with strict per-`thread_id` routing.
- **Pass / Fail Criteria:** 0 cross-topic message bleed in Telegram or `/var/log/atools/sessions/*/console.log`.

#### R23 — Follow-Up Inline Buttons (Suite D (Telegram))
- **What This Tests:** Verifies all in-topic ⚙️ options buttons (star/unstar, log, screen/diff, let go/kill/abort) return HTTP 200 and update state cleanly.
- **Exact Action / Command:** Inside a session topic, tap `⚙️ options` and exercise inline controls: `⭐ star` / `☆ unstar`, `📜 log`, live screen/diff, and `💨 let go` / `🛑 kill` (or `✋ abort` mid-turn).
- **Expected Observable Behavior:** Star toggles `keep` in `topics.json` (updating tab icon `⭐️`), log/screen views render cleanly, and close/kill updates session & topic state.
- **Pass / Fail Criteria:** Every button tap receives `answerCallbackQuery` HTTP 200 and performs its state transition with 0 HTTP 400 wire errors.

#### R24 — All Topics Tracked by afleet (Suite D (Telegram))
- **What This Tests:** Verifies concurrent CLI + Telegram session launches both persist in arouter-fleet.topics.json without file-lock clobbering.
- **Exact Action / Command:** Launch 1 session from CLI (`arouter --detach --turns 1 --label r24-cli cheap 'Hi'`) and 1 from Telegram (`/cheap Hi`) back-to-back, then check `arouter-fleet.topics.json`.
- **Expected Observable Behavior:** Both `r24-cli` and `tg-cheap-*` are persisted in `arouter-fleet.topics.json` without `fcntl.LOCK_EX` clobbering.
- **Pass / Fail Criteria:** Both sessions have valid non-zero `thread_id` entries in `arouter-fleet.topics.json`.

#### R25 — Clear General Topic History (Suite D (Telegram))
- **What This Tests:** Verifies clearing #General removes tracked bot messages, posts/pins a fresh Guide, leaves other topics intact, and avoids confirm-card 400s.
- **Exact Action / Command:** In Telegram #General, tap `⚙️ options` -> `🧽 clear General` -> `⚠️ confirm` (or send `/clear`).
- **Expected Observable Behavior:** Tracked bot/command messages in #General are deleted, a fresh Fleet Guide is posted & pinned, and dedicated session topics remain untouched.
- **Pass / Fail Criteria:** #General contains only the fresh pinned Guide; other open topics are unaffected; 0 `editMessageText` 400s on the deleted confirm card.

#### R26 — Single-Command Delete All Topics (Suite D (Telegram))
- **What This Tests:** Verifies 'remove all topics' deletes all open session topics cleanly, skips already-purged history, and posts a single accurate recap card.
- **Exact Action / Command:** In Telegram #General, tap `⚙️ options` -> `🗑 remove all topics` -> `⚠️ confirm remove all` (also verify `🧹 remove inactive topics` skips `⭐️` starred topics first if desired).
- **Expected Observable Behavior:** All non-purged exited topics (including starred ones on remove all) are deleted on Telegram, already-purged historical topics are skipped, and a `🗑️ All N topic(s) have been removed.` recap card is posted.
- **Pass / Fail Criteria:** 0 open session topics left in Telegram sidebar; 0 historical `TOPIC_ID_INVALID` storm; 0 `editMessageText` 400s after confirm.

#### R27 — Per-ID Delete Confirmation & Ephemeral Retention (Suite D (Telegram))
- **What This Tests:** Verifies message deletion state tracking: failed deletes stay queued for retry while confirmed deletes immediately unregister ephemeral timers.
- **Exact Action / Command:** Run `env -u ATOOLS_TELEGRAM_AUDIT_LOG PYTHONPATH=src pytest -q test/fleet/test_v3_1_closure.py test/fleet/test_pr4a_state_consistency.py`.
- **Expected Observable Behavior:** Unconfirmed message deletes remain retained in `.tg_msgs` for retry, while confirmed `delete_telegram_message` calls immediately unregister ephemeral countdown bars.
- **Pass / Fail Criteria:** Both test modules pass 100%.

#### R28 — Attachment Delivery & Security Rejection (Suite D (Telegram))
- **What This Tests:** Verifies .tg_attach security: in-workspace files upload via sendDocument while /etc/shadow or symlink escapes are blocked.
- **Exact Action / Command:** Run a session that writes a workspace artifact path AND an unauthorized `/etc/shadow` or symlink-escape path into its `.tg_attach` sidecar (or run attachment security tests + live `.tg_attach` smoke).
- **Expected Observable Behavior:** In-workspace file is delivered to the topic via `sendDocument` with matching SHA-256; outside/symlink-escape path is blocked and logged.
- **Pass / Fail Criteria:** Valid `sendDocument` returns HTTP 200; escape path is rejected with 0 data exfiltration.

#### R29 — Long-Output Chunking & Markdown Safety (Suite D (Telegram))
- **What This Tests:** Verifies long responses (>4096 chars) with code fences and < > & symbols split into valid Telegram chunks with zero HTML parse 400s.
- **Exact Action / Command:** Run `arouter --detach --turns 1 --label r29-chunk cheap 'Write a 5000-character response containing 3 fenced python code blocks and < > & symbols.'`
- **Expected Observable Behavior:** Long output splits cleanly into multiple sequential Telegram messages <=4096 chars with balanced HTML/code tags.
- **Pass / Fail Criteria:** All `sendMessage` chunks return HTTP 200 in `tg_wire.jsonl` (0 HTML parse fallback 400s).

#### R30 — Telegram 429 Flood Backoff & Progress Heartbeat (Suite D (Telegram))
- **What This Tests:** Verifies live progress heartbeat edits update in place without 'message is not modified' 400 retries and honor Telegram 429 retry_after.
- **Exact Action / Command:** Run a multi-tool turn (~15-30s) to observe live in-place progress card edits (`editMessageText`) and verify 429 `retry_after` backoff coverage.
- **Expected Observable Behavior:** Progress heartbeat updates edit cleanly in place (ignoring `message is not modified` without plain-text 400 retries); 429s sleep `retry_after` safely.
- **Pass / Fail Criteria:** Live heartbeat `editMessageText` calls succeed with 0 plain-text retry 400s.

#### R31 — Daemon Restart Mid-Flight & empty_turn_exhausted (Suite D (Telegram))
- **What This Tests:** Verifies mid-flight daemon restart resilience: restarting arouter-fleet.service produces 0 tracebacks/warnings and still delivers final cards.
- **Exact Action / Command:** While a detached session is mid-turn, run `systemctl restart arouter-fleet.service` and wait for the session to finish.
- **Expected Observable Behavior:** Daemon restarts cleanly with 0 `RuntimeWarning` on startup and still delivers the session's final completion card; `empty_turn_exhausted` sessions emit a clear warning card.
- **Pass / Fail Criteria:** `journalctl -u arouter-fleet.service` has 0 tracebacks/warnings and completion card arrives in the topic.

#### R32 — File Attachments (Implicit vs. Explicit Sidecar) (Suite D (Telegram))
- **What This Tests:** Verifies explicit-only file uploads: mentioning a host path in prose never auto-uploads it; only explicit .tg_attach entries are sent.
- **Exact Action / Command:** Run a session that mentions `/etc/hostname` in prose (implicit mention) while registering only `/tmp/.../report.txt` inside `.tg_attach` (explicit sidecar).
- **Expected Observable Behavior:** Only the explicit `.tg_attach` artifact is uploaded via `sendDocument`; mentioning file paths in prose never auto-uploads host files.
- **Pass / Fail Criteria:** Exactly 1 `sendDocument` call in `tg_wire.jsonl` for the explicit sidecar file.

#### R33 — Post-Rehearsal Clean State & Wire Parity (Suite D (Telegram))
- **What This Tests:** Verifies final 4-stream reconciliation (--strict-live): zero daemon tracebacks, zero secret leaks, zero unexpected Telegram 400/500s, and clean teardown.
- **Exact Action / Command:** Finish/quit (`q` or complete R33) so `attest_playbook.sh` executes `reconcile_rehearsal.py --strict-live` against the captured rehearsal directory.
- **Expected Observable Behavior:** 4-stream reconciler verifies 0 daemon tracebacks, 0 secret leaks, 0 unexpected HTTP 400/500 responses in `tg_wire.jsonl`, and restores `/root/atools` systemd state.
- **Pass / Fail Criteria:** `reconcile_rehearsal.py --strict-live` exits 0 with clean wire parity.
