#!/usr/bin/env python3
"""Standalone interactive CLI for attesting all 33 E2E Playbook rehearsals (R1-R33).

Run directly in a terminal (outside abash). Supports pause/resume, per-item y/n/s + comments,
optional automated execution of R1-R9 contract tests, and emits one consolidated
PLAYBOOK_ATTESTATION_REPORT.md.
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
    {"id": "R1", "suite": "Baseline Pods", "title": "Two-wave RateLimiter L1->L2 resume", "check": "arouter resume routes to warm pod without SQLite chat bloat"},
    {"id": "R2", "suite": "Baseline Pods", "title": "Warm pod workspace continuation on L2 resume", "check": "Gate 2 max-turns -> warm resume -> Gate 1 publish"},
    {"id": "R3", "suite": "Baseline Pods", "title": "Active label flock exit 73 & verifier fallback", "check": "Duplicate label exits 73; verifier failure downgrades to Gate 2"},
    {"id": "R4", "suite": "Baseline Pods", "title": "Single-turn L1 wait loop & parent_id provenance", "check": "Child L2 mints fresh canonical_id with parent_id pointing to L1"},
    {"id": "R5", "suite": "Baseline Pods", "title": "16k head+tail log windowing & multi-line DETAILS", "check": "digest_tool redact windows logs and preserves multi-line DETAILS"},
    {"id": "R6", "suite": "Baseline Pods", "title": "3-pod fan-out, exit 75 slot saturation & STATUS split", "check": "4th pod exits 75; concatenated EXIT_CODE:0STATUS splits cleanly"},
    {"id": "R7", "suite": "Baseline Pods", "title": "Asymmetric wave selective warm resume & env forwarding", "check": "Runner forwards ATOOLS_MAX_TURNS/ACTIONS/PODS/MODEL"},
    {"id": "R8", "suite": "Baseline Pods", "title": "Mid-flight host SHA-256 drift TOCTOU guard", "check": "pod_fs publish blocks overwrite when host file drifted"},
    {"id": "R9", "suite": "Baseline Pods", "title": "250KB log flood, secret scrubbing & cgroup reap", "check": "Canary secrets scrubbed; orphaned setsid child reaped"},
    {"id": "R10", "suite": "Suite A (Routing)", "title": "Engine x Provider x Tier Smoke Matrix", "check": "cheap/balanced/smart/direct/auto resolve & deliver cleanly"},
    {"id": "R11", "suite": "Suite A (Routing)", "title": "Config-Switch Isolation", "check": "goose/gemini -> goose/nvidia -> cursor/free with 0 env bleed"},
    {"id": "R12", "suite": "Suite A (Routing)", "title": "auto Tier Behavior", "check": "cursor auto succeeds; goose auto matches supports_auto_tier()"},
    {"id": "R13", "suite": "Suite B (Lifecycle)", "title": "Clean Task Completion (L0 -> L1 -> L2)", "check": "session_started/user_turn/session_finished + topic + digest"},
    {"id": "R14", "suite": "Suite B (Lifecycle)", "title": "Session Resume (Warm & History)", "check": "arouter resume and Telegram reopen:/topic reply reuse topic"},
    {"id": "R15", "suite": "Suite B (Lifecycle)", "title": "Request User Feedback (Human-in-the-Loop)", "check": "Agent pauses, asks in Telegram topic; user reply resumes session"},
    {"id": "R16", "suite": "Suite B (Lifecycle)", "title": "Approval Gate (Approve & Reject)", "check": "appr: Approve executes; Reject halts; double-tap idempotent"},
    {"id": "R17", "suite": "Suite B (Lifecycle)", "title": "Clean Timeout & Teardown", "check": "Past max-turns/watchdog -> 0 orphaned children + clean alert"},
    {"id": "R18", "suite": "Suite C (Quota)", "title": "API Rate Limit Hit (429)", "check": "Bounded backoff/retry, no crash-loop, clear status alert"},
    {"id": "R19", "suite": "Suite C (Quota)", "title": "API Limit Spent (Manual Quota Gate)", "check": "Exhausted capped key classifies cleanly without retry burn"},
    {"id": "R20", "suite": "Suite D (Telegram)", "title": "Launch Session from Telegram + afleet Tracking", "check": "Forum topic created, registered in topics.json, tracked by afleet"},
    {"id": "R21", "suite": "Suite D (Telegram)", "title": "asessions from General Topic", "check": "/sessions lists active/recent sessions with clean formatting"},
    {"id": "R22", "suite": "Suite D (Telegram)", "title": "Bidirectional Topic Replies", "check": "Replies in 2 concurrent topics route strictly with 0 cross-bleed"},
    {"id": "R23", "suite": "Suite D (Telegram)", "title": "Follow-Up Inline Buttons", "check": "star/let_go/keep/reopen/log/screen/diff/tools/kill/deltopic work"},
    {"id": "R24", "suite": "Suite D (Telegram)", "title": "All Topics Tracked by afleet", "check": "Concurrent CLI + L0/L1 + Telegram spawns tracked 100%"},
    {"id": "R25", "suite": "Suite D (Telegram)", "title": "Clear General Topic History", "check": "/clear removes General messages & reposts Guide; other topics untouched"},
    {"id": "R26", "suite": "Suite D (Telegram)", "title": "Single-Command Delete All Topics", "check": "/remove_all_topics skips purged, shows trash-emoji batched card"},
    {"id": "R27", "suite": "Suite D (Telegram)", "title": "Per-ID Delete Confirmation & Ephemeral Retention", "check": "Failed delete stays tracked until confirmed on retry"},
    {"id": "R28", "suite": "Suite D (Telegram)", "title": "Attachment Delivery & Security Rejection", "check": "Valid .tg_attach sent via sendDocument; symlink escape rejected"},
    {"id": "R29", "suite": "Suite D (Telegram)", "title": "Long-Output Chunking & Markdown Safety", "check": ">4096-char output chunks cleanly with 0 HTTP 400 drops"},
    {"id": "R30", "suite": "Suite D (Telegram)", "title": "Telegram 429 Flood Backoff & Progress Heartbeat", "check": "Flood backoff preserves state; editMessageText heartbeats work"},
    {"id": "R31", "suite": "Suite D (Telegram)", "title": "Daemon Restart Mid-Flight & empty_turn_exhausted", "check": "Restart mid-flight: 0 RuntimeWarning; empty_turn_guard behaves"},
    {"id": "R32", "suite": "Suite D (Telegram)", "title": "File Attachments (Implicit vs. Explicit Sidecar)", "check": "Explicit .tg_attach sends document; implicit path mentions do not"},
    {"id": "R33", "suite": "Suite D (Telegram)", "title": "Post-Rehearsal Clean State & Wire Parity", "check": "0 tracebacks, 0 secret leaks, 0 wasted TOPIC_ID_INVALID calls"},
]


def _render_report(state: Dict[str, Any]) -> str:
    results = state.get("results", {})
    counts = {"PASS": 0, "FAIL": 0, "SKIP": 0, "PENDING": 0}
    for item in PLAYBOOK_ITEMS:
        st = (results.get(item["id"]) or {}).get("status", "PENDING")
        counts[st] = counts.get(st, 0) + 1

    lines = [
        "# Playbook Rehearsal Attestation Report (R1–R33)",
        "",
        f"- **Date UTC:** {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}",
        f"- **Candidate Ref / SHA:** `{state.get('candidate_ref', 'HEAD')}` @ `{state.get('candidate_sha', 'unknown')}`",
        f"- **Owner:** `{state.get('owner', 'root')}`",
        f"- **Summary:** **{counts['PASS']} PASS** · **{counts['FAIL']} FAIL** · **{counts['SKIP']} SKIP** · **{counts['PENDING']} PENDING** (total 33)",
        "",
        "| ID | Suite | Scenario | Status | Comment |",
        "|---|---|---|---|---|",
    ]
    for item in PLAYBOOK_ITEMS:
        rec = results.get(item["id"]) or {}
        st = rec.get("status", "PENDING")
        cmt = str(rec.get("comment") or "").replace("|", "/").replace("\n", " ").strip()
        lines.append(f"| **{item['id']}** | {item['suite']} | {item['title']} | `{st}` | {cmt or '-'} |")

    failed = [i["id"] for i in PLAYBOOK_ITEMS if (results.get(i["id"]) or {}).get("status") == "FAIL"]
    if failed:
        lines.extend(["", "## Failed Items Requiring Follow-Up", ""])
        for fid in failed:
            rec = results[fid]
            lines.append(f"- **{fid}:** {rec.get('comment') or '(no comment)'}")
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
    print("Commands: [y] pass | [n] fail | [s] skip | [a] auto-run R1-R9 pytest | [q] save & exit\n")

    for idx, item in enumerate(items, 1):
        rid = item["id"]
        prev = state["results"].get(rid)
        if prev and prev.get("status") in ("PASS", "FAIL", "SKIP"):
            print(f"[{idx}/{len(items)}] {rid} already recorded as {prev['status']} ({prev.get('comment') or '-'}) — skipping.")
            continue

        print(f"\n[{idx}/{len(items)}] {rid} ({item['suite']}): {item['title']}")
        print(f"  Check: {item['check']}")
        while True:
            try:
                ans = input("  Result [y/n/s/a/q]: ").strip().lower()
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
            if ans in ("y", "n", "s"):
                status = {"y": "PASS", "n": "FAIL", "s": "SKIP"}[ans]
                try:
                    cmt = input("  Comment (optional, Enter for none): ").strip()
                except (EOFError, KeyboardInterrupt):
                    cmt = ""
                state["results"][rid] = {
                    "status": status,
                    "comment": cmt,
                    "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
                state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
                break
            print("  Invalid choice. Enter y, n, s, a (for R1-R9), or q.")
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
