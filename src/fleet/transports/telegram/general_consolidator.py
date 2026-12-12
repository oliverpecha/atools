"""Pre-48h group-specific consolidation, overflow archiving, and >48h bug accounting for #General.

DEV POLICY NOTE (#General Control-Plane Contract):
- Telegram #General is used as an interactive fleet control-plane workaround prior
  to a dedicated app.
- Do NOT manually pin messages, rename #General/the group, or alter group members:
  native Telegram service notices cannot be bot-deleted or consolidated.
- Every tracked #General message must either expire ephemerally, refresh in place
  (#General Guide), roll into its group-specific consolidated digest before
  Telegram's 48-hour Bot API deletion ceiling, or be emitted as an explicit
  archived overflow digest card (left fixed past 48h for manual removal).
- Any non-archived tracked #General message observed at >= 48h is a defect (e.g.,
  missed rollover or prolonged daemon downtime) and is explicitly logged and
  persisted in arouter-fleet.general_anomalies.json without HTTP 400 delete calls.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from fleet.transports.telegram import topic_store as _topic_store

PERSISTENT_GROUPS: Tuple[str, ...] = ("removal_recap", "bench_alert", "ops_error")

GROUP_HEADERS: Dict[str, str] = {
    "removal_recap": "🧹 **Consolidated Topic Removals ({count})**",
    "bench_alert": "📊 **Consolidated [abench] Alerts ({count})**",
    "ops_error": "⚠️ **Consolidated Operational & Error Notices ({count})**",
}

ARCHIVED_GROUP_HEADERS: Dict[str, str] = {
    "removal_recap": "🗄️ **Archived Topic Removals ({count})**",
    "bench_alert": "🗄️ **Archived [abench] Alerts ({count})**",
    "ops_error": "🗄️ **Archived Operational & Error Notices ({count})**",
}

ARCHIVED_FOOTER_NOTE: str = (
    "📌 Archived overflow — stays fixed past 48h (delete manually if desired)."
)

TELEGRAM_DELETE_LIMIT_S: float = 48.0 * 3600.0
DEFAULT_CONSOLIDATE_AGE_S: float = 36.0 * 3600.0
DEFAULT_CONSOLIDATE_INTERVAL_S: float = 1800.0
DIGEST_MAX_CHARS: int = 3500
SUMMARY_MAX_CHARS: int = 96

_MD_NOISE_RE = re.compile(r"[*_~`]+")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def general_consolidate_age_s() -> float:
    raw = os.environ.get("ATOOLS_GENERAL_CONSOLIDATE_AGE_S", "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return DEFAULT_CONSOLIDATE_AGE_S


def general_consolidate_interval_s() -> float:
    raw = os.environ.get("ATOOLS_GENERAL_CONSOLIDATE_INTERVAL_S", "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return DEFAULT_CONSOLIDATE_INTERVAL_S


def _clean_line(text: str, limit: int = SUMMARY_MAX_CHARS) -> str:
    raw = _HTML_TAG_RE.sub(" ", str(text or ""))
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    joined = " ".join(lines[:2]) if lines else ""
    cleaned = _WS_RE.sub(" ", _MD_NOISE_RE.sub("", joined)).strip()
    if len(cleaned) > limit:
        return cleaned[: max(1, limit - 1)].rstrip() + "…"
    return cleaned


def compact_general_summary(
    text: str,
    *,
    group: str = "ops_error",
    session_name: str = "",
) -> str:
    """Produce a single compact line (<= 96 chars) suitable for group consolidation."""
    raw = _HTML_TAG_RE.sub(" ", str(text or ""))
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]

    if group == "removal_recap":
        header_0 = (
            _MD_NOISE_RE.sub("", lines[0]).rstrip(" •").strip()
            if lines
            else (session_name or "topic")
        )
        reason = ""
        for ln in lines[1:4]:
            low = ln.lower()
            if "removed after" in low:
                reason = _MD_NOISE_RE.sub("", ln).replace("removed after", "").strip()
                break
        if reason:
            base = f"`{header_0}` ({reason})"
        elif lines and lines[0].startswith("🗑️"):
            base = _clean_line(lines[0], limit=SUMMARY_MAX_CHARS)
        else:
            base = f"`{header_0}` removed"
        if len(base) > SUMMARY_MAX_CHARS:
            return base[: SUMMARY_MAX_CHARS - 1].rstrip() + "…"
        return base

    if group == "bench_alert":
        first = lines[0] if lines else (session_name or "[abench]")
        return _clean_line(first, limit=SUMMARY_MAX_CHARS)

    if group == "user":
        snip = _clean_line(raw, limit=max(20, SUMMARY_MAX_CHARS - 8))
        return f"👤 {snip}" if snip else "👤 (message)"

    return _clean_line(raw, limit=SUMMARY_MAX_CHARS) or (session_name or "notice")


def classify_general_message(
    session_name: str,
    body_text: str,
    *,
    extra: Optional[Dict[str, Any]] = None,
    is_ephemeral: bool = False,
) -> Dict[str, Any]:
    """Classify a #General outbound message into tracking metadata for topic_store."""
    ex = extra or {}
    explicit_group = str(ex.get("general_group") or "").strip().lower()
    is_digest = bool(ex.get("general_is_digest"))
    is_archived = bool(ex.get("general_is_archived"))
    digest_items = ex.get("general_digest_items")

    stripped = (body_text or "").lstrip()
    if is_archived or explicit_group == "archived_digest":
        group = "archived_digest"
    elif explicit_group:
        group = explicit_group
    elif is_ephemeral or ex.get("ttl_s") is not None:
        group = "ephemeral"
    elif stripped.startswith("#General Guide"):
        group = "guide"
    elif stripped.startswith("[abench]") or (session_name or "").startswith("abench-"):
        group = "bench_alert"
    elif "removed after " in (body_text or "").lower() or stripped.startswith("🗑️"):
        group = "removal_recap"
    else:
        group = "ops_error"

    meta: Dict[str, Any] = {"group": group}
    if is_archived or group == "archived_digest":
        meta["archived"] = True
        meta["is_digest"] = True
        meta["summary"] = f"archived_digest({len(digest_items) if isinstance(digest_items, list) else 0})"
    elif is_digest and isinstance(digest_items, list):
        meta["is_digest"] = True
        meta["items"] = [str(x).strip() for x in digest_items if str(x).strip()]
        meta["summary"] = f"digest({group}, {len(meta['items'])})"
    elif group not in ("guide", "ephemeral"):
        meta["summary"] = compact_general_summary(
            body_text, group=group, session_name=session_name
        )
    return meta


def _render_active_digest(group: str, items: Sequence[str]) -> str:
    header_tpl = GROUP_HEADERS.get(group, GROUP_HEADERS["ops_error"])
    hdr = header_tpl.format(count=len(items))
    body_lines = [f"- {ln}" for ln in items]
    return "\n".join([hdr, "──────", *body_lines])


def _render_archived_digest(group: str, items: Sequence[str]) -> str:
    header_tpl = ARCHIVED_GROUP_HEADERS.get(group, ARCHIVED_GROUP_HEADERS["ops_error"])
    hdr = header_tpl.format(count=len(items))
    body_lines = [f"- {ln}" for ln in items]
    return "\n".join([hdr, "──────", *body_lines, "──────", ARCHIVED_FOOTER_NOTE])


def plan_group_digest_cards(
    group: str,
    items: Sequence[str],
    *,
    max_chars: int = DIGEST_MAX_CHARS,
) -> Tuple[List[Tuple[str, List[str]]], str, List[str]]:
    """Split a group's items into (archived_cards, active_text, active_items).

    When all items fit inside one rolling active card (<= max_chars), no archived
    card is produced. Once items exceed max_chars, oldest items are packed into
    full archived digest card(s) (each <= max_chars with manual-removal note) and
    the remaining newest items stay in the fresh rolling active digest card.
    """
    clean_items = [str(x).strip() for x in items if str(x).strip()]
    if not clean_items:
        return [], "", []

    full_active = _render_active_digest(group, clean_items)
    if len(full_active) <= max_chars:
        return [], full_active, clean_items

    archived_cards: List[Tuple[str, List[str]]] = []
    remaining = list(clean_items)

    while remaining and len(_render_active_digest(group, remaining)) > max_chars:
        pack: List[str] = []
        for idx, item in enumerate(remaining):
            cand = pack + [item]
            if len(_render_archived_digest(group, cand)) <= max_chars:
                pack.append(item)
            else:
                if not pack:
                    # Single item alone exceeds max_chars; truncate it so we always make progress
                    budget = max(24, max_chars - len(_render_archived_digest(group, ["x"])) - 4)
                    pack.append(item[:budget].rstrip() + "…")
                    remaining = remaining[1:]
                else:
                    remaining = remaining[idx:]
                break
        else:
            # All remaining items fit in an archived card, even though active slightly exceeded?
            # Archive all but the newest item so active still has fresh tail, unless only 1 item.
            if len(pack) > 1:
                pack = pack[:-1]
                remaining = remaining[len(pack) :]
            else:
                remaining = []
        archived_cards.append((_render_archived_digest(group, pack), pack))

    if not remaining:
        return archived_cards, "", []
    return archived_cards, _render_active_digest(group, remaining), remaining


def consolidate_expiring_general_messages(
    *,
    now: Optional[float] = None,
    consolidate_age_s: Optional[float] = None,
    max_chars: int = DIGEST_MAX_CHARS,
    cfg: Optional[Dict[str, Any]] = None,
    meta_dir_fn: Callable[[], Path],
    dedicated_topic_id_fn: Callable[[str], Optional[int]],
    send_digest_fn: Callable[[str, str, List[str]], Optional[int]],
    send_archived_fn: Optional[Callable[[str, str, List[str]], Optional[int]]] = None,
    delete_messages_fn: Callable[..., Any],
    load_ephemeral_fn: Callable[[], List[Dict[str, Any]]],
    save_ephemeral_fn: Callable[[List[Dict[str, Any]]], None],
    load_guide_msg_id_fn: Callable[[], int],
    bump_guide_fn: Callable[[], int],
    log_fn: Optional[Callable[[str], None]] = None,
    fleet_session_name: str = "arouter-fleet",
) -> Dict[str, Any]:
    """Roll expiring (36h..48h) #General cards into per-group digests, archive overflow, and log >=48h bugs."""
    cur = time.time() if now is None else float(now)
    eff_age = general_consolidate_age_s() if consolidate_age_s is None else float(consolidate_age_s)
    age_thresh = max(60.0, min(eff_age, TELEGRAM_DELETE_LIMIT_S - 600.0))

    skip_owned = _topic_store.topic_owned_message_ids(
        meta_dir_fn=meta_dir_fn,
        dedicated_topic_id_fn=dedicated_topic_id_fn,
    )
    guide_mid = 0
    try:
        guide_mid = int(load_guide_msg_id_fn() or 0)
    except Exception:
        guide_mid = 0

    records_by_mid: Dict[int, Tuple[str, Dict[str, Any]]] = {}
    touched_sessions: Set[str] = {fleet_session_name}
    meta_d = meta_dir_fn()
    scan_names: List[str] = [fleet_session_name]
    if meta_d.is_dir():
        for mf in sorted(meta_d.glob("*.tg_msgs")):
            sname = mf.name[: -len(".tg_msgs")]
            if sname and sname != fleet_session_name:
                scan_names.append(sname)

    for sname in scan_names:
        for row in _topic_store.load_topic_message_records(sname, meta_dir_fn=meta_dir_fn):
            mid = int(row.get("id") or 0)
            thread = int(row.get("thread") or 0)
            if mid <= 0 or mid in skip_owned or thread > 1:
                continue
            if mid not in records_by_mid:
                records_by_mid[mid] = (sname, row)
                touched_sessions.add(sname)

    anomalies: List[Dict[str, Any]] = []
    expired_prune_ids: Set[int] = set()
    orphan_ephemeral_ids: List[int] = []
    tracked_guide_ids: Set[int] = set()
    expiring_by_group: Dict[str, List[Tuple[int, Dict[str, Any]]]] = {
        g: [] for g in PERSISTENT_GROUPS
    }
    fresh_digest_by_group: Dict[str, List[Tuple[int, Dict[str, Any]]]] = {
        g: [] for g in PERSISTENT_GROUPS
    }
    needs_guide_refresh = False

    for mid in sorted(records_by_mid.keys()):
        sname, row = records_by_mid[mid]
        ts = float(row.get("ts") or 0.0)
        if ts <= 0.0:
            continue
        age_s = cur - ts
        raw_group = str(row.get("group") or "").strip().lower()
        is_archived = bool(row.get("archived")) or raw_group == "archived_digest"

        # Archived overflow digest cards stay fixed past 48h by design (no rollover, no bug anomaly)
        if is_archived:
            if age_s >= TELEGRAM_DELETE_LIMIT_S:
                expired_prune_ids.add(mid)
            continue

        if mid == guide_mid or raw_group == "guide":
            group = "guide"
            tracked_guide_ids.add(mid)
        elif raw_group in PERSISTENT_GROUPS:
            group = raw_group
        elif raw_group == "ephemeral":
            group = "ephemeral"
        elif raw_group == "user":
            group = "ops_error"
        elif sname.startswith("abench-"):
            group = "bench_alert"
        else:
            group = "ops_error"

        if age_s >= TELEGRAM_DELETE_LIMIT_S:
            anomalies.append(
                {
                    "id": mid,
                    "session": sname,
                    "group": group,
                    "age_h": round(age_s / 3600.0, 2),
                    "summary": str(row.get("summary") or ""),
                    "detected_at": cur,
                    "source": "consolidator",
                }
            )
            expired_prune_ids.add(mid)
            if group == "guide":
                needs_guide_refresh = True
            continue

        if age_s >= age_thresh:
            if group == "guide":
                needs_guide_refresh = True
            elif group == "ephemeral":
                orphan_ephemeral_ids.append(mid)
            else:
                expiring_by_group[group].append((mid, row))
        else:
            if group in PERSISTENT_GROUPS and row.get("is_digest"):
                fresh_digest_by_group[group].append((mid, row))

    if guide_mid > 0 and guide_mid not in records_by_mid:
        gpath = meta_d / f"{fleet_session_name}.guide_msg_id"
        if gpath.is_file():
            try:
                g_age = cur - float(gpath.stat().st_mtime)
                if g_age >= age_thresh:
                    needs_guide_refresh = True
            except Exception:
                pass

    if anomalies:
        _topic_store.record_general_expiry_anomalies(anomalies, meta_dir_fn=meta_dir_fn)
        if log_fn is not None:
            mids_str = ",".join(str(a["id"]) for a in anomalies[:10])
            log_fn(
                f"BUG: {len(anomalies)} #General message(s) aged >=48h past Bot API delete limit "
                f"(mids=[{mids_str}]; logged to general_anomalies.json)"
            )

    result: Dict[str, Any] = {
        "consolidated_groups": {},
        "archived_cards": 0,
        "deleted_ephemeral": 0,
        "anomalies": len(anomalies),
        "guide_refreshed": False,
    }
    confirmed_prune: Set[int] = set(expired_prune_ids)
    posted_any_card = False

    if orphan_ephemeral_ids:
        res_eph = delete_messages_fn(orphan_ephemeral_ids, cfg=cfg)
        if isinstance(res_eph, (list, set, tuple)):
            wiped_eph = {int(x) for x in res_eph if int(x) in set(orphan_ephemeral_ids)}
        else:
            cnt = int(res_eph or 0)
            wiped_eph = set(orphan_ephemeral_ids) if cnt >= len(orphan_ephemeral_ids) else set()
        confirmed_prune |= wiped_eph
        result["deleted_ephemeral"] = len(wiped_eph)

    archive_sender = send_archived_fn or send_digest_fn

    for group in PERSISTENT_GROUPS:
        exp_rows = expiring_by_group[group]
        if not exp_rows:
            continue
        merge_rows = sorted(
            fresh_digest_by_group[group] + exp_rows,
            key=lambda pair: (
                0 if pair[1].get("is_digest") else 1,
                float(pair[1].get("ts") or 0.0),
                pair[0],
            ),
        )
        items: List[str] = []
        source_mids: List[int] = []
        for mid, row in merge_rows:
            source_mids.append(mid)
            if row.get("is_digest") and isinstance(row.get("items"), list):
                items.extend(str(x).strip() for x in row["items"] if str(x).strip())
            else:
                snip = str(row.get("summary") or "").strip()
                if not snip:
                    snip = f"msg #{mid}"
                items.append(snip)

        archived_cards, active_text, active_items = plan_group_digest_cards(
            group, items, max_chars=max_chars
        )
        if not archived_cards and not active_text:
            continue

        archived_mids: List[int] = []
        archive_failed = False
        for arch_text, arch_items in archived_cards:
            amid = archive_sender(group, arch_text, arch_items)
            if not isinstance(amid, int) or isinstance(amid, bool) or amid <= 0:
                archive_failed = True
                break
            archived_mids.append(amid)
            posted_any_card = True
            _topic_store.remember_topic_message(
                fleet_session_name,
                amid,
                thread_id=0,
                meta_dir_fn=meta_dir_fn,
                meta={
                    "group": "archived_digest",
                    "archived": True,
                    "is_digest": True,
                    "summary": f"archived_digest({group}, {len(arch_items)})",
                },
                now=cur,
            )

        if archive_failed:
            continue

        new_mid: Optional[int] = None
        if active_text:
            cand_mid = send_digest_fn(group, active_text, active_items)
            if not isinstance(cand_mid, int) or isinstance(cand_mid, bool) or cand_mid <= 0:
                continue
            new_mid = cand_mid
            posted_any_card = True
            _topic_store.remember_topic_message(
                fleet_session_name,
                new_mid,
                thread_id=0,
                meta_dir_fn=meta_dir_fn,
                meta={
                    "group": group,
                    "is_digest": True,
                    "items": active_items,
                    "summary": f"digest({group}, {len(active_items)})",
                },
                now=cur,
            )

        res_del = delete_messages_fn(source_mids, cfg=cfg)
        if isinstance(res_del, (list, set, tuple)):
            wiped = {int(x) for x in res_del if int(x) in set(source_mids)}
        else:
            cnt = int(res_del or 0)
            wiped = set(source_mids) if cnt >= len(source_mids) else set()
        confirmed_prune |= wiped
        result["archived_cards"] += len(archived_mids)
        result["consolidated_groups"][group] = {
            "new_mid": new_mid,
            "archived_mids": archived_mids,
            "rolled_mids": len(source_mids),
            "deleted_mids": len(wiped),
            "active_items": len(active_items),
            "archived_items": sum(len(a_items) for _, a_items in archived_cards),
        }

    if posted_any_card or needs_guide_refresh:
        try:
            refreshed_mid = int(bump_guide_fn() or 0)
            result["guide_refreshed"] = refreshed_mid > 0
            if refreshed_mid > 0:
                confirmed_prune |= (tracked_guide_ids - {refreshed_mid})
                if guide_mid > 0 and guide_mid != refreshed_mid:
                    confirmed_prune.add(guide_mid)
        except Exception:
            result["guide_refreshed"] = False

    if confirmed_prune:
        for sname in touched_sessions:
            rem = [
                row
                for row in _topic_store.load_topic_message_records(sname, meta_dir_fn=meta_dir_fn)
                if int(row.get("id") or 0) not in confirmed_prune
            ]
            _topic_store.save_topic_message_records(sname, rem, meta_dir_fn=meta_dir_fn)
        keep_eph = [
            row
            for row in load_ephemeral_fn()
            if int(row.get("id") or 0) not in confirmed_prune
        ]
        save_ephemeral_fn(keep_eph)

    return result
