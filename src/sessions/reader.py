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
    """Loads all metadata files generated by arouter to match transcripts."""
    meta_dir = os.environ.get("ATOOLS_SESSION_DIR") or os.path.expanduser("~/.atools/sessions")
    results = []
    seen_files = set()
    for d in dirs:
        if d and os.path.isdir(d):
            for f in glob.glob(os.path.join(d, "*.json")):
                if os.path.basename(f) in ("topics.json", "arouter-fleet.topics.json"):
                    continue
                if f in seen_files:
                    continue
                seen_files.add(f)
                try:
                    with open(f, "r", encoding="utf-8") as fp:
                        data = json.load(fp)
                        if isinstance(data, dict):
                            results.append(data)
                except Exception:
                    pass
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


def find_session_name(meta: Dict[str, Any], query: str, session_records: list) -> str:
    """Matches a transcript to an arouter session record by prompt or timestamp."""
    created_ms = meta.get("created_ms")
    created_sec = (created_ms / 1000.0) if created_ms else None

    # 1. First priority: match by initial prompt text
    clean_q = query.strip()
    if clean_q and clean_q != "N/A":
        for rec in session_records:
            rec_prompt = rec.get("prompt", "").strip()
            if rec_prompt and (rec_prompt.startswith(clean_q[:30]) or clean_q.startswith(rec_prompt[:30])):
                return rec.get("session", "")

    # 2. Second priority: match by timestamp proximity (within 30 seconds)
    if created_sec:
        for rec in session_records:
            start_time = rec.get("start_time")
            if start_time and abs(start_time - created_sec) < 30.0:
                return rec.get("session", "")

    return ""


def _resolve_session_transcript(session_name: str) -> tuple[Optional[str], Optional[str]]:
    """
    Resolve session_name to (transcript_path, parent_dir_uuid).

    Matching order matches get_session_completion_and_sha:
      1. Direct UUID / UUID-prefix match on transcript parent dir
      2. ~/.cursor/sessions/<name>.json prompt / start_time proximity
      3. Latest transcript fallback
    Returns (None, None) when no transcript files exist.
    """
    from sessions.storage import get_unique_session_files
    files = get_unique_session_files()
    if not files:
        return None, None

    clean_target = session_name.strip()
    target_file = None
    resolved_full_id = None

    # 1. Direct match: session_name is already a UUID or UUID prefix
    for f in files:
        parent = Path(f).parent.name
        uid = parent[:8]
        if uid.lower() == clean_target.lower():
            target_file = f
            resolved_full_id = parent
            break

    # 2. Match via arouter session metadata (.cursor/sessions/<session_name>.json)
    if not target_file:
        meta_dir = os.environ.get("ATOOLS_SESSION_DIR") or os.path.expanduser("~/.atools/sessions")
        meta_file = os.path.join(meta_dir, f"{clean_target}.json")
        prompt_needle = ""
        start_time_sec = None

        if os.path.exists(meta_file):
            try:
                with open(meta_file, "r", encoding="utf-8") as fp:
                    m_data = json.load(fp)
                    prompt_needle = m_data.get("prompt", "").strip()
                    start_time_sec = m_data.get("start_time")
            except Exception:
                pass

        if prompt_needle:
            for f in files:
                try:
                    with open(f, "r", encoding="utf-8") as fp:
                        for line in fp:
                            entry = json.loads(line)
                            if entry.get("role") in ("user", "human"):
                                q = clean_text(entry.get("message", entry.get("content", "")))
                                if q and (q.startswith(prompt_needle[:30]) or prompt_needle.startswith(q[:30])):
                                    target_file = f
                                    resolved_full_id = Path(f).parent.name
                                    break
                            if target_file:
                                break
                except Exception:
                    pass
                if target_file:
                    break

        # 3. Fallback: match by timestamp proximity (within ±45s)
        if not target_file and start_time_sec:
            for f in files:
                parent = Path(f).parent.name
                uid = parent[:8]
                meta = get_session_meta(uid)
                c_ms = meta.get("created_ms")
                if c_ms and abs((c_ms / 1000.0) - start_time_sec) <= 45.0:
                    target_file = f
                    resolved_full_id = parent
                    break

    # 4. Fallback: only use latest transcript if no session metadata exists, or if
    #    files[0] was modified after this session started (prevents hijacking an old session).
    if not target_file and files:
        latest_mtime = os.path.getmtime(files[0]) if os.path.exists(files[0]) else 0.0
        meta_dir = os.environ.get("ATOOLS_SESSION_DIR") or os.path.expanduser("~/.cursor/sessions")
        meta_file = os.path.join(meta_dir, f"{clean_target}.json")
        start_ts = None
        if os.path.exists(meta_file):
            try:
                start_ts = json.loads(Path(meta_file).read_text(encoding="utf-8")).get("start_time")
            except Exception:
                start_ts = None
        if start_ts is None or latest_mtime >= (float(start_ts) - 5.0):
            target_file = files[0]
            resolved_full_id = Path(target_file).parent.name

    return target_file, resolved_full_id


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
    """
    from sessions.storage import get_unique_session_files
    files = get_unique_session_files()
    if not files:
        return None, None

    clean_target = session_name.strip()
    target_file = None
    resolved_sha = None

    # 1. Direct match: session_name is already a UUID or UUID prefix
    for f in files:
        uid = Path(f).parent.name[:8]
        if uid.lower() == clean_target.lower():
            target_file = f
            resolved_sha = uid
            break

    # 2. Match via arouter session metadata (.cursor/sessions/<session_name>.json)
    if not target_file:
        meta_dir = os.environ.get("ATOOLS_SESSION_DIR") or os.path.expanduser("~/.atools/sessions")
        meta_file = os.path.join(meta_dir, f"{clean_target}.json")
        prompt_needle = ""
        start_time_sec = None

        if os.path.exists(meta_file):
            try:
                with open(meta_file, "r", encoding="utf-8") as fp:
                    m_data = json.load(fp)
                    prompt_needle = m_data.get("prompt", "").strip()
                    start_time_sec = m_data.get("start_time")
            except Exception:
                pass

        if prompt_needle:
            for f in files:
                try:
                    with open(f, "r", encoding="utf-8") as fp:
                        for line in fp:
                            entry = json.loads(line)
                            if entry.get("role") in ("user", "human"):
                                q = clean_text(entry.get("message", entry.get("content", "")))
                                if q and (q.startswith(prompt_needle[:30]) or prompt_needle.startswith(q[:30])):
                                    target_file = f
                                    resolved_sha = Path(f).parent.name[:8]
                                    break
                            if target_file:
                                break
                except Exception:
                    pass
                if target_file:
                    break

        # 3. Fallback: match by timestamp proximity (within ±45s)
        if not target_file and start_time_sec:
            for f in files:
                uid = Path(f).parent.name[:8]
                meta = get_session_meta(uid)
                c_ms = meta.get("created_ms")
                if c_ms and abs((c_ms / 1000.0) - start_time_sec) <= 45.0:
                    target_file = f
                    resolved_sha = uid
                    break

    # 4. Fallback: latest transcript if resolution yielded nothing
    if not target_file and files:
        target_file = files[0]
        resolved_sha = Path(target_file).parent.name[:8]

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
        g = match_goose_session_for_arouter(session_name)
        if g and g.get("last_msg"):
            return g["id"], g["last_msg"].strip()
    return resolved_sha, (last_assistant_msg.strip() if last_assistant_msg else None)


# --- Engine-agnostic loader & matcher extensions ---
def load_all_session_names() -> List[Dict[str, Any]]:
    dirs = [
        os.path.expanduser("~/.atools/sessions"),
        os.path.expanduser("~/.cursor/sessions"),
    ]
    seen_names = set()
    results = []
    for d in dirs:
        if not (d and os.path.isdir(d)):
            continue
        for f in sorted(glob.glob(os.path.join(d, "*.json")), key=os.path.getmtime, reverse=True):
            try:
                with open(f, "r", encoding="utf-8") as fp:
                    data = json.load(fp)
                if not isinstance(data, dict):
                    continue
                if "topics" in data and isinstance(data["topics"], dict):
                    for t_name, t_info in data["topics"].items():
                        if isinstance(t_info, dict) and t_name not in seen_names:
                            seen_names.add(t_name)
                            results.append({
                                "session": t_info.get("session") or t_name,
                                "label": t_name,
                                "chat_id": t_info.get("full_id") or t_info.get("sha") or "",
                                "start_time": t_info.get("created_at") or 0.0,
                                "_from_topics": True,
                            })
                    continue
                s_name = data.get("session")
                if s_name and s_name not in seen_names:
                    seen_names.add(s_name)
                    results.append(data)
            except Exception:
                pass
    return results


def find_session_name(meta: Dict[str, Any], query: str, session_records: list, full_id: str = "") -> str:
    candidates = [
        str(full_id or "").lower(),
        str(meta.get("id") or "").lower(),
        str(meta.get("uuid") or "").lower(),
    ]
    candidates = [c for c in candidates if c]
    for cid in candidates:
        for rec in session_records:
            for key in ("chat_id", "resumed_from", "session"):
                val = str(rec.get(key) or "").lower()
                if val and (val == cid or val.startswith(cid[:8]) or cid.startswith(val[:8])):
                    return rec.get("label") or rec.get("session") or ""

    created_ms = meta.get("created_ms")
    created_sec = (created_ms / 1000.0) if created_ms else None

    clean_q = (query or "").strip().strip('“”"\'')
    if clean_q and clean_q != "N/A":
        for rec in session_records:
            if rec.get("_from_topics"):
                continue
            rec_prompt = (rec.get("prompt") or "").strip().strip('“”"\'')
            if rec_prompt and (rec_prompt.startswith(clean_q[:25]) or clean_q.startswith(rec_prompt[:25])):
                return rec.get("label") or rec.get("session") or ""

    if created_sec:
        for rec in session_records:
            start_time = rec.get("start_time") or rec.get("original_start_time")
            if start_time and abs(float(start_time) - created_sec) < 45.0:
                return rec.get("label") or rec.get("session") or ""

    return ""
