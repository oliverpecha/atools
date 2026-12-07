#!/usr/bin/env python3
"""Standalone interactive CLI for attesting all 33 E2E Playbook rehearsals (R1-R33).

Run directly in a terminal (outside abash). Supports pause/resume, per-item y/n/o/s + multi-line
written experiment observations, optional automated execution of R1-R9 contract tests, and emits
one consolidated PLAYBOOK_ATTESTATION_REPORT.md.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

PLAYBOOK_ITEMS: List[Dict[str, str]] = [
    {
        "id": "R1",
        "suite": "Baseline Pods",
        "title": "Two-wave RateLimiter L1->L2 resume",
        "why": "Verifies that resuming an L2 worker pod reuses the warm pod and SQLite session without duplicating prior turns.",
        "action": "Press [a] in attester to auto-run R1-R9 via pytest, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r1",
        "expected": "Wave 2 resumes on the warm L2 pod via `arouter resume` without duplicating prior SQLite chat history.",
        "check": "Contract test exits 0; warm pod reused with 0 SQLite chat history duplication."
    },
    {
        "id": "R2",
        "suite": "Baseline Pods",
        "title": "Warm pod workspace continuation on L2 resume",
        "why": "Verifies that uncommitted file edits inside a warm pod survive a max-turns handoff and publish cleanly on resume.",
        "action": "Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r2",
        "expected": "Gate 2 max-turns handoff resumes inside the existing warm pod workspace and reaches Gate 1 publish.",
        "check": "Contract test exits 0; uncommitted pod workspace edits survive across resume and publish cleanly."
    },
    {
        "id": "R3",
        "suite": "Baseline Pods",
        "title": "Active label flock exit 73 & verifier fallback",
        "why": "Verifies that concurrent spawns with the same active label fail fast (exit 73) and that a failing verifier safely downgrades Gate 1 to Gate 2.",
        "action": "Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r3",
        "expected": "Concurrent spawn with an active label fails fast with exit 73 (`flock`); verifier failure downgrades Gate 1 to Gate 2.",
        "check": "Contract test exits 0; exit code 73 enforced and Gate 2 fallback recorded."
    },
    {
        "id": "R4",
        "suite": "Baseline Pods",
        "title": "Single-turn L1 wait loop & parent_id provenance",
        "why": "Verifies that an L1 orchestrator waiting on a child L2 pod records a valid parent_id -> canonical_id lineage in meta.json.",
        "action": "Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r4",
        "expected": "L1 single-turn wait loop spawns child L2 with a fresh `canonical_id` and `parent_id` pointing to L1.",
        "check": "Contract test exits 0; `meta.json` parent->child lineage is intact."
    },
    {
        "id": "R5",
        "suite": "Baseline Pods",
        "title": "16k head+tail log windowing & multi-line DETAILS",
        "why": "Verifies that oversized pod transcripts are windowed to 16 KB head+tail without truncating multi-line DETAILS blocks.",
        "action": "Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r5",
        "expected": "`digest_tool redact` windows oversized transcripts to 16 KB head+tail while preserving multi-line `DETAILS` blocks.",
        "check": "Contract test exits 0; head, tail, and multi-line `DETAILS` remain intact after redaction."
    },
    {
        "id": "R6",
        "suite": "Baseline Pods",
        "title": "3-pod fan-out, exit 75 slot saturation & STATUS split",
        "why": "Verifies the 3-pod concurrency pool cap (4th pod exits 75) and clean parsing of concatenated EXIT_CODE/STATUS markers.",
        "action": "Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r6",
        "expected": "3 concurrent pods fill the pool; a 4th pod exits 75 (slot saturation); concatenated `EXIT_CODE:0STATUS` splits cleanly.",
        "check": "Contract test exits 0; exit 75 slot cap and digest status parser verified."
    },
    {
        "id": "R7",
        "suite": "Baseline Pods",
        "title": "Asymmetric wave selective warm resume & env forwarding",
        "why": "Verifies that selective warm resume only targets the requested pod and forwards ATOOLS_MAX_TURNS/MAX_ACTIONS/MAX_PODS/MODEL.",
        "action": "Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r7",
        "expected": "Runner selectively resumes only targeted warm pods and forwards `ATOOLS_MAX_TURNS`, `ATOOLS_MAX_ACTIONS`, `ATOOLS_MAX_PODS`, and `ATOOLS_MODEL`.",
        "check": "Contract test exits 0; selective warm resume preserves all four `ATOOLS_*` overrides."
    },
    {
        "id": "R8",
        "suite": "Baseline Pods",
        "title": "Mid-flight host SHA-256 drift TOCTOU guard",
        "why": "Verifies the TOCTOU host-file drift guard: if a host file changes mid-flight, pod publish aborts instead of clobbering it.",
        "action": "Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r8",
        "expected": "Mutating the target host file mid-flight causes `pod_fs` publish to abort with a SHA-256 drift conflict.",
        "check": "Contract test exits 0; host file is never clobbered when baseline SHA-256 drifts."
    },
    {
        "id": "R9",
        "suite": "Baseline Pods",
        "title": "250KB log flood, secret scrubbing & cgroup reap",
        "why": "Verifies that 250 KB log floods + canary secrets are scrubbed from all logs/digests and detached child processes are reaped.",
        "action": "Press [a] for automated R1-R9 suite, or run: env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q test/router/test_rehearsal_contracts.py -k r9",
        "expected": "250 KB output + canary tokens are scrubbed of secrets and any detached `setsid` child processes are reaped on pod exit.",
        "check": "Contract test exits 0; 0 canary secret strings in logs/digests and 0 surviving orphan PIDs."
    },
    {
        "id": "R10",
        "suite": "Suite A (Routing)",
        "title": "Engine x Provider x Tier Smoke Matrix",
        "why": "Verifies end-to-end routing across active (engine, provider, tier) combinations from CLI spawn to Telegram topic completion.",
        "action": "Run 1-turn detached probes across active tiers/engines, e.g.: `arouter --detach --turns 1 --engine goose --label r10-cheap cheap 'Name one planet.'` (repeat for balanced, smart, direct, and cursor auto).",
        "expected": "Each session resolves its configured provider/model in `/var/log/atools/sessions/<id>/meta.json`, opens a forum topic, and posts its completion card.",
        "check": "Every active `(engine, provider, tier)` cell exits 0, records expected model in `meta.json`, and emits HTTP 200 Telegram wire events."
    },
    {
        "id": "R11",
        "suite": "Suite A (Routing)",
        "title": "Config-Switch Isolation",
        "why": "Verifies that switching /root/.atools/arouter-config.json takes effect immediately on the next spawn with zero stale credential/model bleed.",
        "action": "Sequentially switch `/root/.atools/arouter-config.json` across 2+ provider/engine profiles and run `arouter --detach --turns 1 --label r11-<n> cheap 'Reply PONG.'` after each switch (restore config afterward).",
        "expected": "Each spawn picks up only the newly active config with zero cached credentials or model bleed from the prior profile.",
        "check": "`meta.json` `engine` and `model` fields match the exact config active at spawn time for every run."
    },
    {
        "id": "R12",
        "suite": "Suite A (Routing)",
        "title": "auto Tier Behavior",
        "why": "Verifies that the 'auto' tier succeeds on cursor and either routes or fails fast with a clear ValueError on goose per supports_auto_tier().",
        "action": "Run `arouter --detach --turns 1 --engine cursor --label r12-cur auto 'Reply OK.'` and `arouter --detach --turns 1 --engine goose --label r12-goose auto 'Reply OK.'`.",
        "expected": "`cursor` `auto` completes cleanly; `goose` `auto` either routes per `supports_auto_tier()` or fails fast with a clear `ValueError` validation message.",
        "check": "Observed CLI exit code and error/completion match `src/router/config.py:supports_auto_tier()`."
    },
    {
        "id": "R13",
        "suite": "Suite B (Lifecycle)",
        "title": "Clean Task Completion (L0 -> L1 -> L2)",
        "why": "Verifies full L0 -> L1 -> L2 orchestration: L1 gets a Telegram topic while child L2 runs silently and reports back via parent_id.",
        "action": "Spawn an L1 orchestrator that runs one L2 sub-pod: `arouter --detach --label r13-l1 balanced 'Spawn one L2 cheap pod to echo 42, wait for it, and report its answer.'`",
        "expected": "L1 opens a Telegram topic and posts start + completion cards; L2 (`*-L2`) runs silently without opening a noisy Telegram topic; `parent_id` links L2 to L1.",
        "check": "L1 topic shows final answer `42`; no stray `*-L2` topic in Telegram; `parent_id` verified in L2 `meta.json`."
    },
    {
        "id": "R14",
        "suite": "Suite B (Lifecycle)",
        "title": "Session Resume (Warm & History)",
        "why": "Verifies that resuming a finished session from CLI or by replying in Telegram reuses the same topic and keeps conversation context.",
        "action": "1) Run `arouter resume r10-cheap 'Now name a second planet.'` from CLI. 2) Once finished, reply directly inside that same Telegram topic (or tap `▶️ resume`) with `'And a third planet?'`.",
        "expected": "Both CLI and Telegram resumes reuse the existing `thread_id`, display `🔄 Reopened` / `launch: resumed`, and retain prior turn context.",
        "check": "No duplicate topic created; agent answers reference prior turns; `tg_wire.jsonl` shows HTTP 200 on the same `message_thread_id`."
    },
    {
        "id": "R15",
        "suite": "Suite B (Lifecycle)",
        "title": "Request User Feedback (Human-in-the-Loop)",
        "why": "Verifies human-in-the-loop (HITL): a session pauses to ask a question in Telegram and resumes cleanly when you reply in the topic.",
        "action": "Run `arouter --detach --label r15-hitl cheap 'Ask me for a secret fruit codeword and wait; once received, repeat it in uppercase.'` When prompted in Telegram, reply `MANGO` inside the topic.",
        "expected": "Session transitions to ready/waiting after posting its question; your Telegram topic reply injects a `user_turn` and the agent replies `MANGO`.",
        "check": "Bidirectional turn completes cleanly with `MANGO` in the topic and `user_turn` recorded in session logs."
    },
    {
        "id": "R16",
        "suite": "Suite B (Lifecycle)",
        "title": "Approval Gate (Approve & Reject)",
        "why": "Verifies interactive approval cards: Approve proceeds, Reject blocks with zero side effects, and double-tapping a resolved button is a safe no-op.",
        "action": "Trigger two approval cards (`appr:`): tap Approve on the first, tap Reject on the second, then tap an already-resolved approval button a second time.",
        "expected": "Approve allows the gated action to proceed; Reject aborts cleanly with zero side effects; the second tap on a resolved card is a harmless idempotent no-op.",
        "check": "All `answerCallbackQuery` calls return HTTP 200; rejected action does not execute; double-tap produces 0 errors."
    },
    {
        "id": "R17",
        "suite": "Suite B (Lifecycle)",
        "title": "Clean Timeout & Teardown",
        "why": "Verifies that --timeout kills runaway child processes and tmux panes cleanly and posts a timeout card in Telegram.",
        "action": "Run `arouter --detach --label r17-timeout --timeout 12s cheap 'Run bash: sleep 60'` and wait ~15 seconds.",
        "expected": "Watchdog terminates the session at ~12s, reaps the `sleep 60` child tree and tmux pane, and posts a timeout status card in Telegram.",
        "check": "`pgrep -af 'sleep 60'` and `tmux ls` show 0 leftover processes for `r17-timeout`; timeout card delivered in Telegram."
    },
    {
        "id": "R18",
        "suite": "Suite C (Quota)",
        "title": "API Rate Limit Hit (429)",
        "why": "Verifies that upstream HTTP 429 rate limits trigger bounded Retry-After backoff without crashing the daemon or losing the topic.",
        "action": "Trigger an upstream HTTP 429 (via retry proxy fault injection or concurrent burst) and inspect Router/Fleet logs + Telegram topic.",
        "expected": "Proxy/engine performs bounded exponential backoff honoring `Retry-After` without crash-looping the daemon, surfacing a clear rate-limit notice if exhausted.",
        "check": "0 unhandled Python tracebacks; bounded retry timestamps visible in logs."
    },
    {
        "id": "R19",
        "suite": "Suite C (Quota)",
        "title": "API Limit Spent (Manual Quota Gate)",
        "why": "Verifies that a spent/zero-balance API key fails fast with a clear quota alert instead of burning retries in a 429 loop.",
        "action": "MANUAL OPERATOR GATE: Point a test run at a $0/spent-quota API key (or capped OpenRouter sub-key) and run `arouter --detach --turns 1 --label r19-quota cheap 'Ping'`.",
        "expected": "System classifies insufficient quota/credits distinctly from transient 429s, skips useless retry loops, and posts an actionable quota-exhausted alert to Telegram.",
        "check": "Immediate fail-fast exit (0 wasted backoff loops) and clear quota/credit alert card in Telegram."
    },
    {
        "id": "R20",
        "suite": "Suite D (Telegram)",
        "title": "Launch Session from Telegram + afleet Tracking",
        "why": "Verifies launching a new session directly from Telegram #General (button or slash command) and tracking it in afleet and topics.json.",
        "action": "In Telegram #General, tap `⚡ new session` on the Guide (or send `/cheap Name two moons of Jupiter`) and run `afleet` (or `/sessions`) while/after it runs.",
        "expected": "Slash message is cleaned up, a new forum topic opens with an open-topic banner, `arouter-fleet.topics.json` registers it, and `afleet` tracks its lifecycle.",
        "check": "New topic `thread_id` appears in `arouter-fleet.topics.json` and `telegram_topics_ledger.jsonl` with HTTP 200 wire status."
    },
    {
        "id": "R21",
        "suite": "Suite D (Telegram)",
        "title": "asessions from General Topic",
        "why": "Verifies the #General sessions panel: renders history/active links, ticks down cleanly, and auto-deletes at 0s with zero trailing HTTP 400s.",
        "action": "In Telegram #General, tap `📋 show sessions` (or send `/sessions`), test pagination/refresh if shown, and let the 30s countdown finish.",
        "expected": "Renders Sessions History (and Active Sessions when live) with valid topic deep links and a live countdown bar that auto-deletes at 0s without 400s.",
        "check": "Panel renders cleanly, countdown edits return HTTP 200, and final `deleteMessage` unregisters the ephemeral entry with 0 trailing 400s."
    },
    {
        "id": "R22",
        "suite": "Suite D (Telegram)",
        "title": "Bidirectional Topic Replies",
        "why": "Verifies strict topic isolation: simultaneous replies in two different Telegram topics never bleed across sessions.",
        "action": "With 2 distinct session topics open (e.g. Topic A and Topic B), send `'Reply ALPHA'` in Topic A and `'Reply BETA'` in Topic B simultaneously.",
        "expected": "Topic A receives ALPHA and Topic B receives BETA with strict per-`thread_id` routing.",
        "check": "0 cross-topic message bleed in Telegram or `/var/log/atools/sessions/*/console.log`."
    },
    {
        "id": "R23",
        "suite": "Suite D (Telegram)",
        "title": "Follow-Up Inline Buttons",
        "why": "Verifies all in-topic ⚙️ options buttons (star/unstar, log, screen/diff, let go/kill/abort) return HTTP 200 and update state cleanly.",
        "action": "Inside a session topic, tap `⚙️ options` and exercise inline controls: `⭐ star` / `☆ unstar`, `📜 log`, live screen/diff, and `💨 let go` / `🛑 kill` (or `✋ abort` mid-turn).",
        "expected": "Star toggles `keep` in `topics.json` (updating tab icon `⭐️`), log/screen views render cleanly, and close/kill updates session & topic state.",
        "check": "Every button tap receives `answerCallbackQuery` HTTP 200 and performs its state transition with 0 HTTP 400 wire errors."
    },
    {
        "id": "R24",
        "suite": "Suite D (Telegram)",
        "title": "All Topics Tracked by afleet",
        "why": "Verifies concurrent CLI + Telegram session launches both persist in arouter-fleet.topics.json without file-lock clobbering.",
        "action": "Launch 1 session from CLI (`arouter --detach --turns 1 --label r24-cli cheap 'Hi'`) and 1 from Telegram (`/cheap Hi`) back-to-back, then check `arouter-fleet.topics.json`.",
        "expected": "Both `r24-cli` and `tg-cheap-*` are persisted in `arouter-fleet.topics.json` without `fcntl.LOCK_EX` clobbering.",
        "check": "Both sessions have valid non-zero `thread_id` entries in `arouter-fleet.topics.json`."
    },
    {
        "id": "R25",
        "suite": "Suite D (Telegram)",
        "title": "Clear General Topic History",
        "why": "Verifies clearing #General removes tracked bot messages, posts/pins a fresh Guide, leaves other topics intact, and avoids confirm-card 400s.",
        "action": "In Telegram #General, tap `⚙️ options` -> `🧽 clear General` -> `⚠️ confirm` (or send `/clear`).",
        "expected": "Tracked bot/command messages in #General are deleted, a fresh Fleet Guide is posted & pinned, and dedicated session topics remain untouched.",
        "check": "#General contains only the fresh pinned Guide; other open topics are unaffected; 0 `editMessageText` 400s on the deleted confirm card."
    },
    {
        "id": "R26",
        "suite": "Suite D (Telegram)",
        "title": "Single-Command Delete All Topics",
        "why": "Verifies 'remove all topics' deletes all open session topics cleanly, skips already-purged history, and posts a single accurate recap card.",
        "action": "In Telegram #General, tap `⚙️ options` -> `🗑 remove all topics` -> `⚠️ confirm remove all` (also verify `🧹 remove inactive topics` skips `⭐️` starred topics first if desired).",
        "expected": "All non-purged exited topics (including starred ones on remove all) are deleted on Telegram, already-purged historical topics are skipped, and a `🗑️ All N topic(s) have been removed.` recap card is posted.",
        "check": "0 open session topics left in Telegram sidebar; 0 historical `TOPIC_ID_INVALID` storm; 0 `editMessageText` 400s after confirm."
    },
    {
        "id": "R27",
        "suite": "Suite D (Telegram)",
        "title": "Per-ID Delete Confirmation & Ephemeral Retention",
        "why": "Verifies message deletion state tracking: failed deletes stay queued for retry while confirmed deletes immediately unregister ephemeral timers.",
        "action": "Run `env -u ATOOLS_TELEGRAM_AUDIT_LOG PYTHONPATH=src pytest -q test/fleet/test_v3_1_closure.py test/fleet/test_pr4a_state_consistency.py`.",
        "expected": "Unconfirmed message deletes remain retained in `.tg_msgs` for retry, while confirmed `delete_telegram_message` calls immediately unregister ephemeral countdown bars.",
        "check": "Both test modules pass 100%."
    },
    {
        "id": "R28",
        "suite": "Suite D (Telegram)",
        "title": "Attachment Delivery & Security Rejection",
        "why": "Verifies .tg_attach security: in-workspace files upload via sendDocument while /etc/shadow or symlink escapes are blocked.",
        "action": "Run a session that writes a workspace artifact path AND an unauthorized `/etc/shadow` or symlink-escape path into its `.tg_attach` sidecar (or run attachment security tests + live `.tg_attach` smoke).",
        "expected": "In-workspace file is delivered to the topic via `sendDocument` with matching SHA-256; outside/symlink-escape path is blocked and logged.",
        "check": "Valid `sendDocument` returns HTTP 200; escape path is rejected with 0 data exfiltration."
    },
    {
        "id": "R29",
        "suite": "Suite D (Telegram)",
        "title": "Long-Output Chunking & Markdown Safety",
        "why": "Verifies long responses (>4096 chars) with code fences and < > & symbols split into valid Telegram chunks with zero HTML parse 400s.",
        "action": "Run `arouter --detach --turns 1 --label r29-chunk cheap 'Write a 5000-character response containing 3 fenced python code blocks and < > & symbols.'`",
        "expected": "Long output splits cleanly into multiple sequential Telegram messages <=4096 chars with balanced HTML/code tags.",
        "check": "All `sendMessage` chunks return HTTP 200 in `tg_wire.jsonl` (0 HTML parse fallback 400s)."
    },
    {
        "id": "R30",
        "suite": "Suite D (Telegram)",
        "title": "Telegram 429 Flood Backoff & Progress Heartbeat",
        "why": "Verifies live progress heartbeat edits update in place without 'message is not modified' 400 retries and honor Telegram 429 retry_after.",
        "action": "Run a multi-tool turn (~15-30s) to observe live in-place progress card edits (`editMessageText`) and verify 429 `retry_after` backoff coverage.",
        "expected": "Progress heartbeat updates edit cleanly in place (ignoring `message is not modified` without plain-text 400 retries); 429s sleep `retry_after` safely.",
        "check": "Live heartbeat `editMessageText` calls succeed with 0 plain-text retry 400s."
    },
    {
        "id": "R31",
        "suite": "Suite D (Telegram)",
        "title": "Daemon Restart Mid-Flight & empty_turn_exhausted",
        "why": "Verifies mid-flight daemon restart resilience: restarting arouter-fleet.service produces 0 tracebacks/warnings and still delivers final cards.",
        "action": "While a detached session is mid-turn, run `systemctl restart arouter-fleet.service` and wait for the session to finish.",
        "expected": "Daemon restarts cleanly with 0 `RuntimeWarning` on startup and still delivers the session's final completion card; `empty_turn_exhausted` sessions emit a clear warning card.",
        "check": "`journalctl -u arouter-fleet.service` has 0 tracebacks/warnings and completion card arrives in the topic."
    },
    {
        "id": "R32",
        "suite": "Suite D (Telegram)",
        "title": "File Attachments (Implicit vs. Explicit Sidecar)",
        "why": "Verifies explicit-only file uploads: mentioning a host path in prose never auto-uploads it; only explicit .tg_attach entries are sent.",
        "action": "Run a session that mentions `/etc/hostname` in prose (implicit mention) while registering only `/tmp/.../report.txt` inside `.tg_attach` (explicit sidecar).",
        "expected": "Only the explicit `.tg_attach` artifact is uploaded via `sendDocument`; mentioning file paths in prose never auto-uploads host files.",
        "check": "Exactly 1 `sendDocument` call in `tg_wire.jsonl` for the explicit sidecar file."
    },
    {
        "id": "R33",
        "suite": "Suite D (Telegram)",
        "title": "Post-Rehearsal Clean State & Wire Parity",
        "why": "Verifies final 4-stream reconciliation (--strict-live): zero daemon tracebacks, zero secret leaks, zero unexpected Telegram 400/500s, and clean teardown.",
        "action": "Finish/quit (`q` or complete R33) so `attest_playbook.sh` executes `reconcile_rehearsal.py --strict-live` against the captured rehearsal directory.",
        "expected": "4-stream reconciler verifies 0 daemon tracebacks, 0 secret leaks, 0 unexpected HTTP 400/500 responses in `tg_wire.jsonl`, and restores `/root/atools` systemd state.",
        "check": "`reconcile_rehearsal.py --strict-live` exits 0 with clean wire parity."
    }
]


def _read_multiline_note(prompt_label: str, required: bool = False) -> str:
    """Read an optional or required multi-line written result from the operator."""
    if required:
        print(f"  {prompt_label} (multi-line supported; finish with a blank line or '.'):")
    else:
        print(f"  {prompt_label} (optional; Enter to skip, or type multiple lines and finish with a blank line or '.'):")
    lines: List[str] = []
    while True:
        try:
            prefix = "    > " if lines else "  > "
            line = input(prefix)
        except (EOFError, KeyboardInterrupt):
            break
        stripped = line.strip()
        if not lines and stripped == "":
            if required:
                print("    (Please enter at least one line describing what you observed.)")
                continue
            return ""
        if stripped == "" or stripped == ".":
            break
        lines.append(line.rstrip())
    return "\n".join(lines).strip()


def _render_report(state: Dict[str, Any]) -> str:
    results = state.get("results", {})
    counts = {"PASS": 0, "FAIL": 0, "OBSERVED": 0, "SKIP": 0, "PENDING": 0}
    for item in PLAYBOOK_ITEMS:
        st = (results.get(item["id"]) or {}).get("status", "PENDING")
        counts[st] = counts.get(st, 0) + 1

    lines = [
        "# Playbook Rehearsal Attestation Report (R1–R33)",
        "",
        f"- **Date UTC:** {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}",
        f"- **Candidate Ref / SHA:** `{state.get('candidate_ref', 'HEAD')}` @ `{state.get('candidate_sha', 'unknown')}`",
        f"- **Owner:** `{state.get('owner', 'root')}`",
        (
            f"- **Summary:** **{counts['PASS']} PASS** · **{counts['FAIL']} FAIL** · "
            f"**{counts['OBSERVED']} OBSERVED** · **{counts['SKIP']} SKIP** · "
            f"**{counts['PENDING']} PENDING** (total {len(PLAYBOOK_ITEMS)})"
        ),
        "",
        "| ID | Suite | Scenario | Status | Summary Note |",
        "|---|---|---|---|---|",
    ]
    detailed_notes: List[Dict[str, str]] = []
    for item in PLAYBOOK_ITEMS:
        rec = results.get(item["id"]) or {}
        st = rec.get("status", "PENDING")
        raw_note = str(rec.get("observation") or rec.get("comment") or "").strip()
        one_line = raw_note.replace("|", "/").replace("\n", " ").strip()
        if len(one_line) > 120:
            one_line = one_line[:117] + "..."
        lines.append(f"| **{item['id']}** | {item['suite']} | {item['title']} | `{st}` | {one_line or '-'} |")
        if raw_note and (st in ("FAIL", "OBSERVED") or "\n" in raw_note or len(raw_note) > 80):
            detailed_notes.append({
                "id": item["id"],
                "title": item["title"],
                "status": st,
                "note": raw_note,
            })

    failed = [i["id"] for i in PLAYBOOK_ITEMS if (results.get(i["id"]) or {}).get("status") == "FAIL"]
    if failed:
        lines.extend(["", "## Failed Items Requiring Follow-Up", ""])
        for fid in failed:
            rec = results[fid]
            note = str(rec.get("observation") or rec.get("comment") or "").strip() or "(no comment)"
            lines.append(f"- **{fid}:** {note.splitlines()[0]}")

    if detailed_notes:
        lines.extend(["", "## Detailed Written Observations & Notes", ""])
        for entry in detailed_notes:
            lines.append(f"### {entry['id']} — {entry['title']} (`{entry['status']}`)")
            lines.append("")
            for nline in entry["note"].splitlines():
                lines.append(f"> {nline}")
            lines.append("")

    lines.append("")
    return "\n".join(lines)


def _run_automated_r1_r9(repo_root: Path) -> bool:
    cmd = ["env", "-u", "ATOOLS_TELEGRAM_AUDIT_LOG", "pytest", "-q", str(repo_root / "test/router/test_rehearsal_contracts.py")]
    print(f"Running: {' '.join(cmd)}")
    res = subprocess.run(cmd)
    return res.returncode == 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Interactive R1-R33 Playbook Attestation CLI")
    ap.add_argument("--run-dir", type=Path, required=True, help="Directory to store state and final report")
    ap.add_argument("--repo-root", type=Path, required=True, help="Candidate worktree root")
    ap.add_argument("--candidate-ref", default="HEAD")
    ap.add_argument("--candidate-sha", default="unknown")
    ap.add_argument("--owner", default="root")
    ap.add_argument("--only", default="", help="Optional comma-separated subset e.g. R20,R25,R26")
    args = ap.parse_args()

    args.run_dir.mkdir(parents=True, exist_ok=True)
    state_path = args.run_dir / "attestation_state.json"
    if state_path.is_file():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        print(f"[Resumed] Loaded existing state from {state_path}")
    else:
        state = {
            "candidate_ref": args.candidate_ref,
            "candidate_sha": args.candidate_sha,
            "owner": args.owner,
            "results": {},
        }

    only_set = {x.strip().upper() for x in args.only.split(",") if x.strip()} if args.only else set()
    items = [it for it in PLAYBOOK_ITEMS if not only_set or it["id"] in only_set]

    print("\n=== Interactive Playbook Attestation (R1–R33) ===")
    print("Commands: [y] pass | [n] fail | [o] observed (written result) | [s] skip | [a] auto-run R1-R9 pytest | [q] save & exit\n")

    for idx, item in enumerate(items, 1):
        rid = item["id"]
        prev = state["results"].get(rid)
        if prev and prev.get("status") in ("PASS", "FAIL", "OBSERVED", "SKIP"):
            prev_note = str(prev.get("observation") or prev.get("comment") or "-").splitlines()[0]
            print(f"[{idx}/{len(items)}] {rid} already recorded as {prev['status']} ({prev_note}) — skipping.")
            continue

        print(f"\n{'=' * 76}")
        print(f"[{idx}/{len(items)}] {rid} ({item['suite']}): {item['title']}")
        print(f"{'-' * 76}")
        if item.get("why"):
            print(f"  WHAT THIS TESTS: {item['why']}")
        if item.get("action"):
            print(f"  1. DO:           {item['action']}")
        if item.get("expected"):
            print(f"  2. EXPECT:       {item['expected']}")
        print(f"  3. PASS IF:      {item['check']}")
        while True:
            try:
                ans = input("  Result [y/n/o/s/a/q]: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                ans = "q"
            if ans == "q":
                print("\nSaving progress and generating report...")
                break
            if ans == "a" and rid in {f"R{i}" for i in range(1, 10)}:
                ok = _run_automated_r1_r9(args.repo_root)
                st = "PASS" if ok else "FAIL"
                for r_i in range(1, 10):
                    key = f"R{r_i}"
                    state["results"][key] = {
                        "status": st,
                        "comment": "Automated test_rehearsal_contracts.py",
                        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    }
                state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
                print(f"  -> Recorded R1-R9 as {st} via automated contracts suite.")
                break
            if ans in ("y", "n", "o", "s"):
                status = {"y": "PASS", "n": "FAIL", "o": "OBSERVED", "s": "SKIP"}[ans]
                if ans == "o":
                    note = _read_multiline_note("Written experiment result", required=True)
                elif ans == "n":
                    note = _read_multiline_note("What failed / observed behavior", required=False)
                else:
                    note = _read_multiline_note("Written notes / observations", required=False)
                state["results"][rid] = {
                    "status": status,
                    "comment": note,
                    "observation": note,
                    "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
                state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
                break
            print("  Invalid choice. Enter y (pass), n (fail), o (written observation), s (skip), a (R1-R9), or q (quit).")
        if ans == "q":
            break

    report_md = _render_report(state)
    report_path = args.run_dir / "PLAYBOOK_ATTESTATION_REPORT.md"
    report_path.write_text(report_md, encoding="utf-8")
    print(f"\n=== Report written to: {report_path} ===\n")
    print(report_md)
    any_fail = any((v or {}).get("status") == "FAIL" for v in state["results"].values())
    return 1 if any_fail else 0


if __name__ == "__main__":
    sys.exit(main())
