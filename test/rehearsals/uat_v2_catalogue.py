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
UAT_PLAN_VERSION = "uat-v2.0-slug26"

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

    def render_for_terminal(self, idx: int, total: int, ts_token: str, width: int = 96) -> str:
        tag = f"[{self.scope}]"
        header = f"=== [{idx}/{total}] {self.slug}  {tag} — {self.title} ==="
        do_txt = self.do.replace("{ts}", ts_token)
        exp_txt = self.expect.replace("{ts}", ts_token)
        pass_txt = self.pass_if.replace("{ts}", ts_token)

        def _fmt(prefix: str, body: str) -> str:
            indent = " " * len(prefix)
            lines = body.splitlines()
            out_lines: List[str] = []
            for i, ln in enumerate(lines):
                p = prefix if i == 0 else indent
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
            header,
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
    # --- Block 1: CLI Config, Tiers & Direct Runs ---
    UatItem(
        slug="cli.tiers_general_and_engine",
        group="cli",
        title="General & Engine-Scoped Tier Switching (--show / --set)",
        scope="CORE",
        tests="Verifies arouter --show displays the active engine header and --set updates default and --engine-scoped tiers cleanly without bleed.",
        do=(
            "In your second terminal, first point PATH to the candidate build, then run:\n"
            "  export PATH=\"/tmp/atools-candidate-attest/bin:$PATH\"\n"
            "  arouter --show\n"
            "  arouter --engine grok --show\n"
            "  arouter --set cheap google:gemini-3.8-flash\n"
            "  arouter --engine grok --set cheap grok-4.7-low\n"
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
        do="Run: arouter --single-shot cheap 'Write a 2-line haiku about Barcelona.'",
        expect="Returns a 2-line haiku promptly (typically under 30s) and exits 0 cleanly.",
        pass_if="Haiku printed without hanging or error; exit code 0.",
    ),
    UatItem(
        slug="cli.single_shot_thinking",
        group="cli",
        title="Direct CLI --thinking Flag on Valid Model",
        scope="CORE",
        tests="Verifies --thinking level is accepted and forwarded cleanly.",
        do="Run: arouter --single-shot --thinking low cheap 'Reply with ONLY the word PONG.'",
        expect="Returns PONG cleanly with no flag rejection or provider error.",
        pass_if="Output contains PONG and exits 0.",
    ),
    UatItem(
        slug="cli.invalid_model_failfast",
        group="cli",
        title="Invalid --model Fail-Fast Hint",
        scope="CORE",
        tests="Verifies unknown model specs fail fast with an actionable error.",
        do="Run: arouter --single-shot --model nonexistent:foo 'hi'",
        expect="Fails quickly (<5s) with a clear error/hint rather than hanging.",
        pass_if="Non-zero exit with readable error message.",
    ),
    UatItem(
        slug="cli.grok_single_shot",
        group="cli",
        title="Grok CLI Native Single-Shot & Init Model Capture",
        scope="CORE",
        tests="Verifies engines/grok.sh runs natively via agent-host and records true model from stream-json init.",
        do="Run: arouter --engine grok --single-shot cheap 'Reply with ONLY GROK_OK.'",
        expect="Returns GROK_OK quickly without falling back to legacy cursor-agent paths.",
        pass_if="Output contains GROK_OK and exits 0.",
    ),
    UatItem(
        slug="cli.duplicate_label_guard",
        group="cli",
        title="Unique Label Guard (Duplicate --label Rejection)",
        scope="FULL",
        tests="Verifies launching a second session with an already-active --label is rejected cleanly.",
        do=(
            "Run twice with the same label:\n"
            "  arouter --engine goose --detach --label uatDup-{ts} cheap 'Count slowly from 1 to 20.'\n"
            "  arouter --engine goose --detach --label uatDup-{ts} cheap 'Duplicate check'"
        ),
        expect="First command launches uatDup-{ts}; second command fails fast explaining that label uatDup-{ts} already exists.",
        pass_if="Second command rejects the duplicate label without clobbering the first session.",
    ),
    # --- Block 2: Seed Topics (Terminal Spawn) ---
    UatItem(
        slug="seed.clarifying_and_short",
        group="seed",
        title="Seed Topic A (Clarifying Question) & Topic B (Short Answer)",
        scope="CORE",
        tests="Spawns two concurrent Goose cheap topics from terminal so later blocks have live topics ready.",
        do=(
            "Run both commands:\n"
            "  arouter --engine goose --detach --label uatA-{ts} cheap 'Before doing anything, ask me one clarifying question with 2 options (JSON or YAML).'\n"
            "  arouter --engine goose --detach --label uatB-{ts} cheap 'Reply with the capital of Spain.'"
        ),
        expect="Two Telegram forum topics (uatA-{ts} and uatB-{ts}) open and deliver Ready cards promptly.",
        pass_if="Topic A asks JSON/YAML question; Topic B answers Madrid; no premature boot-banner Ready card.",
    ),
    UatItem(
        slug="seed.grok_topic",
        group="seed",
        title="Seed Interactive Grok CLI Forum Topic",
        scope="CORE",
        tests="Verifies detached Grok CLI session spawns a live Telegram forum topic and delivers Ready card.",
        do="Run: arouter --engine grok --detach --label uatGrok-{ts} cheap 'Reply with one short sentence confirming Grok CLI is live.'",
        expect="Forum topic uatGrok-{ts} opens in Telegram and posts a Ready reply.",
        pass_if="Topic uatGrok-{ts} reaches Ready cleanly.",
    ),
    UatItem(
        slug="seed.turns_cap",
        group="seed",
        title="Seed --turns 1 Topic (Turn-Cap Approval Card)",
        scope="FULL",
        tests="Verifies --turns 1 pauses after 1 tool batch and sends the Max-Turns approval card to Telegram.",
        do="Run: arouter --engine goose --detach --label uatTurns-{ts} --turns 1 cheap 'Inspect /etc/os-release and summarize it in 3 steps.'",
        expect="Topic uatTurns-{ts} pauses at 1-Turn Cap Reached with [Continue (Yes)], [Debrief], [Kill], [log], [live] buttons.",
        pass_if="Approval card arrives in Telegram; tapping Continue (Yes) completes the 3-step summary.",
    ),
    UatItem(
        slug="seed.l1_to_l2_delegation",
        group="seed",
        title="L1->L2 Natural Delegation & Silent Subsession Delivery",
        scope="CORE",
        tests="Verifies an L1 session delegates a scoped sub-task to a silent L2 worker without spamming a second topic.",
        do=(
            "Run:\n"
            "  arouter --engine goose --detach --label uatL1-{ts} balanced 'Act as L1 coordinator. Delegate an isolated L2 sub-task (using arouter --detach --label uatL1-{ts}-l2 cheap) to compute 6*7, write 42 to /tmp/uat_l2_{ts}.txt, wait for completion, verify the file contains 42, and report the final result.'"
        ),
        expect="L1 topic uatL1-{ts} opens; L2 worker runs silently (no separate forum topic auto-opened); L1 reports verified result 42.",
        pass_if="/tmp/uat_l2_{ts}.txt contains 42, L1 delivers Ready summary, and no unsolicited L2 topic appeared.",
    ),
    UatItem(
        slug="seed.daemon_restart_midflight",
        group="seed",
        title="Live Daemon Restart Mid-Flight (arouter-fleet.service)",
        scope="FULL",
        tests="Verifies restarting arouter-fleet.service during an active turn does not lose the reply or traceback.",
        do=(
            "1) Run: arouter --engine goose --detach --label uatRestart-{ts} cheap 'Write a detailed 15-line numbered explanation of how TCP handshakes work.'\n"
            "2) ~5 seconds later, run: systemctl --user restart arouter-fleet.service"
        ),
        expect="Daemon restarts cleanly and still delivers the completed 15-line explanation to uatRestart-{ts}.",
        pass_if="Reply delivered intact after restart with zero Python tracebacks in daemon log.",
    ),
    # --- Block 3: #General Onboarding & Picker ---
    UatItem(
        slug="general.clear_and_guide",
        group="general",
        title="#General /clear Sweep & Reposted Guide Card",
        scope="CORE",
        tests="Verifies /clear sweeps recent tracked bot clutter in #General and reposts the #General Guide.",
        do="In Telegram #General, send /clear.",
        expect="Recent bot messages are cleared cleanly and #General Guide is reposted at the bottom.",
        pass_if="Guide card is visible in #General with its 4 action buttons.",
    ),
    UatItem(
        slug="general.show_sessions_preserves_guide",
        group="general",
        title="Guide '📋 sessions' Button Preserves Guide",
        scope="CORE",
        tests="Verifies tapping 📋 sessions opens the Active sessions panel without deleting the Guide.",
        do="In #General, tap '📋 sessions' on the Guide card.",
        expect="Active sessions panel appears listing your seeded topics (uatA, uatB, uatGrok, etc.) while the Guide remains intact.",
        pass_if="Sessions panel lists active topics and Guide card is still present.",
    ),
    UatItem(
        slug="general.picker_launch_topic",
        group="general",
        title="Guide '⚡ start' 3-Step Interactive Picker Launch",
        scope="CORE",
        tests="Verifies the 3-step #General picker cleans up after itself and spawns a live forum topic.",
        do="In #General, tap '⚡ start' -> pick Engine (Goose) -> pick Tier (cheap) -> send 'Name 3 colors of the Spanish flag.'",
        expect="Picker messages clean up and a new forum topic opens with Params + Ready answer.",
        pass_if="New topic delivers the 3 colors cleanly and picker clutter is removed.",
    ),
    # --- Block 4: /sessions Browser & Reopen ---
    UatItem(
        slug="sessions.pagination_and_refresh",
        group="sessions",
        title="/sessions Inactive Pagination & Refresh (No Duplicates)",
        scope="FULL",
        tests="Verifies Inactive history paging (next/prev) and refresh update cleanly without duplicate panels.",
        do="In #General, tap '📋 sessions' -> '📜 Inactive' -> tap 'next ➡️' -> tap '◀️ prev' -> tap '🔄 refresh'.",
        expect="Panel updates cleanly across pages with accurate range counters and no duplicate panel stacking.",
        pass_if="Pagination and refresh work smoothly with a single panel at a time.",
    ),
    UatItem(
        slug="sessions.reopen_inactive_history",
        group="sessions",
        title="Reopen Closed History Record from /sessions Inactive",
        scope="FULL",
        tests="Verifies selecting a closed history item opens a live reopened topic (not a dead shortcut).",
        do="In /sessions -> '📜 Inactive', tap a numbered button for a recent finished session.",
        expect="A live reopened forum topic opens with last-request / last-ready recap and clickable deep link.",
        pass_if="Reopened topic opens cleanly in Telegram with recap card.",
    ),
    UatItem(
        slug="sessions.reopen_l2_subsession",
        group="sessions",
        title="Manual Attach to Silent -l2 Subsession via /sessions",
        scope="FULL",
        tests="Verifies a silent -l2 subsession can be manually opened on demand from /sessions.",
        do="In #General, run /sessions uatL1-{ts}-l2 (or select it in /sessions) and open it.",
        expect="Dedicated forum topic opens for the -l2 worker showing its history/recap.",
        pass_if="-l2 topic opens cleanly on manual selection.",
    ),
    # --- Block 5: Bidirectional Replies & Approvals ---
    UatItem(
        slug="reply.concurrent_isolated",
        group="reply",
        title="Concurrent Isolated Replies in Topic A & Topic B",
        scope="CORE",
        tests="Verifies replying in two active topics simultaneously keeps context and replies strictly isolated.",
        do=(
            "1) In Topic A (uatA-{ts}), reply: JSON\n"
            "2) Immediately in Topic B (uatB-{ts}), reply: What is 2+2?"
        ),
        expect="Topic A continues with JSON context; Topic B replies 4; zero cross-talk between topics.",
        pass_if="Both replies land in their own topics accurately.",
    ),
    UatItem(
        slug="reply.approval_gate_idempotent",
        group="reply",
        title="Guarded Approval Gate (appr:) Idempotency & Reject",
        scope="CORE",
        tests="Verifies approval buttons handle double-taps idempotently and Reject cancels cleanly.",
        do="In Topic uatGrok-{ts} (or an interactive CLI topic), send a prompt requiring approval (e.g. run a shell command), then test Approve (double-tap) or Reject.",
        expect="Approval card renders cleanly; double-tap does not duplicate execution; Reject cancels safely.",
        pass_if="Approval/Reject flow completes cleanly with HTTP 200 wire parity.",
    ),
    # --- Block 6: Attachments & Long Markdown Delivery ---
    UatItem(
        slug="delivery.tg_attach_explicit",
        group="delivery",
        title="Explicit .tg_attach Delivery (Ignores Plain-Text Paths)",
        scope="CORE",
        tests="Verifies explicit .tg_attach <path> directive sends the requested file while ignoring prose paths like /etc/hostname.",
        do=(
            "In Topic A (uatA-{ts}), send:\n"
            "  Write a 3-line summary to /tmp/uat_attach_{ts}.txt, include a line '.tg_attach /tmp/uat_attach_{ts}.txt' in your reply, and mention /etc/hostname in plain text (do not attach /etc/hostname)."
        ),
        expect="Telegram delivers /tmp/uat_attach_{ts}.txt as a document attachment and does NOT attach /etc/hostname.",
        pass_if="Only uat_attach_{ts}.txt arrives as a Telegram file.",
    ),
    UatItem(
        slug="delivery.long_markdown_code_fences",
        group="delivery",
        title=">4,500-Char Markdown Reply with Fenced Python Code Blocks",
        scope="CORE",
        tests="Verifies fence-aware chunk_text keeps triple-backtick code blocks balanced across Telegram chunks.",
        do=(
            "In Topic A (uatA-{ts}), send:\n"
            "  Output a >4,500-character technical overview of async task queues with at least two fenced ```python code blocks that include 'from __future__ import annotations' and 'def __init__(self):'."
        ),
        expect="Reply splits cleanly across multiple Telegram chunks with properly formatted code blocks and intact __future__ / __init__ identifiers.",
        pass_if="Zero broken <b>future</b>/<b>init</b> tags and zero unclosed code fences across all chunks.",
    ),
    # --- Block 7: Lifecycle Controls & Retention ---
    UatItem(
        slug="lifecycle.kill_abort",
        group="lifecycle",
        title="Kill Countdown '✋ abort' Button (No Spurious Resumed Card)",
        scope="CORE",
        tests="Verifies tapping 🛑 kill starts a countdown with '✋ abort' and aborting cancels removal without posting a Resumed card.",
        do="In Topic B (uatB-{ts}), tap options -> '🛑 kill', then tap '✋ abort' during the 10s countdown.",
        expect="Countdown cancels cleanly and posts an Aborted notice (no spurious 'Resumed' card).",
        pass_if="Topic stays open, countdown stops, and no 'Resumed' card is sent.",
    ),
    UatItem(
        slug="lifecycle.letgo_log_resume",
        group="lifecycle",
        title="let go Countdown, Abort, #General Recap & log -> resume Chain",
        scope="CORE",
        tests="Verifies let go abort + completion, #General recap card with log download, and resume reopen.",
        do=(
            "1) On a finished topic, tap 'let go 💨' -> tap '✋ abort'.\n"
            "2) Tap 'let go 💨' again and let the 10s countdown finish.\n"
            "3) In #General recap card, tap '📜 log', then tap '▶️ resume'."
        ),
        expect="First let go aborts cleanly; second deletes topic and posts #General recap; 📜 log sends .md; ▶️ resume reopens topic.",
        pass_if="All 4 steps complete cleanly with HTTP 200.",
    ),
    UatItem(
        slug="lifecycle.star_and_sweep",
        group="lifecycle",
        title="Starred (keep=True) Preservation on Inactive Sweep & Dynamic Unstar",
        scope="FULL",
        tests="Verifies starred topics survive remove_inactive_topics and are removed once unstarred.",
        do=(
            "1) Star one finished topic ('star ⭐️'), leave another finished topic unstarred.\n"
            "2) In #General Options -> '🧹 remove inactive topics' -> confirm.\n"
            "3) Tap 'unstar ☆' on the surviving topic and run '🧹 remove inactive topics' again."
        ),
        expect="First sweep removes unstarred topic while keeping starred topic; second sweep removes the now-unstarred topic.",
        pass_if="Star preserves and unstar allows removal cleanly.",
    ),
    # --- Block 8: Quota & Final Cleanup ---
    UatItem(
        slug="cleanup.quota_gate_optional",
        group="cleanup",
        title="Manual Quota / Spend-Cap Gate (Skippable via [s])",
        scope="OPT-SKIP",
        tests="Optional manual verification of provider spend-cap/quota guardrails (press [s] to skip).",
        do="Press [s] to skip unless actively testing spend caps.",
        expect="Skipped cleanly without failing release gate.",
        pass_if="Skipped via [s] or verified when testing spend caps.",
    ),
    UatItem(
        slug="cleanup.remove_all_topics_two_step",
        group="cleanup",
        title="Two-Step '🗑 remove all topics' (Cancel/Timeout + Confirm)",
        scope="FULL",
        tests="Verifies 15s Options TTL auto-cancels safely if ignored/cancelled, and Confirm removes all topics cleanly.",
        do=(
            "1) In #General, tap '⚙️ options' -> '🗑 remove all topics' -> tap '✖️ cancel' (or let the 15s timer expire).\n"
            "2) Repeat and tap '⚠️ confirm remove all' within 15s."
        ),
        expect="Step 1 preserves all topics; Step 2 deletes all remaining session topics and posts summary in #General.",
        pass_if="Cancel/timeout is non-destructive and Confirm wipes all test topics cleanly.",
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
