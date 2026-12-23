"""Interactive Human UAT Runner (UAT_decompose_pre_merge_v2 — slug-keyed YAML, carry-forward, 2-file output)."""

from __future__ import annotations

import argparse
import builtins
import json
import os
import select
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import yaml

try:
    from test.uat_attestations.uat_v2_catalogue import (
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


_ORIG_INPUT = builtins.input


def _is_real_foreground_tty() -> bool:
    """True when stdin is an unmocked TTY in the foreground process group (avoids SIGTTOU on tcflush)."""
    if builtins.input is not _ORIG_INPUT:
        return False
    try:
        if not sys.stdin.isatty():
            return False
    except Exception:
        return False
    if sys.stdin is not sys.__stdin__:
        return True
    try:
        return os.tcgetpgrp(sys.stdin.fileno()) == os.getpgrp()
    except OSError:
        return True
    except Exception:
        return False


def _read_result_key(prompt: str) -> str:
    """Read a verdict key (p/f/o/s/q). Instant single-keypress on TTY; exact token on non-TTY."""
    exact = {
        "p": "p", "pass": "p",
        "f": "f", "fail": "f",
        "o": "o", "obs": "o", "observed": "o",
        "s": "s", "skip": "s",
        "q": "q", "quit": "q",
    }
    labels = {"p": "PASS", "f": "FAIL", "o": "OBSERVED", "s": "SKIP", "q": "QUIT"}
    if _is_real_foreground_tty():
        try:
            import termios
            import tty

            fd = sys.stdin.fileno()
            termios.tcflush(fd, termios.TCIFLUSH)
            old_attrs = termios.tcgetattr(fd)
            sys.stdout.write(prompt)
            sys.stdout.flush()
            try:
                tty.setcbreak(fd)
                while True:
                    ch = sys.stdin.read(1)
                    if not ch or ch == "\x04":
                        sys.stdout.write("\n")
                        sys.stdout.flush()
                        return "q"
                    if ch == "\x03":
                        sys.stdout.write("\n")
                        sys.stdout.flush()
                        raise KeyboardInterrupt
                    if ch == "\x1b":
                        # Drain ANSI escape sequences (e.g. arrow keys) so trailing letters are ignored.
                        while select.select([sys.stdin], [], [], 0.02)[0]:
                            sys.stdin.read(1)
                        continue
                    if ch in ("\r", "\n", " ", "\t"):
                        continue
                    low = ch.lower()
                    if low in labels:
                        sys.stdout.write(f"{low}\n  -> {labels[low]}\n")
                        sys.stdout.flush()
                        return low
                    sys.stdout.write(f"\n  (Press one of: p, f, o, s, q)\n{prompt}")
                    sys.stdout.flush()
            finally:
                termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)
        except KeyboardInterrupt:
            raise
        except Exception:
            pass
    while True:
        try:
            raw = input(prompt).strip().lower()
        except EOFError:
            return "q"
        if not raw:
            continue
        if raw in exact:
            key = exact[raw]
            if _is_real_foreground_tty():
                print(f"  -> {labels[key]}")
            return key
        print("  (Enter one of: p, f, o, s, q)")


TIMING_HISTORY_PATH = Path(
    os.environ.get("ATOOLS_UAT_TIMING_HISTORY", "/home/syncer/Sync/abash/uat_attestations/persistent_history/uat_timing_history.jsonl")
)


def _fmt_duration(seconds: float) -> str:
    secs = max(0, int(round(seconds)))
    if secs < 60:
        return f"{secs}s"
    mins, rem = divmod(secs, 60)
    if mins < 60:
        return f"{mins}m {rem:02d}s"
    hrs, mins = divmod(mins, 60)
    return f"{hrs}h {mins:02d}m"


def _load_timing_averages(history_path: Optional[Path] = None) -> Dict[str, float]:
    path = history_path if history_path is not None else TIMING_HISTORY_PATH
    buckets: Dict[str, List[float]] = {}
    if not path.is_file():
        return {}
    try:
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            if str(obj.get("status") or "").upper() == "SKIP":
                continue
            slug = str(obj.get("slug") or "").strip()
            dur = obj.get("duration_s")
            if slug and isinstance(dur, (int, float)) and dur >= 0:
                buckets.setdefault(slug, []).append(float(dur))
    except OSError:
        return {}
    return {slug: sum(vals) / len(vals) for slug, vals in buckets.items() if vals}


def _append_timing_record(
    *,
    run_id: str,
    candidate_sha: str,
    campaign: str,
    slug: str,
    group: str,
    status: str,
    duration_s: float,
    history_path: Optional[Path] = None,
) -> None:
    if str(status).upper() == "SKIP":
        return
    path = history_path if history_path is not None else TIMING_HISTORY_PATH
    rec = {
        "ts_utc": _utc_now(),
        "run_id": run_id,
        "candidate_sha": candidate_sha,
        "campaign": campaign,
        "slug": slug,
        "group": group,
        "status": status,
        "duration_s": round(max(0.0, float(duration_s)), 2),
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fp:
            fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _read_block_action(prompt: str) -> str:
    """Read block heads-up action: Enter=start, s=skip block, q=quit (flushes stale stdin)."""
    if _is_real_foreground_tty():
        try:
            import termios
            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
        except Exception:
            pass
    try:
        raw = input(prompt).strip().lower()
    except EOFError:
        return "q"
    if not raw:
        return ""
    if raw in ("s", "skip"):
        return "s"
    if raw in ("q", "quit"):
        return "q"
    return ""


def _read_note(prompt_label: str, required: bool = False) -> str:
    """Consistent multiline note reader: blank first line submits ''; non-empty reads until blank line or Ctrl+D.
    When pasting multiline text containing blank lines on a TTY, checks select() briefly before terminating
    so buffered paste lines never spill into subsequent decision prompts.
    """
    clean_lbl = prompt_label.replace("(optional)", "").strip()
    prompt = f"{clean_lbl} (optional — Enter to skip, or type/paste + Enter): "
    is_tty = False
    try:
        is_tty = _is_real_foreground_tty()
    except Exception:
        is_tty = False
    if is_tty:
        try:
            import termios

            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
        except Exception:
            pass
    try:
        first = input(prompt)
    except EOFError:
        return ""
    if not first.strip():
        return ""
    lines: List[str] = [first]
    if is_tty:
        # Submit 1-line comments on a single Enter; drain any buffered multiline paste seamlessly.
        while True:
            try:
                ready, _, _ = select.select([sys.stdin], [], [], 0.15)
            except Exception:
                ready = []
            if not ready:
                break
            try:
                nxt = input()
            except EOFError:
                break
            lines.append(nxt)
        return "\n".join(lines).strip()
    while True:
        try:
            nxt = input()
        except EOFError:
            break
        if not nxt.strip():
            break
        lines.append(nxt)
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
        prev_st_cf = str(prev.get("status") or "").upper() if isinstance(prev, dict) else ""
        if isinstance(prev, dict) and prev_st_cf == "PASS":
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
    run_id = run_dir.name
    yaml_path = run_dir / f"{run_id}.yaml"
    legacy_yaml_path = run_dir / f"{args.campaign}.yaml"
    report_path = run_dir / f"{run_id}_REPORT.md"

    selected_slugs = parse_only_selection(args.only)
    carry_data: Dict[str, Any] = {}
    if yaml_path.is_file():
        carry_data = _load_yaml_or_json(yaml_path)
    elif legacy_yaml_path.is_file():
        carry_data = _load_yaml_or_json(legacy_yaml_path)
    elif args.carry_forward:
        cf_path = Path(args.carry_forward)
        if not cf_path.is_file():
            print(f"ERROR: --carry-forward file not found: {cf_path}", file=sys.stderr)
            return 2
        carry_data = _load_yaml_or_json(cf_path)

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
    global_index = {it.slug: pos for pos, it in enumerate(items_ordered, start=1)}
    selected_set = set(selected_slugs)
    active_items = [it for it in items_ordered if it.slug in selected_set]
    total = len(active_items)

    timing_avgs = _load_timing_averages()
    _save_campaign_yaml(yaml_path, state)
    current_group = None
    quit_early = False
    interrupted = False
    skipped_groups: set[str] = set()

    try:
        for idx, it in enumerate(active_items, start=1):
            if it.group != current_group:
                current_group = it.group
                group_items = [g_it for g_it in active_items if g_it.group == current_group]
                pending_in_group = [
                    g_it for g_it in group_items
                    if str(state["items"][g_it.slug].get("status") or "PENDING").upper() == "PENDING"
                ]
                avg_group_s = sum(timing_avgs.get(g_it.slug, 0.0) for g_it in pending_in_group)
                avg_tag = f"  (~{_fmt_duration(avg_group_s)} avg)" if avg_group_s > 0 else ""
                print(f"\n{'=' * 78}\n  {GROUP_TITLES.get(current_group, current_group)}  [{len(pending_in_group)} pending]{avg_tag}\n{'=' * 78}")
                for g_it in group_items:
                    g_num = global_index.get(g_it.slug, 0)
                    g_st = str(state["items"][g_it.slug].get("status") or "PENDING").upper()
                    g_avg = timing_avgs.get(g_it.slug, 0.0)
                    g_eta = f" (~{_fmt_duration(g_avg)})" if g_avg > 0 else ""
                    print(f"  {g_num:>2}. [{g_st:<8}] {g_it.title}{g_eta}")
                if pending_in_group:
                    blk_act = _read_block_action("[Enter = start block / s = skip entire block / q = quit]: ")
                    if blk_act == "q":
                        quit_early = True
                        print("\nSaved progress and exiting early. Resume with --resume or --carry-forward.")
                        break
                    if blk_act == "s":
                        reason = _read_note("Block skip reason") or f"block {current_group} skipped by operator"
                        for g_it in pending_in_group:
                            state["items"][g_it.slug].update(
                                {"status": "SKIP", "skip_reason": reason, "ts": _utc_now()}
                            )
                        skipped_groups.add(current_group)
                        _save_campaign_yaml(yaml_path, state)
                        report_path.write_text(_render_report(state), encoding="utf-8")
                        print(f"[SKIP] Marked {len(pending_in_group)} PENDING item(s) in {current_group} as SKIP.")
                        continue

            if it.group in skipped_groups:
                continue

            rec = state["items"][it.slug]
            prev_st = str(rec.get("status") or "PENDING").upper()
            if prev_st in ("PASS", "SKIP"):
                why = rec.get("skip_reason") or rec.get("note") or f"carried forward ({rec.get('ts') or 'prior run'})"
                print(f"\n[{idx}/{total}] {it.slug} — AUTO-SKIP ({prev_st}): {why}")
                continue

            item_avg = timing_avgs.get(it.slug, 0.0)
            avg_hint = f"  (~{_fmt_duration(item_avg)} avg)" if item_avg > 0 else ""
            try:
                rendered_item = it.render_for_terminal(idx, total, ts_token=ts_token, avg_hint=avg_hint)
            except TypeError:
                rendered_item = it.render_for_terminal(idx, total, ts_token=ts_token)
            print("\n" + rendered_item)

            t0 = time.monotonic()
            choice = _read_result_key("Result [(p)ass / (f)ail / (o)bserved / (s)kip / (q)uit]: ")
            elapsed_s = round(max(0.0, time.monotonic() - t0), 2)
            if choice == "p":
                note = _read_note("Pass note")
                state["items"][it.slug].update({"status": "PASS", "note": note, "duration_s": elapsed_s, "ts": _utc_now()})
                _append_timing_record(run_id=run_id, candidate_sha=args.candidate_sha, campaign=args.campaign, slug=it.slug, group=it.group, status="PASS", duration_s=elapsed_s)
            elif choice == "f":
                note = _read_note("Failure note")
                state["items"][it.slug].update({"status": "FAIL", "note": note, "duration_s": elapsed_s, "ts": _utc_now()})
                _append_timing_record(run_id=run_id, candidate_sha=args.candidate_sha, campaign=args.campaign, slug=it.slug, group=it.group, status="FAIL", duration_s=elapsed_s)
            elif choice == "o":
                note = _read_note("Observation note")
                state["items"][it.slug].update({"status": "OBSERVED", "note": note, "duration_s": elapsed_s, "ts": _utc_now()})
                _append_timing_record(run_id=run_id, candidate_sha=args.candidate_sha, campaign=args.campaign, slug=it.slug, group=it.group, status="OBSERVED", duration_s=elapsed_s)
            elif choice == "s":
                state["items"][it.slug].update({"status": "SKIP", "skip_reason": "skipped by operator", "ts": _utc_now()})
            elif choice == "q":
                quit_early = True

            if not quit_early:
                rec_st = str(state["items"][it.slug].get("status") or "")
                dur_bit = f" · {_fmt_duration(elapsed_s)}" if rec_st != "SKIP" else ""
                print(f"  -> Recorded [{rec_st}{dur_bit}]")

            _save_campaign_yaml(yaml_path, state)
            report_path.write_text(_render_report(state), encoding="utf-8")
            if quit_early:
                print("\nSaved progress and exiting early. Resume with --carry-forward or --resume.")
                break

        if not quit_early:
            print()
            extra = _read_note("Closing general UX note", required=False)
            if extra:
                state["open_ux_observations"].append(extra)
                _save_campaign_yaml(yaml_path, state)
                report_path.write_text(_render_report(state), encoding="utf-8")
    except KeyboardInterrupt:
        interrupted = True
        _save_campaign_yaml(yaml_path, state)
        report_path.write_text(_render_report(state), encoding="utf-8")
        print(f"\n[Interrupted] Progress saved cleanly. Resume with: --resume {run_dir}")

    return 130 if interrupted else 0


if __name__ == "__main__":
    raise SystemExit(main())
