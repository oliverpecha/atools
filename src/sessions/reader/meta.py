import datetime
import glob
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

from sessions.reader.text import format_pretty_utc, parse_embedded_timestamp
from sessions.storage import get_sessions_root
from sessions.multi_uid import (
    load_json_records,
    multi_uid_enabled,
    safe_is_dir,
    session_meta_dirs,
    tag_owner,
)


_CHAT_DIR_LIST: Optional[List[str]] = None

def _chat_dir_list() -> List[str]:
    """One filesystem walk of ~/.cursor/chats/*/* instead of a glob per session."""
    global _CHAT_DIR_LIST
    _ch = (os.environ.get("ATOOLS_CURSOR_HOME") or os.path.join(os.path.expanduser("~"), ".cursor")).rstrip("/")
    if _ch != "/root/.cursor":
        return glob.glob(os.path.join(_ch, "chats", "*", "*"))
    if _CHAT_DIR_LIST is None:
        _CHAT_DIR_LIST = glob.glob("/root/.cursor/chats/*/*")
    return _CHAT_DIR_LIST

def invalidate_chat_dir_cache() -> None:
    global _CHAT_DIR_LIST
    _CHAT_DIR_LIST = None

def _find_chat_dir(uuid_str: str) -> Optional[str]:
    if not uuid_str:
        return None
    for path in _chat_dir_list():
        if uuid_str in os.path.basename(path):
            return path
    return None

def get_session_meta(uuid_str: str) -> Dict[str, Any]:
    meta = {
        "model": "",
        "title": "N/A",
        "duration": "N/A",
        "created_ms": None,
        "updated_ms": None,
        "created_utc": "N/A",
        "updated_utc": "N/A",
        "cwd": "unknown",
        "approval_mode": "default"
    }
    cdir = _find_chat_dir(uuid_str)
    if not cdir:
        try:
            from sessions.storage.grok import load_grok_summary_meta
            gmeta = load_grok_summary_meta(uuid_str)
            if gmeta:
                meta.update(gmeta)
        except Exception:
            pass
        return meta

    meta_json = os.path.join(cdir, "meta.json")
    if os.path.exists(meta_json):
        try:
            with open(meta_json, "r", encoding="utf-8") as f:
                d = json.load(f)
                meta["created_ms"] = d.get("createdAtMs")
                meta["updated_ms"] = d.get("updatedAtMs")
                meta["created_utc"] = format_pretty_utc(meta["created_ms"])
                meta["updated_utc"] = format_pretty_utc(meta["updated_ms"])
                meta["cwd"] = d.get("cwd", meta["cwd"])
                meta["title"] = d.get("title", meta["title"])
                if meta["created_ms"] and meta["updated_ms"] and meta["updated_ms"] >= meta["created_ms"]:
                    sec = int((meta["updated_ms"] - meta["created_ms"]) / 1000)
                    from core.duration import format_compact_duration
                    meta["duration"] = format_compact_duration(sec)
        except Exception:
            pass

    store_db = os.path.join(cdir, "store.db")
    if os.path.exists(store_db):
        try:
            conn = sqlite3.connect(store_db)
            row = conn.cursor().execute("SELECT * FROM meta LIMIT 1;").fetchone()
            conn.close()
            if row:
                for col in row:
                    raw = col if isinstance(col, str) else ""
                    if raw.startswith("7b") or raw.startswith("7B"):
                        try:
                            raw = bytes.fromhex(raw).decode("utf-8", errors="ignore")
                        except Exception:
                            pass
                    if "lastUsedModel" in raw:
                        parsed = json.loads(raw)
                        meta["model"] = parsed.get("lastUsedModel", meta["model"])
                        meta["approval_mode"] = parsed.get("approvalMode", meta["approval_mode"])
                        if "name" in parsed and meta["title"] == "N/A":
                            meta["title"] = parsed.get("name")
                        break
        except Exception:
            pass
    return meta

def enrich_meta_from_transcript(meta: dict, fpath: str) -> dict:
    if not fpath or not os.path.exists(fpath):
        return meta
    try:
        timestamps = []
        init_model = ""
        init_session_id = ""
        with open(fpath, "r", encoding="utf-8") as f:
            for idx, line in enumerate(f):
                if idx < 30 and (not init_model or not init_session_id):
                    sline = line.lstrip()
                    if sline.startswith("{"):
                        try:
                            ev = json.loads(sline)
                            if isinstance(ev, dict):
                                if ev.get("type") == "system" and ev.get("subtype") == "init":
                                    if not init_model and ev.get("model"):
                                        init_model = str(ev["model"]).strip()
                                    if not init_session_id and ev.get("session_id"):
                                        init_session_id = str(ev["session_id"]).strip()
                        except Exception:
                            pass
                m = re.search(r"<timestamp>(.*?)</timestamp>", line)
                if m:
                    dt = parse_embedded_timestamp(m.group(1))
                    if dt:
                        timestamps.append(dt)

        if init_model:
            meta.setdefault("resolved_model_label", init_model)
            cur_model = str(meta.get("model") or "").strip()
            if not cur_model or cur_model in ("-", "unknown", "gemini-3.8-flash"):
                meta["model"] = init_model
        if init_session_id and not meta.get("session_id"):
            meta["session_id"] = init_session_id
        stat = os.stat(fpath)
        file_mtime = datetime.datetime.fromtimestamp(stat.st_mtime, tz=datetime.timezone.utc)
        file_ctime = datetime.datetime.fromtimestamp(stat.st_ctime, tz=datetime.timezone.utc)

        start_dt = timestamps[0] if timestamps else file_ctime
        end_dt = timestamps[-1] if len(timestamps) > 1 else file_mtime
        if end_dt < start_dt:
            end_dt = file_mtime

        if (not meta.get("created_utc") or meta["created_utc"] == "N/A") and start_dt:
            meta["created_utc"] = start_dt.strftime("%a, %b %d, %Y · %H:%M UTC")
            meta["created_ms"] = int(start_dt.timestamp() * 1000)

        if (not meta.get("updated_utc") or meta["updated_utc"] == "N/A") and end_dt:
            meta["updated_utc"] = end_dt.strftime("%a, %b %d, %Y · %H:%M UTC")
            meta["updated_ms"] = int(end_dt.timestamp() * 1000)

        if (not meta.get("duration") or meta["duration"] == "N/A") and start_dt and end_dt and end_dt >= start_dt:
            sec = int((end_dt - start_dt).total_seconds())
            from core.duration import format_compact_duration
            meta["duration"] = format_compact_duration(sec)
    except Exception:
        pass
    return meta

def load_all_session_names() -> List[Dict[str, Any]]:
    """Loads all metadata files generated by arouter across /var/log/atools/sessions, ~/.atools/arouter/sessions, ~/.atools/sessions, and ~/.cursor/sessions."""
    env_dir = os.environ.get("ATOOLS_SESSION_DIR")
    sess_root = str(get_sessions_root())
    custom_legacy = (os.environ.get("ATOOLS_LEGACY_META_DIRS") or "").strip()
    legacy_dirs = [p for p in custom_legacy.split(os.pathsep) if p.strip()] if custom_legacy else [
        os.path.expanduser("~/.atools/arouter/sessions"),
        os.path.expanduser("~/.atools/sessions"),
        os.path.expanduser("~/.cursor/sessions"),
    ]
    if env_dir:
        dirs = [env_dir]
    else:
        dirs = [sess_root] + legacy_dirs
    if multi_uid_enabled():
        for extra, _owner in session_meta_dirs():
            dirs.append(str(extra))
    deduped: List[str] = []
    seen_dirs = set()
    for d in dirs:
        if not d:
            continue
        key = os.path.normpath(d)
        if key in seen_dirs:
            continue
        seen_dirs.add(key)
        deduped.append(d)
    dirs = deduped
    results: List[Dict[str, Any]] = []
    seen_files = set()
    topics_backfill: List[Dict[str, Any]] = []

    for d in dirs:
        if d and safe_is_dir(d):
            try:
                found_files = sorted(glob.glob(os.path.join(d, "*.json")))
                found_files.extend(sorted(glob.glob(os.path.join(d, "*", "meta.json"))))
            except OSError:
                found_files = []
            for f in found_files:
                bname = os.path.basename(f)
                if bname in ("topics.json", "arouter-fleet.topics.json", "tg_ephemeral.json"):
                    if not env_dir and bname == "arouter-fleet.topics.json":
                        try:
                            with open(f, "r", encoding="utf-8") as fp:
                                tdata = json.load(fp)
                            topics = (tdata or {}).get("topics") or {}
                            if isinstance(topics, dict):
                                for tkey, tval in topics.items():
                                    if not isinstance(tval, dict):
                                        continue
                                    sess_lbl = str(tval.get("session") or tkey or "").strip()
                                    fid = str(tval.get("full_id") or "").strip()
                                    if sess_lbl and fid and not sess_lbl.startswith(("none-", "resume-", "agent-resumed")):
                                        topics_backfill.append({
                                            "session": sess_lbl,
                                            "label": sess_lbl,
                                            "name": sess_lbl,
                                            "session_id": fid,
                                            "chat_id": fid,
                                            "start_time": tval.get("created_at"),
                                        })
                        except Exception:
                            pass
                    continue
                try:
                    real_f = os.path.realpath(f)
                except OSError:
                    real_f = f
                if f in seen_files or real_f in seen_files:
                    continue
                seen_files.add(f)
                seen_files.add(real_f)
                try:
                    with open(f, "r", encoding="utf-8") as fp:
                        data = json.load(fp)
                        if isinstance(data, dict) and (data.get("session") or data.get("label") or data.get("id")):
                            if not data.get("session") and data.get("label"):
                                data["session"] = data["label"]
                            tag_owner(data, f)
                            results.append(data)
                except Exception:
                    pass
        elif d and multi_uid_enabled():
            for data in load_json_records(Path(d), ""):
                key = str(data.get("_meta_path") or "")
                if key and key not in seen_files:
                    seen_files.add(key)
                    results.append(data)

    by_label = {str(r.get("label") or r.get("session") or ""): r for r in results}
    for tb in topics_backfill:
        lbl = tb["label"]
        if lbl in by_label:
            rec = by_label[lbl]
            if not rec.get("chat_id") and (not rec.get("session_id") or rec.get("session_id") == lbl):
                rec["session_id"] = tb["session_id"]
                rec["chat_id"] = tb["chat_id"]
        else:
            results.append(tb)

    return results

def cursor_chat_title(meta: Dict[str, Any]) -> str:
    """Title Cursor Agent stores in chats/<id>/meta.json — same source `agent ls` uses."""
    title = str((meta or {}).get("title") or "").strip()
    if not title or title.upper() == "N/A":
        return ""
    return title

def pick_display_name(arouter_name: str, meta: Dict[str, Any], uid: str) -> str:
    """Friendly name: Prefer semantic chat/session title, fallback to label or UID."""
    title = str((meta or {}).get("title") or "").strip()
    if title and title.upper() != "N/A":
        return title
    an = (arouter_name or "").strip()
    uid8 = (uid or "")[:8]
    generated = an.startswith(("resume-", "agent-resumed", "none-"))
    if an and an not in (uid, uid8) and not generated:
        return an
    return uid8 or an or "-"

def _parse_record_start_time(start_time: Any) -> Optional[float]:
    if start_time is None:
        return None
    if isinstance(start_time, (int, float)):
        return float(start_time)
    if isinstance(start_time, str):
        s = start_time.strip()
        if not s:
            return None
        try:
            return float(s)
        except ValueError:
            try:
                return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
            except Exception:
                return None
    return None

def _is_synthetic_label(name: str) -> bool:
    n = (name or "").strip()
    return not n or n.startswith(("none-", "resume-", "agent-resumed"))

def find_session_name(meta: Dict[str, Any], query: str, session_records: list) -> str:
    # Return a legacy display identity only when the highest-priority match is unique.
    from sessions.storage import AmbiguousSessionError

    created_ms = meta.get("created_ms")
    created_sec = (created_ms / 1000.0) if created_ms else None
    ordered_records = _ordered_records(session_records)

    def unique_label(candidates, stage: str) -> Optional[str]:
        # Count distinct session labels: canonical <uuid>/meta.json and legacy
        # <label>.meta.json stubs for the same session share one label, whereas
        # distinct candidate sessions have different labels and must fail closed.
        if len(candidates) > 1:
            unique_by_label = []
            seen_labels = set()
            for c in candidates:
                lbl = str(c.get("label") or c.get("session") or "").strip()
                if lbl and lbl in seen_labels:
                    continue
                if lbl:
                    seen_labels.add(lbl)
                unique_by_label.append(c)
            candidates = unique_by_label
        if len(candidates) > 1:
            raise AmbiguousSessionError(
                f"Ambiguous legacy history {stage} match: {len(candidates)} candidate records"
            )
        if not candidates:
            return None
        rec = candidates[0]
        label = str(rec.get("label") or rec.get("session") or "").strip()
        return label or None

    # 1. Native/session ID matching has priority over heuristic matching.
    meta_id = str(
        meta.get("id") or meta.get("chat_id") or meta.get("full_id") or ""
    ).strip().lower()
    if meta_id:
        id_matches = []
        for rec in ordered_records:
            label = str(rec.get("label") or rec.get("session") or "").strip()
            if not label:
                continue
            matched = False
            is_seq_meta = bool(re.match(r"^\d{8}_\d+$", meta_id))
            for key in ("engine_session_id", "session_id", "chat_id", "resumed_from", "full_id", "id"):
                value = str(rec.get(key) or "").strip().lower()
                if not value or value == label.lower():
                    continue
                if is_seq_meta or re.match(r"^\d{8}_\d+$", value):
                    is_match = (value == meta_id)
                else:
                    is_match = (
                        value == meta_id
                        or (len(value) >= 8 and meta_id.startswith(value))
                        or (len(meta_id) >= 8 and value.startswith(meta_id))
                    )
                if is_match:
                    matched = True
                    break
            if matched:
                id_matches.append(rec)
        label = unique_label(id_matches, "identifier-prefix")
        if label is not None:
            return label

    # 2. Prompt matching is considered only when ID matching found no record.
    clean_query = (query or "").strip()
    if clean_query and clean_query != "N/A":
        prompt_matches = []
        for rec in ordered_records:
            label = str(rec.get("label") or rec.get("session") or "").strip()
            prompt = str(rec.get("prompt") or "").strip()
            if label and prompt and (
                prompt.startswith(clean_query[:30]) or clean_query.startswith(prompt[:30])
            ):
                prompt_matches.append(rec)
        label = unique_label(prompt_matches, "prompt")
        if label is not None:
            return label

    # 3. Timestamp matching remains the final legacy fallback. Preserve the
    # historical 300-second window but reject multiple candidate records.
    if created_sec is not None:
        timestamp_matches = []
        for rec in ordered_records:
            label = str(rec.get("label") or rec.get("session") or "").strip()
            if not label or _is_synthetic_label(label):
                continue
            start_time = _parse_record_start_time(rec.get("start_time"))
            if start_time is not None and abs(start_time - created_sec) < 300.0:
                timestamp_matches.append(rec)
        label = unique_label(timestamp_matches, "timestamp-proximity")
        if label is not None:
            return label

    return ""

_ORDERED_RECORDS_CACHE: Dict[int, tuple] = {}

def _ordered_records(session_records: list) -> list:
    """Memoized synthetic-label-last ordering used by find_session_name."""
    key = id(session_records)
    hit = _ORDERED_RECORDS_CACHE.get(key)
    if hit is not None and hit[0] is session_records:
        return hit[1]
    ordered = sorted(
        session_records or [],
        key=lambda r: 1 if _is_synthetic_label(str(r.get("label") or r.get("session") or "")) else 0,
    )
    if len(_ORDERED_RECORDS_CACHE) >= 4:
        _ORDERED_RECORDS_CACHE.pop(next(iter(_ORDERED_RECORDS_CACHE)))
    _ORDERED_RECORDS_CACHE[key] = (session_records, ordered)
    return ordered
