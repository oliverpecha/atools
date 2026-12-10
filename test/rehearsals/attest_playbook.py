"""Interactive Human UAT Runner (UAT_decompose_pre_merge_v2 — slug-keyed YAML, carry-forward, 2-file output)."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import yaml

try:
    from test.rehearsals.uat_v2_catalogue import (
        CATALOGUE,
        CATALOGUE_BY_SLUG,
        GROUPS_ORDER,
        GROUP_TITLES,
        SKIPPABLE_SLUGS,
        UAT_CAMPAIGN_NAME,
        UAT_PLAN_VERSION,
        ordered_catalogue,
        parse_only_selection,
        run_provider_readiness_probe,
    )
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from uat_v2_catalogue import (  # type: ignore
        CATALOGUE,
        CATALOGUE_BY_SLUG,
        GROUPS_ORDER,
        GROUP_TITLES,
        SKIPPABLE_SLUGS,
        UAT_CAMPAIGN_NAME,
        UAT_PLAN_VERSION,
        ordered_catalogue,
        parse_only_selection,
        run_provider_readiness_probe,
    )


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_result_key(prompt: str) -> str:
    """Read a single valid decision key (p/f/o/s/q) without Enter on a TTY; flush stale stdin first."""
    valid = {"p": "PASS", "f": "FAIL", "o": "OBSERVED", "s": "SKIP", "q": "QUIT"}
    if sys.stdin.isatty():
        import termios
        import tty

        fd = sys.stdin.fileno()
        try:
            termios.tcflush(fd, termios.TCIFLUSH)
        except Exception:
            pass
        sys.stdout.write(prompt)
        sys.stdout.flush()
        old_settings = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            while True:
                ch = sys.stdin.read(1)
                if not ch or ch == "\x04":
                    sys.stdout.write("QUIT\n")
                    sys.stdout.flush()
                    return "q"
                if ch == "\x03":
                    sys.stdout.write("^C\n")
                    sys.stdout.flush()
                    raise KeyboardInterrupt
                key = ch.lower()
                if key in valid:
                    sys.stdout.write(f"{key} ({valid[key]})\n")
                    sys.stdout.flush()
                    return key
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)

    while True:
        try:
            raw = input(prompt).strip().lower()
        except EOFError:
            return "q"
        if not raw:
            continue
        key = raw[0]
        if key in valid:
            return key


def _read_note(prompt_label: str, required: bool = False) -> str:
    """Optional note reader: Enter submits immediately; multi-line terminal pastes are captured into one note."""
    prompt = f"{prompt_label} (optional — Enter to submit, multi-line paste OK): "
    try:
        first = input(prompt)
    except EOFError:
        return ""
    lines: List[str] = [first]
    # Drain any remaining lines that arrived in the same paste burst on a TTY
    if sys.stdin.isatty():
        import select

        while True:
            try:
                ready, _, _ = select.select([sys.stdin], [], [], 0.12)
            except Exception:
                break
            if not ready:
                break
            extra = sys.stdin.readline()
            if not extra:
                break
            lines.append(extra.rstrip("\r\n"))
    return "\n".join(lines).strip()


def _load_yaml_or_json(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {}
    raw = path.read_text(encoding="utf-8")
    if path.suffix.lower() in (".yaml", ".yml"):
        loaded = yaml.safe_load(raw)
    else:
        loaded = json.loads(raw)
    return loaded if isinstance(loaded, dict) else {}


def _save_campaign_yaml(path: Path, state: Dict[str, Any]) -> None:
    path.write_text(
        yaml.safe_dump(state, sort_keys=False, allow_unicode=True, width=110),
        encoding="utf-8",
    )


def _build_initial_state(
    *,
    campaign: str,
    candidate_ref: str,
    candidate_sha: str,
    owner: str,
    only_raw: str,
    selected_slugs: List[str],
    carry_from: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    items_ordered = ordered_catalogue()
    prev_items = (carry_from or {}).get("items") if isinstance((carry_from or {}).get("items"), dict) else {}
    items_state: Dict[str, Dict[str, Any]] = {}
    archived: Dict[str, Any] = dict((carry_from or {}).get("archived_results") or {})

    for it in items_ordered:
        prev = prev_items.get(it.slug)
        if isinstance(prev, dict) and str(prev.get("status") or "").upper() in ("PASS", "SKIP"):
            entry = dict(prev)
            entry["group"] = it.group
            entry["title"] = it.title
            items_state[it.slug] = entry
        else:
            items_state[it.slug] = {
                "group": it.group,
                "title": it.title,
                "status": "PENDING",
                "note": "",
                "skip_reason": "",
                "ts": "",
            }

    for old_slug, old_val in prev_items.items():
        if old_slug not in CATALOGUE_BY_SLUG and old_slug not in archived:
            archived[old_slug] = old_val

    return {
        "campaign": campaign,
        "plan_version": UAT_PLAN_VERSION,
        "date_utc": _utc_now(),
        "candidate_ref": candidate_ref,
        "candidate_sha": candidate_sha,
        "owner": owner,
        "only_raw": only_raw,
        "groups_order": list(GROUPS_ORDER),
        "selected_slugs": list(selected_slugs),
        "skippable_slugs": sorted(SKIPPABLE_SLUGS),
        "preflight_providers": list((carry_from or {}).get("preflight_providers") or []),
        "items": items_state,
        "open_ux_observations": list((carry_from or {}).get("open_ux_observations") or []),
        "archived_results": archived,
    }


def _render_report(
    state: Dict[str, Any],
    reconciliation: Optional[Dict[str, Any]] = None,
    wire_errors: Optional[List[str]] = None,
    fleet_log_tail: Optional[List[str]] = None,
    checksums: Optional[Dict[str, str]] = None,
) -> str:
    items_ordered = ordered_catalogue()
    items_map = state.get("items") or {}
    counts = {"PASS": 0, "FAIL": 0, "OBSERVED": 0, "SKIP": 0, "PENDING": 0}
    for it in items_ordered:
        st = str((items_map.get(it.slug) or {}).get("status") or "PENDING").upper()
        counts[st] = counts.get(st, 0) + 1

    lines: List[str] = [
        f"# Live UAT Campaign Report — {state.get('campaign', UAT_CAMPAIGN_NAME)}",
        "",
        f"- Plan Version: `{state.get('plan_version', UAT_PLAN_VERSION)}`",
        f"- Date UTC: `{state.get('date_utc', _utc_now())}`",
        f"- Candidate: `{state.get('candidate_ref', 'HEAD')}` @ `{state.get('candidate_sha', 'unknown')}`",
        f"- Owner: `{state.get('owner', 'root')}`",
        f"- Selection: `{state.get('only_raw') or 'Full suite'}` ({len(state.get('selected_slugs') or items_ordered)}/{len(items_ordered)})",
        f"- Summary: **{counts['PASS']} PASS** · **{counts['FAIL']} FAIL** · **{counts['OBSERVED']} OBSERVED** · **{counts['SKIP']} SKIP** · **{counts['PENDING']} PENDING**",
        "",
    ]

    preflight = state.get("preflight_providers") or []
    if preflight:
        lines.extend([
            "## Startup Provider Readiness Probe",
            "",
            "| Provider | Status | Latency | Detail |",
            "|---|---|---|---|",
        ])
        for row in preflight:
            lines.append(
                f"| `{row.get('provider')}` | **{row.get('status')}** | {row.get('latency_ms', 0)} ms | {row.get('detail', '')} |"
            )
        lines.append("")

    lines.extend([
        "## Results by Block",
        "",
        "| # | Slug | Group | Scope | Title | Status | Note / Reason |",
        "|---|---|---|---|---|---|---|",
    ])
    for idx, it in enumerate(items_ordered, start=1):
        rec = items_map.get(it.slug) or {}
        st = str(rec.get("status") or "PENDING").upper()
        note = str(rec.get("note") or rec.get("skip_reason") or "").replace("\n", " / ")
        short = (note[:95] + "...") if len(note) > 98 else note
        lines.append(f"| {idx} | `{it.slug}` | `{it.group}` | `{it.scope}` | {it.title} | **{st}** | {short or '—'} |")

    failed = [(it, items_map.get(it.slug) or {}) for it in items_ordered if str((items_map.get(it.slug) or {}).get("status") or "").upper() == "FAIL"]
    if failed:
        lines.extend(["", "## Failed Items Requiring Follow-Up", ""])
        for it, rec in failed:
            lines.append(f"- **`{it.slug}`** ({it.title}): {rec.get('note') or '(no note)'}")

    notes_present = [
        (it, items_map.get(it.slug) or {})
        for it in items_ordered
        if (items_map.get(it.slug) or {}).get("note") or (items_map.get(it.slug) or {}).get("skip_reason")
    ]
    if notes_present:
        lines.extend(["", "## Detailed Observations & Skip Reasons", ""])
        for it, rec in notes_present:
            st = str(rec.get("status") or "PENDING").upper()
            body = rec.get("note") or rec.get("skip_reason") or ""
            lines.append(f"### `{it.slug}` — {it.title} ({st})")
            lines.append("")
            for bl in str(body).splitlines():
                lines.append(f"> {bl}")
            lines.append("")

    open_obs = state.get("open_ux_observations") or []
    if open_obs:
        lines.extend(["## General UX Observations", ""])
        for obs in open_obs:
            lines.append(f"- {obs}")
        lines.append("")

    if reconciliation:
        verdict = "PASS" if reconciliation.get("pass") else "FAIL"
        lines.extend([
            "## Wiretap & Daemon Reconciliation",
            "",
            f"- Overall Gate: **{verdict}** (wire events: `{reconciliation.get('wire_event_count', 0)}`)",
            "",
            "| Invariant | Pass | Summary |",
            "|---|---|---|",
        ])
        for inv_name, inv_val in (reconciliation.get("invariants") or {}).items():
            ok = "PASS" if inv_val.get("pass") else "FAIL"
            notes = inv_val.get("notes") or []
            summary = f"{len(notes)} note(s): {notes[0][:90]}" if notes else "OK"
            lines.append(f"| `{inv_name}` | **{ok}** | {summary} |")
        lines.append("")

    if wire_errors:
        lines.extend([f"### Non-200 Wire Events ({len(wire_errors)} total, showing up to 25)", ""])
        for err in wire_errors[:25]:
            lines.append(f"- {err}")
        lines.append("")

    if fleet_log_tail:
        lines.extend(["### Daemon Log Error / Traceback Tail", "", "```text"])
        lines.extend(fleet_log_tail[-30:])
        lines.extend(["```", ""])

    if checksums:
        lines.extend(["## Artifact Integrity (SHA-256)", ""])
        for fname, digest in sorted(checksums.items()):
            lines.append(f"- `{fname}`: `{digest}`")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _print_preflight_table(rows: List[Dict[str, Any]]) -> bool:
    print("\n=== Startup Provider Readiness Probe ===")
    print(f"  {'PROVIDER':<18} {'STATUS':<8} {'LATENCY':>9}  DETAIL")
    print("  " + "-" * 68)
    any_issue = False
    for r in rows:
        st = str(r.get("status") or "FAIL")
        if st != "PASS":
            any_issue = True
        print(f"  {str(r.get('provider')):<18} {st:<8} {int(r.get('latency_ms', 0)):>6} ms  {r.get('detail', '')}")
    print()
    return not any_issue


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Interactive UAT v2 Campaign Runner (slug-keyed YAML).")
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--repo-root", default="")
    ap.add_argument("--campaign", default=UAT_CAMPAIGN_NAME)
    ap.add_argument("--candidate-ref", default="HEAD")
    ap.add_argument("--candidate-sha", default="unknown")
    ap.add_argument("--owner", default="root")
    ap.add_argument("--only", default="")
    ap.add_argument("--carry-forward", default="", help="Path to prior campaign YAML to carry forward PASS/SKIP items.")
    ap.add_argument("--skip-preflight", action="store_true")
    args = ap.parse_args(argv)

    run_dir = Path(args.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    yaml_path = run_dir / f"{args.campaign}.yaml"
    report_path = run_dir / "UAT_REPORT.md"

    selected_slugs = parse_only_selection(args.only)
    carry_data: Dict[str, Any] = {}
    if yaml_path.is_file():
        carry_data = _load_yaml_or_json(yaml_path)
    elif args.carry_forward:
        carry_data = _load_yaml_or_json(Path(args.carry_forward))

    state = _build_initial_state(
        campaign=args.campaign,
        candidate_ref=args.candidate_ref,
        candidate_sha=args.candidate_sha,
        owner=args.owner,
        only_raw=args.only,
        selected_slugs=selected_slugs,
        carry_from=carry_data,
    )

    # Generalized startup provider readiness probe
    if not args.skip_preflight:
        rows = run_provider_readiness_probe(Path(args.repo_root) if args.repo_root else None)
        state["preflight_providers"] = rows
        all_ok = _print_preflight_table(rows)
        if not all_ok:
            ans = input("One or more providers reported issues. Continue anyway? [y/N]: ").strip().lower()
            if ans not in ("y", "yes"):
                _save_campaign_yaml(yaml_path, state)
                report_path.write_text(_render_report(state), encoding="utf-8")
                return 2

    ts_token = datetime.now(timezone.utc).strftime("%H%M")
    items_ordered = ordered_catalogue()
    selected_set = set(selected_slugs)
    active_items = [it for it in items_ordered if it.slug in selected_set]
    total = len(active_items)

    _save_campaign_yaml(yaml_path, state)
    current_group = None
    quit_early = False

    for idx, it in enumerate(active_items, start=1):
        if it.group != current_group:
            current_group = it.group
            print(f"\n{'=' * 78}\n  {GROUP_TITLES.get(current_group, current_group)}\n{'=' * 78}")

        rec = state["items"][it.slug]
        prev_st = str(rec.get("status") or "PENDING").upper()
        if prev_st in ("PASS", "SKIP"):
            why = rec.get("skip_reason") or rec.get("note") or f"carried forward ({rec.get('ts') or 'prior run'})"
            print(f"\n[{idx}/{total}] {it.slug} — AUTO-SKIP ({prev_st}): {why}")
            continue

        print(it.render_for_terminal(idx, total, ts_token=ts_token))

        choice = _read_result_key("Result [(p)ass / (f)ail / (o)bserved / (s)kip / (q)uit]: ")
        if choice == "p":
            note = _read_note("Pass note")
            state["items"][it.slug].update({"status": "PASS", "note": note, "ts": _utc_now()})
        elif choice == "f":
            note = _read_note("Failure note")
            state["items"][it.slug].update({"status": "FAIL", "note": note, "ts": _utc_now()})
        elif choice == "o":
            note = _read_note("Observation note")
            state["items"][it.slug].update({"status": "OBSERVED", "note": note, "ts": _utc_now()})
        elif choice == "s":
            state["items"][it.slug].update({"status": "SKIP", "skip_reason": "skipped by operator", "ts": _utc_now()})
        elif choice == "q":
            quit_early = True

        _save_campaign_yaml(yaml_path, state)
        report_path.write_text(_render_report(state), encoding="utf-8")
        if quit_early:
            print("\nSaved progress and exiting early. Resume with --carry-forward or --resume.")
            break

    if not quit_early:
        print()
        extra = _read_note("Closing general UX note (optional)", required=False)
        if extra:
            state["open_ux_observations"].append(extra)
            _save_campaign_yaml(yaml_path, state)
            report_path.write_text(_render_report(state), encoding="utf-8")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
