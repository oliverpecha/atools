import datetime
import glob
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from sessions.reader.meta import _parse_record_start_time
from sessions.reader.text import format_pretty_utc
from sessions.multi_uid import safe_is_file

def _reader_facade():
    mod = sys.modules.get("sessions.reader")
    if mod is None:
        import sessions.reader as mod
    return mod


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
    if not dbp or not safe_is_file(dbp):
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
    dbp = _reader_facade()._goose_db_path()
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
    if not safe_is_file(dbp):
        return []
    old_env = os.environ.get("GOOSE_SESSIONS_DB")
    try:
        os.environ["GOOSE_SESSIONS_DB"] = str(dbp)
        return _reader_facade().get_goose_sessions(light=True) if light else _reader_facade().get_goose_sessions()
    finally:
        if old_env is None:
            os.environ.pop("GOOSE_SESSIONS_DB", None)
        else:
            os.environ["GOOSE_SESSIONS_DB"] = old_env

_DEFAULT_GET_GOOSE_SESSIONS = get_goose_sessions

_DEFAULT_GET_GOOSE_SESSIONS_FROM_DB = get_goose_sessions_from_db

_RECORDS_LOOKUP_CACHE: Dict[int, tuple] = {}

_GSESSIONS_LOOKUP_CACHE: Dict[int, tuple] = {}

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
        records = _reader_facade().load_all_session_names()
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
        if pod_db and safe_is_file(pod_db):
            target_db = Path(pod_db)

    # Fast single-session SQLite path for unmocked active-turn telemetry lookups
    if (
        gsessions is None
        and not light
        and _reader_facade().get_goose_sessions is _DEFAULT_GET_GOOSE_SESSIONS
        and _reader_facade().get_goose_sessions_from_db is _DEFAULT_GET_GOOSE_SESSIONS_FROM_DB
    ):
        eff_db = target_db if target_db is not None else _reader_facade()._goose_db_path()
        if eff_db and safe_is_file(eff_db):
            handled, single_g = _fetch_single_goose_session_from_db(eff_db, clean, rec, strict=strict)
            if handled:
                if single_g is not None and target_db:
                    single_g["_db_path"] = str(target_db)
                return single_g

    if target_db:
        gsessions = _reader_facade().get_goose_sessions_from_db(target_db, light=True) if light else _reader_facade().get_goose_sessions_from_db(target_db)
    elif gsessions is None:
        gsessions = _reader_facade().get_goose_sessions(light=True) if light else _reader_facade().get_goose_sessions()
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
