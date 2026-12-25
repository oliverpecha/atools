import datetime
import glob
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from sessions.reader.blocks import (
    _collect_tool_names,
    _content_dicts,
    _extract_assistant_prose,
    _extract_assistant_thoughts,
    _is_tool_result_block,
    _is_tool_use_block,
    _normalize_turn_role,
    _permission_kind,
    _tool_call_id,
)
from sessions.reader.meta import _parse_record_start_time
from sessions.reader.text import _looks_like_tool_payload, clean_text
from sessions.storage import get_sessions_root

def _reader_facade():
    mod = sys.modules.get("sessions.reader")
    if mod is None:
        import sessions.reader as mod
    return mod


def _iter_transcript_entries(target_file: str) -> List[Dict[str, Any]]:
    tp = Path(target_file)
    if tp.suffix == ".sqlite":
        try:
            from sessions.storage.grok import read_grok_sqlite_messages
            return read_grok_sqlite_messages(tp)
        except Exception:
            return []
    entries: List[Dict[str, Any]] = []
    with open(target_file, "r", encoding="utf-8") as fp:
        for line in fp:
            try:
                entry = json.loads(line)
            except Exception:
                continue
            if isinstance(entry, dict):
                entries.append(entry)
    return entries


def _live_grok_transcript(meta_path: Path) -> Optional[tuple[str, str]]:
    """Prefer the live native Grok jsonl over a frozen arouter export snapshot."""
    if not meta_path.is_file():
        return None
    try:
        cm = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(cm, dict):
        return None
    eng = str(cm.get("engine") or "").strip().lower()
    if eng not in ("grok", "grok-cli"):
        return None
    bound = str(
        cm.get("engine_session_id") or cm.get("chat_id") or cm.get("session_id") or ""
    ).strip()
    src = str((cm.get("artifacts") or {}).get("transcript_source") or "").strip()
    if src and Path(src).is_file():
        return src, bound or Path(src).parent.name
    if not bound:
        return None
    try:
        from sessions.storage.grok import find_grok_transcript_file
        gf = find_grok_transcript_file(bound)
        if gf is not None and gf.is_file():
            return str(gf), bound
    except Exception:
        pass
    return None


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
            live = _live_grok_transcript(candidate.parent / "meta.json") or _live_cursor_transcript(candidate.parent / "meta.json")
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
                and str(cm.get("engine") or "").strip().lower() in ("grok", "grok-cli")
            ):
                from sessions.storage.grok import (
                    discover_proven_grok_native_id_from_proc,
                    find_grok_transcript_file,
                )
                bound_native = str(cm.get("engine_session_id") or cm.get("chat_id") or "").strip()
                if not bound_native:
                    lbl = str(cm.get("label") or cm.get("session") or "").strip()
                    bound_native = discover_proven_grok_native_id_from_proc(lbl) or ""
                if bound_native:
                    gf = find_grok_transcript_file(bound_native)
                    if gf is not None and gf.is_file():
                        return str(gf), bound_native
            elif (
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
            meta = _reader_facade().get_session_meta(uid)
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

def get_session_completion_and_sha(session_name: str) -> tuple[Optional[str], Optional[str]]:
    """
    Given a session name (or uuid prefix), resolves:
      1. sha: 8-character transcript UUID prefix (e.g. 'd54548b5')
      2. final_msg: Uncollapsed final agent message from the transcript
    Explicit selectors "latest", "last", and numeric history positions are
    honored only when supplied by the caller. An unresolved ordinary label is
    never rebound to the newest transcript.
    """
    target_file, full_id = _reader_facade()._resolve_session_transcript(session_name)
    resolved_sha = full_id[:8] if full_id else None

    # Extract the last assistant response without UI folding
    last_assistant_msg = ""
    if target_file:
        try:
            turn_parts: List[str] = []
            for entry in _iter_transcript_entries(target_file):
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
            g = _reader_facade().match_goose_session_for_arouter(session_name, strict=True)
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
        "target_file": "",
    }
    from sessions.storage import AmbiguousSessionError
    try:
        target_file, full_id = _reader_facade()._resolve_session_transcript(session_name)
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
            _mf = get_sessions_root() / str(full_id) / "meta.json"
            if _mf.is_file():
                resolved_engine = str(json.loads(_mf.read_text(encoding="utf-8")).get("engine") or "").strip().lower()
        except Exception:
            pass

    if not target_file or not full_id or target_empty or resolved_engine == "goose":
        try:
            g = _reader_facade().match_goose_session_for_arouter(session_name, strict=True)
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
                "target_file": str(target_file or ""),
            }
        if not target_file or not full_id:
            return empty

    sha = full_id[:8]
    meta = _reader_facade().get_session_meta(full_id)
    if not meta.get("model") and target_file:
        meta = _reader_facade().enrich_meta_from_transcript(meta, target_file)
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
        for entry in _iter_transcript_entries(target_file):
            if True:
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
        "target_file": str(target_file or ""),
    }
