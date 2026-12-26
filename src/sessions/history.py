"""History record assembly and listing for the asessions CLI (split out of sessions/cli.py)."""
import datetime
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.duration import (
    DURATION_CELL_W,
    duration_shows_seconds,
    duration_to_seconds,
    format_duration_cell,
)
from core.terminal import (
    C,
    clip_visible,
    get_wrap_width,
    pad_visible,
    physical_rows,
    visible_width,
    wrap_indent,
)
from sessions.storage import (
    AmbiguousSessionError,
    get_unique_session_files,
    get_all_engine_session_files,
    resolve_session_path,
    delete_sessions,
)
from sessions.reader import (
    get_session_meta,
    enrich_meta_from_transcript,
    format_pretty_utc,
    format_table_utc,
    format_table_clock,
    display_model,
    parse_embedded_timestamp,
    clean_text,
    load_all_session_names,
    find_session_name,
    pick_display_name,
)
from sessions.renderers import format_inline_md, render_markdown


class _CliProxy:
    """Resolve names through the sessions.cli module object at call time.

    The test-suite monkeypatches attributes on sessions.cli (e.g. show_session,
    load_all_session_names, resolve_session_path). Routing lookups through the
    cli module keeps those patches effective after cli.py was decomposed into
    focused submodules.
    """

    def __getattr__(self, name):
        import sessions.cli as _cli_mod

        return getattr(_cli_mod, name)


_cli = _CliProxy()

def list_sessions() -> None:
    records = _cli.get_all_history_records(strict=False)
    if not records:
        print("No agent sessions found.")
        return
    print("\n" + "=" * 130)
    print(f" {'#':<4} {'ID':<10} {'NAME':<16} {'LABEL':<14} {'ELAPSED':<8} {'FINISHED':<12} {'ENGINE':<7} {'TIER':<8} {'MODEL':<14} QUERY")
    print("=" * 130)
    for r in records:
        idx = r["idx"]
        uid = r["uuid"][:16]
        name_disp = (r["name"] or "-")[:16]
        label_disp = (r["label"] or "—")[:14]
        dur = r["duration"]
        finished = r["finished"]
        tier_disp = (r["tier"] or "—")[:10]
        model_disp = (r["model"] or "-")[:14]
        q_raw = r.get("query") or "N/A"
        query = (q_raw[:38] + "..") if len(q_raw) > 38 else q_raw
        eng = (r.get("engine") or "grok")[:7]
        disp_uid = re.sub(r"^\d{4}(\d{4}_\d+)$", r"\1", uid) if re.match(r"^20\d{6}_\d+$", uid) else uid[:8]
        id_cell = f"[{disp_uid:<8}]"
        owner = str(r.get("owner_user") or "")
        try:
            from sessions.multi_uid import should_show_owner
            owner_bit = f" @{owner}" if should_show_owner(owner) else ""
        except Exception:
            owner_bit = ""
        print(
            f" {idx:<4} {id_cell:<10} {name_disp:<16} {label_disp:<14} {dur:<8} "
            f"{finished:<12} {eng:<7} {tier_disp:<8} {model_disp:<14} {query}{owner_bit}"
        )
    print("=" * 130)
    print("💡 Run 'asessions <id|label|#>' to view full execution transcript.")
    print("💡 Run 'asessions <id|label|#> --summary' for metadata and token economics.")
    print("💡 Run 'asessions rm <id|label|#...>' to delete test sessions.\n")


def get_all_history_records(limit: Optional[int] = None, *, strict: bool = True):
    from sessions.reader import get_goose_sessions, match_goose_session_for_arouter
    from sessions.storage import list_canonical_sessions, parse_utc_to_epoch, _first_user_query
    from core.duration import format_compact_duration

    session_records = _cli.load_all_session_names()
    combined = []
    seen_canonical_ids = set()
    seen_native_ids = set()

    _goose_main_box: List[Optional[list]] = [None]
    def _goose_main():
        # Load the main Goose DB session list at most once per list run and share
        # it with match_goose_session_for_arouter instead of re-scanning per row.
        if _goose_main_box[0] is None:
            try:
                _goose_main_box[0] = get_goose_sessions(light=True)
            except TypeError:
                # Test doubles may replace get_goose_sessions with a no-kwarg lambda.
                _goose_main_box[0] = get_goose_sessions()
        return _goose_main_box[0]

    for cmeta in list_canonical_sessions():
        cid = str(cmeta.get("id") or "")
        if not cid or cid in seen_canonical_ids:
            continue
        seen_canonical_ids.add(cid)
        native_id = str(cmeta.get("engine_session_id") or "").strip()
        if native_id:
            seen_native_ids.add(native_id)

        sdir = Path(cmeta["_canonical_dir"])
        label = str(cmeta.get("label") or cmeta.get("session") or cid)
        engine = str(cmeta.get("engine") or "grok").lower()
        tier = str(cmeta.get("tier") or "—")
        model = str(cmeta.get("model") or "-")
        c_sec = parse_utc_to_epoch(cmeta.get("created_at") or cmeta.get("start_time")) or 0.0
        u_sec = parse_utc_to_epoch(cmeta.get("updated_at")) or c_sec
        ended_ms = int(u_sec * 1000) if u_sec else 0
        dur_str = format_compact_duration(max(0, int(u_sec - c_sec))) if (u_sec and c_sec and u_sec >= c_sec) else "0s"

        query = str(cmeta.get("prompt") or "").strip()
        tpath = sdir / "transcript.jsonl"
        if not query and tpath.is_file():
            query = _first_user_query(str(tpath))

        title = str(cmeta.get("name") or label)
        if engine == "goose" and native_id:
            try:
                g = (match_goose_session_for_arouter(native_id, records=session_records, gsessions=_goose_main())
                     or match_goose_session_for_arouter(cid, records=session_records, gsessions=_goose_main()))
            except AmbiguousSessionError:
                g = None
            if g:
                if not query or query == "N/A":
                    query = str(g.get("first_query") or query or "N/A")
                if g.get("updated_ms"):
                    ended_ms = int(g["updated_ms"])
                if g.get("duration") and g["duration"] != "0s":
                    dur_str = str(g["duration"])
                if g.get("name"):
                    title = str(g["name"])

        if not query:
            tx_state = str((cmeta.get("artifacts") or {}).get("transcript_state") or "metadata-only")
            query = f"[{cmeta.get('status', 'recorded')} · {tx_state}]"

        clock_str = _cli.format_table_clock(ended_ms) if ended_ms else "N/A"
        date_str = _cli.format_table_utc(ended_ms) if ended_ms else "N/A"
        combined.append((
            ended_ms,
            {
                "uuid": cid[:8],
                "full_id": cid,
                "canonical_id": cid,
                "engine_session_id": native_id,
                "name": title,
                "label": label,
                "session": label,
                "clock": clock_str,
                "date": date_str,
                "model": _cli.display_model(model),
                "tier": tier,
                "duration": dur_str,
                "elapsed": dur_str,
                "until": "",
                "finished": " ".join(x for x in (clock_str, date_str) if x and x != "N/A") or "—",
                "query": query,
                "engine": engine,
                "status": cmeta.get("status", "completed"),
            },
        ))

    for p in _cli.get_unique_session_files():
        full_id = Path(p).parent.name
        if full_id in seen_canonical_ids or full_id in seen_native_ids:
            continue
        seen_native_ids.add(full_id)
        uid = full_id[:8]
        meta = _cli.get_session_meta(uid)
        meta = _cli.enrich_meta_from_transcript(meta, p)
        ended = meta.get("updated_ms") or meta.get("created_ms") or 0
        clock_str = _cli.format_table_clock(ended) if ended else "N/A"
        date_str = _cli.format_table_utc(ended) if ended else "N/A"
        query = _first_user_query(p) or "N/A"
        try:
            session_name = _cli.find_session_name(meta, query, session_records)
        except Exception:
            if strict:
                raise
            session_name = ""
        label_disp, tier_disp = _cli._label_and_tier(session_name, session_records)
        combined.append((
            ended,
            {
                "uuid": uid,
                "name": _cli.pick_display_name(session_name, meta, full_id),
                "label": label_disp,
                "full_id": full_id,
                "clock": clock_str,
                "date": date_str,
                "model": _cli.display_model(meta.get("model", "-")),
                "tier": tier_disp,
                "duration": meta.get("duration", "-"),
                "elapsed": meta.get("duration", "-"),
                "until": "",
                "finished": " ".join(x for x in (clock_str, date_str) if x and x != "N/A") or "—",
                "query": query,
                "engine": next(
                    (
                        str(r.get("engine"))
                        for r in (session_records or [])
                        if r.get("session") == session_name and str(r.get("engine") or "").strip()
                    ),
                    "cursor" if "/.cursor/" in str(p).replace("\\", "/") else "grok",
                ),
            },
        ))

    for g in _goose_main():
        gid = g["id"]
        if gid in seen_canonical_ids or gid in seen_native_ids:
            continue
        seen_native_ids.add(gid)
        ended = g.get("updated_ms") or g.get("created_ms") or 0
        clock_str = _cli.format_table_clock(ended) if ended else "N/A"
        date_str = _cli.format_table_utc(ended) if ended else "N/A"
        query = g.get("first_query") or "N/A"
        meta_stub = {"created_ms": g.get("created_ms"), "title": g.get("name"), "id": gid}
        g_name = str(g.get("name") or "").strip()
        direct_lbl = [
            str(r.get("label") or r.get("session") or "").strip()
            for r in (session_records or [])
            if g_name and str(r.get("label") or r.get("session") or "").strip() == g_name
        ]
        if len(direct_lbl) == 1:
            session_name = direct_lbl[0]
        else:
            try:
                session_name = _cli.find_session_name(meta_stub, query, session_records)
            except Exception:
                if strict:
                    raise
                session_name = ""
        label_disp, tier_disp = _cli._label_and_tier(session_name, session_records)
        if tier_disp == "—":
            tier_disp = "cheap"
        combined.append((
            ended,
            {
                "uuid": gid,
                "name": _cli.pick_display_name(session_name, meta_stub, gid),
                "label": label_disp,
                "full_id": gid,
                "clock": clock_str,
                "date": date_str,
                "model": _cli.display_model(g.get("model", "gemini-3.8-flash")),
                "tier": tier_disp,
                "duration": g.get("duration", "-"),
                "elapsed": g.get("duration", "-"),
                "until": "",
                "finished": " ".join(x for x in (clock_str, date_str) if x and x != "N/A") or "—",
                "query": query,
                "engine": "goose",
            },
        ))

    try:
        from sessions.multi_uid import (
            goose_db_paths,
            list_live_foreground_sessions,
            load_json_records,
            multi_uid_enabled,
            session_meta_dirs,
            tag_owner,
        )
        from sessions.reader.goose import get_goose_sessions_from_db
    except Exception:
        goose_db_paths = None

    if goose_db_paths is not None:
        seen_ids = {str(rec.get("full_id") or rec.get("uuid") or "") for _ts, rec in combined}
        if multi_uid_enabled():
            for directory, owner in session_meta_dirs():
                for raw in load_json_records(directory, owner):
                    cid = str(raw.get("id") or raw.get("session") or raw.get("label") or "")
                    if not cid or cid in seen_ids:
                        continue
                    seen_ids.add(cid)
                    tag_owner(raw, raw.get("_meta_path"))
                    combined.append((0, {
                        "uuid": cid[:8], "full_id": cid, "name": str(raw.get("name") or cid),
                        "label": str(raw.get("label") or raw.get("session") or "—"),
                        "session": str(raw.get("session") or cid), "clock": "N/A", "date": "N/A",
                        "model": str(raw.get("model") or "-"), "tier": str(raw.get("tier") or "—"),
                        "duration": "-", "elapsed": "-", "until": "", "finished": "—",
                        "query": str(raw.get("prompt") or "N/A"), "engine": str(raw.get("engine") or "grok"),
                        "owner_user": raw.get("owner_user") or owner, "status": str(raw.get("status") or "recorded"),
                    }))
            for dbp, owner in goose_db_paths():
                try:
                    extra = get_goose_sessions_from_db(dbp, light=True)
                except Exception:
                    extra = []
                for g in extra:
                    gid = g["id"]
                    if gid in seen_ids:
                        continue
                    seen_ids.add(gid)
                    combined.append((g.get("updated_ms") or 0, {
                        "uuid": gid, "full_id": gid, "name": g.get("name") or gid, "label": "—",
                        "clock": "N/A", "date": "N/A", "model": g.get("model") or "-", "tier": "cheap",
                        "duration": g.get("duration") or "-", "elapsed": g.get("duration") or "-",
                        "until": "", "finished": "—", "query": g.get("first_query") or "N/A",
                        "engine": "goose", "owner_user": owner,
                    }))
        for raw in list_live_foreground_sessions():
            cid = str(raw.get("_session_name") or raw.get("session") or "")
            if cid and cid not in seen_ids:
                seen_ids.add(cid)

    combined.sort(key=lambda item: item[0], reverse=True)
    if limit is not None:
        combined = combined[: max(0, int(limit))]
    records = []
    for idx, (_ts, rec) in enumerate(combined, 1):
        rec["idx"] = idx
        try:
            from sessions.multi_uid import tag_owner
            tag_owner(rec)
        except Exception:
            pass
        records.append(rec)
    return records


def get_recent_history(limit: int = 5):
    return _cli.get_all_history_records(limit=limit)


def _label_and_tier(session_name: str, records: list) -> tuple:
    label = (session_name or "").strip()
    tier = ""
    for rec in records or []:
        sess = str(rec.get("session") or "")
        lab = str(rec.get("label") or "")
        if session_name and session_name in (sess, lab):
            label = lab or sess or label
            tier = str(rec.get("tier") or "")
            break
    try:
        from router.process import format_active_tier
        shown = format_active_tier(tier, source="tmux") if tier else "—"
    except Exception:
        shown = tier or "—"
    return (label or "—"), shown


def explorer_record_label(rec: Dict[str, Any]) -> str:
    """Arouter label for depth tags. Cursor NAME is not a depth key."""
    for key in ("label", "session"):
        val = str(rec.get(key) or "").strip()
        if val and val not in ("—", "-", "N/A"):
            return val
    return ""


def explorer_depth_level(rec: Dict[str, Any]) -> Optional[int]:
    from core.labels import label_depth_level
    return label_depth_level(_cli.explorer_record_label(rec))


def explorer_is_sub_depth(rec: Dict[str, Any]) -> bool:
    """Explicit role=subworker, execution_class=L2, or strict uppercase -L2+ labels."""
    role = str((rec or {}).get("role") or "").strip().lower()
    if role == "subworker":
        return True
    ecls = str((rec or {}).get("execution_class") or "").strip().upper()
    if ecls == "L2":
        return True
    level = _cli.explorer_depth_level(rec)
    return level is not None and level >= 2


def explorer_is_main_depth(rec: Dict[str, Any]) -> bool:
    """Untagged, main roles, -L0, or -L1 (same gate as fleet Telegram transmit)."""
    return not _cli.explorer_is_sub_depth(rec)


def filter_explorer_records(records: List[Dict[str, Any]], mode: str) -> List[Dict[str, Any]]:
    if mode == "sub":
        return [r for r in records or [] if _cli.explorer_is_sub_depth(r)]
    if mode == "all":
        return list(records or [])
    return [r for r in records or [] if _cli.explorer_is_main_depth(r)]


def take_recent_main_history(
    records: List[Dict[str, Any]],
    active_keys: set,
    limit: Optional[int] = 5,
) -> List[Dict[str, Any]]:
    recent: List[Dict[str, Any]] = []
    for r in records or []:
        uid8 = str(r.get("uuid") or r.get("full_id") or "")[:8].lower()
        cid8 = str(r.get("canonical_id") or "")[:8].lower()
        eng8 = str(r.get("engine_session_id") or "")[:8].lower()
        lbl = str(r.get("label") or r.get("session") or "").strip().lower()
        if (
            (uid8 and uid8 in active_keys)
            or (cid8 and cid8 in active_keys)
            or (eng8 and eng8 in active_keys)
            or (lbl and lbl in active_keys)
        ):
            continue
        if not _cli.explorer_is_main_depth(r):
            continue
        recent.append(r)
        if limit is not None and len(recent) >= limit:
            break
    return recent

