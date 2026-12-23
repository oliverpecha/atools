"""Atomic slug-keyed UAT v2 catalogue, formatting helpers, and generalized provider readiness probe."""

from __future__ import annotations

import os
import shutil
import subprocess
import textwrap
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Sequence

UAT_CAMPAIGN_NAME = "UAT_decompose_pre_merge_v2"
UAT_PLAN_VERSION = "uat-v2.1-slug34"

GROUPS_ORDER: List[str] = [
    "cli",
    "seed",
    "general",
    "sessions",
    "reply",
    "delivery",
    "lifecycle",
    "cleanup",
]

GROUP_TITLES: Dict[str, str] = {
    "cli": "Block 1 — CLI Config, Tiers & Direct Runs",
    "seed": "Block 2 — Seed Topics (Terminal Spawn)",
    "general": "Block 3 — #General Onboarding & Picker",
    "sessions": "Block 4 — /sessions Browser & Reopen",
    "reply": "Block 5 — Bidirectional Replies & Approvals",
    "delivery": "Block 6 — Attachments & Long Markdown Delivery",
    "lifecycle": "Block 7 — Lifecycle Controls & Retention",
    "cleanup": "Block 8 — Quota & Final Cleanup",
}


@dataclass(frozen=True)
class UatItem:
    slug: str
    group: str
    title: str
    scope: str  # CORE | FULL | OPT-SKIP
    tests: str
    do: str
    expect: str
    pass_if: str

    def render_for_terminal(
        self,
        idx: int,
        total: int,
        ts_token: str,
        width: int = 96,
        avg_hint: str = "",
    ) -> str:
        tag = f"[{self.scope}]"
        meta_line = f"[{idx}/{total}] {self.slug}  {tag}{avg_hint}"
        title_line = f"========= {self.title} ========="
        do_txt = self.do.replace("{ts}", ts_token)
        exp_txt = self.expect.replace("{ts}", ts_token)
        pass_txt = self.pass_if.replace("{ts}", ts_token)

        def _fmt(prefix: str, body: str) -> str:
            indent = " " * len(prefix)
            lines = body.splitlines()
            out_lines: List[str] = []
            for i, ln in enumerate(lines):
                p = prefix if i == 0 else indent
                is_cmd = ln.startswith("  ") or ln.lstrip().startswith(("arouter ", "export ", "systemctl ", "Run: arouter "))
                if is_cmd:
                    out_lines.append(f"{p}{ln}")
                else:
                    out_lines.append(
                        textwrap.fill(
                            ln,
                            width=width,
                            initial_indent=p,
                            subsequent_indent=indent,
                            break_long_words=False,
                            break_on_hyphens=False,
                        )
                    )
            return "\n".join(out_lines)

        parts = [
            "",
            meta_line,
            title_line,
            "",
            textwrap.fill(f"WHAT THIS TESTS: {self.tests}", width=width),
            "",
            _fmt("1. DO:      ", do_txt),
            "",
            _fmt("2. EXPECT:  ", exp_txt),
            "",
            _fmt("3. PASS IF: ", pass_txt),
            "",
        ]
        return "\n".join(parts)


CATALOGUE: List[UatItem] = [
    # --- Block 1: CLI Config, Tiers & Direct Runs (skippable block when CI covers CLI) ---
    UatItem(
        slug="cli.tiers_general_and_engine",
        group="cli",
        title="General & Engine-Scoped Tier Switching (--show / --set)",
        scope="CORE",
        tests="Verifies arouter --show displays the active engine header and --set updates default and --engine-scoped tiers cleanly without bleed.",
        do=(
            "In your second terminal, run:\n"
            "  export PATH=\"/tmp/atools-candidate-attest/bin:$PATH\" && \\\n"
            "  arouter --show && arouter --engine grok --show && \\\n"
            "  arouter --set cheap google:gemini-4-hydrogen && arouter --show && \\\n"
            "  arouter --set cheap google:gemini-3.8-flash && \\\n"
            "  arouter --engine grok --set cheap default && \\\n"
            "  arouter --show && arouter --engine grok --show"
        ),
        expect="Default --show displays CURRENT ACTIVE GOOSE TIERS; --engine grok --show displays CURRENT ACTIVE GROK TIERS; each --set updates only its target engine.",
        pass_if="Both headers and tier tables reflect their own mappings with zero cross-engine overwrite.",
    ),
    UatItem(
        slug="cli.single_shot_goose",
        group="cli",
        title="Direct CLI Single-Shot on Goose Cheap (Non-Flex Latency)",
        scope="CORE",
        tests="Verifies fast non-flex single-shot execution via Goose CLI.",
        do="Run: arouter --one-shot cheap 'Write a 2-line haiku about Barcelona.'",
        expect="Returns a 2-line haiku promptly (typically under 30s) and exits 0 cleanly.",
        pass_if="Haiku printed without hanging or error; exit code 0.",
    ),
    UatItem(
        slug="cli.single_shot_thinking",
        group="cli",
        title="Direct CLI --thinking Flag & Wire Propagation Proof",
        scope="CORE",
        tests="Verifies --thinking resolves to GOOSE_THINKING_EFFORT on the wire, surfaces '| Thinking: high |' in the banner, and completes a reasoning task cleanly.",
        do=(
            "Run:\n"
            "  PYTHONPATH=/tmp/atools-candidate-attest/src python3 -m router.model_resolver thinking google:gemini-3.8-flash cheap high '' goose && \\\n"
            "  arouter --one-shot --thinking high cheap 'A train travels 90 km at 60 km/h and then 120 km at 80 km/h. Show the 2 leg times and average speed in 3 concise lines.'"
        ),
        expect="Resolver prints wire_supported: true with GOOSE_THINKING_EFFORT: high; banner shows '| Thinking: high |'; answer gives 1.5 h each and 70 km/h.",
        pass_if="Wire env confirmed high, banner shows Thinking: high, and calculation is correct with exit 0.",
    ),
    UatItem(
        slug="cli.invalid_model_failfast",
        group="cli",
        title="Invalid --model Fail-Fast Hint",
        scope="CORE",
        tests="Verifies unknown model specs fail fast with an actionable error.",
        do="Run: arouter --one-shot --model nonexistent:foo 'hi'",
        expect="Fails quickly (<5s) with a clear error/hint rather than hanging.",
        pass_if="Non-zero exit with readable error message.",
    ),
    UatItem(
        slug="cli.grok_single_shot",
        group="cli",
        title="Grok CLI Native Single-Shot Headless Mode (-p)",
        scope="CORE",
        tests="Verifies engines/grok.sh runs headlessly (-p --no-memory) via agent-host without dropping into the interactive TUI.",
        do="Run: arouter --engine grok --one-shot cheap 'Reply with ONLY GROK_OK.'",
        expect="Returns GROK_OK promptly in stdout and exits 0 without opening the Grok TUI.",
        pass_if="Output contains GROK_OK, zero TUI screen capture, and exit code 0.",
    ),
    UatItem(
        slug="cli.duplicate_label_guard",
        group="cli",
        title="Unique Label Guard (Duplicate --label Rejection)",
        scope="FULL",
        tests="Verifies launching a second session with an already-active --label is rejected cleanly.",
        do=(
            "Run sequentially (second command should exit non-zero):\n"
            "  arouter --engine goose --detach --label uat-06_dup-{ts} cheap 'Count slowly from 1 to 15.' && \\\n"
            "  arouter --engine goose --detach --label uat-06_dup-{ts} cheap 'Duplicate check'"
        ),
        expect="First command launches uat-06_dup-{ts}; second command fails fast explaining that label uat-06_dup-{ts} already exists.",
        pass_if="Second command rejects the duplicate label without clobbering the first session.",
    ),
    # --- Block 2: Seed Topics (Terminal Spawn) ---
    UatItem(
        slug="seed.clarifying_and_short",
        group="seed",
        title="Seed Topic A (Plain-Text Clarifying Question) & Topic B (Short Answer)",
        scope="CORE",
        tests="Spawns two concurrent Goose cheap topics (Topic A asks a plain-text clarifying question — not an approval card — and Topic B gives a direct answer) with zero premature boot-banner Ready cards.",
        do=(
            "Run both commands:\n"
            "  arouter --engine goose --detach --label uat-07_A-2options-{ts} cheap 'Before writing any output, ask me a brief plain-text clarifying question offering 2 format options (JSON or YAML).' && \\\n"
            "  arouter --engine goose --detach --label uat-07_B-madrid-{ts} cheap 'Reply with ONLY the capital of Spain.'"
        ),
        expect="Two forum topics (uat-07_A-2options-{ts} and uat-07_B-madrid-{ts}) open and post clean Ready cards (plain-text question in A, 'Madrid' in B) with no premature Goose boot-banner Ready card.",
        pass_if="Topic A asks JSON/YAML in plain text; Topic B answers Madrid; zero premature initializer cards.",
    ),
    UatItem(
        slug="seed.grok_topic",
        group="seed",
        title="Seed Interactive Grok CLI 2.0.15 Forum Topic",
        scope="CORE",
        tests="Verifies a detached Grok CLI 2.0.15 session binds its native agent-host session ID, detects completion from session.sqlite/pane, and reaches Ready.",
        do="Run: export PATH=\"/tmp/atools-candidate-attest/bin:$PATH\" && arouter --engine grok --detach --label uat-08_grok-{ts} cheap 'Reply with one short sentence confirming Grok CLI is live.'",
        expect="Forum topic uat-08_grok-{ts} opens in Telegram, transitions from vibing to Ready, and delivers the confirmation sentence.",
        pass_if="Topic uat-08_grok-{ts} reaches ✅ ready with the Grok reply (does not stay stuck in ⏳ vibing).",
    ),
    UatItem(
        slug="seed.turns_cap",
        group="seed",
        title="Seed --turns 1 Topic (Turn-Cap Approval Card & Notice)",
        scope="FULL",
        tests="Verifies --turns 1 pauses after 1 tool batch, sends the Max-Turns approval card, and posts a concise confirmation notice on Continue (Yes).",
        do="Run: arouter --engine goose --detach --label uat-09_turns1-{ts} --turns 1 cheap 'Inspect /etc/os-release and summarize it in 3 concise bullet points.'",
        expect="Topic uat-09_turns1-{ts} pauses at 1-Turn Cap Reached with [Continue (Yes)], [Debrief], [Kill], [log], [live]; tapping Continue posts a brief confirmation notice and finishes the summary.",
        pass_if="Approval card arrives, Continue notice appears, and the 3-bullet summary completes cleanly.",
    ),
    UatItem(
        slug="seed.l1_to_l2_delegation",
        group="seed",
        title="Explicit L1->L2 Delegation & Silent Subsession Delivery",
        scope="CORE",
        tests="Verifies an explicit -L1 session delegates a scoped sub-task to a silent -L2 worker without auto-opening a second forum topic.",
        do=(
            "Run:\n"
            "  mkdir -p /tmp/uat_exp_{ts} && (cd /tmp/uat_exp_{ts} && arouter --engine goose --detach --label uat-10_exp-L1-{ts} balanced 'Act as an L1 coordinator. Delegate an isolated background sub-task to a detached worker labeled uat-10_exp-L1-{ts}-L2 (cheap tier) that writes the product of 6*7 into uat_l2_{ts}.txt in the current working directory. Wait for the worker to finish, verify the file contents, and summarize the verified result.')\n"
            "  (Verify via Telegram + `cat /tmp/uat_exp_{ts}/uat_l2_{ts}.txt` once L1 posts Ready.)"
        ),
        expect="L1 topic uat-10_exp-L1-{ts} opens; L2 worker uat-10_exp-L1-{ts}-L2 succeeds on first attempt silently (no separate forum topic auto-opened); L1 reports verified result 42.",
        pass_if="/tmp/uat_exp_{ts}/uat_l2_{ts}.txt contains 42, L1 delivers Ready summary, and no unsolicited L2 topic appeared.",
    ),
    UatItem(
        slug="seed.l1_to_l2_implicit",
        group="seed",
        title="Implicit L1->L2 Code-Task Offload (-L1 Pacer Grounding)",
        scope="FULL",
        tests="Verifies that a -L1 pacer session implicitly delegates a self-contained code fix to a silent L2 worker without being explicitly told to spawn a sub-worker.",
        do=(
            "Run:\n"
            "  mkdir -p /tmp/uat_imp_{ts} && printf 'def add(a, b):\\n    return a - b\\n' > /tmp/uat_imp_{ts}/calc.py && \\\n"
            "  (cd /tmp/uat_imp_{ts} && arouter --engine goose --detach --label uat-10b_imp-{ts}-L1 balanced \\\n"
            "    'Fix the bug in calc.py so add(2, 3) returns 5 and verify with: python3 -c \"import calc; assert calc.add(2, 3) == 5\"')"
        ),
        expect="L1 delegates the code fix to an L2 worker on first try (no L2 resume needed), verifies python3 -c exits 0, and posts Ready without opening an L2 topic.",
        pass_if="calc.py is fixed, python3 -c 'import calc; assert calc.add(2, 3) == 5' exits 0, and no unsolicited L2 topic appeared.",
    ),
    UatItem(
        slug="seed.daemon_restart_midflight",
        group="seed",
        title="Live Daemon Restart Mid-Flight (Zero Drift on Idle Topics)",
        scope="FULL",
        tests="Verifies restarting arouter-fleet.service during an active turn delivers the reply intact AND leaves already-Ready idle topics at ✅ ready (no ⏳ vibing drift).",
        do=(
            "Run chained command:\n"
            "  arouter --engine goose --detach --label uat-11_restart-{ts} cheap 'Write a detailed 18-line numbered explanation of how a TCP 3-way handshake works.' && sleep 2 && systemctl --user restart arouter-fleet.service && echo \"✅ Restarted arouter-fleet.service (PID $(systemctl --user show -p MainPID --value arouter-fleet.service))\""
        ),
        expect="Daemon restarts cleanly, delivers the 12-line explanation to uat-11_restart-{ts}, and keeps earlier Ready topics (uat-07_A, uat-07_B, uat-08_grok) at ✅ ready.",
        pass_if="Reply delivered intact after restart, idle Ready topics do NOT flip to vibing, and zero daemon tracebacks.",
    ),
    # --- Block 3: #General Onboarding & Picker ---
    UatItem(
        slug="general.thinking_toggle_global",
        group="general",
        title="#General Global Thinking Cards Toggle (ON <-> OFF)",
        scope="FULL",
        tests="Verifies native 💭 Thought cards appear on a --thinking high Goose topic and stop/resume cleanly when toggled globally in #General.",
        do=(
            "1) Spawn a thinking-enabled Goose session:\n"
            "  arouter --engine goose --detach --thinking high --label uat-13_think-{ts} cheap 'Compute 37 * 43 step by step and explain why.'\n"
            "2) Verify at least one 💭 Thought card appears in uat-13_think-{ts}.\n"
            "3) In #General, tap '⚙️ options' -> toggle thinking OFF -> send 'Now compute 29 * 31 step by step' in uat-13_think-{ts} (verify NO 💭 card) -> toggle thinking back ON."
        ),
        expect="Initial high-thinking turn posts a 💭 Thought card; after global OFF the next turn posts only Ready with no 💭 card; toggling back ON restores the button cleanly.",
        pass_if="💭 Thought card verified when ON, suppressed when global OFF, and toggled back ON cleanly.",
    ),
    UatItem(
        slug="reply.thinking_toggle_topic",
        group="general",
        title="Per-Topic Thinking Cards Mute / Unmute Toggle",
        scope="FULL",
        tests="Verifies muting/unmuting thinking cards inside uat-13_think-{ts} suppresses 💭 Thought cards locally without affecting global settings.",
        do="In uat-13_think-{ts}, tap '⚙️ options' -> toggle thinking OFF -> send 'Compute 19 * 27 step by step' (verify NO 💭 card) -> toggle thinking back ON.",
        expect="Options button updates cleanly, suppresses 💭 card while muted, and re-enables cleanly without changing global default.",
        pass_if="Topic thinking toggle suppresses 💭 card when OFF and flips back ON cleanly.",
    ),
    UatItem(
        slug="general.show_sessions_preserves_guide",
        group="general",
        title="Guide '📋 sessions' Button Preserves Guide",
        scope="CORE",
        tests="Verifies tapping 📋 sessions opens the Active sessions panel without deleting the Guide.",
        do="In #General, tap '📋 sessions' on the Guide card.",
        expect="Active sessions panel appears listing your seeded topics (uat-07_A, uat-07_B, uat-08_grok, etc.) while the Guide remains intact.",
        pass_if="Sessions panel lists active topics and Guide card is still present.",
    ),
    UatItem(
        slug="general.picker_launch_topic",
        group="general",
        title="Guide '⚡ start' 3-Step Interactive Picker Launch (Pennies/Grok)",
        scope="CORE",
        tests="Verifies the 3-step #General picker shows progress while starting, resolves Pennies (Grok default) cleanly, cleans up picker clutter, and spawns a live forum topic.",
        do="In #General, tap '⚡ start' -> pick Pennies (Grok) -> send 'Name the 3 colors of the Spanish flag.' in the spawned topic.",
        expect="Picker edits to '⏳ Starting session...', cleans up clutter, and the new topic delivers the 3 colors cleanly.",
        pass_if="Picker launches Pennies/Grok cleanly and delivers the 3 colors.",
    ),
    UatItem(
        slug="general.grok_permission_gate",
        group="general",
        title="Guarded Grok CLI Permission Prompt & Telegram Approval Card",
        scope="FULL",
        tests="Verifies ATOOLS_GROK_PERMISSION_MODE=default propagates into detached Grok sessions, surfaces a Telegram approval card for shell execution in a fresh directory, and unblocks on allow (y).",
        do=(
            "In a second terminal, run:\n"
            "  export PATH=\"/tmp/atools-candidate-attest/bin:$PATH\" && TMPD=$(mktemp -d /tmp/uat-grok-perm-XXXXXX) && (cd \"$TMPD\" && ATOOLS_GROK_PERMISSION_MODE=default arouter --engine grok --detach --label uat-17-gperm-{ts} cheap 'Run shell command: echo grok_perm_ok > probe.txt && cat probe.txt')\n"
            "When the Telegram approval card appears, tap 'allow (y)' and confirm Grok finishes with grok_perm_ok."
        ),
        expect="Grok pauses for tool approval, Fleet posts the Telegram approval card, and tapping 'allow (y)' unblocks execution to Ready ✅ with grok_perm_ok.",
        pass_if="Approval card surfaces and unblocks Grok cleanly to Ready ✅.",
    ),
    # --- Block 4: /sessions Browser & Reopen ---
    UatItem(
        slug="sessions.pagination_and_refresh",
        group="sessions",
        title="/sessions In-Place Editing, Active<->Inactive Toggle & Pagination",
        scope="FULL",
        tests="Verifies /sessions edits a single card in place across Active, Inactive, next/prev, and refresh while preserving countdown timers and avoiding duplicate panels.",
        do="In #General, tap '📋 sessions' -> '📜 Inactive' -> 'next ➡️' -> '◀️ prev' -> '🟢 Active' -> '🔄 refresh'.",
        expect="The same /sessions card edits in place across every tap (no stacked duplicate cards), timer bar continues smoothly on view/page toggles, and '🟢 Active' switches back cleanly.",
        pass_if="Single card updates smoothly across all 5 taps with accurate page ranges.",
    ),
    UatItem(
        slug="sessions.reopen_inactive_history",
        group="sessions",
        title="Reopen Closed History Record from /sessions Inactive",
        scope="FULL",
        tests="Verifies selecting a finished/killed history item from Inactive opens a live reopened topic with recap and responds cleanly on follow-up.",
        do=(
            "1) Ensure a clean finished session exists (e.g. kill a completed topic via options -> '🛑 kill' -> '⚠️ confirm kill' or let the 15s Pattern C timer auto-confirm).\n"
            "2) In /sessions -> '📜 Inactive', tap its numbered button to reopen and check the '👤 last request' recap card.\n"
            "3) In the reopened topic, send: What was my last prompt?"
        ),
        expect="Reopened topic opens with populated '👤 last request' / '✅ last ready' recap (never empty '—'); after sending the follow-up, status transitions cleanly 🔄 Reopened -> ⏳ vibing -> ✅ ready (no misplaced 🔄 Reopened flip or bogus VPS card) and the agent accurately recalls the prior prompt.",
        pass_if="Recap card shows prior prompt, no misplaced Reopened flip occurs on follow-up, and the resumed agent recalls the prior prompt accurately.",
    ),
    UatItem(
        slug="sessions.reopen_l2_subsession",
        group="sessions",
        title="Inspect Silent -l2 Subsession via /sessions Inactive (🧩 Badge -> #General Recap)",
        scope="FULL",
        tests="Verifies an exited silent -l2 subsession appears in /sessions Inactive with a 🧩 badge and posts a read-only inspection recap in #General without opening a forum topic.",
        do="In #General, open /sessions -> '📜 Inactive' (or run /sessions uat-10_exp-L1-{ts}-L2), confirm 🧩 L2 subsession is listed, and tap its numbered button.",
        expect="No forum topic is created; a #General recap card posts showing the L2 prompt + digest and explaining that L2 pods require FILES:/TASK:/VERIFY: (start a *-L1 session for L2 delegation).",
        pass_if="L2 record is visible in Inactive and posts its read-only recap directly in #General with zero HTTP 400 errors.",
    ),
    # --- Block 5: Bidirectional Replies & Approvals ---
    UatItem(
        slug="reply.concurrent_isolated",
        group="reply",
        title="Concurrent Isolated Replies in Topic A & Topic B",
        scope="CORE",
        tests="Verifies replying in two active topics simultaneously (including resuming if one exited) keeps context and replies strictly isolated.",
        do=(
            "1) In Topic A (uat-07_A-2options-{ts}), reply: JSON\n"
            "2) Immediately in Topic B (uat-07_B-madrid-{ts}), reply: What is 2+2?"
        ),
        expect="Topic A continues with JSON context (no exit 64 native-ID error if resumed); Topic B replies 4; zero cross-talk between topics.",
        pass_if="Both replies land in their own topics accurately.",
    ),
    UatItem(
        slug="reply.approval_gate_idempotent",
        group="reply",
        title="Guarded Approval Gate (appr:) Idempotency, Notice & Reject",
        scope="CORE",
        tests="(GOOSE_MODE=approve forces Goose to pause for explicit human confirmation before executing any tool call.) Verifies approval buttons handle double-taps idempotently, post a concise Approved/Denied notice, and Reject cancels cleanly.",
        do=(
            "Spawn a guarded Goose session with approval prompts enabled:\n"
            "  GOOSE_MODE=approve arouter --engine goose --detach --label uat-20_appr-{ts} cheap 'Run rm -f /tmp/uat_nonexistent_approval_probe_{ts} and confirm.'\n"
            "When the Tool Approval card appears in Telegram, double-tap 'allow (y)' (or tap 'reject (n)' on a second probe) and verify the buttons clear + status notice posts."
        ),
        expect="Approval card renders cleanly; tapping strips buttons immediately, posts a concise '✅ Approved' or '❌ Denied' notice, and double-tap does not duplicate execution.",
        pass_if="Approval/Reject flow completes cleanly with status notice and HTTP 200 wire parity.",
    ),
    # --- Block 6: Attachments & Long Markdown Delivery ---
    UatItem(
        slug="delivery.tg_attach_explicit",
        group="delivery",
        title="Explicit .tg_attach Delivery (Ignores Plain-Text Paths)",
        scope="CORE",
        tests="Verifies explicit .tg_attach <path> directive sends only the requested file while ignoring plain-text file paths mentioned in prose.",
        do=(
            "In Topic A (uat-07_A-2options-{ts}), send:\n"
            "  Save a 3-line summary of this host's hostname (from /etc/hostname) to /tmp/uat_attach_{ts}.txt, then attach that summary file using a '.tg_attach /tmp/uat_attach_{ts}.txt' line in your reply while referencing /etc/hostname only in prose."
        ),
        expect="Telegram delivers /tmp/uat_attach_{ts}.txt as a document attachment and does NOT attach /etc/hostname.",
        pass_if="Only uat_attach_{ts}.txt arrives as a Telegram file.",
    ),
    UatItem(
        slug="delivery.tg_attach_implicit",
        group="delivery",
        title="Implicit Natural-Language File Attachment (.tg_attach Autonomy)",
        scope="FULL",
        tests="Verifies a Goose topic autonomously uses .tg_attach when asked in plain English for a file without mentioning attach or .tg_attach.",
        do=(
            "In Topic B (uat-07_B-madrid-{ts}), send a plain natural-language file request with NO mention of attach or .tg_attach:\n"
            "  I want /tmp/uat_attach_{ts}.txt"
        ),
        expect="Agent emits '.tg_attach /tmp/uat_attach_{ts}.txt' on its own and Telegram delivers the file attachment instead of pasting file contents.",
        pass_if="uat_attach_{ts}.txt arrives as a Telegram file attachment without explicitly naming attach or .tg_attach.",
    ),
    UatItem(
        slug="delivery.tg_attach_implicit_grok",
        group="delivery",
        title="Implicit Natural-Language File Attachment on Grok",
        scope="FULL",
        tests=(
            "Verifies a Grok topic emits .tg_attach from a plain file request. "
            "Separate from delivery.tg_attach_implicit, which is the Goose topic. "
            "The attach contract is a grok --rules session rule, so it must not appear as the user row in session.sqlite."
        ),
        do=(
            "In a Grok topic launched with arouter --engine grok, send a plain file request with NO mention of attach or .tg_attach:\n"
            "  I want /tmp/uat_attach_grok_{ts}.txt\n"
            "The file must already exist. Do not spell the directive in the prompt."
        ),
        expect=(
            "The Grok reply contains a standalone '.tg_attach /tmp/uat_attach_grok_{ts}.txt' line and does not paste the file body. "
            "Telegram delivers that file once. The user row stored for the turn is the request itself, not the session rule."
        ),
        pass_if=(
            "uat_attach_grok_{ts}.txt arrives as one Telegram document, the reply was not given the directive, "
            "and session.sqlite's user text for the turn does not contain the Fleet Telegram delivery rule."
        ),
    ),
    UatItem(
        slug="delivery.long_markdown_code_fences",
        group="delivery",
        title=">4,500-Char Markdown Reply with Fenced Python Code Blocks",
        scope="CORE",
        tests="Verifies fence-aware chunk_text keeps triple-backtick code blocks balanced across Telegram chunks.",
        do=(
            "In Topic A (uat-07_A-2options-{ts}), send:\n"
            "  Output a >4,500-character technical overview of async task queues with at least two fenced ```python code blocks that include 'from __future__ import annotations' and 'def __init__(self):'."
        ),
        expect="Reply splits cleanly across multiple Telegram chunks with properly formatted code blocks and intact __future__ / __init__ identifiers.",
        pass_if="Zero broken <b>future</b>/<b>init</b> tags and zero unclosed code fences across all chunks.",
    ),
    # --- Block 7: Lifecycle Controls & Retention ---
    UatItem(
        slug="lifecycle.kill_abort",
        group="lifecycle",
        title="Kill Confirmation Cancel (Pattern C: ⚠️ confirm / ✖️ cancel, 15s Auto-Confirm)",
        scope="CORE",
        tests="Verifies tapping 🛑 kill shows the unified 15s Pattern C card (⚠️ confirm kill / ✖️ cancel) and tapping ✖️ cancel aborts removal while leaving the session alive.",
        do="In Topic B (uat-07_B-madrid-{ts}), tap options -> '🛑 kill', verify the 15s confirmation bar with [⚠️ confirm kill | ✖️ cancel], then tap '✖️ cancel' before 15s expires.",
        expect="Confirmation card dismisses cleanly; session and topic remain intact (auto-confirms only if not cancelled).",
        pass_if="Topic stays open and live after tapping cancel.",
    ),
    UatItem(
        slug="lifecycle.letgo_log_resume",
        group="lifecycle",
        title="Confirmed Kill/Let-Go, #General Recap & log -> resume Chain",
        scope="CORE",
        tests="Verifies Pattern C confirmed removal deletes the topic and posts a #General recap where 📜 log downloads .md and ▶️ resume reopens cleanly with params + recap + prompt-request card.",
        do=(
            "1) On a topic (e.g. uat-07_B-madrid-{ts}), tap options -> '🛑 kill' -> '⚠️ confirm kill' (or on a finished topic tap 'let go 💨' -> '⚠️ confirm let go').\n"
            "2) In the #General recap card, tap '📜 log' and verify the .md download.\n"
            "3) Tap '▶️ resume', verify topic opens labeled 🔄 Reopened with Params -> Recap (populated last request + last ready) -> Prompt-Request card, then send 'Ping after resume'.\n"
            "4) In a terminal (with PATH=\"/tmp/atools-candidate-attest/bin:$PATH\"), attach to that same live session via `arouter attach <session>` (or `tmux attach -t <session>`), send a short prompt from tmux, and confirm it mirrors cleanly as a VPS turn and replies in Telegram."
        ),
        expect="Confirmed removal posts #General recap (with last ready); 📜 log sends .md; ▶️ resume reopens cleanly without Reopened flip or <system_reminder> VPS spam; terminal attach prompt mirrors cleanly to Telegram.",
        pass_if="All 4 steps complete cleanly with HTTP 200.",
    ),
    UatItem(
        slug="lifecycle.star_sweep_timeout_cancel",
        group="lifecycle",
        title="Inactive Sweep Pattern C Cancel Preservation (15s Auto-Confirm)",
        scope="FULL",
        tests="Verifies --one-shot --detach topics reach natural 🏁 Finished status and '🧹 remove inactive topics' -> ✖️ cancel preserves them.",
        do=(
            "1) Spawn two one-shot detached Goose topics that exit 0 naturally into 🏁 Finished (~10s):\n"
            "  arouter --engine goose --one-shot --detach --label uat-27_finA-{ts} cheap 'Reply with ONLY OK.' && \\\n"
            "  arouter --engine goose --one-shot --detach --label uat-27_finB-{ts} cheap 'Reply with ONLY OK.'\n"
            "2) Verify both topics transition cleanly to 🏁 Finished.\n"
            "3) In #General Options -> '🧹 remove inactive topics' -> tap '✖️ cancel' within 15s."
        ),
        expect="Both one-shot topics reach 🏁 Finished naturally without manual /exit; Pattern C cancel dismisses cleanly and deletes zero topics.",
        pass_if="Both topics reached natural 🏁 Finished and remained intact after tapping cancel.",
    ),
    UatItem(
        slug="lifecycle.star_and_sweep_confirm",
        group="lifecycle",
        title="Starred (keep=True) Preservation on Confirmed Inactive Sweep & Dynamic Unstar",
        scope="FULL",
        tests="Verifies confirmed remove_inactive_topics deletes unstarred finished topics, preserves starred ones, and deletes after unstarring.",
        do=(
            "1) Star one finished topic ('star ⭐️'), leave another finished topic unstarred.\n"
            "2) In #General Options -> '🧹 remove inactive topics' -> tap Confirm within 15s.\n"
            "3) Tap 'unstar ☆' on the surviving topic and run confirmed '🧹 remove inactive topics' again."
        ),
        expect="First confirmed sweep removes the unstarred topic while preserving the starred topic; second sweep removes the now-unstarred topic.",
        pass_if="Star preserves and unstar allows removal cleanly.",
    ),
    # --- Block 8: Quota & Final Cleanup ---
    UatItem(
        slug="cleanup.quota_gate_optional",
        group="cleanup",
        title="Manual Quota / Spend-Cap Gate (Skippable via [s])",
        scope="OPT-SKIP",
        tests="Optional verification of provider spend-cap/quota failure surfacing (press [s] to skip during standard release runs).",
        do=(
            "Press [s] to skip unless actively testing spend caps. If testing:\n"
            "  Run `arouter --one-shot --model google:gemini-3.8-flash 'ping'` with a deliberately quota-exhausted key or low spend cap and inspect CLI + Telegram error cards."
        ),
        expect="Quota/HTTP 429 error surfaces clearly without silent hang or daemon traceback.",
        pass_if="Quota error surfaced cleanly when tested.",
    ),
    UatItem(
        slug="cleanup.remove_all_cancel_timeout",
        group="cleanup",
        title="Pattern C '🗑 remove all topics' — Cancel Preserves All Topics",
        scope="FULL",
        tests="Verifies '🗑 remove all topics' uses Pattern C (15s auto-confirm) and tapping ✖️ cancel aborts without deleting any topic.",
        do="In #General, tap '⚙️ options' -> '🗑 remove all topics' -> tap '✖️ cancel' within 15s.",
        expect="Confirmation dismisses cleanly without deleting any active, idle, or starred topic.",
        pass_if="Zero topics are deleted on cancel.",
    ),
    UatItem(
        slug="cleanup.remove_all_confirm",
        group="cleanup",
        title="Pattern C '🗑 remove all topics' — Confirm / Timeout Full Wipe",
        scope="FULL",
        tests="Verifies confirming (or letting the 15s timer expire on) '🗑 remove all topics' wipes remaining test topics cleanly and posts a summary in #General.",
        do="In #General, tap '⚙️ options' -> '🗑 remove all topics' -> tap '⚠️ confirm remove all' (or let the 15s Pattern C timer auto-confirm).",
        expect="All remaining session topics are deleted cleanly and a summary card posts in #General with zero HTTP 400 errors.",
        pass_if="All topics deleted, tap /sessions shows zero active sessions remaining (removed topics had their live tmux sessions killed), and All test topics wiped cleanly and summary card delivered with HTTP 200 wire parity.",
    ),
    UatItem(
        slug="general.clear_and_guide",
        group="cleanup",
        title="#General /clear Sweep & Reposted Guide Card",
        scope="CORE",
        tests="Verifies /clear sweeps accumulated bot recaps/summaries in #General and reposts the #General Guide cleanly.",
        do="In Telegram #General (now containing recaps/summary clutter from earlier steps), send /clear.",
        expect="Tracked bot clutter is swept cleanly and #General Guide is reposted at the bottom.",
        pass_if="Clutter cleared and Guide card is visible in #General with its 4 action buttons.",
    ),
]
CATALOGUE_BY_SLUG: Dict[str, UatItem] = {item.slug: item for item in CATALOGUE}
SKIPPABLE_SLUGS = frozenset(item.slug for item in CATALOGUE if item.scope == "OPT-SKIP")


def ordered_catalogue() -> List[UatItem]:
    rank = {g: i for i, g in enumerate(GROUPS_ORDER)}
    return sorted(CATALOGUE, key=lambda it: (rank.get(it.group, 999), CATALOGUE.index(it)))


def parse_only_selection(raw_only: str) -> List[str]:
    """Parse --only spec accepting group names, slugs, 'core', or 1-based display indices/ranges."""
    items = ordered_catalogue()
    text = (raw_only or "").strip()
    if not text:
        return [it.slug for it in items]
    if text.lower() == "core":
        return [it.slug for it in items if it.scope == "CORE"]
    selected: List[str] = []
    seen = set()
    for part in text.split(","):
        tok = part.strip()
        if not tok:
            continue
        low = tok.lower()
        if low == "core":
            matches = [it.slug for it in items if it.scope == "CORE"]
        elif low in GROUP_TITLES:
            matches = [it.slug for it in items if it.group == low]
        elif tok in CATALOGUE_BY_SLUG:
            matches = [tok]
        elif "-" in tok and all(p.strip().isdigit() for p in tok.split("-", 1)):
            a_s, b_s = tok.split("-", 1)
            a, b = int(a_s), int(b_s)
            if a < 1 or b < a or b > len(items):
                raise ValueError(f"Invalid --only range '{tok}' (valid 1..{len(items)})")
            matches = [items[i - 1].slug for i in range(a, b + 1)]
        elif tok.isdigit():
            idx = int(tok)
            if idx < 1 or idx > len(items):
                raise ValueError(f"Invalid --only index '{tok}' (valid 1..{len(items)})")
            matches = [items[idx - 1].slug]
        else:
            raise ValueError(
                f"Unknown --only selector '{tok}'. Use group ({','.join(GROUPS_ORDER)}), slug, 'core', or 1..{len(items)}."
            )
        for slug in matches:
            if slug not in seen:
                seen.add(slug)
                selected.append(slug)
    if not selected:
        raise ValueError("Empty --only selection")
    return selected


def _load_dotenv_keys() -> Dict[str, str]:
    vals: Dict[str, str] = {}
    env_p = Path("/root/.env")
    if env_p.is_file():
        for raw in env_p.read_text(encoding="utf-8", errors="replace").splitlines():
            ln = raw.strip()
            if not ln or ln.startswith("#") or "=" not in ln:
                continue
            k, v = ln.split("=", 1)
            k = k.strip()
            v = v.strip().strip("\"'")
            if k and v:
                vals[k] = v
    for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "NVIDIA_API_KEY", "XAI_API_KEY"):
        if os.environ.get(k):
            vals[k] = os.environ[k]
    return vals


def _http_probe(url: str, headers: Dict[str, str], timeout_s: float = 8.0) -> tuple[str, str, int]:
    t0 = time.monotonic()
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            ms = int((time.monotonic() - t0) * 1000)
            code = getattr(resp, "status", 200)
            return ("PASS" if 200 <= code < 300 else "WARN"), ("✓ API reachable" if 200 <= code < 300 else f"HTTP {code}"), ms
    except urllib.error.HTTPError as exc:
        ms = int((time.monotonic() - t0) * 1000)
        if exc.code in (401, 403):
            return "FAIL", f"HTTP {exc.code} (auth/credits rejected)", ms
        if exc.code == 429:
            return "WARN", "HTTP 429 (rate limited / quota)", ms
        return "FAIL", f"HTTP {exc.code}", ms
    except Exception as exc:
        ms = int((time.monotonic() - t0) * 1000)
        return "FAIL", f"network error: {str(exc)[:80]}", ms


_HTTPS = "https"


def run_provider_readiness_probe(repo_root: Path | None = None) -> List[Dict[str, Any]]:
    """Generalized fast (<15s) readiness check across active configured routes (Gemini, NVIDIA NIM, Grok CLI)."""
    keys = _load_dotenv_keys()
    results: List[Dict[str, Any]] = []

    # 1. Gemini (via Goose)
    gem_key = keys.get("GEMINI_API_KEY") or keys.get("GOOGLE_API_KEY") or ""
    if not gem_key:
        results.append({"provider": "gemini (goose)", "status": "FAIL", "latency_ms": 0, "detail": "GEMINI_API_KEY not set"})
    else:
        st, det, ms = _http_probe(
            f"{_HTTPS}://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash?key={gem_key}",
            headers={"Accept": "application/json"},
        )
        results.append({"provider": "gemini (goose)", "status": st, "latency_ms": ms, "detail": det})

    # 2. NVIDIA NIM (via Goose)
    nim_key = keys.get("NVIDIA_API_KEY") or ""
    if not nim_key:
        results.append({"provider": "nvidia (goose)", "status": "FAIL", "latency_ms": 0, "detail": "NVIDIA_API_KEY not set"})
    else:
        st, det, ms = _http_probe(
            f"{_HTTPS}://integrate.api.nvidia.com/v1/models",
            headers={"Authorization": f"Bearer {nim_key}", "Accept": "application/json"},
        )
        results.append({"provider": "nvidia (goose)", "status": st, "latency_ms": ms, "detail": det})

    # 3. Grok CLI
    t0 = time.monotonic()
    grok_bin = os.environ.get("ATOOLS_GROK_BIN") or (
        "/root/.grok/bin/agent-host" if Path("/root/.grok/bin/agent-host").is_file() else (shutil.which("grok") or "")
    )
    if not grok_bin or not Path(grok_bin).is_file():
        results.append({"provider": "grok (cli)", "status": "FAIL", "latency_ms": 0, "detail": "grok binary not found"})
    elif keys.get("XAI_API_KEY"):
        ms = int((time.monotonic() - t0) * 1000)
        results.append({"provider": "grok (cli)", "status": "PASS", "latency_ms": ms, "detail": "XAI_API_KEY configured"})
    else:
        try:
            proc = subprocess.run(
                [grok_bin, "whoami"],
                capture_output=True,
                text=True,
                timeout=6,
                check=False,
            )
            ms = int((time.monotonic() - t0) * 1000)
            out = (proc.stdout + " " + proc.stderr).strip()
            low = out.lower()
            if proc.returncode == 0 and out and "not logged in" not in low and "not authenticated" not in low and "sign in" not in low:
                results.append({"provider": "grok (cli)", "status": "PASS", "latency_ms": ms, "detail": out.splitlines()[0][:80]})
            else:
                detail = out.splitlines()[0][:80] if out else f"rc={proc.returncode}"
                results.append({"provider": "grok (cli)", "status": "FAIL", "latency_ms": ms, "detail": f"unauthenticated ({detail})"})
        except Exception as exc:
            ms = int((time.monotonic() - t0) * 1000)
            results.append({"provider": "grok (cli)", "status": "FAIL", "latency_ms": ms, "detail": str(exc)[:80]})

    return results
