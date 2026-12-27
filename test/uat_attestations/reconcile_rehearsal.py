#!/usr/bin/env python3
"""4-Stream Reconciliation Harness & Telegram Transcript Renderer.

Reconciles a timestamped rehearsal artifact directory across 4 streams:
  1. Router Stream (config_snapshot.json, router_events.jsonl, sessions_meta.json)
  2. Agent / Pod Stream (pod_logs/, digests/, snapshot.json)
  3. Fleet Daemon Stream (arouter-fleet.log, topics.json, tg_msgs.json, ephemeral.json)
  4. Exact Telegram Wire Stream (tg_wire.jsonl -> telegram_transcript.md)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

DEFAULT_TOPICS_REGISTRY = Path("/var/log/atools/sessions/arouter-fleet.topics.json")


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.is_file():
        return []
    out: List[Dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                out.append(obj)
        except Exception:
            continue
    return out


def _read_json(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None



def _render_topics_status_md(registry_path: Path = DEFAULT_TOPICS_REGISTRY) -> str:
    """Render current topic registry + live tmux status as a Markdown table."""
    import subprocess
    import time as _time

    lines = ["## Topics Registry & Status", ""]
    try:
        registry_present = registry_path.is_file()
    except OSError:
        registry_present = False
    if not registry_present:
        lines.append(f"_Registry not found at `{registry_path}`._")
        lines.append("")
        return "\n".join(lines)
    try:
        data = json.loads(registry_path.read_text(encoding="utf-8"))
    except Exception as exc:
        lines.append(f"_Failed to read `{registry_path}`: {exc}_")
        lines.append("")
        return "\n".join(lines)

    topics = data.get("topics") if isinstance(data, dict) and "topics" in data else data
    if not isinstance(topics, dict) or not topics:
        lines.append("_No topics recorded._")
        lines.append("")
        return "\n".join(lines)

    tmux_out = subprocess.run(["tmux", "ls", "-F", "#{session_name}"], capture_output=True, text=True)
    live_tmux = set(tmux_out.stdout.splitlines()) if tmux_out.returncode == 0 else set()
    now = _time.time()

    # Show active/non-purged first, then summary of purged count
    active_rows = []
    purged_count = 0
    for sess, rec in sorted(topics.items()):
        if not isinstance(rec, dict):
            continue
        st = str(rec.get("state") or "-")
        if st == "purged":
            purged_count += 1
            continue
        tid = rec.get("thread_id", "-")
        alive = "LIVE" if sess in live_tmux else "dead"
        ref = float(rec.get("last_active_at") or rec.get("closed_at") or rec.get("created_at") or 0)
        idle_h = f"{(now - ref)/3600:.1f}h" if ref else "-"
        ka = rec.get("kill_close_at")
        ka_s = f"{ka - now:+.0f}s" if isinstance(ka, (int, float)) else "-"
        active_rows.append(f"| `{sess}` | `{tid}` | {alive} | `{st}` | {idle_h} | {ka_s} |")

    lines.append(f"Registry: `{registry_path}` — **{len(active_rows)}** non-purged, **{purged_count}** purged")
    lines.append("")
    if active_rows:
        lines.append("| Session | Thread | Tmux | State | Idle | Auto-Close |")
        lines.append("|---|---|---|---|---|---|")
        lines.extend(active_rows)
        lines.append("")
    return "\n".join(lines)


def render_telegram_transcript(
    wire_events: List[Dict[str, Any]],
    topics_data: Optional[Dict[str, Any]] = None,
) -> str:
    """Render tg_wire.jsonl into a human-readable Markdown transcript grouped by topic."""
    tid_to_name: Dict[str, str] = {"general": "General (no thread_id)"}
    topics = (topics_data or {}).get("topics") if isinstance(topics_data, dict) else {}
    if isinstance(topics, dict):
        for sess, rec in topics.items():
            if isinstance(rec, dict) and rec.get("thread_id"):
                tid_to_name[str(rec["thread_id"])] = f"{sess} (thread {rec['thread_id']})"

    grouped: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for ev in wire_events:
        req = ev.get("request") if isinstance(ev.get("request"), dict) else {}
        resp = ev.get("response") if isinstance(ev.get("response"), dict) else {}
        res = resp.get("result") if isinstance(resp.get("result"), dict) else {}
        tid = req.get("message_thread_id") or res.get("message_thread_id")
        key = str(tid) if tid else "general"
        grouped[key].append(ev)

    lines: List[str] = [
        "# Telegram Wiretap Transcript",
        "",
        f"Total API calls captured: **{len(wire_events)}**",
        "",
    ]
    ordered_keys = ["general"] + sorted(k for k in grouped if k != "general")
    for key in ordered_keys:
        evs = grouped.get(key)
        if not evs:
            continue
        title = tid_to_name.get(key, f"Topic {key}")
        lines.append(f"## {title}")
        lines.append("")
        last_topic_name: Optional[str] = None
        last_topic_icon: Optional[str] = None
        for idx, ev in enumerate(evs, 1):
            ts = ev.get("ts", "")
            method = ev.get("method", "unknown")
            status = ev.get("status", "ERR")
            err = ev.get("error")
            req = ev.get("request") if isinstance(ev.get("request"), dict) else {}
            resp = ev.get("response") if isinstance(ev.get("response"), dict) else {}
            res = resp.get("result") if isinstance(resp.get("result"), dict) else {}
            mid = res.get("message_id") or req.get("message_id")
            mid_s = f" | msg_id={mid}" if mid else ""
            err_s = f" | ERROR={err}" if err else ""
            lines.append(f"### {idx}. `{method}` (HTTP {status}{mid_s}{err_s}) @ `{ts}`")
            if method in ("createForumTopic", "editForumTopic"):
                new_name = req.get("name")
                new_icon = req.get("icon_custom_emoji_id")
                changes: List[str] = []
                if new_name is not None:
                    if last_topic_name is None:
                        changes.append(f"name: `{new_name}`")
                    else:
                        changes.append(f"name: `{last_topic_name}` -> `{new_name}`")
                    last_topic_name = str(new_name)
                if new_icon is not None:
                    if last_topic_icon is None:
                        changes.append(f"icon: `{new_icon}`")
                    else:
                        changes.append(f"icon: `{last_topic_icon}` -> `{new_icon}`")
                    last_topic_icon = str(new_icon)
                if changes:
                    lines.append("")
                    lines.append("Topic change: " + " | ".join(changes))
            if method == "sendDocument":
                doc = res.get("document") if isinstance(res.get("document"), dict) else {}
                fname = doc.get("file_name") or "(unknown)"
                cap = res.get("caption") or req.get("caption") or ""
                lines.append("")
                lines.append(f"Document: `{fname}`" + (f" (caption: `{cap}`)" if cap else ""))
            text = req.get("text") or req.get("caption")
            if text:
                lines.append("")
                for tline in str(text).splitlines():
                    lines.append(f"> {tline}")
            rm = req.get("reply_markup")
            if isinstance(rm, dict) and isinstance(rm.get("inline_keyboard"), list):
                btns: List[str] = []
                for row in rm["inline_keyboard"]:
                    if isinstance(row, list):
                        for b in row:
                            if isinstance(b, dict):
                                btns.append(f"[{b.get('text', '')}](`{b.get('callback_data', '')}`)")
                if btns:
                    lines.append("")
                    lines.append("Buttons: " + " · ".join(btns))
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def check_lineage(sessions_meta: Any) -> Tuple[bool, List[str]]:
    """Invariant 1: Every L2 parent_id traces to L1, and L1 traces to L0."""
    if not sessions_meta:
        return True, ["No L0/L1/L2 sessions_meta.json provided (skipped)"]
    records = sessions_meta if isinstance(sessions_meta, list) else list(sessions_meta.values())
    by_id = {str(r.get("canonical_id")): r for r in records if isinstance(r, dict) and r.get("canonical_id")}
    errors: List[str] = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        cid = str(rec.get("canonical_id") or "")
        pid = str(rec.get("parent_id") or "").strip()
        role = str(rec.get("role") or "").upper()
        if role in ("L1", "L2"):
            if not pid:
                errors.append(f"{role} session {cid} missing parent_id")
            elif pid not in by_id:
                errors.append(f"{role} session {cid} parent_id={pid} not found in lineage")
            elif role == "L2":
                parent_role = str(by_id[pid].get("role") or "").upper()
                if parent_role and parent_role != "L1":
                    errors.append(f"L2 session {cid} parent {pid} has role={parent_role}, expected L1")
    return (len(errors) == 0), (errors or [f"Verified {len(by_id)} session lineage records"])


def check_event_to_wire_parity(
    router_events: List[Dict[str, Any]],
    wire_events: List[Dict[str, Any]],
    notify_disabled: bool = False,
) -> Tuple[bool, List[str]]:
    """Invariant 2: Router lifecycle events map to Telegram wire calls (or suppressed)."""
    if notify_disabled:
        if wire_events:
            return False, [f"ATOOLS_NOTIFY_DISABLE=1 but {len(wire_events)} wire events were emitted"]
        return True, ["Notify disabled: 0 wire events emitted as expected"]
    if not router_events:
        return True, [f"No router_events.jsonl provided; wire has {len(wire_events)} events"]
    send_calls = [e for e in wire_events if e.get("method") in ("sendMessage", "sendDocument", "editMessageText")]
    if len(send_calls) < len(router_events):
        return False, [
            f"Parity mismatch: {len(router_events)} router lifecycle events vs {len(send_calls)} outbound Telegram message calls"
        ]
    return True, [f"Event-to-wire parity OK ({len(router_events)} router events, {len(send_calls)} wire message calls)"]


def check_topic_and_message_parity(
    wire_events: List[Dict[str, Any]],
    tg_msgs_state: Any,
    ephemeral_state: Any,
) -> Tuple[bool, List[str]]:
    """Invariant 3: Returned message_ids tracked; failed deletes remain tracked."""
    sent_ids: set[int] = set()
    confirmed_deleted: set[int] = set()
    failed_deleted: set[int] = set()

    for ev in wire_events:
        method = ev.get("method")
        req = ev.get("request") if isinstance(ev.get("request"), dict) else {}
        resp = ev.get("response") if isinstance(ev.get("response"), dict) else {}
        ok = isinstance(resp, dict) and resp.get("ok") is True
        if method in ("sendMessage", "sendDocument") and ok:
            mid = (resp.get("result") or {}).get("message_id")
            if isinstance(mid, int):
                sent_ids.add(mid)
        elif method == "deleteMessage":
            mid = req.get("message_id")
            if isinstance(mid, int):
                if ok:
                    confirmed_deleted.add(mid)
                else:
                    failed_deleted.add(mid)
        elif method == "deleteMessages":
            mids = req.get("message_ids")
            if isinstance(mids, list):
                for mid in mids:
                    if isinstance(mid, int):
                        if ok:
                            confirmed_deleted.add(mid)
                        else:
                            failed_deleted.add(mid)

    errors: List[str] = []
    tracked_ids: set[int] = set()
    if isinstance(tg_msgs_state, dict):
        for v in tg_msgs_state.values():
            if isinstance(v, list):
                for item in v:
                    if isinstance(item, int):
                        tracked_ids.add(item)
    elif isinstance(tg_msgs_state, list):
        tracked_ids = {int(x) for x in tg_msgs_state if isinstance(x, int)}

    ephemeral_ids: set[int] = set()
    if isinstance(ephemeral_state, dict):
        for k in ephemeral_state.keys():
            try:
                ephemeral_ids.add(int(k))
            except Exception:
                pass
    elif isinstance(ephemeral_state, list):
        for item in ephemeral_state:
            if isinstance(item, dict) and isinstance(item.get("message_id"), int):
                ephemeral_ids.add(item["message_id"])
            elif isinstance(item, int):
                ephemeral_ids.add(item)

    if tg_msgs_state is not None:
        for mid in failed_deleted:
            if mid not in tracked_ids:
                errors.append(f"Unconfirmed delete msg_id={mid} was prematurely removed from .tg_msgs")
    if ephemeral_state is not None:
        for mid in failed_deleted:
            if mid in sent_ids and mid not in ephemeral_ids:
                errors.append(f"Unconfirmed delete msg_id={mid} was prematurely removed from ephemeral state")

    if errors:
        return False, errors
    return True, [
        f"Message parity OK (sent={len(sent_ids)}, confirmed_del={len(confirmed_deleted)}, failed_del={len(failed_deleted)})"
    ]


def check_zero_secret_leakage(artifact_dir: Path, canaries: Sequence[str]) -> Tuple[bool, List[str]]:
    """Invariant 4: Canary secrets must never appear in any artifact file."""
    active_canaries = [c for c in canaries if c]
    if not active_canaries:
        return True, ["No canary secrets configured for scan"]
    leaks: List[str] = []
    for p in sorted(artifact_dir.rglob("*")):
        if not p.is_file() or p.name in ("SHA256SUMS.txt", "reconciliation_report.json"):
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for c in active_canaries:
            if c in text:
                leaks.append(f"Canary secret leaked in {p.relative_to(artifact_dir)}")
    return (len(leaks) == 0), (leaks or [f"Zero secret leakage across {len(active_canaries)} canary token(s)"])



BUILTIN_SECRET_PATTERNS = (
    ("nvapi-", re.compile(r"nvapi-[A-Za-z0-9_-]{12,}")),
    ("AIzaSy", re.compile(r"AIzaSy[A-Za-z0-9_-]{20,}")),
    ("sk-ant-", re.compile(r"sk-ant-[A-Za-z0-9_-]{12,}")),
    ("sk-proj-", re.compile(r"sk-proj-[A-Za-z0-9_-]{12,}")),
    ("telegram_bot_token", re.compile(r"\bbot[0-9]{6,}:[A-Za-z0-9_-]{30,}\b")),
)


def check_wire_http_parity(wire_events: List[Dict[str, Any]], *, require_non_empty: bool = False) -> Tuple[bool, List[str]]:
    """Verify every captured Telegram wire event returned HTTP 200 and ok=true."""
    if not wire_events:
        if require_non_empty:
            return False, ["Zero Telegram wire events captured during strict live rehearsal"]
        return True, ["No wire events to validate"]
    errors: List[str] = []
    method_counts: Dict[str, int] = defaultdict(int)
    for idx, ev in enumerate(wire_events, 1):
        method = str(ev.get("method") or "unknown")
        method_counts[method] += 1
        status = ev.get("status")
        err = ev.get("error")
        resp = ev.get("response") if isinstance(ev.get("response"), dict) else {}
        ok = resp.get("ok")
        desc = str(resp.get("description") or "")
        desc_low = desc.lower()
        if method in ("deleteMessage", "deleteMessages") and status == 400 and "message to delete not found" in desc_low:
            continue
        if method == "deleteForumTopic" and status == 400 and (
            "topic_id_invalid" in desc_low or "topic_deleted" in desc_low or "topic not found" in desc_low
        ):
            continue
        if status != 200 or ok is not True or err:
            desc_part = f" desc={desc!r}" if desc else ""
            errors.append(
                f"Wire event #{idx} ({method}) failed: status={status} ok={ok}{desc_part} error={err}"
            )
    summary = ", ".join(f"{k}={v}" for k, v in sorted(method_counts.items()))
    if errors:
        return False, errors
    return True, [f"All {len(wire_events)} wire calls returned HTTP 200 ok=true ({summary})"]


def check_daemon_tracebacks(artifact_dir: Path) -> Tuple[bool, List[str]]:
    """Verify sliced arouter-fleet.log contains zero Python tracebacks."""
    log_path = artifact_dir / "arouter-fleet.log"
    if not log_path.is_file():
        return True, ["No arouter-fleet.log slice present (skipped)"]
    text = log_path.read_text(encoding="utf-8", errors="replace")
    hits = [
        f"line {i}: {ln.strip()}"
        for i, ln in enumerate(text.splitlines(), 1)
        if "Traceback (most recent call last):" in ln
    ]
    if hits:
        return False, [f"Daemon traceback detected in arouter-fleet.log: {h}" for h in hits[:10]]
    return True, [f"Zero Python tracebacks in arouter-fleet.log ({len(text.splitlines())} lines)"]


def check_builtin_secret_patterns(artifact_dir: Path) -> Tuple[bool, List[str]]:
    """Scan artifact files for raw API key or Telegram bot token leaks."""
    leaks: List[str] = []
    for f in sorted(artifact_dir.rglob("*")):
        if not f.is_file() or f.name in ("SHA256SUMS.txt", "reconciliation_report.json"):
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for label, pat in BUILTIN_SECRET_PATTERNS:
            if pat.search(text):
                leaks.append(f"Potential secret ({label}) leaked in {f.relative_to(artifact_dir)}")
    if leaks:
        return False, leaks
    return True, ["Zero built-in API key/token prefixes detected across artifacts"]


def _find_campaign_yaml(artifact_dir: Path) -> Optional[Path]:
    run_prefixed = artifact_dir / f"{artifact_dir.name}.yaml"
    if run_prefixed.is_file():
        return run_prefixed
    for cand in sorted(artifact_dir.glob("UAT_*.yaml")):
        if cand.is_file():
            return cand
    for cand in sorted(artifact_dir.glob("*.yaml")):
        if cand.is_file():
            return cand
    return None


def check_attestation_completeness(
    artifact_dir: Path,
    *,
    require_full_suite: bool = False,
    expected_sha: Optional[str] = None,
) -> Tuple[bool, List[str]]:
    """Verify interactive attestation_state.json has zero FAIL/PENDING and no partial --only filter on full release gates."""
    yaml_path = _find_campaign_yaml(artifact_dir)
    if yaml_path is not None:
        import yaml
        try:
            ydata = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
        except Exception:
            return False, [f"{yaml_path.name} is corrupt YAML"]
        if not isinstance(ydata, dict):
            return False, [f"{yaml_path.name} is not a YAML mapping"]
        items = ydata.get("items") or {}
        selected = ydata.get("selected_slugs") or list(items.keys())
        skippable = set(ydata.get("skippable_slugs") or [])
        only_raw = str(ydata.get("only_raw") or "").strip()
        notes: List[str] = []
        if require_full_suite and only_raw:
            notes.append(f"Partial --only filter '{only_raw}' not allowed on full release gate")
        for slug in selected:
            rec = items.get(slug) if isinstance(items, dict) else None
            st = str((rec or {}).get("status") or "PENDING").upper()
            if st == "FAIL":
                notes.append(f"UAT item {slug} recorded FAIL")
            elif st == "PENDING":
                notes.append(f"UAT item {slug} is still PENDING")
            elif st == "SKIP" and require_full_suite and slug not in skippable:
                notes.append(f"Non-skippable UAT item {slug} was SKIPPED")
        return (len(notes) == 0), (notes or [f"All {len(selected)} campaign items attested cleanly"])

    state_path = artifact_dir / "attestation_state.json"
    if not state_path.is_file():
        return True, ["No attestation_state.json present (non-interactive run)"]
    state = _read_json(state_path)
    if not isinstance(state, dict):
        return False, ["attestation_state.json is corrupt or not a JSON object"]

    errors: List[str] = []
    rec_sha = str(state.get("candidate_sha") or "")
    if expected_sha and rec_sha and expected_sha != "unknown" and rec_sha != expected_sha:
        errors.append(f"Attestation SHA mismatch: state has {rec_sha}, expected {expected_sha}")

    only_raw = str(state.get("only_raw") or "").strip()
    if require_full_suite and only_raw:
        errors.append(f"Partial --only filter ({only_raw!r}) cannot satisfy full release qualification")

    catalogue_ids = [str(x) for x in (state.get("catalogue_ids") or [])]
    skippable_ids = {str(x) for x in (state.get("skippable_ids") or [])}
    results = state.get("results") if isinstance(state.get("results"), dict) else {}

    for cid in catalogue_ids:
        rec = results.get(cid) if isinstance(results.get(cid), dict) else {}
        st = str(rec.get("status") or "PENDING")
        if st == "FAIL":
            errors.append(f"UAT item {cid} recorded FAIL")
        elif require_full_suite and st == "PENDING":
            errors.append(f"UAT item {cid} is still PENDING")
        elif require_full_suite and st == "SKIP" and cid not in skippable_ids:
            errors.append(f"UAT item {cid} was SKIPped but is not marked skippable for release qualification")

    for cid, rec in sorted(results.items()):
        if cid not in catalogue_ids and isinstance(rec, dict) and rec.get("status") == "FAIL":
            errors.append(f"UAT item {cid} recorded FAIL")

    if errors:
        return False, errors
    return True, [f"Attestation state verified ({len(results)} recorded, full_suite={require_full_suite})"]


def check_preflight_smoke(artifact_dir: Path, *, require_smoke: bool = False) -> Tuple[bool, List[str]]:
    """Verify Layer 2 abench smoke summary if present or required."""
    smoke_path = artifact_dir / "preflight_smoke.json"
    if not smoke_path.is_file():
        if require_smoke:
            return False, ["Missing preflight_smoke.json required for release qualification"]
        return True, ["No preflight_smoke.json present (smoke opt-in not requested)"]
    data = _read_json(smoke_path)
    if not isinstance(data, dict):
        return False, ["preflight_smoke.json is unreadable"]
    if not data.get("pass"):
        return False, [f"Layer 2 pre-flight smoke failed (rc={data.get('returncode')})"]
    return True, [f"Layer 2 pre-flight smoke PASS (run_dir={data.get('smoke_run_dir', '-')})"]


def write_sha256sums(artifact_dir: Path) -> Path:
    out = artifact_dir / "SHA256SUMS.txt"
    lines: List[str] = []
    for p in sorted(artifact_dir.rglob("*")):
        if not p.is_file() or p.name == "SHA256SUMS.txt":
            continue
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        lines.append(f"{digest}  {p.relative_to(artifact_dir)}")
    out.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return out


def _detect_commit_sha(cwd: Optional[Path] = None) -> str:
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def append_ledger(
    ledger_path: Path,
    *,
    commit_sha: str,
    profile: str,
    passed: bool,
    artifact_dir: Path,
    candidate_ref: Optional[str] = None,
    attest_owner: Optional[str] = None,
    sha256sums_sha256: Optional[str] = None,
) -> Dict[str, Any]:
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    record: Dict[str, Any] = {
        "date_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "commit_sha": commit_sha,
        "profile": profile,
        "pass": bool(passed),
        "artifact_dir": str(artifact_dir),
    }
    if candidate_ref:
        record["candidate_ref"] = candidate_ref
    if attest_owner:
        record["attest_owner"] = attest_owner
    if sha256sums_sha256:
        record["sha256sums_sha256"] = sha256sums_sha256
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, sort_keys=False) + "\n")
    return record


def reconcile(
    artifact_dir: Path,
    *,
    canaries: Sequence[str] = (),
    notify_disabled: bool = False,
    topics_registry: Path = DEFAULT_TOPICS_REGISTRY,
    ledger_path: Optional[Path] = None,
    profile: str = "smoke",
    commit_sha: Optional[str] = None,
    strict_live: bool = False,
    require_full_suite: bool = False,
    require_smoke: bool = False,
    candidate_ref: Optional[str] = None,
    attest_owner: Optional[str] = None,
) -> Dict[str, Any]:
    wire_events = _read_jsonl(artifact_dir / "tg_wire.jsonl")
    router_events = _read_jsonl(artifact_dir / "router_events.jsonl")
    topics_data = _read_json(artifact_dir / "topics.json")
    sessions_meta = _read_json(artifact_dir / "sessions_meta.json")
    tg_msgs_state = _read_json(artifact_dir / "tg_msgs.json")
    ephemeral_state = _read_json(artifact_dir / "ephemeral.json")

    transcript_md = render_telegram_transcript(wire_events, topics_data=topics_data)
    topics_md = (
        _render_topics_status_md()
        if topics_registry == DEFAULT_TOPICS_REGISTRY
        else _render_topics_status_md(topics_registry)
    )
    (artifact_dir / "telegram_transcript.md").write_text(topics_md + "\n" + transcript_md, encoding="utf-8")

    inv1_ok, inv1_notes = check_lineage(sessions_meta)
    inv2_ok, inv2_notes = check_event_to_wire_parity(router_events, wire_events, notify_disabled=notify_disabled)
    inv3_ok, inv3_notes = check_topic_and_message_parity(wire_events, tg_msgs_state, ephemeral_state)
    inv4_ok, inv4_notes = check_zero_secret_leakage(artifact_dir, canaries)

    checks = [inv1_ok, inv2_ok, inv3_ok, inv4_ok]
    invariants: Dict[str, Any] = {
        "lineage_integrity": {"pass": inv1_ok, "notes": inv1_notes},
        "event_to_wire_parity": {"pass": inv2_ok, "notes": inv2_notes},
        "topic_and_message_parity": {"pass": inv3_ok, "notes": inv3_notes},
        "zero_secret_leakage": {"pass": inv4_ok, "notes": inv4_notes},
    }
    if strict_live:
        http_ok, http_notes = check_wire_http_parity(wire_events, require_non_empty=(not notify_disabled))
        tb_ok, tb_notes = check_daemon_tracebacks(artifact_dir)
        pat_ok, pat_notes = check_builtin_secret_patterns(artifact_dir)
        att_ok, att_notes = check_attestation_completeness(
            artifact_dir,
            require_full_suite=require_full_suite,
            expected_sha=commit_sha,
        )
        smk_ok, smk_notes = check_preflight_smoke(artifact_dir, require_smoke=require_smoke)
        invariants["wire_http_200_parity"] = {"pass": http_ok, "notes": http_notes}
        invariants["zero_daemon_tracebacks"] = {"pass": tb_ok, "notes": tb_notes}
        invariants["zero_builtin_secret_leaks"] = {"pass": pat_ok, "notes": pat_notes}
        invariants["attestation_completeness"] = {"pass": att_ok, "notes": att_notes}
        invariants["preflight_smoke"] = {"pass": smk_ok, "notes": smk_notes}
        checks.extend([http_ok, tb_ok, pat_ok, att_ok, smk_ok])

    overall_ok = all(checks)
    resolved_sha = commit_sha or _detect_commit_sha(Path(__file__).resolve().parent)
    report: Dict[str, Any] = {
        "date_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "artifact_dir": str(artifact_dir),
        "commit_sha": resolved_sha,
        "profile": profile,
        "pass": overall_ok,
        "wire_event_count": len(wire_events),
        "invariants": invariants,
    }
    if candidate_ref:
        report["candidate_ref"] = candidate_ref
    if attest_owner:
        report["attest_owner"] = attest_owner

    (artifact_dir / "reconciliation_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    sums_path = write_sha256sums(artifact_dir)
    sums_digest = hashlib.sha256(sums_path.read_bytes()).hexdigest()
    if ledger_path is not None:
        append_ledger(
            ledger_path,
            commit_sha=resolved_sha,
            profile=profile,
            passed=overall_ok,
            artifact_dir=artifact_dir,
            candidate_ref=candidate_ref,
            attest_owner=attest_owner,
            sha256sums_sha256=sums_digest,
        )
    return report


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Reconcile a 4-stream atools rehearsal artifact folder.")
    ap.add_argument("artifact_dir", type=Path)
    ap.add_argument("--canary", action="append", default=[], help="Canary secret that must not appear in artifacts")
    ap.add_argument("--notify-disabled", action="store_true", help="Expect 0 outbound Telegram wire calls")
    ap.add_argument(
        "--topics-registry",
        type=Path,
        default=DEFAULT_TOPICS_REGISTRY,
        help="Path to arouter-fleet.topics.json registry",
    )
    ap.add_argument("--ledger", type=Path, default=None, help="Optional rehearsals_ledger.jsonl path to append")
    ap.add_argument("--profile", default="smoke", help="Rehearsal profile name recorded in ledger")
    ap.add_argument("--commit-sha", default=None, help="Override commit SHA recorded in ledger")
    ap.add_argument("--strict-live", action="store_true", help="Enforce HTTP 200 wire parity, 0 daemon tracebacks, and built-in secret scan")
    ap.add_argument("--require-full-suite", action="store_true", help="Reject partial --only runs, PENDING items, or unapproved SKIPs")
    ap.add_argument("--require-smoke", action="store_true", help="Require passing preflight_smoke.json in artifact_dir")
    ap.add_argument("--candidate-ref", default=None, help="Candidate branch/ref attested by this run")
    ap.add_argument("--attest-owner", default=None, help="Owner/operator identity recorded in attestation")
    ap.add_argument("--compact-campaign", default="", help="Fold artifacts into UAT_REPORT.md + <campaign>.yaml and remove intermediates")
    args = ap.parse_args(argv)
    report = reconcile(
        args.artifact_dir,
        canaries=args.canary,
        notify_disabled=args.notify_disabled,
        topics_registry=args.topics_registry,
        ledger_path=args.ledger,
        profile=args.profile,
        commit_sha=args.commit_sha,
        strict_live=args.strict_live,
        require_full_suite=args.require_full_suite,
        require_smoke=args.require_smoke,
        candidate_ref=args.candidate_ref,
        attest_owner=args.attest_owner,
    )
    print(json.dumps(report, indent=2))
    if args.compact_campaign:
        import hashlib, yaml
        art_dir = Path(args.artifact_dir)
        camp_yaml = art_dir / f"{args.compact_campaign}.yaml"
        if not camp_yaml.is_file():
            for fallback_name in (f"{art_dir.name}.yaml", "UAT_decompose_pre_merge_v2.yaml"):
                cand = art_dir / fallback_name
                if cand.is_file():
                    camp_yaml = cand
                    break
        if camp_yaml.is_file():
            try:
                from test.uat_attestations.attest_playbook import _render_report
            except ImportError:
                import sys as _sys
                _sys.path.insert(0, str(Path(__file__).resolve().parent))
                from attest_playbook import _render_report  # type: ignore

            state = yaml.safe_load(camp_yaml.read_text(encoding="utf-8")) or {}
            state["reconciliation"] = {
                "pass": bool(report.get("pass")),
                "wire_event_count": int(report.get("wire_event_count") or 0),
                "invariants": report.get("invariants") or {},
            }
            wire_errs = list(((report.get("invariants") or {}).get("wire_http_200_parity") or {}).get("notes") or [])
            fleet_tail: List[str] = []
            flog = art_dir / "arouter-fleet.log"
            if flog.is_file():
                flines = flog.read_text(encoding="utf-8", errors="replace").splitlines()
                err_lines = [ln for ln in flines if "Traceback" in ln or "ERROR" in ln or "Exception" in ln]
                fleet_tail = err_lines[-30:] if err_lines else []

            camp_yaml.write_text(yaml.safe_dump(state, sort_keys=False, allow_unicode=True, width=110), encoding="utf-8")
            checksums = {camp_yaml.name: hashlib.sha256(camp_yaml.read_bytes()).hexdigest()}
            report_md = _render_report(
                state,
                reconciliation=report,
                wire_errors=wire_errs,
                fleet_log_tail=fleet_tail,
                checksums=checksums,
            )
            out_report_name = f"{art_dir.name}_REPORT.md" if camp_yaml.stem == art_dir.name else "UAT_REPORT.md"
            (art_dir / out_report_name).write_text(report_md, encoding="utf-8")
            for clutter in (
                "attestation_state.json",
                "reconciliation_report.json",
                "telegram_transcript.md",
                "tg_wire.jsonl",
                "arouter-fleet.log",
                "SHA256SUMS.txt",
                "PLAYBOOK_ATTESTATION_REPORT.md",
            ):
                cp = art_dir / clutter
                if cp.is_file():
                    cp.unlink()
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
