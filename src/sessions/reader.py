import os
import json
import glob
import re
import datetime
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

def parse_embedded_timestamp(raw_str: str):
    if not raw_str:
        return None
    raw_clean = re.sub(r"\(UTC\)", "", raw_str, flags=re.I).strip()
    try:
        return datetime.datetime.fromisoformat(raw_clean.replace("Z", "+00:00"))
    except Exception:
        pass
    for fmt in (
        "%A, %b %d, %Y, %I:%M %p",
        "%A, %B %d, %Y, %I:%M %p",
        "%a, %b %d, %Y, %I:%M %p",
        "%Y-%m-%d %H:%M:%S",
        "%Y/%m/%d %H:%M:%S",
    ):
        try:
            return datetime.datetime.strptime(raw_clean, fmt).replace(tzinfo=datetime.timezone.utc)
        except Exception:
            pass
    return None

def format_pretty_utc(ms) -> str:
    if not ms:
        return "N/A"
    dt = datetime.datetime.fromtimestamp(ms / 1000, tz=datetime.timezone.utc)
    return dt.strftime("%a, %b %d, %Y · %H:%M:%S UTC") if dt.second > 0 else dt.strftime("%a, %b %d, %Y · %H:%M UTC")

def format_table_clock(ms) -> str:
    """UTC clock for tables/explorer: '23:25'."""
    if not ms:
        return "N/A"
    dt = datetime.datetime.fromtimestamp(ms / 1000, tz=datetime.timezone.utc)
    return dt.strftime("%H:%M")


def format_table_utc(ms) -> str:
    """Compact UTC date for tables/explorer: \"Oct 27 '26\"."""
    if not ms:
        return "N/A"
    dt = datetime.datetime.fromtimestamp(ms / 1000, tz=datetime.timezone.utc)
    return dt.strftime("%b %d")


def display_model(model: str) -> str:
    """Normalize Cursor's 'default' dispatch label to arouter's 'auto'."""
    raw = (model or "-").strip()
    return "auto" if raw.lower() == "default" else raw

def _is_tool_block(block: Any) -> bool:
    if not isinstance(block, dict):
        return False
    btype = str(block.get("type") or "")
    if btype in ("tool_use", "tool_call", "tool_result"):
        return True
    return "input" in block and isinstance(block.get("name"), str)


def _looks_like_tool_payload(text: str) -> bool:
    head = (text or "").lstrip()[:240]
    if not head:
        return False
    if re.search(r"['\"]type['\"]\s*:\s*['\"]tool_use['\"]", head):
        return True
    return head.startswith("{") and "tool_use" in head


def clean_text(raw) -> str:
    while isinstance(raw, (dict, list)):
        if isinstance(raw, dict):
            if _is_tool_block(raw):
                raw = ""
                break
            raw = raw.get("content", raw.get("text", raw.get("message", "")))
        elif isinstance(raw, list):
            bits: List[str] = []
            for b in raw:
                if _is_tool_block(b):
                    continue
                if isinstance(b, dict):
                    piece = b.get("text", b.get("content", ""))
                    if isinstance(piece, str) and piece.strip():
                        bits.append(piece)
                elif isinstance(b, str) and b.strip():
                    bits.append(b)
            raw = "\n".join(bits)
    raw = str(raw or "")
    raw = re.sub(r"<timestamp>.*?</timestamp>", "", raw, flags=re.DOTALL)
    raw = re.sub(r"</?user_query>", "", raw)
    if "Context / Input:" in raw:
        raw = raw.split("Context / Input:")[0]
    return raw.strip()

_CHAT_DIR_LIST: Optional[List[str]] = None


def _chat_dir_list() -> List[str]:
    """One filesystem walk of ~/.cursor/chats/*/* instead of a glob per session."""
    global _CHAT_DIR_LIST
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
        "model": "gemini-3.8-flash",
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
        with open(fpath, "r", encoding="utf-8") as f:
            for line in f:
                m = re.search(r"<timestamp>(.*?)</timestamp>", line)
                if m:
                    dt = parse_embedded_timestamp(m.group(1))
                    if dt:
                        timestamps.append(dt)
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
    sess_root = os.environ.get("ATOOLS_SESSIONS_ROOT", "/var/log/atools/sessions")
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
    results: List[Dict[str, Any]] = []
    seen_files = set()
    topics_backfill: List[Dict[str, Any]] = []

    for d in dirs:
        if d and os.path.isdir(d):
            found_files = sorted(glob.glob(os.path.join(d, "*.json")))
            found_files.extend(sorted(glob.glob(os.path.join(d, "*", "meta.json"))))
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
                real_f = os.path.realpath(f)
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
                            results.append(data)
                except Exception:
                    pass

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

def _live_cursor_transcript(meta_path: Path) -> Optional[tuple[str, str]]:
    """Prefer the live Cursor jsonl over a frozen arouter export snapshot."""
    if not meta_path.is_file():
        return None
    try:
        cm = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(cm, dict):
        return None
    eng = str(cm.get("engine") or "").strip().lower()
    if eng not in ("", "cursor", "cursor-agent"):
        return None
    bound = str(
        cm.get("engine_session_id") or cm.get("chat_id") or cm.get("session_id") or ""
    ).strip()
    src = str((cm.get("artifacts") or {}).get("transcript_source") or "").strip()
    if src and Path(src).is_file():
        return src, bound or Path(src).parent.name
    if not bound:
        return None
    from sessions.storage import get_unique_session_files

    for fpath in get_unique_session_files():
        fp = Path(fpath)
        if fp.parent.name == bound or fp.stem == bound:
            return str(fp), bound
    return None


def _resolve_session_transcript(session_name: str) -> tuple[Optional[str], Optional[str]]:
    """Resolve a transcript through canonical storage before legacy heuristics.

    Exact IDs, unique prefixes/substrings, canonical labels, and unique legacy
    metadata mappings are delegated to sessions.storage.resolve_session_path.
    The explicit selectors "latest" and "last" (and the resolver's explicit
    numeric history selector) remain available. There is deliberately no
    implicit files[0] / newest-transcript fallback.

    Older Cursor metadata that has only prompt/start_time and no bound ID is
    retained as a compatibility path, but every heuristic must identify one
    and only one transcript.
    """
    from sessions.storage import get_unique_session_files, resolve_session_path
    from sessions.storage import AmbiguousSessionError

    clean_target = str(session_name or "").strip()
    if not clean_target:
        return None, None

    # Canonical storage is the authority for ordinary ID, label, prefix,
    # substring, explicit latest/last, numeric, and bound legacy metadata reads.
    resolved_path, resolved_id = resolve_session_path(
        clean_target,
        name_only=False,
        for_resume=False,
    )
    m_data = None
    canonical_meta_path: Optional[Path] = None
    if resolved_path:
        # Goose DB sessions are read by the explicit Goose fallback in the
        # public APIs, not opened as JSONL transcript paths here.
        if str(resolved_path).startswith("goose:"):
            return None, None
        candidate = Path(resolved_path)
        if candidate.is_file() and candidate.name == "transcript.jsonl":
            live = _live_cursor_transcript(candidate.parent / "meta.json")
            if live:
                return live
            return str(candidate), str(resolved_id or candidate.parent.name)
        # Canonical Cursor session whose native engine_session_id has not been bound yet:
        # match its unique Cursor transcript by prompt/start_time and bind engine_session_id.
        meta_cand = candidate.parent / "meta.json"
        if meta_cand.is_file():
            try:
                cm = json.loads(meta_cand.read_text(encoding="utf-8"))
            except Exception:
                cm = None
            if (
                isinstance(cm, dict)
                and str(cm.get("engine") or "").strip().lower() in ("cursor", "cursor-agent")
            ):
                bound_native = str(cm.get("engine_session_id") or "").strip()
                if bound_native:
                    for fpath in get_unique_session_files():
                        fp = Path(fpath)
                        if fp.parent.name == bound_native or fp.stem == bound_native:
                            return str(fp), bound_native
                else:
                    m_data = cm
                    canonical_meta_path = meta_cand
        if m_data is None:
            # A resolved log/meta artifact is not a transcript. Do not search for
            # an unrelated transcript using prompt or timestamp similarity.
            return None, None

    if m_data is None:
        # Compatibility only: legacy Cursor metadata without a bound native ID.
        meta_dir = os.environ.get("ATOOLS_SESSION_DIR") or os.path.expanduser("~/.cursor/sessions")
        meta_file = Path(meta_dir) / f"{clean_target}.json"
        if not meta_file.is_file():
            return None, None
        try:
            m_data = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            return None, None
        if not isinstance(m_data, dict):
            return None, None

    files = get_unique_session_files()
    if not files:
        return None, None

    prompt_needle = str(m_data.get("prompt") or "").strip()
    if prompt_needle:
        exact_matches = []
        prefix_matches = []
        for fpath in files:
            first_user_query = ""
            try:
                with open(fpath, "r", encoding="utf-8") as fp:
                    for line in fp:
                        try:
                            entry = json.loads(line)
                        except Exception:
                            continue
                        if not isinstance(entry, dict):
                            continue
                        if str(entry.get("role") or "").lower() in ("user", "human"):
                            first_user_query = clean_text(
                                entry.get("message", entry.get("content", ""))
                            )
                            if first_user_query:
                                break
            except Exception:
                continue
            if not first_user_query:
                continue
            if first_user_query == prompt_needle:
                exact_matches.append(fpath)
            elif (
                first_user_query.startswith(prompt_needle[:30])
                or prompt_needle.startswith(first_user_query[:30])
            ):
                prefix_matches.append(fpath)
        prompt_matches = exact_matches if exact_matches else prefix_matches

        if len(prompt_matches) > 1:
            raise AmbiguousSessionError(
                f"Ambiguous Cursor prompt match '{clean_target}' matches {len(prompt_matches)} transcripts"
            )
        if len(prompt_matches) == 1:
            chosen = prompt_matches[0]
            native_id = Path(chosen).parent.name
            if canonical_meta_path is not None and native_id:
                try:
                    cm_upd = json.loads(canonical_meta_path.read_text(encoding="utf-8"))
                    if isinstance(cm_upd, dict) and not cm_upd.get("engine_session_id"):
                        cm_upd["engine_session_id"] = native_id
                        cm_upd["chat_id"] = native_id
                        canonical_meta_path.write_text(json.dumps(cm_upd, indent=2) + "\n", encoding="utf-8")
                except Exception:
                    pass
            return chosen, native_id

    start_time_sec = _parse_record_start_time(m_data.get("start_time"))
    if start_time_sec is not None:
        timestamp_matches = []
        for fpath in files:
            uid = Path(fpath).parent.name[:8]
            meta = get_session_meta(uid)
            created_ms = meta.get("created_ms") if isinstance(meta, dict) else None
            try:
                created_sec = float(created_ms) / 1000.0 if created_ms else None
            except (TypeError, ValueError):
                created_sec = None
            if created_sec is not None and abs(created_sec - start_time_sec) <= 45.0:
                timestamp_matches.append(fpath)

        if len(timestamp_matches) > 1:
            raise AmbiguousSessionError(
                f"Ambiguous Cursor timestamp match '{clean_target}' matches {len(timestamp_matches)} transcripts within 45s"
            )
        if len(timestamp_matches) == 1:
            chosen = timestamp_matches[0]
            native_id = Path(chosen).parent.name
            if canonical_meta_path is not None and native_id:
                try:
                    cm_upd = json.loads(canonical_meta_path.read_text(encoding="utf-8"))
                    if isinstance(cm_upd, dict) and not cm_upd.get("engine_session_id"):
                        cm_upd["engine_session_id"] = native_id
                        cm_upd["chat_id"] = native_id
                        canonical_meta_path.write_text(json.dumps(cm_upd, indent=2) + "\n", encoding="utf-8")
                except Exception:
                    pass
            return chosen, native_id

    return None, None
def _normalize_turn_role(role: Any) -> str:
    raw = str(role or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if low in ("user", "human"):
        return "user"
    if low in ("assistant", "model", "agent"):
        return "assistant"
    return raw


def _extract_assistant_prose(entry: Dict[str, Any]) -> str:
    """Extract non-thought text blocks from an assistant JSONL entry."""
    msg = entry.get("message", entry.get("content", ""))
    blocks = msg.get("content", msg) if isinstance(msg, dict) else msg
    if isinstance(blocks, str):
        txt = clean_text(blocks)
        return "" if _looks_like_tool_payload(txt) else txt
    if not isinstance(blocks, list):
        txt = clean_text(blocks)
        return "" if _looks_like_tool_payload(txt) else txt
    parts: List[str] = []
    for b in blocks:
        if isinstance(b, dict):
            if b.get("type") in ("tool_use", "tool_call") or "name" in b:
                continue
            if str(b.get("type") or "") in ("thinking", "reasoning", "thought"):
                continue
            txt = clean_text(b.get("text", b.get("content", "")))
            if not txt:
                continue
            parts.append(txt)
        elif isinstance(b, str):
            cleaned = clean_text(b)
            if cleaned:
                parts.append(cleaned)
    if parts:
        return "\n\n".join(parts).strip()
    return ""


def _extract_assistant_thoughts(entry: Dict[str, Any]) -> List[str]:
    """Extract native model thinking/reasoning blocks from an assistant JSONL entry."""
    msg = entry.get("message", entry.get("content", ""))
    blocks = msg.get("content", msg) if isinstance(msg, dict) else msg
    if not isinstance(blocks, list):
        return []
    thoughts: List[str] = []
    for b in blocks:
        if not isinstance(b, dict):
            continue
        if str(b.get("type") or "") in ("thinking", "reasoning", "thought"):
            raw_th = str(b.get("thinking") or b.get("text") or b.get("content") or "").strip()
            if raw_th:
                thoughts.append(raw_th)
    return thoughts


def _collect_tool_names(entry: Dict[str, Any]) -> List[str]:
    """Extract tool names from a transcript entry (blocks + tool-like roles)."""
    names: List[str] = []
    role = str(entry.get("role") or "")
    if "tool" in role.lower():
        name = entry.get("name")
        if isinstance(name, str) and name:
            names.append(name)

    payload = entry.get("message", entry.get("content", None))
    blocks: List[Any] = []
    if isinstance(payload, list):
        blocks = payload
    elif isinstance(payload, dict):
        content = payload.get("content")
        if isinstance(content, list):
            blocks = content
        elif payload.get("type") in ("tool_use", "tool_call") or "name" in payload:
            blocks = [payload]

    for block in blocks:
        if not isinstance(block, dict):
            continue
        btype = str(block.get("type") or "")
        name = block.get("name")
        if not isinstance(name, str) or not name:
            continue
        # tool_use/tool_call blocks, or any dict block carrying a name
        if btype in ("tool_use", "tool_call") or "name" in block:
            names.append(name)
    return names


_PERMISSION_REJECT_RE = re.compile(
    r"user rejected|rejected by user|permission denied|permission rejected|"
    r"denied by user|rejected this (?:command|tool)|not allowed|"
    r"approval denied|request denied",
    re.I,
)
_PERMISSION_WAIT_RE = re.compile(
    r"waiting for approval|needs (?:your )?approval|approval required|"
    r"blocked until you approve|requesting approval",
    re.I,
)


def _content_dicts(entry: Dict[str, Any]) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []
    payload = entry.get("message", entry.get("content", entry))
    if isinstance(payload, dict):
        inner = payload.get("content", payload)
        if isinstance(inner, list):
            found.extend(b for b in inner if isinstance(b, dict))
        elif isinstance(inner, dict):
            found.append(inner)
        else:
            found.append(payload)
    elif isinstance(payload, list):
        found.extend(b for b in payload if isinstance(b, dict))
    etype = str(entry.get("type") or "")
    if etype in ("tool_use", "tool_call", "tool_result", "error") or entry.get("is_error"):
        found.append(entry)
    return found


def _block_text(block: Any) -> str:
    if isinstance(block, str):
        return block
    if not isinstance(block, dict):
        return str(block or "")
    bits: List[str] = []
    for key in ("content", "text", "message", "error", "result"):
        val = block.get(key)
        if isinstance(val, str) and val.strip():
            bits.append(val)
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, str) and item.strip():
                    bits.append(item)
                elif isinstance(item, dict):
                    piece = item.get("text", item.get("content", ""))
                    if isinstance(piece, str) and piece.strip():
                        bits.append(piece)
    return "\n".join(bits)


def _tool_call_id(block: Dict[str, Any]) -> str:
    for key in ("tool_use_id", "id", "call_id", "toolCallId", "tool_call_id"):
        val = block.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def _permission_kind(block: Dict[str, Any], entry: Dict[str, Any]) -> Optional[str]:
    """Classify a compact tool status, never a file dump that quotes these phrases."""
    text = " ".join(
        part
        for part in (
            _block_text(block),
            _block_text(entry),
            str(block.get("type") or ""),
            str(entry.get("type") or ""),
        )
        if part
    )
    is_error = bool(
        block.get("is_error")
        or entry.get("is_error")
        or str(block.get("type") or "").lower() == "error"
    )
    # Read/Grep of atools source includes "waiting for approval" in the body.
    hay = text if len(text) <= 500 else (text[:400] if is_error else "")
    if not hay:
        return None
    if _PERMISSION_REJECT_RE.search(hay):
        return "rejected"
    if is_error and ("reject" in hay.lower() or "denied" in hay.lower()):
        return "rejected"
    if _PERMISSION_WAIT_RE.search(hay):
        return "waiting"
    return None


def _is_tool_use_block(block: Dict[str, Any]) -> bool:
    btype = str(block.get("type") or "")
    if btype in ("tool_use", "tool_call"):
        return True
    return "input" in block and isinstance(block.get("name"), str)


def _is_tool_result_block(block: Dict[str, Any], entry: Dict[str, Any]) -> bool:
    btype = str(block.get("type") or entry.get("type") or "")
    if btype in ("tool_result", "error"):
        return True
    if block.get("is_error") or entry.get("is_error"):
        return True
    if _tool_call_id(block) and not _is_tool_use_block(block):
        role = str(entry.get("role") or "").lower()
        if "tool" in role or btype:
            return True
    role = str(entry.get("role") or "").lower()
    return "tool" in role and not _is_tool_use_block(block)


def get_session_completion_and_sha(session_name: str) -> tuple[Optional[str], Optional[str]]:
    """
    Given a session name (or uuid prefix), resolves:
      1. sha: 8-character transcript UUID prefix (e.g. 'd54548b5')
      2. final_msg: Uncollapsed final agent message from the transcript
    Explicit selectors "latest", "last", and numeric history positions are
    honored only when supplied by the caller. An unresolved ordinary label is
    never rebound to the newest transcript.
    """
    target_file, full_id = _resolve_session_transcript(session_name)
    resolved_sha = full_id[:8] if full_id else None

    # Extract the last assistant response without UI folding
    last_assistant_msg = ""
    if target_file:
        try:
            with open(target_file, "r", encoding="utf-8") as fp:
                turn_parts: List[str] = []
                for line in fp:
                    entry = json.loads(line)
                    role = str(entry.get("role") or "").lower()
                    if role in ("user", "human"):
                        q = clean_text(entry.get("message", entry.get("content", "")))
                        if q:
                            turn_parts = []
                    elif role in ("assistant", "model", "agent"):
                        txt = _extract_assistant_prose(entry)
                        if txt and not _looks_like_tool_payload(txt):
                            turn_parts.append(txt)
                            last_assistant_msg = turn_parts[-1]
        except Exception:
            pass

    if not last_assistant_msg:
        try:
            g = match_goose_session_for_arouter(session_name, strict=True)
        except Exception:
            g = None
        if g and g.get("last_msg"):
            return g["id"], g["last_msg"].strip()
    return resolved_sha, (last_assistant_msg.strip() if last_assistant_msg else None)


def get_session_turn_telemetry(session_name: str, engine: str = "") -> Dict[str, Any]:
    """
    Resolve a session transcript and return turn-watcher telemetry:
      sha, full_id, model, duration, cwd, last_role, assistant_turns,
      last_msg, recent_tools, mtime
    Never raises for missing sessions. Ambiguous identifiers raise
    AmbiguousSessionError. Explicit "latest", "last", and numeric history
    selectors are honored only when supplied by the caller; there is no
    implicit newest-transcript fallback.
    """
    empty: Dict[str, Any] = {
        "sha": None,
        "full_id": None,
        "model": "",
        "duration": "",
        "cwd": "",
        "last_role": "",
        "assistant_turns": 0,
        "user_turns": 0,
        "turn_id": "u0",
        "last_user_msg": None,
        "last_msg": None,
        "turn_bubbles": [],
        "turn_thoughts": [],
        "prev_turn_thoughts": [],
        "dialogue": [],
        "recent_tools": [],
        "approval_events": [],
        "question_events": [],
        "latest_pending_tool_id": None,
        "mtime": 0.0,
    }
    from sessions.storage import AmbiguousSessionError
    try:
        target_file, full_id = _resolve_session_transcript(session_name)
    except AmbiguousSessionError:
        # Ambiguity is a contract violation, not an ordinary missing session.
        raise
    except Exception:
        return empty

    target_empty = False
    if target_file:
        try:
            target_empty = (not Path(target_file).is_file()) or Path(target_file).stat().st_size == 0
        except Exception:
            target_empty = True

    resolved_engine = str(engine or "").strip().lower()
    if not resolved_engine:
        try:
            from router.process import load_session_metadata
            _meta = load_session_metadata(session_name) or (load_session_metadata(full_id) if full_id else None) or {}
            resolved_engine = str(_meta.get("engine") or "").strip().lower()
        except Exception:
            pass
    if not resolved_engine and full_id:
        try:
            _mf = Path("/var/log/atools/sessions") / str(full_id) / "meta.json"
            if _mf.is_file():
                resolved_engine = str(json.loads(_mf.read_text(encoding="utf-8")).get("engine") or "").strip().lower()
        except Exception:
            pass

    if not target_file or not full_id or target_empty or resolved_engine == "goose":
        try:
            g = match_goose_session_for_arouter(session_name, strict=True)
        except AmbiguousSessionError:
            raise
        except Exception:
            g = None
        if g and (not target_file or not full_id or target_empty or g.get("user_turns", 0) > 0 or g.get("agent_turns", 0) > 0):
            eff_id = str(full_id or g["id"])
            return {
                "engine": "goose",
                "sha": eff_id[:8] if len(eff_id) >= 8 else g["id"],
                "full_id": eff_id,
                "model": g.get("model") or "gemini-3.8-flash",
                "duration": g.get("duration") or "",
                "cwd": g.get("cwd") or "",
                "last_role": g.get("last_role") or "",
                "assistant_turns": g.get("agent_turns", 0),
                "user_turns": g.get("user_turns", 0),
                "turn_id": f"u{g.get('user_turns', 0)}",
                "last_user_msg": g.get("last_user_msg"),
                "last_msg": g.get("last_msg"),
                "is_error": bool(g.get("is_error")),
                "turn_bubbles": list(g.get("turn_bubbles") or []),
                "turn_thoughts": list(g.get("turn_thoughts") or []),
                "prev_turn_thoughts": list(g.get("prev_turn_thoughts") or []),
                "dialogue": list(g.get("dialogue_pairs") or []),
                "recent_tools": list(g.get("recent_tools") or []),
                "approval_events": [],
                "question_events": [],
                "latest_pending_tool_id": None,
                "mtime": (g.get("updated_ms") or 0) / 1000.0,
            }
        if not target_file or not full_id:
            return empty

    sha = full_id[:8]
    meta = get_session_meta(sha)
    last_role = ""
    assistant_turns = 0
    user_turns = 0
    last_user_msg = None
    last_msg = None
    dialogue: List[Dict[str, str]] = []
    tool_names: List[str] = []
    turn_bubbles: List[str] = []
    turn_thoughts: List[str] = []
    prev_turn_thoughts: List[str] = []
    approval_events: List[Dict[str, str]] = []
    question_events: List[Dict[str, Any]] = []
    pending_tools: List[Dict[str, str]] = []
    tool_names_by_id: Dict[str, str] = {}
    tool_idx = 0

    try:
        with open(target_file, "r", encoding="utf-8") as fp:
            for line in fp:
                try:
                    entry = json.loads(line)
                except Exception:
                    continue
                if not isinstance(entry, dict):
                    continue
                role = entry.get("role")
                norm_role = _normalize_turn_role(role)
                if norm_role in ("user", "assistant"):
                    last_role = norm_role
                if str(role or "").lower() in ("user", "human"):
                    u_txt = clean_text(entry.get("message", entry.get("content", "")))
                    if u_txt:
                        user_turns += 1
                        last_user_msg = u_txt
                        last_msg = None
                        turn_bubbles = []
                        if turn_thoughts:
                            prev_turn_thoughts = list(turn_thoughts)
                        turn_thoughts = []
                        pending_tools = []
                        approval_events = []
                        question_events = []
                        tool_names_by_id = {}
                        tool_idx = 0
                        dialogue.append({"role": "user", "text": u_txt})
                elif str(role or "").lower() in ("assistant", "model", "agent"):
                    assistant_turns += 1
                    th_list = _extract_assistant_thoughts(entry)
                    if th_list:
                        turn_thoughts.extend(th_list)
                    txt = _extract_assistant_prose(entry)
                    if txt and not _looks_like_tool_payload(txt):
                        turn_bubbles.append(txt)
                        last_msg = txt
                        if dialogue and dialogue[-1].get("role") == "assistant":
                            dialogue[-1]["text"] = txt
                        else:
                            dialogue.append({"role": "assistant", "text": txt})
                for block in _content_dicts(entry):
                    if _is_tool_use_block(block):
                        tool_idx += 1
                        name = str(block.get("name") or entry.get("name") or "tool")
                        tid = _tool_call_id(block) or f"u{user_turns}:t{tool_idx}:{name}"
                        tool_names_by_id[tid] = name
                        pending_tools.append({"id": tid, "tool": name})
                        try:
                            from router.engines.pane import askquestion_payload_from_tool_block

                            aq = askquestion_payload_from_tool_block(block)
                        except Exception:
                            aq = None
                        if aq:
                            aq = dict(aq)
                            aq["id"] = tid
                            question_events.append(aq)
                    elif _is_tool_result_block(block, entry):
                        name = str(block.get("name") or entry.get("name") or "")
                        tid = _tool_call_id(block)
                        if not tid and pending_tools:
                            tid = pending_tools[-1]["id"]
                            if not name:
                                name = pending_tools[-1].get("tool") or ""
                        if not tid:
                            tool_idx += 1
                            name = name or "tool"
                            tid = f"u{user_turns}:t{tool_idx}:{name}"
                        if not name:
                            name = tool_names_by_id.get(tid, "tool")
                        kind = _permission_kind(block, entry)
                        pending_tools = [p for p in pending_tools if p.get("id") != tid]
                        question_events = [q for q in question_events if q.get("id") != tid]
                        if kind:
                            approval_events.append({"id": tid, "tool": name, "kind": kind})
                tool_names.extend(_collect_tool_names(entry))
    except Exception:
        pass

    last_msg = turn_bubbles[-1] if turn_bubbles else None
    latest_pending = pending_tools[-1]["id"] if pending_tools else None

    try:
        mtime = float(os.path.getmtime(target_file)) if os.path.exists(target_file) else 0.0
    except Exception:
        mtime = 0.0

    return {
        "sha": sha,
        "full_id": full_id,
        "model": meta.get("model") or "",
        "duration": meta.get("duration") or "",
        "cwd": meta.get("cwd") or "",
        "last_role": last_role,
        "assistant_turns": assistant_turns,
        "user_turns": user_turns,
        "turn_id": f"u{user_turns}",
        "last_user_msg": last_user_msg,
        "last_msg": last_msg,
        "turn_bubbles": list(turn_bubbles),
        "turn_thoughts": list(turn_thoughts),
        "prev_turn_thoughts": list(prev_turn_thoughts),
        "dialogue": dialogue,
        "recent_tools": tool_names[-8:],
        "approval_events": list(approval_events),
        "question_events": list(question_events),
        "latest_pending_tool_id": latest_pending,
        "mtime": mtime,
    }



def _goose_db_path() -> Path:
    custom = os.environ.get("GOOSE_SESSIONS_DB")
    if custom:
        return Path(custom)
    # Only read real home goose db if not running inside isolated pytest temp env
    if os.environ.get("ATOOLS_SESSION_DIR") and "/tmp/" in os.environ.get("ATOOLS_SESSION_DIR", ""):
        return Path(os.environ["ATOOLS_SESSION_DIR"]) / "goose_sessions.db"
    return Path.home() / ".local" / "share" / "goose" / "sessions" / "sessions.db"


def _parse_sqlite_utc_ms(ts_str: Any) -> Optional[int]:
    if not ts_str:
        return None
    if isinstance(ts_str, (int, float)):
        return int(ts_str * 1000) if ts_str < 1e11 else int(ts_str)
    s = str(ts_str).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            dt = datetime.datetime.strptime(s[:19], fmt).replace(tzinfo=datetime.timezone.utc)
            return int(dt.timestamp() * 1000)
        except Exception:
            pass
    return None


_GOOSE_SESSIONS_CACHE: Dict[tuple, List[Dict[str, Any]]] = {}


def _goose_db_cache_key(dbp: Path) -> Optional[tuple]:
    try:
        st = dbp.stat()
    except OSError:
        return None
    wal = Path(f"{dbp}-wal")
    try:
        wst = wal.stat()
        wal_sig = (wst.st_mtime_ns, wst.st_size)
    except OSError:
        wal_sig = None
    return (str(dbp), st.st_mtime_ns, st.st_size, wal_sig)


def _build_goose_session_dict(
    r: Any,
    msg_rows: List[Any],
    *,
    light: bool = False,
    first_query_override: str = "",
) -> Dict[str, Any]:
    sid = r["id"]
    c_ms = _parse_sqlite_utc_ms(r["created_at"])
    u_ms = _parse_sqlite_utc_ms(r["updated_at"]) or c_ms
    model_name = "gemini-3.8-flash"
    if r["model_config_json"]:
        try:
            mc = json.loads(r["model_config_json"])
            model_name = mc.get("model_name") or model_name
        except Exception:
            pass
    first_query = ""
    user_turns = 0
    agent_turns = 0
    last_role = ""
    last_msg = None
    last_user_msg = None
    last_turn_is_error = False
    turn_bubbles: List[str] = []
    turn_thoughts: List[str] = []
    prev_turn_thoughts: List[str] = []
    recent_tools: List[str] = []
    batch_tool_calls = 0
    total_tool_calls = 0
    dialogue_pairs: List[Dict[str, str]] = []
    for mr in ([] if light else msg_rows):
        meta_j = {}
        if mr["metadata_json"]:
            try:
                meta_j = json.loads(mr["metadata_json"])
            except Exception:
                pass
        if meta_j.get("turnContext") or meta_j.get("userVisible") is False:
            continue
        role = str(mr["role"] or "").lower()
        blocks = []
        try:
            blocks = json.loads(mr["content_json"] or "[]")
        except Exception:
            pass
        texts = []
        row_thoughts: List[str] = []
        row_has_error = False
        row_has_text = False
        for b in (blocks if isinstance(blocks, list) else []):
            if not isinstance(b, dict):
                continue
            btype = str(b.get("type") or "")
            if btype == "text" and b.get("text"):
                texts.append(str(b["text"]).strip())
                row_has_text = True
            elif btype in ("thinking", "reasoning", "thought"):
                raw_th = str(b.get("thinking") or b.get("text") or b.get("content") or "").strip()
                if raw_th:
                    row_thoughts.append(raw_th)
            elif btype == "error" and (b.get("message") or b.get("text")):
                err_msg = str(b.get("message") or b.get("text")).strip()
                texts.append(f"⚠️ **Engine / API Error**\n\n{err_msg}")
                row_has_error = True
            elif btype in ("toolRequest", "tool_use", "tool_call"):
                batch_tool_calls += 1
                total_tool_calls += 1
                tc = b.get("toolCall", b)
                if isinstance(tc, dict) and "value" in tc:
                    tc = tc["value"]
                if isinstance(tc, dict):
                    t_name = str(tc.get("name") or "tool")
                    t_args = tc.get("arguments", tc.get("input", {}))
                    if isinstance(t_args, dict) and "command" in t_args:
                        cmd_1 = str(t_args.get("command") or "").strip().splitlines()
                        cmd_s = cmd_1[0][:72] if cmd_1 else ""
                        recent_tools.append(f"shell: {cmd_s}" if cmd_s else "shell")
                    elif isinstance(t_args, dict) and "path" in t_args:
                        recent_tools.append(f"{t_name}: {t_args.get('path')}")
                    else:
                        recent_tools.append(t_name)
        if role in ("assistant", "agent", "model") and row_thoughts:
            turn_thoughts.extend(row_thoughts)
        body = "\n".join(t for t in texts if t).strip()
        if not body:
            continue
        if role in ("user", "human"):
            user_turns += 1
            last_role = "user"
            last_user_msg = body
            last_msg = None
            last_turn_is_error = False
            turn_bubbles = []
            if turn_thoughts:
                prev_turn_thoughts = list(turn_thoughts)
            turn_thoughts = []
            recent_tools = []
            batch_tool_calls = 0
            if not first_query:
                first_query = body.replace("\n", " ").strip()
            dialogue_pairs.append({"role": "user", "text": body})
        elif role in ("assistant", "agent", "model"):
            if row_has_text or not row_has_error:
                agent_turns += 1
                last_turn_is_error = False
            else:
                last_turn_is_error = True
            last_role = "assistant"
            last_msg = body
            turn_bubbles.append(body)
            dialogue_pairs.append({"role": "assistant", "text": body})

    if light:
        first_query = first_query_override
    dur_str = "0s"
    if c_ms and u_ms and u_ms >= c_ms:
        from core.duration import format_compact_duration
        dur_str = format_compact_duration(int((u_ms - c_ms) / 1000))

    return {
        "id": sid,
        "vpath": f"goose:{sid}",
        "name": r["name"] or sid,
        "cwd": r["working_dir"] or "unknown",
        "created_ms": c_ms,
        "updated_ms": u_ms,
        "created_utc": format_pretty_utc(c_ms),
        "updated_utc": format_pretty_utc(u_ms),
        "duration": dur_str,
        "model": model_name,
        "provider": r["provider_name"] or "google",
        "first_query": first_query or "N/A",
        "user_turns": user_turns,
        "agent_turns": agent_turns,
        "last_role": last_role,
        "last_msg": last_msg,
        "last_user_msg": last_user_msg,
        "is_error": last_turn_is_error,
        "turn_bubbles": turn_bubbles,
        "turn_thoughts": turn_thoughts,
        "prev_turn_thoughts": prev_turn_thoughts,
        "recent_tools": recent_tools[-6:],
        "batch_tool_calls": batch_tool_calls,
        "total_tool_calls": total_tool_calls,
        "dialogue_pairs": dialogue_pairs,
        "input_tokens": int(r["accumulated_input_tokens"] or r["input_tokens"] or 0),
        "output_tokens": int(r["accumulated_output_tokens"] or r["output_tokens"] or 0),
        "cache_read_tokens": int(r["accumulated_cache_read_tokens"] or r["cache_read_tokens"] or 0),
        "total_tokens": int(r["accumulated_total_tokens"] or r["total_tokens"] or 0),
        "cost": float(r["accumulated_cost"] or 0.0),
    }


def _fetch_single_goose_session_from_db(
    dbp: Path,
    clean: str,
    rec: Optional[Dict[str, Any]],
    *,
    strict: bool = True,
) -> tuple[bool, Optional[Dict[str, Any]]]:
    """Targeted SQLite lookup for one Goose session (avoids parsing all DB messages).

    Returns (handled, session_dict_or_none). When handled is False, caller falls back
    to the full get_goose_sessions() path.
    """
    if not dbp or not dbp.is_file():
        return (False, None)
    cl = clean.lower()
    id_keys = [cl]
    if cl.startswith("none-"):
        id_keys.append(cl[5:])
    conn = None
    try:
        conn = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()

        def _load_one(row: Any) -> Dict[str, Any]:
            msg_rows = cur.execute(
                "SELECT session_id, role, content_json, metadata_json, created_timestamp "
                "FROM messages WHERE session_id = ? ORDER BY id ASC",
                (row["id"],),
            ).fetchall()
            return _build_goose_session_dict(row, msg_rows, light=False)

        ph = ",".join("?" for _ in id_keys)
        id_rows = cur.execute(
            f"SELECT * FROM sessions WHERE session_type = 'user' AND lower(id) IN ({ph}) "
            "ORDER BY updated_at DESC, created_at DESC",
            tuple(id_keys),
        ).fetchall()
        if len(id_rows) == 1:
            return (True, _load_one(id_rows[0]))

        name_rows = cur.execute(
            "SELECT * FROM sessions WHERE session_type = 'user' AND lower(name) = ? "
            "ORDER BY updated_at DESC, created_at DESC",
            (cl,),
        ).fetchall()
        if len(name_rows) > 1:
            from sessions.storage import AmbiguousSessionError
            raise AmbiguousSessionError(
                f"Ambiguous Goose session name '{clean}' matches {len(name_rows)} sessions in SQLite"
            )
        if len(name_rows) == 1 and not strict:
            return (True, _load_one(name_rows[0]))

        if rec:
            cid = str(
                rec.get("engine_session_id")
                or rec.get("chat_id")
                or rec.get("resumed_from")
                or rec.get("session_id")
                or ""
            ).strip()
            if cid and cid != clean:
                cid_l = cid.lower()
                cid_row = cur.execute(
                    "SELECT * FROM sessions WHERE session_type = 'user' "
                    "AND (lower(id) = ? OR lower(name) = ?) "
                    "ORDER BY updated_at DESC, created_at DESC LIMIT 1",
                    (cid_l, cid_l),
                ).fetchone()
                if cid_row is not None:
                    return (True, _load_one(cid_row))

            rec_uuid = str(rec.get("id") or "").strip()
            if rec_uuid:
                ru_l = rec_uuid.lower()
                uuid_rows = cur.execute(
                    "SELECT * FROM sessions WHERE session_type = 'user' "
                    "AND (lower(name) = ? OR lower(id) = ?) "
                    "ORDER BY updated_at DESC, created_at DESC",
                    (ru_l, ru_l),
                ).fetchall()
                if len(uuid_rows) == 1:
                    return (True, _load_one(uuid_rows[0]))

            if strict:
                return (True, None)
        if strict:
            return (True, None)
        return (False, None)
    except Exception as exc:
        from sessions.storage import AmbiguousSessionError
        if isinstance(exc, AmbiguousSessionError):
            raise
        return (False, None)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def get_goose_sessions(light: bool = False) -> List[Dict[str, Any]]:
    """Return all user sessions from Goose SQLite db, newest first (WAL-aware stat cache).

    In `light` mode only the first user query per session is extracted from the
    messages table (user-role rows only); message bodies of assistant turns and
    per-turn counters are skipped. Used by the list view where full transcripts
    are never rendered.
    """
    dbp = _goose_db_path()
    cache_key = _goose_db_cache_key(dbp)
    if cache_key is not None and light:
        cache_key = cache_key + ("light",)
    if cache_key is None:
        return []
    cached = _GOOSE_SESSIONS_CACHE.get(cache_key)
    if cached is not None:
        return list(cached)
    out: List[Dict[str, Any]] = []
    try:
        conn = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        rows = cur.execute(
            "SELECT * FROM sessions WHERE session_type = 'user' ORDER BY updated_at DESC, created_at DESC"
        ).fetchall()
        msgs_by_sid: Dict[str, List[Any]] = {}
        first_query_by_sid: Dict[str, str] = {}
        if light:
            for mr in cur.execute(
                "SELECT session_id, content_json, metadata_json FROM messages "
                "WHERE lower(role) IN ('user', 'human') ORDER BY id ASC"
            ):
                sid = mr["session_id"]
                if sid in first_query_by_sid:
                    continue
                meta_j = {}
                if mr["metadata_json"]:
                    try:
                        meta_j = json.loads(mr["metadata_json"])
                    except Exception:
                        pass
                if meta_j.get("turnContext") or meta_j.get("userVisible") is False:
                    continue
                try:
                    blocks = json.loads(mr["content_json"] or "[]")
                except Exception:
                    blocks = []
                texts = []
                for b in (blocks if isinstance(blocks, list) else []):
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "text" and b.get("text"):
                        texts.append(str(b["text"]).strip())
                    elif b.get("type") == "error" and (b.get("message") or b.get("text")):
                        texts.append(str(b.get("message") or b.get("text")).strip())
                body = "\n".join(t for t in texts if t).strip()
                if body:
                    first_query_by_sid[sid] = body.replace("\n", " ").strip()
        else:
            for mr in cur.execute(
                "SELECT session_id, role, content_json, metadata_json, created_timestamp FROM messages ORDER BY id ASC"
            ):
                msgs_by_sid.setdefault(mr["session_id"], []).append(mr)
        for r in rows:
            sid = r["id"]
            msg_rows = [] if light else msgs_by_sid.get(sid, [])
            out.append(
                _build_goose_session_dict(
                    r,
                    msg_rows,
                    light=light,
                    first_query_override=first_query_by_sid.get(sid, ""),
                )
            )
        conn.close()
        # Bounded FIFO cache: cap at 4 DB snapshots so full-history copies don't bloat RSS.
        if cache_key not in _GOOSE_SESSIONS_CACHE and len(_GOOSE_SESSIONS_CACHE) >= 4:
            _GOOSE_SESSIONS_CACHE.pop(next(iter(_GOOSE_SESSIONS_CACHE)))
        _GOOSE_SESSIONS_CACHE[cache_key] = out
    except Exception:
        pass
    return list(out)


def get_goose_sessions_from_db(dbp: Path, light: bool = False) -> List[Dict[str, Any]]:
    if not dbp.is_file():
        return []
    old_env = os.environ.get("GOOSE_SESSIONS_DB")
    try:
        os.environ["GOOSE_SESSIONS_DB"] = str(dbp)
        return get_goose_sessions(light=True) if light else get_goose_sessions()
    finally:
        if old_env is None:
            os.environ.pop("GOOSE_SESSIONS_DB", None)
        else:
            os.environ["GOOSE_SESSIONS_DB"] = old_env


_DEFAULT_GET_GOOSE_SESSIONS = get_goose_sessions
_DEFAULT_GET_GOOSE_SESSIONS_FROM_DB = get_goose_sessions_from_db


_RECORDS_LOOKUP_CACHE: Dict[int, tuple] = {}
_GSESSIONS_LOOKUP_CACHE: Dict[int, tuple] = {}
_ORDERED_RECORDS_CACHE: Dict[int, tuple] = {}


def _records_match(records: List[Dict[str, Any]], clean: str) -> List[Dict[str, Any]]:
    """Exact-match lookup over id/session/label/name, indexed once per records list."""
    key = id(records)
    hit = _RECORDS_LOOKUP_CACHE.get(key)
    if hit is None or hit[0] is not records:
        by_field: Dict[tuple, List[int]] = {}
        for i, r in enumerate(records):
            for f in ("id", "session", "label", "name"):
                v = r.get(f)
                if v is not None:
                    by_field.setdefault((f, v), []).append(i)
        if len(_RECORDS_LOOKUP_CACHE) >= 4:
            _RECORDS_LOOKUP_CACHE.pop(next(iter(_RECORDS_LOOKUP_CACHE)))
        hit = (records, by_field)
        _RECORDS_LOOKUP_CACHE[key] = hit
    by_field = hit[1]
    idxs = set()
    for f in ("id", "session", "label", "name"):
        idxs.update(by_field.get((f, clean), ()))
    return [records[i] for i in sorted(idxs)]


def _gsessions_lookup(gsessions: List[Dict[str, Any]]):
    """Index goose sessions by lowercased id and name once per sessions list."""
    key = id(gsessions)
    hit = _GSESSIONS_LOOKUP_CACHE.get(key)
    if hit is None or hit[0] is not gsessions:
        by_id: Dict[str, List[Dict[str, Any]]] = {}
        by_name: Dict[str, List[Dict[str, Any]]] = {}
        for g in gsessions:
            by_id.setdefault(str(g["id"]).lower(), []).append(g)
            by_name.setdefault(str(g["name"]).lower(), []).append(g)
        if len(_GSESSIONS_LOOKUP_CACHE) >= 4:
            _GSESSIONS_LOOKUP_CACHE.pop(next(iter(_GSESSIONS_LOOKUP_CACHE)))
        hit = (gsessions, (by_id, by_name))
        _GSESSIONS_LOOKUP_CACHE[key] = hit
    return hit[1]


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


def match_goose_session_for_arouter(session_name: str, strict: bool = True, db_path: Optional[Path] = None,
                                     records: Optional[List[Dict[str, Any]]] = None,
                                     gsessions: Optional[List[Dict[str, Any]]] = None,
                                     light: bool = False) -> Optional[Dict[str, Any]]:
    """Resolve an arouter session label, canonical ID, or Goose ID to a Goose session dict.

    `records` / `gsessions` may be pre-loaded by batch callers (e.g. the list view) to
    avoid re-scanning the metadata dirs and Goose DB once per call; public behavior is
    unchanged when they are omitted.
    """
    clean = (session_name or "").strip()
    if clean.startswith("goose:"):
        clean = clean.split(":", 1)[1]

    if records is None:
        records = load_all_session_names()
    matching_recs = _records_match(records, clean)
    if len(matching_recs) > 1:
        # Deduplicate records that share the same canonical ID or engine_session_id
        deduped = []
        seen_keys = set()
        for r in matching_recs:
            k = str(r.get("id") or r.get("engine_session_id") or r.get("chat_id") or "")
            if k and k in seen_keys:
                continue
            if k:
                seen_keys.add(k)
            deduped.append(r)
        if len(deduped) > 1:
            # If one record has a bound canonical/engine ID and another is a bare legacy stub, prefer the bound one
            bound = [r for r in deduped if r.get("id") or r.get("engine_session_id")]
            if len(bound) == 1:
                deduped = bound
        if len(deduped) > 1:
            from sessions.storage import AmbiguousSessionError
            raise AmbiguousSessionError(f"Ambiguous Goose session target '{clean}' matches {len(deduped)} records")
        matching_recs = deduped
    rec = matching_recs[0] if matching_recs else None

    target_db = db_path
    if target_db is None and rec:
        lbl = str(rec.get("label") or rec.get("session") or "")
        pod_db = ((rec.get("artifacts") or {}).get("pod_db")) or (
            f"{os.environ.get('ATOOLS_PODS_ROOT', '/var/lib/atools/pods')}/{lbl}/home/.local/share/goose/sessions/sessions.db"
            if re.search(r"-L([2-9]|[1-9][0-9]+)$", lbl) else ""
        )
        if pod_db and Path(pod_db).is_file():
            target_db = Path(pod_db)

    # Fast single-session SQLite path for unmocked active-turn telemetry lookups
    if (
        gsessions is None
        and not light
        and get_goose_sessions is _DEFAULT_GET_GOOSE_SESSIONS
        and get_goose_sessions_from_db is _DEFAULT_GET_GOOSE_SESSIONS_FROM_DB
    ):
        eff_db = target_db if target_db is not None else _goose_db_path()
        if eff_db and eff_db.is_file():
            handled, single_g = _fetch_single_goose_session_from_db(eff_db, clean, rec, strict=strict)
            if handled:
                if single_g is not None and target_db:
                    single_g["_db_path"] = str(target_db)
                return single_g

    if target_db:
        gsessions = get_goose_sessions_from_db(target_db, light=True) if light else get_goose_sessions_from_db(target_db)
    elif gsessions is None:
        gsessions = get_goose_sessions(light=True) if light else get_goose_sessions()
    if not gsessions:
        return None
    cl = clean.lower()
    by_id, by_name = _gsessions_lookup(gsessions)
    id_matches = list(by_id.get(cl, []))
    if cl.startswith("none-"):
        id_matches += by_id.get(cl[5:], [])
    if len(id_matches) == 1:
        if target_db:
            id_matches[0]["_db_path"] = str(target_db)
        return id_matches[0]
    name_matches = list(by_name.get(cl, []))
    if len(name_matches) > 1:
        from sessions.storage import AmbiguousSessionError
        raise AmbiguousSessionError(f"Ambiguous Goose session name '{clean}' matches {len(name_matches)} sessions in SQLite")
    if len(name_matches) == 1 and not strict:
        if target_db:
            name_matches[0]["_db_path"] = str(target_db)
        return name_matches[0]

    if rec:
        cid = str(rec.get("engine_session_id") or rec.get("chat_id") or rec.get("resumed_from") or rec.get("session_id") or "").strip()
        if cid and cid != clean:
            for g in gsessions:
                if g["id"].lower() == cid.lower() or g["name"].lower() == cid.lower():
                    if target_db:
                        g["_db_path"] = str(target_db)
                    return g
        rec_uuid = str(rec.get("id") or "").strip()
        if rec_uuid:
            uuid_matches = [g for g in gsessions if g["name"].lower() == rec_uuid.lower() or g["id"].lower() == rec_uuid.lower()]
            if len(uuid_matches) == 1:
                if target_db:
                    uuid_matches[0]["_db_path"] = str(target_db)
                return uuid_matches[0]
        if strict:
            return None
        prompt = (rec.get("prompt") or "").strip()
        start_time = _parse_record_start_time(rec.get("start_time") or rec.get("created_at"))
        if prompt:
            for g in gsessions:
                fq = g["first_query"]
                if fq and fq != "N/A" and (prompt.startswith(fq[:30]) or fq.startswith(prompt[:30])):
                    return g
        if start_time:
            best = None
            best_delta = 300.0
            for g in gsessions:
                c_ms = g.get("created_ms")
                if c_ms:
                    delta = abs((c_ms / 1000.0) - float(start_time))
                    if delta < best_delta:
                        best_delta = delta
                        best = g
            if best:
                return best
    return None
