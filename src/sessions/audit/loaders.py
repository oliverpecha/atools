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

def _audit_facade():
    mod = sys.modules.get("sessions.audit")
    if mod is None:
        import sessions.audit as mod
    return mod


_MILESTONE_KEYWORDS = r"Plan|Finding|Pivot|Milestone|Blocked"

_MILESTONE_TEXT_RE = re.compile(
    r"^\s*(?:"
    r"(?:[^\w\s*`#]+\s*)*\*\*(?:[^\w\s*`#]+\s*)*(?:" + _MILESTONE_KEYWORDS + r")(?::)?\*\*(?=\s*(?:\n|$|:)|\s+)"
    r"|"
    r"(?:[^\w\s*`#]+\s*)*(?:" + _MILESTONE_KEYWORDS + r"):(?=\s|$)"
    r")",
    re.I,
)

def _is_milestone_text(text: str) -> bool:
    return bool(_audit_facade()._MILESTONE_TEXT_RE.match(text or ""))

def _parse_milestone_heading_and_body(text: str) -> tuple[str, str]:
    lines = str(text or "").splitlines()
    if not lines:
        return "Milestone", ""
    first = lines[0].strip()
    m = _audit_facade().re.match(r"^(?:[^\w\s*`#]+\s*)*\*\*(?:[^\w\s*`#]+\s*)*(.+?)\*\*(.*)$", first)
    if m:
        title = m.group(1).rstrip(":").strip()
        rest_first = m.group(2).lstrip(" :—-").strip()
        tail_lines = ([rest_first] if rest_first else []) + lines[1:]
        return title or "Milestone", "\n".join(tail_lines).strip()
    m_plain = _audit_facade().re.match(
        r"^(?:[^\w\s*`#]+\s*)*(" + _audit_facade()._MILESTONE_KEYWORDS + r")\s*:(.*)$",
        first,
        _audit_facade().re.I,
    )
    if m_plain:
        title = m_plain.group(1).strip().capitalize()
        rest_first = m_plain.group(2).strip()
        tail_lines = ([rest_first] if rest_first else []) + lines[1:]
        return title or "Milestone", "\n".join(tail_lines).strip()
    cleaned = first.replace("**", "").strip()
    return cleaned or "Milestone", "\n".join(lines[1:]).strip()

_MILESTONE_EMOJIS = {
    "plan": "📝",
}

def _milestone_emoji(title: str) -> str:
    return _audit_facade()._MILESTONE_EMOJIS.get((title or "").strip().lower(), "📍")

def format_tool(name: str, args) -> str:
    if isinstance(args, dict):
        if name == "Shell" or "command" in args:
            cmd = args.get("command", "")
            lines = cmd.splitlines() if cmd else []
            first = lines[0] if lines else ""
            extra = f" {_audit_facade().C.GRAY}(+{len(lines)-1} lines){_audit_facade().C.RESET}" if len(lines) > 1 else ""
            desc = args.get("description", "")
            desc_tag = f" {_audit_facade().C.GRAY}[{desc}]{_audit_facade().C.RESET}" if desc else ""
            header = f"{_audit_facade().C.YELLOW}${_audit_facade().C.RESET}{desc_tag} {_audit_facade().C.BOLD}{first}{_audit_facade().C.RESET}{extra}"
            if len(lines) > 1:
                preview = "\n".join(f"    {_audit_facade().C.GRAY}│{_audit_facade().C.RESET} {l}" for l in lines[1:])
                return f"{header}\n{preview}"
            return header

        if name == "Read" or ("path" in args and name not in ("Write", "StrReplace")):
            path = args.get("path", "")
            lines_spec = ""
            if "start_line" in args or "end_line" in args:
                s = args.get("start_line", 1)
                e = args.get("end_line", "")
                lines_spec = f" {_audit_facade().C.GRAY}lines {s}-{e}{_audit_facade().C.RESET}" if e else f" {_audit_facade().C.GRAY}line {s}+{_audit_facade().C.RESET}"
            return f"{_audit_facade().C.CYAN}📖 Read{_audit_facade().C.RESET} {path}{lines_spec}"

        if name == "Write":
            path = args.get("path", "")
            content = args.get("contents", args.get("content", ""))
            lines = content.splitlines() if isinstance(content, str) else []
            count_str = f" {_audit_facade().C.GREEN}+{len(lines)}{_audit_facade().C.RESET}" if lines else ""
            return f"{_audit_facade().C.BLUE}📝 Edited{_audit_facade().C.RESET} {path}{count_str}"

        if name == "StrReplace":
            path = args.get("path", "")
            old_str = str(args.get("old_string", args.get("old_str", "")))
            new_str = str(args.get("new_string", args.get("new_str", "")))
            old_lines = old_str.splitlines()
            new_lines = new_str.splitlines()
            diff_badge = f" {_audit_facade().C.GREEN}+{len(new_lines)}{_audit_facade().C.RESET} {_audit_facade().C.RED}-{len(old_lines)}{_audit_facade().C.RESET}"
            return f"{_audit_facade().C.BLUE}📝 Edited{_audit_facade().C.RESET} {path}{diff_badge}"

        if name == "Glob":
            return f"{_audit_facade().C.MAGENTA}📁 Globbed{_audit_facade().C.RESET} \"{args.get('glob_pattern', args.get('pattern', ''))}\""

        if name == "Grep":
            return f"{_audit_facade().C.MAGENTA}🔍 Grepped{_audit_facade().C.RESET} \"{args.get('pattern', '')}\""

        items = [f"{k}={repr(v)[:30]}" for k, v in args.items() if k not in ("contents", "new_string", "old_string", "content")]
        return f"{_audit_facade().C.CYAN}⚙️ {name}{_audit_facade().C.RESET}: {', '.join(items)}"
    return f"{_audit_facade().C.CYAN}⚙️ {name}{_audit_facade().C.RESET}: {str(args)[:70]}"

def _load_goose_session_audit(fpath: str, full_id: str) -> Dict[str, Any]:
    from sessions.reader import match_goose_session_for_arouter, _goose_db_path
    import sqlite3
    gid = fpath.split(":", 1)[1] if fpath.startswith("goose:") else full_id
    g = match_goose_session_for_arouter(gid)
    meta = {
        "model": (g or {}).get("model", "gemini-3.8-flash"),
        "title": (g or {}).get("name", gid),
        "duration": (g or {}).get("duration", "0s"),
        "created_ms": (g or {}).get("created_ms"),
        "updated_ms": (g or {}).get("updated_ms"),
        "created_utc": (g or {}).get("created_utc", "N/A"),
        "updated_utc": (g or {}).get("updated_utc", "N/A"),
        "cwd": (g or {}).get("cwd", "unknown"),
        "approval_mode": "auto",
    }
    dialogue: List[List[str]] = []
    user_turns = 0
    agent_turns = 0
    tool_calls = 0
    dialogue_chars = 0
    dbp = Path((g or {}).get("_db_path")) if (g or {}).get("_db_path") else _goose_db_path()
    rows = []
    if dbp.is_file():
        try:
            conn = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True, timeout=2.0)
            conn.row_factory = sqlite3.Row
            real_sid = str((g or {}).get("id") or gid)
            rows = conn.execute(
                "SELECT role, content_json, metadata_json FROM messages WHERE session_id = ? ORDER BY id ASC",
                (real_sid,),
            ).fetchall()
            for mr in rows:
                meta_j = {}
                if mr["metadata_json"]:
                    try:
                        meta_j = _audit_facade().json.loads(mr["metadata_json"])
                    except Exception:
                        pass
                if meta_j.get("turnContext") or meta_j.get("userVisible") is False:
                    continue
                role = str(mr["role"] or "").lower()
                blocks = _audit_facade().json.loads(mr["content_json"] or "[]")
                if role in ("user", "human"):
                    texts = [str(b.get("text", "")).strip() for b in blocks if isinstance(b, dict) and b.get("type") == "text"]
                    txt = "\n".join(t for t in texts if t).strip()
                    if txt:
                        user_turns += 1
                        dialogue_chars += len(txt)
                        dialogue.append(["USER", txt])
                elif role in ("assistant", "agent", "model"):
                    agent_turns += 1
                    for b in blocks:
                        if not isinstance(b, dict):
                            continue
                        btype = str(b.get("type") or "")
                        if btype in ("thinking", "reasoning", "thought"):
                            raw_th = str(b.get("thinking") or b.get("text") or b.get("content") or "").strip()
                            if raw_th:
                                if not raw_th.startswith("**"):
                                    raw_th = f"**Thinking**\n{raw_th}"
                                dialogue_chars += len(raw_th)
                                dialogue.append(["THOUGHT", raw_th])
                        elif btype == "text" and str(b.get("text") or "").strip():
                            txt = str(b["text"]).strip()
                            dialogue_chars += len(txt)
                            if _audit_facade()._is_milestone_text(txt):
                                dialogue.append(["MILESTONE", txt])
                            else:
                                is_thought = txt.startswith("**") and "\n" in txt and not txt.startswith("###")
                                dialogue.append(["THOUGHT" if is_thought else "AGENT", txt])
                        elif btype in ("toolRequest", "tool_use", "tool_call"):
                            tool_calls += 1
                            tc = b.get("toolCall", b)
                            if isinstance(tc, dict) and "value" in tc:
                                tc = tc["value"]
                            t_name = tc.get("name", "Tool") if isinstance(tc, dict) else "Tool"
                            t_in = tc.get("arguments", tc.get("input", {})) if isinstance(tc, dict) else {}
                            dialogue.append(["TOOL", _audit_facade()._cli.format_tool(t_name, t_in), t_name, t_in])
            conn.close()
        except Exception:
            pass
    in_tok = (g or {}).get("input_tokens", 0) or max(100, int(dialogue_chars / 3.7))
    cached_tok = (g or {}).get("cache_read_tokens", 0)
    fresh_tok = max(0, in_tok - cached_tok)
    out_tok = (g or {}).get("output_tokens", 0) or max(10, int(dialogue_chars / 7.4))
    tot_tok = (g or {}).get("total_tokens", 0) or (in_tok + out_tok)
    cost = float((g or {}).get("cost", 0.0)) or ((in_tok * 0.15 + out_tok * 0.60) / 1e6)
    cache_pct = (cached_tok / in_tok * 100.0) if in_tok else 0.0
    blended = (cost / (tot_tok / 1e6)) if tot_tok else 0.0
    return {
        "meta": meta,
        "full_id": gid,
        "total_db_messages": len(rows),
        "dialogue": dialogue,
        "user_turns": user_turns,
        "agent_turns": agent_turns,
        "tool_calls": tool_calls,
        "dialogue_chars": dialogue_chars,
        "total_in": in_tok,
        "cum_cached": cached_tok,
        "cum_fresh": fresh_tok,
        "cum_out": out_tok,
        "total_tokens": tot_tok,
        "cache_pct": cache_pct,
        "realized_cost": cost,
        "uncached_cost": cost,
        "blended": blended,
        "plan_pct": (cost / 20.0) * 100.0,
    }

def _load_raw_log_session_audit(fpath: str, full_id: str) -> Dict[str, Any]:
    from router.process import load_session_metadata
    p = Path(fpath).resolve()
    sdir = p.parent
    mdata = {}
    if (sdir / "meta.json").is_file():
        try:
            mdata = _audit_facade().json.loads((sdir / "meta.json").read_text(encoding="utf-8"))
        except Exception:
            pass
    if not mdata:
        mdata = load_session_metadata(full_id) or {}
    raw_text = ""
    seen_files = set()
    for candidate in ([p] if p.name != "meta.json" else []) + [sdir / "console.log", sdir / "authoritative.log", sdir / "digest.txt"]:
        try:
            rcand = candidate.resolve()
        except Exception:
            rcand = candidate
        if rcand in seen_files or not candidate.is_file():
            continue
        seen_files.add(rcand)
        try:
            t = candidate.read_text(encoding="utf-8", errors="replace").strip()
            if t:
                hdr = chr(10) + "--- " + candidate.name + " ---" + chr(10)
                raw_text += (hdr + t) if raw_text else t
        except Exception:
            pass
    prompt = str(mdata.get("prompt") or "Session execution")
    dialogue = [["USER", prompt]]
    if raw_text:
        dialogue.append(["AGENT", raw_text])
    in_tok = max(10, int(len(prompt) / 3.7))
    out_tok = max(10, int(len(raw_text) / 3.7))
    tot = in_tok + out_tok
    cost = (in_tok * 0.15 + out_tok * 0.60) / 1e6
    raw_st = mdata.get("start_time")
    if isinstance(raw_st, (int, float)):
        created_utc = _audit_facade().format_pretty_utc(int(float(raw_st) * 1000))
    else:
        created_utc = str(raw_st or "N/A")
    return {
        "meta": {
            "model": str(mdata.get("model") or "gemini-3.8-flash"),
            "title": str(mdata.get("label") or mdata.get("session") or full_id),
            "duration": "1s",
            "created_ms": None,
            "updated_ms": None,
            "created_utc": created_utc,
            "updated_utc": str(mdata.get("updated_at") or "N/A"),
            "cwd": str(mdata.get("cwd") or "unknown"),
            "approval_mode": "auto",
        },
        "full_id": str(mdata.get("id") or full_id),
        "dialogue": dialogue,
        "user_turns": 1,
        "agent_turns": 1 if raw_text else 0,
        "tool_calls": 0,
        "dialogue_chars": len(prompt) + len(raw_text),
        "total_in": in_tok,
        "cum_cached": 0,
        "cum_fresh": in_tok,
        "cum_out": out_tok,
        "total_tokens": tot,
        "cache_pct": 0.0,
        "realized_cost": cost,
        "uncached_cost": cost,
        "blended": (cost / (tot / 1e6)) if tot else 0.0,
        "plan_pct": (cost / 20.0) * 100.0,
    }

def _load_session_audit(fpath: str, full_id: str) -> Dict[str, Any]:
    if str(fpath).startswith("goose:"):
        return _audit_facade()._cli._load_goose_session_audit(fpath, full_id)
    fp_obj = Path(str(fpath))
    if fp_obj.name == "transcript.jsonl":
        try:
            t_stat = fp_obj.stat()
            is_empty = t_stat.st_size == 0
            t_mtime_ns = t_stat.st_mtime_ns
        except OSError:
            is_empty = True
            t_mtime_ns = 0
        meta_p = fp_obj.parent / "meta.json"
        if meta_p.is_file():
            try:
                mdata = _audit_facade().json.loads(meta_p.read_text(encoding="utf-8"))
                eng = str(mdata.get("engine") or "").lower()
                exec_cls = str(mdata.get("execution_class") or "").upper()
                gsid = str(mdata.get("engine_session_id") or mdata.get("chat_id") or "").strip()
                if eng == "goose" and exec_cls != "L2" and gsid:
                    from sessions.reader import _goose_db_path
                    dbp = _goose_db_path()
                    walp = Path(f"{dbp}-wal")
                    db_newer = False
                    for cand_db in (dbp, walp):
                        try:
                            if cand_db.is_file() and cand_db.stat().st_mtime_ns > t_mtime_ns:
                                db_newer = True
                        except OSError:
                            pass
                    if is_empty or db_newer:
                        g_audit = _audit_facade()._cli._load_goose_session_audit(f"goose:{gsid}", full_id)
                        if g_audit.get("user_turns") or g_audit.get("agent_turns") or not is_empty:
                            return g_audit
            except Exception:
                pass
        if is_empty:
            for fallback_log in (fp_obj.parent / "authoritative.log", fp_obj.parent / "console.log"):
                try:
                    if fallback_log.is_file() and fallback_log.stat().st_size > 0:
                        return _audit_facade()._cli._load_raw_log_session_audit(str(fallback_log), full_id)
                except OSError:
                    pass
    if str(fpath).endswith((".log", ".txt", "meta.json")):
        return _audit_facade()._cli._load_raw_log_session_audit(fpath, full_id)
    meta = _audit_facade()._cli.enrich_meta_from_transcript(_audit_facade()._cli.get_session_meta(full_id), fpath)

    is_frontier = any(x in meta["model"].lower() for x in ("sonnet", "opus", "gpt-4", "o1", "o3"))
    in_rate = 3.00 if is_frontier else 0.75
    cache_rate = 0.30 if is_frontier else 0.075
    out_rate = 15.00 if is_frontier else 3.50

    current_context = 4200
    prev_context = 0
    cum_cached = 0
    cum_fresh = 0
    cum_out = 0
    user_turns = 0
    agent_turns = 0
    tool_calls = 0
    dialogue_chars = 0
    dialogue: List[List[str]] = []

    with open(fpath, "r", encoding="utf-8") as f:
        for line in f:
            try:
                entry = _audit_facade().json.loads(line)
            except Exception:
                continue

            role = entry.get("role", "").lower()
            msg = entry.get("message", entry.get("content", {}))

            if role in ("user", "human"):
                user_turns += 1
                txt = _audit_facade().clean_text(msg)
                dialogue_chars += len(txt)
                u_toks = max(1, int(len(txt) / 3.7))
                current_context = min(_audit_facade()._cli.CONTEXT_PLATEAU_PEAK, current_context + u_toks)
                dialogue.append(["USER", txt])

            elif role in ("assistant", "agent"):
                agent_turns += 1
                raw_txt = str(msg)
                dialogue_chars += len(raw_txt)
                out_toks = max(10, int(len(raw_txt) / 3.7)) + _audit_facade()._cli.ESTIMATED_REASONING_PER_TURN
                cum_out += out_toks

                active_ceiling = (
                    _audit_facade()._cli.CONTEXT_PLATEAU_PEAK
                    if agent_turns <= _audit_facade()._cli.COMPACTION_START_TURN
                    else max(_audit_facade()._cli.CONTEXT_PLATEAU_FLOOR, _audit_facade()._cli.CONTEXT_PLATEAU_PEAK - int((agent_turns - _audit_facade()._cli.COMPACTION_START_TURN) * 550))
                )

                cached = min(prev_context, active_ceiling)
                fresh = max(0, min(current_context, active_ceiling) - cached)
                cum_cached += cached
                cum_fresh += fresh

                current_context = min(active_ceiling, current_context + out_toks)
                prev_context = current_context

                blocks = msg.get("content", msg) if isinstance(msg, dict) else msg
                if isinstance(blocks, str):
                    blocks = [{"type": "text", "text": blocks}]
                elif not isinstance(blocks, list):
                    blocks = [blocks]

                for b in blocks:
                    if isinstance(b, dict):
                        if str(b.get("type") or "") in ("thinking", "reasoning", "thought"):
                            raw_th = str(b.get("thinking") or b.get("text") or b.get("content") or "").strip()
                            if raw_th:
                                if not raw_th.startswith("**"):
                                    raw_th = f"**Thinking**\n{raw_th}"
                                dialogue.append(["THOUGHT", raw_th])
                        elif b.get("type") == "text" and b.get("text", "").strip():
                            raw_t = b.get("text", "").strip()
                            if _audit_facade()._is_milestone_text(raw_t):
                                dialogue.append(["MILESTONE", raw_t])
                            else:
                                is_thought = raw_t.startswith("**") and "\n" in raw_t and not raw_t.startswith("###")
                                dialogue.append(["THOUGHT" if is_thought else "AGENT", raw_t])
                        elif b.get("type") in ("tool_use", "tool_call") or "name" in b:
                            tool_calls += 1
                            t_name = b.get("name", "Tool")
                            t_in = b.get("input", b.get("arguments", {}))
                            dialogue.append(["TOOL", _audit_facade()._cli.format_tool(t_name, t_in), t_name, t_in])
                            current_context = min(active_ceiling, current_context + _audit_facade()._cli.ESTIMATED_TOOL_RETURN_TOKENS)

            elif "tool" in role:
                tool_calls += 1

    total_in = cum_cached + cum_fresh
    total_tokens = total_in + cum_out
    cost_cached = (cum_cached / 1e6) * cache_rate
    cost_fresh = (cum_fresh / 1e6) * in_rate
    cost_out = (cum_out / 1e6) * out_rate
    realized_cost = cost_cached + cost_fresh + cost_out
    uncached_cost = (total_in / 1e6) * in_rate + (cum_out / 1e6) * out_rate
    cache_pct = (cum_cached / total_in * 100) if total_in else 0
    blended = (realized_cost / (total_tokens / 1e6)) if total_tokens else 0
    plan_pct = (realized_cost / 20.0) * 100
    return {
        "meta": meta,
        "full_id": full_id,
        "dialogue": dialogue,
        "user_turns": user_turns,
        "agent_turns": agent_turns,
        "tool_calls": tool_calls,
        "dialogue_chars": dialogue_chars,
        "total_in": total_in,
        "cum_cached": cum_cached,
        "cum_fresh": cum_fresh,
        "cum_out": cum_out,
        "total_tokens": total_tokens,
        "cache_pct": cache_pct,
        "realized_cost": realized_cost,
        "uncached_cost": uncached_cost,
        "blended": blended,
        "plan_pct": plan_pct,
    }
