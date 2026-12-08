#!/usr/bin/env python3
"""Standalone interactive CLI for Human-in-the-Loop Live UAT (Journeys 1-12).

Run directly in a terminal (outside abash). Deterministic mechanics (legacy R1-R10, R18/R30 429
backoff, R27 partial delete, R33 role defaults, R44 taxonomy AST) live in pytest. Layer 2 live
multi-engine ping runs via abench smoke. This CLI covers strictly human-initiated, content-delivery,
and confirmation journeys, emitting PLAYBOOK_ATTESTATION_REPORT.md.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

UAT_PLAN_VERSION = "uat-v1.0-int12"
CORE_IDS: Tuple[int, ...] = (1, 2, 3, 4, 5)
SKIPPABLE_RELEASE_IDS: Tuple[int, ...] = (11,)

PLAYBOOK_ITEMS: List[Dict[str, Any]] = [
    {
        "num": 1,
        "id": "1",
        "core": True,
        "skippable": False,
        "suite": "Telegram Core",
        "title": "#General /clear, Pinned Guide & Interactive Picker Launch",
        "why": "Verifies operator onboarding in #General: /clear pins the Fleet Guide, non-destructive buttons preserve the pin, and the 3-step picker launches a live topic.",
        "action": "In Telegram #General, send `/clear`. Tap `📋 show sessions` on the pinned `🧭 Fleet Guide`, then tap `⚡ new session` -> pick Engine -> pick Tier -> send a colorful trivia prompt in #General.",
        "expected": "`/clear` sweeps old #General clutter and pins the Guide card; `📋 show sessions` does NOT delete the pinned Guide; completing the 3-step prompt cleans up picker messages and spawns a dedicated forum topic.",
        "check": "Pinned Guide remains intact in #General; new forum topic opens with Params + Ready answer and HTTP 200 wire parity.",
    },
    {
        "num": 2,
        "id": "2",
        "core": True,
        "skippable": False,
        "suite": "Telegram Core",
        "title": "End-to-End L0->L1->L2 Lifecycle & Silent Subsession Delivery",
        "why": "Verifies multi-tier orchestration where L1 coordinates a child L2 worker silently and delivers the synthesized result back to the operator's L1 topic.",
        "action": "Spawn an L1 task that delegates to one L2 worker: `arouter --detach --label uat2-l1 balanced 'Spawn one L2 cheap pod to compute 6*7, wait for its digest, and report the result.'`",
        "expected": "L1 opens/updates its dedicated Telegram topic and `afleet` tracks it; child `*-l2` runs silently with zero stray Telegram topics; L1 delivers the final `42` answer card.",
        "check": "L1 topic receives start + final completion card (`42`); zero `*-l2` forum topics appear; `meta.json` records `parent_id` lineage.",
    },
    {
        "num": 3,
        "id": "3",
        "core": True,
        "skippable": False,
        "suite": "Telegram Core",
        "title": "Human-in-the-Loop Feedback, Approval Gate (appr:) & Concurrent Replies",
        "why": "Verifies operator confirmation gates (Approve, Reject, duplicate/stale tap idempotency) and isolated bidirectional replies across two active topics.",
        "action": "1) Trigger a clarifying question in Topic A and reply while also replying to a separate Topic B. 2) Trigger a guarded `appr:` action: tap Approve once, then immediately tap Approve a second time; trigger another `appr:` and tap Reject.",
        "expected": "Replies in Topic A and Topic B stay strictly isolated; first Approve executes once while the duplicate/stale tap safely no-ops without re-running; Reject halts cleanly with zero side effects.",
        "check": "Zero cross-topic message bleed; `appr:` executes at most once on double-tap; Reject halts action cleanly.",
    },
    {
        "num": 4,
        "id": "4",
        "core": True,
        "skippable": False,
        "suite": "Telegram Core",
        "title": "let go Countdown, abort, General Recap & Purged log: -> resume Chain",
        "why": "Verifies reversible topic teardown (`let go` + `abort`) and post-purge recovery from #General (`log:` without topic recreation, followed by `resume` into `Reopened`).",
        "action": "In a completed topic, tap `options` -> `let go 💨`, then tap `✋ abort` within 8s. Tap `let go 💨` again and let the 8s countdown finish. On the #General recap card, tap `📜 log`, then tap `▶️ resume`.",
        "expected": "`✋ abort` cancels teardown; second `let go 💨` deletes the forum topic and posts a 2-line #General recap; `📜 log` delivers the `.md` file directly in #General (zero topic creation); `▶️ resume` opens the topic in `🔄 Reopened` status with zero TUI spinner garbage.",
        "check": "Abort works; #General recap renders cleanly; `📜 log` stays in #General; `▶️ resume` posts `▶️ Resumed` shortcut and clean `🔄 Reopened` recap.",
    },
    {
        "num": 5,
        "id": "5",
        "core": True,
        "skippable": False,
        "suite": "CLI Core",
        "title": "Direct CLI Ergonomics: Single-Shot, Custom --model, Tiers & --thinking",
        "why": "Verifies direct terminal UX outside Telegram: single-shot output hygiene, explicit `--model` & `--thinking` delivery, tier switching, invalid-model fail-fast, and Ctrl+C teardown.",
        "action": "Run in terminal: 1) `arouter --single-shot cheap 'Write a 2-line haiku about Barcelona.'` 2) `arouter --single-shot --model <verified_model> --thinking low balanced 'Reply PONG.'` 3) `arouter --single-shot --model nonexistent-model-xyz cheap 'hi'` 4) Start a streaming CLI run and press `Ctrl+C` mid-turn.",
        "expected": "1 & 2 stream/print clean stdout and exit 0 using the requested tier/model/thinking level (no silent default fallback); 3 exits non-zero immediately with actionable candidate hints on stderr; 4 exits cleanly on SIGINT without orphan engine processes or broken TTY echo.",
        "check": "Exit codes (0 vs non-zero), target model/thinking honored in `meta.json`, actionable error on bad model, and clean TTY after `Ctrl+C`.",
    },
    {
        "num": 6,
        "id": "6",
        "core": False,
        "skippable": False,
        "suite": "Sessions & Subsessions",
        "title": "Two-Panel /sessions, Pagination/Refresh & Manual -l2 Subsession Reopen",
        "why": "Verifies session discovery UX: History + Active split panels, delete-before-regenerate pagination, and on-demand operator attach to a normally silent `-l2` subsession.",
        "action": "While an L1 + `-l2` subsession exist, run `/sessions` in #General. Tap `next`/`refresh` on the panels, reopen a closed history item, and tap the active `-l2` entry to manually attach.",
        "expected": "`/sessions` renders History and Active panels cleanly, deletes old panel messages before posting refreshed pages, reopens closed sessions with `▶️ Resumed`, and opens a dedicated bidirectional topic for the selected `-l2` (`manual_attach=True`).",
        "check": "Zero duplicate lingering `/sessions` panels during pagination; manual `-l2` pick opens a working forum topic.",
    },
    {
        "num": 7,
        "id": "7",
        "core": False,
        "skippable": False,
        "suite": "Topic Retention",
        "title": "Starred (keep=True) Preservation on Sweeps & Dynamic unstar",
        "why": "Verifies operator retention control: starring protects an idle/timed-out topic from `/remove_inactive_topics`, and unstarring immediately restores sweep eligibility.",
        "action": "In a finished topic, tap `star ⭐️` (or via `options`). Run `/remove_inactive_topics` in #General. Then open `options` in the starred topic, tap `unstar ☆`, and run `/remove_inactive_topics` again.",
        "expected": "Starring posts ``⭐ `<label>` won't be removed`` and flips options to `unstar ☆`; first `/remove_inactive_topics` skips the starred topic; unstarring posts ``☆ `<label>` is subject to timed removal`` and second sweep removes it cleanly.",
        "check": "Starred topic survives sweep intact; dynamic `unstar ☆` toggles cleanly and allows removal on subsequent sweep.",
    },
    {
        "num": 8,
        "id": "8",
        "core": False,
        "skippable": False,
        "suite": "Content Delivery",
        "title": "Explicit .tg_attach Delivery & >4096-Char Markdown Boundary Rendering",
        "why": "Verifies file delivery security/UX and Telegram's 4096-char message split boundary with fenced code blocks.",
        "action": "Prompt a session to: 1) stage one explicit `.tg_attach` report file while also mentioning `/etc/hostname` in prose, and 2) emit a >4,500-character response containing fenced code blocks and inline backticks.",
        "expected": "Telegram delivers `sendDocument` ONLY for the explicit `.tg_attach` artifact (ignoring prose file mentions) and splits the >4,500-char Markdown cleanly across 2+ messages with balanced code fences and zero HTTP 400 parse failures.",
        "check": "Exact 1 `sendDocument` received with intact content; multi-part long response renders formatted Markdown with zero dropped chunks or buttons.",
    },
    {
        "num": 9,
        "id": "9",
        "core": False,
        "skippable": False,
        "suite": "Lifecycle Controls",
        "title": "Turn-Cap / Watchdog Timeout Card & Kill Countdown Ergonomics",
        "why": "Verifies operator-visible notification and teardown controls when an agent hits ATOOLS_MAX_TURNS or watchdog timeout, plus manual `kill:` countdown.",
        "action": "Launch a multi-step prompt capped at `--turns 1` (or `--timeout 15s`), observe the pause/timeout card in Telegram, then trigger `kill:` from `options` on an active/paused topic.",
        "expected": "Turn-cap / timeout posts an accurate status card (and preserves `⭐️ starred` if starred, never overwriting with Hijacked); `kill:` displays the 8s countdown bar, reaps the session/topic, and posts `removed after killed 🛑` in #General.",
        "check": "Clean timeout/turn-cap card delivered; 0 orphan processes; `kill:` countdown animates and posts standardized #General recap.",
    },
    {
        "num": 10,
        "id": "10",
        "core": False,
        "skippable": False,
        "suite": "Daemon Resilience",
        "title": "Live Daemon Restart Mid-Flight (systemctl --user restart arouter-fleet.service)",
        "why": "Verifies that restarting the Fleet daemon while an agent turn is running neither double-launches work nor strands the operator without the final completion card.",
        "action": "Start a ~15-20s agent task in Telegram, run `systemctl --user restart arouter-fleet.service` mid-turn, and watch the topic through completion.",
        "expected": "Daemon restarts cleanly within startup grace without false premature-finish alerts, picks up the active tmux session, and delivers the completion card once finished with zero Python tracebacks.",
        "check": "Topic receives final completion card after daemon restart; zero duplicate launches or tracebacks in `arouter-fleet.log`.",
    },
    {
        "num": 11,
        "id": "11",
        "core": False,
        "skippable": True,
        "suite": "Billing & Quota",
        "title": "Manual Quota Gate (Skippable via [s] When Not Testing Spend Caps)",
        "why": "Verifies that hitting a hard provider billing/quota cap fails fast with an actionable operator alert instead of burning retries like a transient 429.",
        "action": "OPTIONAL GATE: Either press `[s]` to record SKIP, OR set a temporary low spend cap on the active test API key, send a prompt to exhaust it, and restore the cap afterward.",
        "expected": "When executed, router/fleet classifies quota exhaustion distinctly from transient 429 rate-limits, halts retry loops immediately, and posts an actionable quota-spent alert in Telegram.",
        "check": "Actionable quota failure alert delivered with zero infinite retry loop (or explicitly recorded as SKIP via `[s]`).",
    },
    {
        "num": 12,
        "id": "12",
        "core": False,
        "skippable": False,
        "suite": "Final Cleanup",
        "title": "Multi-Topic Inactive Chunking & Two-Step /remove_all_topics (Cancel + Confirm)",
        "why": "Verifies destructive bulk-cleanup safety (step-2 cancellation must not delete topics) and leaves the Telegram forum clean at the end of UAT.",
        "action": "1) With 3+ inactive topics present, run `/remove_inactive_topics` (or test #General `⚙️ options` -> `🗑 remove all topics` -> tap Cancel at step 2 first!). 2) Re-open `/remove_all_topics` (or `🗑 remove all topics`) and tap `⚠️ confirm remove all`.",
        "expected": "Cancelling at step 2 deletes ZERO forum topics; confirming step 2 deletes remaining forum topics on Telegram, purges confirmed entries from `topics.json`, and posts `🧹 Removed N forum topic(s).` with balanced Markdown.",
        "check": "Step-2 cancel leaves all topics untouched; confirmed wipe removes all non-General topics cleanly with HTTP 200 wire parity.",
    },
]

CATALOGUE_BY_NUM: Dict[int, Dict[str, Any]] = {item["num"]: item for item in PLAYBOOK_ITEMS}


def parse_only_selection(raw_only: str) -> List[int]:
    """Validate and resolve --only into a sorted canonical list of integer journey IDs.

    Accepted grammar:
    - "" (empty) -> all journeys [1..N]
    - "core"     -> list(CORE_IDS)
    - "5" or "1,3,5" (positive integers in 1..N, whitespace around commas allowed, no duplicates)
    Rejects legacy R* / UAT-* strings, 0, negatives, duplicates, empty segments ("1,,3"),
    and mixed "core,5" tokens with ValueError.
    """
    cleaned = raw_only.strip()
    max_id = len(PLAYBOOK_ITEMS)
    if not cleaned:
        return [item["num"] for item in PLAYBOOK_ITEMS]
    if cleaned.lower() == "core":
        return sorted(CORE_IDS)
    parts = [p.strip() for p in cleaned.split(",")]
    if any(p == "" for p in parts):
        raise ValueError(f"Malformed --only={raw_only!r}: empty item between commas.")
    seen: set[int] = set()
    resolved: List[int] = []
    for token in parts:
        low = token.lower()
        if low == "core":
            raise ValueError(
                f"Invalid --only={raw_only!r}: 'core' cannot be combined with integer IDs. Use '--only core' or plain integers."
            )
        if re.match(r"^r\d+$", low):
            raise ValueError(
                f"Legacy rehearsal ID {token!r} is retired. Supply plain integer UAT IDs (1..{max_id}) or '--only core'."
            )
        if re.match(r"^uat[-_]?\d+$", low):
            raise ValueError(
                f"Prefixed ID {token!r} is not accepted. Supply plain integers (e.g. '--only 5' or '--only 1,3,5')."
            )
        if not re.match(r"^\d+$", token):
            raise ValueError(
                f"Invalid --only token {token!r}. Expected positive integers in 1..{max_id} or 'core'."
            )
        val = int(token)
        if val < 1 or val > max_id:
            raise ValueError(f"UAT ID {val} out of range (valid range: 1..{max_id}).")
        if val in seen:
            raise ValueError(f"Duplicate UAT ID {val} in --only={raw_only!r}.")
        seen.add(val)
        resolved.append(val)
    return sorted(resolved)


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


def _load_smoke_summary(run_dir: Optional[Path]) -> Optional[Dict[str, Any]]:
    if not run_dir:
        return None
    p = run_dir / "preflight_smoke.json"
    if not p.is_file():
        return None
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _render_report(state: Dict[str, Any], run_dir: Optional[Path] = None) -> str:
    results = state.get("results", {})
    selected_ids = [str(x) for x in (state.get("resolved_ids") or [it["id"] for it in PLAYBOOK_ITEMS])]
    selected_set = set(selected_ids)
    counts = {"PASS": 0, "FAIL": 0, "OBSERVED": 0, "SKIP": 0, "PENDING": 0}
    for item in PLAYBOOK_ITEMS:
        if item["id"] not in selected_set:
            continue
        st = (results.get(item["id"]) or {}).get("status", "PENDING")
        counts[st] = counts.get(st, 0) + 1
    only_raw = str(state.get("only_raw") or "").strip()
    selection_desc = f"--only {only_raw} -> {'.'.join(selected_ids)}" if only_raw else f"Full suite (1..{len(PLAYBOOK_ITEMS)})"
    smoke = _load_smoke_summary(run_dir) or state.get("preflight_smoke")
    if isinstance(smoke, dict):
        smoke_status = "PASS" if smoke.get("pass") else f"FAIL (rc={smoke.get('returncode')})"
        smoke_line = (
            f"{smoke_status} @ {smoke.get('ts_utc', '-')} "
            f"(engines: {smoke.get('engines', 'rehearsal_r46_smoke.yaml')}, dir: {smoke.get('smoke_run_dir', '-')})"
        )
    else:
        smoke_line = "NOT RUN (opt-in Layer 2 pre-flight smoke not invoked)"
    lines = [
        f"# Live UAT Attestation Report (Journeys 1–{len(PLAYBOOK_ITEMS)})",
        "",
        f"- Plan Version: {state.get('plan_version', UAT_PLAN_VERSION)}",
        f"- Date UTC: {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}",
        f"- Candidate Ref / SHA: {state.get('candidate_ref', 'HEAD')} @ {state.get('candidate_sha', 'unknown')}",
        f"- Owner: {state.get('owner', 'root')}",
        f"- Selection: {selection_desc}",
        f"- Layer 2 Pre-Flight Smoke (abench): {smoke_line}",
        (
            f"- Summary: {counts['PASS']} PASS · {counts['FAIL']} FAIL · "
            f"{counts['OBSERVED']} OBSERVED · {counts['SKIP']} SKIP · "
            f"{counts['PENDING']} PENDING (selected {len(selected_ids)}/{len(PLAYBOOK_ITEMS)})"
        ),
        "",
        "| ID | Scope | Suite | Journey | Status | Summary Note |",
        "|---|---|---|---|---|---|",
    ]
    detailed_notes: List[Dict[str, str]] = []
    ux_observations: List[str] = []
    for item in PLAYBOOK_ITEMS:
        iid = item["id"]
        scope = "[CORE]" if item.get("core") else ("[OPT-SKIP]" if item.get("skippable") else "Full")
        if iid not in selected_set:
            lines.append(f"| {iid} | {scope} | {item['suite']} | {item['title']} | NOT_SELECTED | - |")
            continue
        rec = results.get(iid) or {}
        st = rec.get("status", "PENDING")
        raw_note = str(rec.get("observation") or rec.get("comment") or "").strip()
        one_line = raw_note.replace("|", "/").replace("\n", " ").strip()
        if len(one_line) > 120:
            one_line = one_line[:117] + "..."
        lines.append(f"| {iid} | {scope} | {item['suite']} | {item['title']} | {st} | {one_line or '-'} |")
        if raw_note and (st in ("FAIL", "OBSERVED") or "\n" in raw_note or len(raw_note) > 80):
            detailed_notes.append({
                "id": iid,
                "title": item["title"],
                "status": st,
                "note": raw_note,
            })
        if raw_note and st == "OBSERVED":
            ux_observations.append(f"- UAT {iid} ({item['title']}): {raw_note.replace(chr(10), ' / ')}")
    for gnote in state.get("open_ux_observations") or []:
        g_clean = str(gnote).strip()
        if g_clean:
            ux_observations.append(f"- General UX Note: {g_clean.replace(chr(10), ' / ')}")
    failed = [i["id"] for i in PLAYBOOK_ITEMS if (results.get(i["id"]) or {}).get("status") == "FAIL"]
    if failed:
        lines.extend(["", "## Failed Items Requiring Follow-Up", ""])
        for fid in failed:
            rec = results[fid]
            note = str(rec.get("observation") or rec.get("comment") or "").strip() or "(no comment)"
            lines.append(f"- UAT {fid}: {note.splitlines()[0]}")
    if detailed_notes:
        lines.extend(["", "## Detailed Written Observations & Notes", ""])
        for entry in detailed_notes:
            lines.append(f"### UAT {entry['id']} — {entry['title']} ({entry['status']})")
            lines.append("")
            for nline in entry["note"].splitlines():
                lines.append(f"> {nline}")
            lines.append("")
    lines.extend(["", "## Open UX Observations", ""])
    if ux_observations:
        lines.extend(ux_observations)
    else:
        lines.append("No open UX observations recorded during this session.")
    lines.append("")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Interactive Human Live UAT Attestation CLI (Journeys 1-12)")
    ap.add_argument("--run-dir", type=Path, required=True, help="Directory to store state and final report")
    ap.add_argument("--repo-root", type=Path, required=True, help="Candidate worktree root")
    ap.add_argument("--candidate-ref", default="HEAD")
    ap.add_argument("--candidate-sha", default="unknown")
    ap.add_argument("--owner", default="root")
    ap.add_argument("--only", default="", help="Plain integer UAT IDs (e.g. '5' or '1,3,5') or 'core'")
    args = ap.parse_args(argv)
    try:
        resolved_nums = parse_only_selection(args.only)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    resolved_ids = [str(n) for n in resolved_nums]
    items = [CATALOGUE_BY_NUM[n] for n in resolved_nums]
    args.run_dir.mkdir(parents=True, exist_ok=True)
    state_path = args.run_dir / "attestation_state.json"
    if state_path.is_file():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        print(f"[Resumed] Loaded existing state from {state_path}")
    else:
        state = {
            "plan_version": UAT_PLAN_VERSION,
            "candidate_ref": args.candidate_ref,
            "candidate_sha": args.candidate_sha,
            "owner": args.owner,
            "results": {},
            "open_ux_observations": [],
        }
    state["plan_version"] = UAT_PLAN_VERSION
    state["only_raw"] = args.only.strip()
    state["resolved_ids"] = resolved_ids
    state["catalogue_ids"] = [it["id"] for it in PLAYBOOK_ITEMS]
    state["skippable_ids"] = [str(x) for x in SKIPPABLE_RELEASE_IDS]
    state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    print(f"\n=== Interactive Live UAT Attestation ({UAT_PLAN_VERSION}) ===")
    print(f"Selected journeys ({len(items)}/{len(PLAYBOOK_ITEMS)}): {'.'.join(resolved_ids)}")
    print("Commands: [y] pass | [n] fail | [o] observed (UX note) | [s] skip | [g] add global UX note | [q] save & exit\n")
    quit_early = False
    for idx, item in enumerate(items, 1):
        rid = item["id"]
        prev = state["results"].get(rid)
        if prev and prev.get("status") in ("PASS", "FAIL", "OBSERVED", "SKIP"):
            prev_note = str(prev.get("observation") or prev.get("comment") or "-").splitlines()[0]
            print(f"[{idx}/{len(items)}] UAT {rid} already recorded as {prev['status']} ({prev_note}) — skipping.")
            continue
        tag = " [CORE]" if item.get("core") else (" [SKIPPABLE]" if item.get("skippable") else "")
        print(f"\n{'=' * 76}")
        print(f"[{idx}/{len(items)}] UAT {rid}{tag} ({item['suite']}): {item['title']}")
        print(f"{'-' * 76}")
        print(f"  WHAT THIS TESTS: {item['why']}")
        print(f"  1. DO:           {item['action']}")
        print(f"  2. EXPECT:       {item['expected']}")
        print(f"  3. PASS IF:      {item['check']}")
        while True:
            try:
                ans = input("  Result [y/n/o/s/g/q]: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                ans = "q"
            if ans == "q":
                print("\nSaving progress and generating report...")
                quit_early = True
                break
            if ans == "g":
                gnote = _read_multiline_note("Global Open UX Observation", required=True)
                if gnote:
                    state.setdefault("open_ux_observations", []).append(gnote)
                    state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
                    print("  -> Added to ## Open UX Observations.")
                continue
            if ans in ("y", "n", "o", "s"):
                status = {"y": "PASS", "n": "FAIL", "o": "OBSERVED", "s": "SKIP"}[ans]
                if ans == "o":
                    note = _read_multiline_note("Written UX observation / experiment result", required=True)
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
            print("  Invalid choice. Enter y (pass), n (fail), o (UX observation), s (skip), g (global UX note), or q (quit).")
        if quit_early:
            break
    report_md = _render_report(state, run_dir=args.run_dir)
    report_path = args.run_dir / "PLAYBOOK_ATTESTATION_REPORT.md"
    report_path.write_text(report_md, encoding="utf-8")
    print(f"\n=== Report written to: {report_path} ===\n")
    print(report_md)
    any_fail = any((v or {}).get("status") == "FAIL" for v in state["results"].values())
    return 1 if any_fail else 0


if __name__ == "__main__":
    sys.exit(main())
