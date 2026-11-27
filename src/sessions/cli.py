from sessions.storage import AmbiguousSessionError

def _delete_goose_session_records(target_id: str) -> bool:
    """Deletes a Goose session from SQLite across known user locations."""
    import sqlite3, pathlib, os, re
    target = target_id.strip()
    if not target:
        return False
    candidates_id = [target]
    if re.fullmatch(r"\d{4}_\d+", target):
        candidates_id.append(f"2026{target}")
    elif re.fullmatch(r"20\d{6}_\d+", target):
        candidates_id.append(target[4:])

    db_paths = [
        pathlib.Path("/root/.local/share/goose/sessions/sessions.db"),
        pathlib.Path("/root/.local/share/goose/sessions.db"),
        pathlib.Path("/home/atools_worker/.local/share/goose/sessions/sessions.db"),
        pathlib.Path("/home/atools_worker/.local/share/goose/sessions.db"),
        pathlib.Path.home() / ".local/share/goose/sessions/sessions.db",
        pathlib.Path.home() / ".local/share/goose/sessions.db",
    ]
    custom_db = os.environ.get("GOOSE_SESSIONS_DB")
    if custom_db:
        db_paths.insert(0, pathlib.Path(custom_db))

    deleted = False
    seen_dbs = set()
    for db_file in db_paths:
        if db_file in seen_dbs or not db_file.is_file():
            continue
        seen_dbs.add(db_file)
        try:
            conn = sqlite3.connect(str(db_file))
            cur = conn.cursor()
            tables = [t[0] for t in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
            for cid in candidates_id:
                if "sessions" in tables:
                    cur.execute("DELETE FROM sessions WHERE id = ? OR name = ?", (cid, cid))
                    if cur.rowcount > 0:
                        deleted = True
                if "messages" in tables:
                    cur.execute("DELETE FROM messages WHERE session_id = ?", (cid,))
                    if cur.rowcount > 0:
                        deleted = True
            conn.commit()
            conn.close()
        except Exception:
            pass
    return deleted

import sys
import os
import re
import json
import datetime
import shutil
from pathlib import Path
from typing import Optional, List, Dict, Any

from core.duration import DURATION_CELL_W, duration_shows_seconds, duration_to_seconds, format_duration_cell
from core.terminal import C, clip_visible, get_wrap_width, pad_visible, physical_rows, visible_width, wrap_indent
from sessions.storage import get_unique_session_files, get_all_engine_session_files, resolve_session_path, delete_sessions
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

CONTEXT_PLATEAU_PEAK = 86000
CONTEXT_PLATEAU_FLOOR = 62000
COMPACTION_START_TURN = 32
ESTIMATED_TOOL_RETURN_TOKENS = 3200
ESTIMATED_REASONING_PER_TURN = 580


def next_explorer_tick_wait(now: Optional[float] = None, seconds_visible: bool = True) -> float:
    """Wait until the next visible tick. 1s when seconds are on screen, else next minute."""
    import time
    current = time.time() if now is None else float(now)
    step = 1.0 if seconds_visible else 60.0
    wait = step - (current % step)
    if wait < 0.05:
        wait += step
    return wait


def active_seconds_visible(sessions: Optional[List[Dict[str, Any]]], now: Optional[float] = None) -> bool:
    """True if any live ELAPSED/LEFT shows seconds as a unit."""
    import time
    current = time.time() if now is None else float(now)
    for rec in sessions or []:
        start = rec.get("started")
        if start is None:
            for raw in (rec.get("elapsed"), rec.get("until")):
                text = str(raw or "").strip()
                if text.endswith("s"):
                    return True
            continue
        try:
            start_ts = float(start)
        except (TypeError, ValueError):
            continue
        if duration_shows_seconds(current - start_ts):
            return True
        cap = duration_to_seconds(str(rec.get("watchdog") or ""))
        if cap:
            left = start_ts + cap - current
            if left > 0 and duration_shows_seconds(left):
                return True
    return False


def read_explorer_key(fd: int, timeout: Optional[float] = None) -> str:
    """Read one key. Empty string if `timeout` elapsed with no input."""
    import select
    import time
    try:
        if timeout is not None:
            ready, _, _ = select.select([fd], [], [], max(0.0, float(timeout)))
            if not ready:
                return ""
        first = os.read(fd, 1)
        if not first:
            return ""
        if first != b"\x1b":
            return first.decode("utf-8", errors="replace")
        seq = bytearray(first)
        deadline = time.monotonic() + 0.08
        while time.monotonic() < deadline:
            remain = deadline - time.monotonic()
            if not select.select([fd], [], [], max(0.0, remain))[0]:
                break
            seq.extend(os.read(fd, 32))
            if len(seq) >= 3 and seq[-1] in b"ABCDabcdefghABCDEFGH~":
                break
        return seq.decode("utf-8", errors="replace")
    except KeyboardInterrupt:
        return "\x03"

def is_harness_prompt(txt: str) -> bool:
    t = txt.strip().lower()
    return any(sig in t for sig in [
        "briefly inform the user about the task result",
        "task complete. please summarize",
        "perform any follow-up actions (if needed)",
        "the background task has finished",
    ])

def format_tool(name: str, args) -> str:
    if isinstance(args, dict):
        if name == "Shell" or "command" in args:
            cmd = args.get("command", "")
            lines = cmd.splitlines() if cmd else []
            first = lines[0] if lines else ""
            extra = f" {C.GRAY}(+{len(lines)-1} lines){C.RESET}" if len(lines) > 1 else ""
            desc = args.get("description", "")
            desc_tag = f" {C.GRAY}[{desc}]{C.RESET}" if desc else ""
            header = f"{C.YELLOW}${C.RESET}{desc_tag} {C.BOLD}{first}{C.RESET}{extra}"
            if len(lines) > 1:
                preview = "\n".join(f"    {C.GRAY}│{C.RESET} {l}" for l in lines[1:])
                return f"{header}\n{preview}"
            return header

        if name == "Read" or ("path" in args and name not in ("Write", "StrReplace")):
            path = args.get("path", "")
            lines_spec = ""
            if "start_line" in args or "end_line" in args:
                s = args.get("start_line", 1)
                e = args.get("end_line", "")
                lines_spec = f" {C.GRAY}lines {s}-{e}{C.RESET}" if e else f" {C.GRAY}line {s}+{C.RESET}"
            return f"{C.CYAN}📖 Read{C.RESET} {path}{lines_spec}"

        if name == "Write":
            path = args.get("path", "")
            content = args.get("contents", args.get("content", ""))
            lines = content.splitlines() if isinstance(content, str) else []
            count_str = f" {C.GREEN}+{len(lines)}{C.RESET}" if lines else ""
            return f"{C.BLUE}📝 Edited{C.RESET} {path}{count_str}"

        if name == "StrReplace":
            path = args.get("path", "")
            old_str = str(args.get("old_string", args.get("old_str", "")))
            new_str = str(args.get("new_string", args.get("new_str", "")))
            old_lines = old_str.splitlines()
            new_lines = new_str.splitlines()
            diff_badge = f" {C.GREEN}+{len(new_lines)}{C.RESET} {C.RED}-{len(old_lines)}{C.RESET}"
            return f"{C.BLUE}📝 Edited{C.RESET} {path}{diff_badge}"

        if name == "Glob":
            return f"{C.MAGENTA}📁 Globbed{C.RESET} \"{args.get('glob_pattern', args.get('pattern', ''))}\""

        if name == "Grep":
            return f"{C.MAGENTA}🔍 Grepped{C.RESET} \"{args.get('pattern', '')}\""

        items = [f"{k}={repr(v)[:30]}" for k, v in args.items() if k not in ("contents", "new_string", "old_string", "content")]
        return f"{C.CYAN}⚙️ {name}{C.RESET}: {', '.join(items)}"
    return f"{C.CYAN}⚙️ {name}{C.RESET}: {str(args)[:70]}"

DEFAULT_RESUME_LAST_TURNS = 3


def parse_last_turns(raw: str) -> Optional[int]:
    """Parse --last. None means open every user turn. 'all'/'full'/'*' also mean every turn."""
    text = str(raw or "").strip().lower()
    if text in ("all", "full", "*", "everything"):
        return None
    if not re.fullmatch(r"[0-9]+", text):
        raise ValueError(f"invalid turn window '{raw}'")
    return int(text)


def user_turn_starts(dialogue: List[List[str]]) -> List[int]:
    return [i for i, item in enumerate(dialogue) if item and item[0] == "USER"]


def slice_last_user_turns(dialogue: List[List[str]], last_turns: Optional[int]) -> tuple:
    """Return (slice, shown_user_turns, total_user_turns). last_turns None = all."""
    starts = user_turn_starts(dialogue)
    total = len(starts)
    if last_turns is None:
        return dialogue, total, total
    n = max(0, int(last_turns))
    if n == 0:
        return [], 0, total
    if n >= total:
        return dialogue, total, total
    return dialogue[starts[-n]:], n, total


def opening_turns_banner(shown: int, total: int, resuming: bool = False) -> str:
    verb = "Opening" if resuming else "Showing"
    if total <= 0:
        return f"{verb} 0 of 0 user turns."
    if shown >= total:
        return f"{verb} all {total} user turns."
    return f"{verb} last {shown} of {total} user turns."


def _build_resume_preview_banner(full_uuid: str, name_only: bool = False, last_turns: Optional[int] = DEFAULT_RESUME_LAST_TURNS) -> str:
    import io, contextlib
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            show_session(
                full_uuid,
                name_only=name_only,
                last_turns=last_turns or DEFAULT_RESUME_LAST_TURNS,
                resuming=True,
                missing_ok=True,
            )
    except Exception:
        return ""
    return buf.getvalue()


def resume_cursor_session(
    full_uuid: str,
    detach: bool = False,
    watchdog: str = "8h",
    name_only: bool = False,
    last_turns: Optional[int] = DEFAULT_RESUME_LAST_TURNS,
    show_preview: bool = True,
) -> int:
    """Resume a finished session as a tracked arouter tmux job (default 8h watchdog)."""
    from router.process import resume_tracked_session

    banner = ""
    if show_preview and last_turns != 0:
        banner = _build_resume_preview_banner(full_uuid, name_only=name_only, last_turns=last_turns)

    return resume_tracked_session(
        full_uuid,
        watchdog=watchdog,
        detach=detach,
        name_only=name_only,
        skip_history_replay=True,
        preview_banner=banner,
    )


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
                        meta_j = json.loads(mr["metadata_json"])
                    except Exception:
                        pass
                if meta_j.get("turnContext") or meta_j.get("userVisible") is False:
                    continue
                role = str(mr["role"] or "").lower()
                blocks = json.loads(mr["content_json"] or "[]")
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
                            is_thought = txt.startswith("**") and "\n" in txt and not txt.startswith("###")
                            dialogue.append(["THOUGHT" if is_thought else "AGENT", txt])
                        elif btype in ("toolRequest", "tool_use", "tool_call"):
                            tool_calls += 1
                            tc = b.get("toolCall", b)
                            if isinstance(tc, dict) and "value" in tc:
                                tc = tc["value"]
                            t_name = tc.get("name", "Tool") if isinstance(tc, dict) else "Tool"
                            t_in = tc.get("arguments", tc.get("input", {})) if isinstance(tc, dict) else {}
                            dialogue.append(["TOOL", format_tool(t_name, t_in), t_name, t_in])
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
            mdata = json.loads((sdir / "meta.json").read_text(encoding="utf-8"))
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
        created_utc = format_pretty_utc(int(float(raw_st) * 1000))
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
        return _load_goose_session_audit(fpath, full_id)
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
                mdata = json.loads(meta_p.read_text(encoding="utf-8"))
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
                        g_audit = _load_goose_session_audit(f"goose:{gsid}", full_id)
                        if g_audit.get("user_turns") or g_audit.get("agent_turns") or not is_empty:
                            return g_audit
            except Exception:
                pass
        if is_empty:
            for fallback_log in (fp_obj.parent / "authoritative.log", fp_obj.parent / "console.log"):
                try:
                    if fallback_log.is_file() and fallback_log.stat().st_size > 0:
                        return _load_raw_log_session_audit(str(fallback_log), full_id)
                except OSError:
                    pass
    if str(fpath).endswith((".log", ".txt", "meta.json")):
        return _load_raw_log_session_audit(fpath, full_id)
    meta = enrich_meta_from_transcript(get_session_meta(full_id), fpath)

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
                entry = json.loads(line)
            except Exception:
                continue

            role = entry.get("role", "").lower()
            msg = entry.get("message", entry.get("content", {}))

            if role in ("user", "human"):
                user_turns += 1
                txt = clean_text(msg)
                dialogue_chars += len(txt)
                u_toks = max(1, int(len(txt) / 3.7))
                current_context = min(CONTEXT_PLATEAU_PEAK, current_context + u_toks)
                dialogue.append(["USER", txt])

            elif role in ("assistant", "agent"):
                agent_turns += 1
                raw_txt = str(msg)
                dialogue_chars += len(raw_txt)
                out_toks = max(10, int(len(raw_txt) / 3.7)) + ESTIMATED_REASONING_PER_TURN
                cum_out += out_toks

                active_ceiling = (
                    CONTEXT_PLATEAU_PEAK
                    if agent_turns <= COMPACTION_START_TURN
                    else max(CONTEXT_PLATEAU_FLOOR, CONTEXT_PLATEAU_PEAK - int((agent_turns - COMPACTION_START_TURN) * 550))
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
                            is_thought = raw_t.startswith("**") and "\n" in raw_t and not raw_t.startswith("###")
                            dialogue.append(["THOUGHT" if is_thought else "AGENT", raw_t])
                        elif b.get("type") in ("tool_use", "tool_call") or "name" in b:
                            tool_calls += 1
                            t_name = b.get("name", "Tool")
                            t_in = b.get("input", b.get("arguments", {}))
                            dialogue.append(["TOOL", format_tool(t_name, t_in), t_name, t_in])
                            current_context = min(active_ceiling, current_context + ESTIMATED_TOOL_RETURN_TOKENS)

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


def _print_audit_header(audit: Dict[str, Any]) -> None:
    meta = audit["meta"]
    full_id = audit["full_id"]
    print("\n" + C.BOLD + "═" * 80 + C.RESET)
    print(f"  {C.BOLD}SESSION AUDIT:{C.RESET} {C.CYAN}{full_id}{C.RESET}")
    print(C.BOLD + "═" * 80 + C.RESET)
    print(f"  {C.BOLD}Metadata{C.RESET}")
    print(f"    Session Title:     {meta['title']}")
    print(f"    Dispatched Model:  {C.CYAN}{meta['model']}{C.RESET}")
    print(f"    Start Time (UTC):  {meta['created_utc']}")
    print(f"    End Time (UTC):    {meta['updated_utc']}")
    print(f"    Active Wall-Clock: {C.YELLOW}{meta['duration']}{C.RESET}")
    print(f"    Workspace Root:    {meta['cwd']}")
    print("  " + C.GRAY + "─" * 76 + C.RESET)
    print(f"  {C.BOLD}Heuristic Wire Reconstruction{C.RESET} {C.GRAY}(Tool-Payload & Reasoning Simulation){C.RESET}")
    print(f"    Cumulative Prompt Context:   ~{audit['total_in']:,} tokens")
    print(f"      Cache Read (Repeated):     ~{audit['cum_cached']:,} tokens ({audit['cache_pct']:.1f}%)")
    print(f"      Fresh Input (Payloads):    ~{audit['cum_fresh']:,} tokens ({100 - audit['cache_pct']:.1f}%)")
    print(f"    Cumulative Output Tokens:    ~{audit['cum_out']:,} tokens")
    print(f"    Total Wire Token Volume:     ~{audit['total_tokens']:,} tokens")
    print("  " + C.GRAY + "─" * 76 + C.RESET)
    print(f"  {C.BOLD}Estimated Realized Billing{C.RESET} {C.GRAY}({meta['model']}){C.RESET}")
    uncached = audit["uncached_cost"]
    absorbed = 100 - (audit["realized_cost"] / uncached * 100 if uncached else 0)
    print(f"    Realized Cost:               {C.GREEN}~${audit['realized_cost']:.2f}{C.RESET} {C.GRAY}(~{audit['plan_pct']:.1f}% of $20/mo plan){C.RESET}")
    print(f"    Uncached Benchmark:          ~${uncached:.2f} {C.GRAY}(absorbed {absorbed:.1f}% via caching){C.RESET}")
    print(f"    Effective Blended Rate:      ~${audit['blended']:.3f} / 1M tokens")
    print("  " + C.GRAY + "─" * 76 + C.RESET)
    print(f"  {C.BOLD}Operational Telemetry{C.RESET}")
    if audit.get("total_db_messages"):
        print(f"    {C.BOLD}Goose Memory Assurance:{C.RESET}     {C.GREEN}↻ {audit['total_db_messages']} messages ({audit['user_turns']} user turns) stored in Goose history{C.RESET}")
    print(f"    Turn Accounting:             {audit['user_turns']} user turns | {audit['agent_turns']} agent turns | {audit['tool_calls']} tool calls")
    print(f"    Logged Transcript Text:      ~{int(audit['dialogue_chars'] / 3.7):,} dialogue tokens ({len(audit['dialogue'])} entries)")
    print(C.BOLD + "═" * 80 + C.RESET + "\n")


def _md_fence(code: str, lang: str = "") -> str:
    body = str(code or "").rstrip("\n")
    ticks = "```"
    while ticks in body:
        ticks += "`"
    return f"{ticks}{lang}\n{body}\n{ticks}"


def _md_blockquote(text: str) -> List[str]:
    raw = str(text or "").rstrip("\n")
    if not raw.strip():
        return [">"]
    return [f"> {line}" if line else ">" for line in raw.splitlines()]


def format_tool_markdown(name: str, args) -> str:
    label = str(name or "Tool")
    if not isinstance(args, dict):
        return f"- **{label}**\n\n{_md_fence(str(args))}"
    if label == "Shell" or "command" in args:
        cmd = str(args.get("command") or "")
        desc = str(args.get("description") or "").strip()
        head = f"- **Shell**" + (f" — {desc}" if desc else "")
        return f"{head}\n\n{_md_fence(cmd, 'bash')}" if cmd else head
    if label == "Read" or ("path" in args and label not in ("Write", "StrReplace")):
        path = str(args.get("path") or "")
        spec = ""
        if "start_line" in args or "end_line" in args:
            start = args.get("start_line", 1)
            end = args.get("end_line", "")
            spec = f" (lines {start}-{end})" if end else f" (line {start}+)"
        return f"- **Read** `{path}`{spec}"
    if label == "Write":
        path = str(args.get("path") or "")
        content = args.get("contents", args.get("content", ""))
        n = len(str(content).splitlines()) if content else 0
        extra = f" (+{n} lines)" if n else ""
        return f"- **Write** `{path}`{extra}"
    if label == "StrReplace":
        path = str(args.get("path") or "")
        old_n = len(str(args.get("old_string", args.get("old_str", ""))).splitlines())
        new_n = len(str(args.get("new_string", args.get("new_str", ""))).splitlines())
        return f"- **Edit** `{path}` (+{new_n} −{old_n})"
    if label == "Glob":
        return f"- **Glob** `{args.get('glob_pattern', args.get('pattern', ''))}`"
    if label == "Grep":
        return f"- **Grep** `{args.get('pattern', '')}`"
    skip = {"contents", "new_string", "old_string", "content", "old_str"}
    bits = [f"{k}={v!r}"[:80] for k, v in args.items() if k not in skip]
    detail = ", ".join(bits)
    return f"- **{label}**" + (f" — {detail}" if detail else "")


_UUIDISH_RE = re.compile(
    r"^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$|^[0-9a-fA-F]{8}$"
)


def _markdown_session_label(target: str, full_id: str) -> str:
    """Arouter label for the markdown H1 — never the Cursor chat title."""
    raw = str(target or "").strip()
    if raw and not _UUIDISH_RE.match(raw):
        return raw
    fid = str(full_id or raw or "").strip()
    try:
        records = load_all_session_names()
    except Exception:
        records = []
    for rec in records or []:
        sess = str(rec.get("session") or "").strip()
        cid = str(rec.get("chat_id") or rec.get("resumed_from") or "").strip()
        if not sess:
            continue
        if cid and (fid.startswith(cid) or cid.startswith(fid[:8])):
            return sess
        if fid.startswith(sess) or sess.startswith(fid[:8]):
            return sess
    return (fid or raw or "session")[:8]


def format_session_markdown(audit: Dict[str, Any]) -> str:
    """Phone-readable markdown for a session audit (not the TTY dump)."""
    meta = audit.get("meta") or {}
    full_id = str(audit.get("full_id") or "")
    title = _markdown_session_label(str(audit.get("label") or ""), full_id)
    lines: List[str] = [
        f"# {title}",
        "",
        f"`{full_id}` · {meta.get('model', '-')} · {meta.get('duration', '-')}",
        "",
        f"- **Started:** {meta.get('created_utc', '-')}",
        f"- **Ended:** {meta.get('updated_utc', '-')}",
        f"- **Workspace:** `{meta.get('cwd', '-')}`",
        (
            f"- **Turns:** {audit.get('user_turns', 0)} user · "
            f"{audit.get('agent_turns', 0)} agent · {audit.get('tool_calls', 0)} tools"
        ),
        f"- **Est. cost:** ~${float(audit.get('realized_cost') or 0):.2f}",
        "",
        "---",
        "",
    ]
    for item in audit.get("dialogue") or []:
        if not item:
            continue
        role = item[0]
        text = item[1] if len(item) > 1 else ""
        if role == "USER":
            heading = "## ⚡ Harness" if is_harness_prompt(str(text)) else "## 👤 User"
            lines.append(heading)
            lines.append("")
            lines.extend(_md_blockquote(str(text)))
            lines.append("")
        elif role == "THOUGHT":
            raw_lines = str(text).splitlines()
            thought_title = raw_lines[0].replace("**", "").strip() if raw_lines else "mulling"
            body = "\n".join(raw_lines[1:]).strip() if len(raw_lines) > 1 else ""
            lines.append(f"## 🧠 Mulling: {thought_title}")
            lines.append("")
            if body:
                lines.extend(_md_blockquote(body))
                lines.append("")
        elif role == "DRAFT":
            lines.append("## ✍️ Draft")
            lines.append("")
            lines.append(str(text).rstrip())
            lines.append("")
        elif role == "AGENT":
            lines.append("## ✅ Ready")
            lines.append("")
            lines.append(str(text).rstrip())
            lines.append("")
        elif role == "TOOL":
            t_name = item[2] if len(item) > 2 else "Tool"
            t_args = item[3] if len(item) > 3 else {}
            lines.append(format_tool_markdown(str(t_name), t_args))
            lines.append("")
    return "\n".join(lines).strip() + "\n"


def session_markdown_dump(
    target: str,
    last_turns: Optional[int] = None,
    name_only: bool = False,
) -> str:
    """Return markdown for `asessions <target>` (full dump unless last_turns is set)."""
    fpath, full_id = resolve_session_path(target, name_only=name_only)
    if not fpath:
        return ""
    audit = _load_session_audit(fpath, full_id)
    shown, _n, _total = slice_last_user_turns(audit["dialogue"], last_turns)
    sliced = dict(audit)
    sliced["dialogue"] = shown
    sliced["label"] = target
    return format_session_markdown(sliced)


def _print_dialogue(dialogue: List[List[str]]) -> None:
    for item in dialogue:
        role, text = item[0], item[1]
        if role == "USER":
            if is_harness_prompt(text):
                print(f"\n{C.MAGENTA}{C.BOLD}⚡ HARNESS CALLBACK:{C.RESET}")
                print(wrap_indent(text, prefix=f"  {C.GRAY}│{C.RESET} ") + "\n")
            else:
                print(f"\n{C.CYAN}{C.BOLD}👤 USER:{C.RESET}")
                print(wrap_indent(text, prefix="  ") + "\n")
        elif role == "THOUGHT":
            lines = text.splitlines()
            title = lines[0].replace("**", "").strip() if lines else ""
            body = "\n".join(lines[1:]).strip() if len(lines) > 1 else ""
            print(f"\n  {C.GRAY}💭 {C.BOLD}{title}{C.RESET}")
            if body:
                print(wrap_indent(format_inline_md(body), prefix=f"    {C.GRAY}│{C.RESET} "))
        elif role == "AGENT":
            print(f"\n{C.GREEN}{C.BOLD}🤖 AGENT:{C.RESET}")
            print(render_markdown(text, base_pad="  ") + "\n")
        elif role == "TOOL":
            print(f"  {text}")


def show_session(
    target_uuid: str,
    summary_only: bool = False,
    name_only: bool = False,
    last_turns: Optional[int] = None,
    depth_only: bool = False,
    resuming: bool = False,
    missing_ok: bool = False,
    markdown: bool = False,
) -> bool:
    fpath, full_id = resolve_session_path(target_uuid, name_only=name_only)
    if not fpath:
        kind = "name" if name_only else "id/name"
        if missing_ok:
            return False
        print(f"Error: Session {kind} '{target_uuid}' not found.")
        sys.exit(1)

    audit = _load_session_audit(fpath, full_id)
    meta = audit["meta"]

    if depth_only:
        print(
            f"{C.BOLD}SESSION DEPTH{C.RESET} {C.CYAN}{full_id}{C.RESET}\n"
            f"  {audit['user_turns']} user turns | {audit['agent_turns']} agent turns | {audit['tool_calls']} tool calls"
        )
        return True

    shown_dialogue, shown, total = slice_last_user_turns(audit["dialogue"], last_turns)
    if markdown:
        md_audit = dict(audit)
        md_audit["dialogue"] = shown_dialogue
        md_audit["label"] = target_uuid
        print(format_session_markdown(md_audit), end="")
        return True

    _print_audit_header(audit)

    if summary_only:
        return True

    if last_turns is not None or resuming:
        print(f"{C.BOLD}{opening_turns_banner(shown, total, resuming=resuming)}{C.RESET}")
        if resuming:
            print(f"{C.GRAY}Live history replay is skipped. Use --last N to open more, --last all for the full log, or asessions <id> --depth for totals.{C.RESET}\n")
        elif shown < total:
            print(f"{C.GRAY}Use --last N (or omit it) to open more. Totals: asessions {full_id[:8]} --depth{C.RESET}\n")

    _print_dialogue(shown_dialogue)

    print("\n" + "─" * 80)
    print(f"✨ {C.BOLD}Session {full_id[:8]}{C.RESET} · {C.CYAN}{meta['model']}{C.RESET} · {audit['user_turns']} user | {audit['agent_turns']} agent | {audit['tool_calls']} tools · {C.GREEN}~${audit['realized_cost']:.2f}{C.RESET}")
    print("─" * 80 + "\n")
    return True

def list_sessions() -> None:
    records = get_all_history_records(strict=False)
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
        eng = (r.get("engine") or "cursor")[:7]
        disp_uid = re.sub(r"^\d{4}(\d{4}_\d+)$", r"\1", uid) if re.match(r"^20\d{6}_\d+$", uid) else uid[:8]
        id_cell = f"[{disp_uid:<8}]"
        print(
            f" {idx:<4} {id_cell:<10} {name_disp:<16} {label_disp:<14} {dur:<8} "
            f"{finished:<12} {eng:<7} {tier_disp:<8} {model_disp:<14} {query}"
        )
    print("=" * 130)
    print("💡 Run 'asessions <id|label|#>' to view full execution transcript.")
    print("💡 Run 'asessions <id|label|#> --summary' for metadata and token economics.")
    print("💡 Run 'asessions rm <id|label|#...>' to delete test sessions.\n")


def get_all_history_records(limit: Optional[int] = None, *, strict: bool = True):
    from sessions.reader import get_goose_sessions, match_goose_session_for_arouter
    from sessions.storage import list_canonical_sessions, parse_utc_to_epoch, _first_user_query
    from core.duration import format_compact_duration

    session_records = load_all_session_names()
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
        engine = str(cmeta.get("engine") or "cursor").lower()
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

        clock_str = format_table_clock(ended_ms) if ended_ms else "N/A"
        date_str = format_table_utc(ended_ms) if ended_ms else "N/A"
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
                "model": display_model(model),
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

    for p in get_unique_session_files():
        full_id = Path(p).parent.name
        if full_id in seen_canonical_ids or full_id in seen_native_ids:
            continue
        seen_native_ids.add(full_id)
        uid = full_id[:8]
        meta = get_session_meta(uid)
        meta = enrich_meta_from_transcript(meta, p)
        ended = meta.get("updated_ms") or meta.get("created_ms") or 0
        clock_str = format_table_clock(ended) if ended else "N/A"
        date_str = format_table_utc(ended) if ended else "N/A"
        query = _first_user_query(p) or "N/A"
        try:
            session_name = find_session_name(meta, query, session_records)
        except Exception:
            if strict:
                raise
            session_name = ""
        label_disp, tier_disp = _label_and_tier(session_name, session_records)
        combined.append((
            ended,
            {
                "uuid": uid,
                "name": pick_display_name(session_name, meta, full_id),
                "label": label_disp,
                "full_id": full_id,
                "clock": clock_str,
                "date": date_str,
                "model": display_model(meta.get("model", "-")),
                "tier": tier_disp,
                "duration": meta.get("duration", "-"),
                "elapsed": meta.get("duration", "-"),
                "until": "",
                "finished": " ".join(x for x in (clock_str, date_str) if x and x != "N/A") or "—",
                "query": query,
                "engine": next((str(r.get("engine") or "cursor") for r in (session_records or []) if r.get("session") == session_name), "cursor"),
            },
        ))

    for g in _goose_main():
        gid = g["id"]
        if gid in seen_canonical_ids or gid in seen_native_ids:
            continue
        seen_native_ids.add(gid)
        ended = g.get("updated_ms") or g.get("created_ms") or 0
        clock_str = format_table_clock(ended) if ended else "N/A"
        date_str = format_table_utc(ended) if ended else "N/A"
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
                session_name = find_session_name(meta_stub, query, session_records)
            except Exception:
                if strict:
                    raise
                session_name = ""
        label_disp, tier_disp = _label_and_tier(session_name, session_records)
        if tier_disp == "—":
            tier_disp = "cheap"
        combined.append((
            ended,
            {
                "uuid": gid,
                "name": pick_display_name(session_name, meta_stub, gid),
                "label": label_disp,
                "full_id": gid,
                "clock": clock_str,
                "date": date_str,
                "model": display_model(g.get("model", "gemini-3.8-flash")),
                "tier": tier_disp,
                "duration": g.get("duration", "-"),
                "elapsed": g.get("duration", "-"),
                "until": "",
                "finished": " ".join(x for x in (clock_str, date_str) if x and x != "N/A") or "—",
                "query": query,
                "engine": "goose",
            },
        ))

    combined.sort(key=lambda item: item[0], reverse=True)
    if limit is not None:
        combined = combined[: max(0, int(limit))]
    records = []
    for idx, (_ts, rec) in enumerate(combined, 1):
        rec["idx"] = idx
        records.append(rec)
    return records


def get_recent_history(limit: int = 5):
    return get_all_history_records(limit=limit)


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
    return label_depth_level(explorer_record_label(rec))


def explorer_is_main_depth(rec: Dict[str, Any]) -> bool:
    """Untagged, -L0, or -L1 (same gate as fleet Telegram transmit)."""
    level = explorer_depth_level(rec)
    return level is None or level <= 1


def explorer_is_sub_depth(rec: Dict[str, Any]) -> bool:
    """-L2 and deeper worker labels."""
    level = explorer_depth_level(rec)
    return level is not None and level >= 2


def filter_explorer_records(records: List[Dict[str, Any]], mode: str) -> List[Dict[str, Any]]:
    if mode == "sub":
        return [r for r in records or [] if explorer_is_sub_depth(r)]
    if mode == "all":
        return list(records or [])
    return [r for r in records or [] if explorer_is_main_depth(r)]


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
        if not explorer_is_main_depth(r):
            continue
        recent.append(r)
        if limit is not None and len(recent) >= limit:
            break
    return recent


def _row_gutter(selected: bool) -> str:
    return f" {C.CYAN}❯{C.RESET} " if selected else "   "


def _glyph_cell(emoji: str) -> str:
    return pad_visible(emoji, 2)


def _table_indent(selected: bool, emoji: str) -> str:
    return f"{_row_gutter(selected)}{_glyph_cell(emoji)} "


def _header_indent() -> str:
    return f"{_row_gutter(False)}{_glyph_cell('')} "


_EXPLORER_GAP = "  "
_ELAPSED_W = DURATION_CELL_W
_FOURTH_W = 12


def _explorer_header(fourth: str) -> str:
    return (
        f"{_header_indent()}{C.GRAY}"
        f"{pad_visible('NAME', 16)}{_EXPLORER_GAP}{pad_visible('LABEL', 14)}{_EXPLORER_GAP}"
        f"{pad_visible('ELAPSED', _ELAPSED_W)}{_EXPLORER_GAP}{pad_visible(fourth, _FOURTH_W)}{_EXPLORER_GAP}"
        f"{pad_visible('ENGINE', 7)}{_EXPLORER_GAP}"
        f"{pad_visible('TIER', 8)}{_EXPLORER_GAP}{pad_visible('MODEL', 14)}{C.RESET}"
    )


def _query_follow_lines(text: str, width: int) -> List[str]:
    indent = _header_indent()
    prefix = f"{indent}{C.GRAY}QUERY: {C.RESET}\""
    q = (text or "").replace("\n", " ").strip()
    close = '"'
    avail = max(4, int(width) - visible_width(prefix) - visible_width(close))
    if visible_width(q) > avail:
        q = clip_visible(q, max(1, avail - 3)) + "..."
    line = f"{prefix}{q}{close}"
    rule_cols = max(1, int(width) - visible_width(indent))
    sep = f"{indent}{C.GRAY}{'─' * rule_cols}{C.RESET}"
    return [line, sep]


def _fourth_cell(rec: Dict[str, Any], left_hot: bool, selected: bool = False) -> str:
    finished = (rec.get("finished") or "").strip()
    until_raw = (rec.get("until") or rec.get("left") or "").strip()
    gray = C.BOLD_GRAY if selected else C.GRAY
    if finished and not left_hot:
        body = pad_visible(finished, _FOURTH_W)
        return f"{gray}{body}{C.RESET}"
    body = pad_visible(format_duration_cell(until_raw), _FOURTH_W)
    if left_hot and until_raw:
        return f"{C.BOLD_RED}{body}{C.RESET}"
    return f"{gray}{body}{C.RESET}"


def _explorer_row(
    rec: Dict[str, Any],
    selected: bool,
    *,
    glyph: str,
    name_color: str,
    left_hot: bool,
) -> str:
    name_tag = pad_visible(rec.get("name") or rec.get("session") or rec.get("uuid") or "-", 16)
    label_tag = pad_visible(rec.get("label") or rec.get("session") or "—", 14)
    elapsed_str = format_duration_cell(rec.get("elapsed") or rec.get("duration") or "")
    engine_val = rec.get("engine") or ("goose" if "goose" in str(rec.get("model", "")).lower() or "goose" in str(rec.get("uuid", "")).lower() else "cursor")
    engine_str = pad_visible(engine_val, 7)
    tier_str = pad_visible(rec.get("tier") or "-", 8)
    model_str = pad_visible(display_model(str(rec.get("model") or "-")), 14)
    yellow = C.BOLD_YELLOW if selected else C.YELLOW
    blue = C.BOLD_BLUE if selected else C.BLUE
    cyan = C.CYAN
    return (
        f"{_table_indent(selected, glyph)}"
        f"{name_color}{name_tag}{_EXPLORER_GAP}{label_tag}{_EXPLORER_GAP}{elapsed_str}{C.RESET}{_EXPLORER_GAP}"
        f"{_fourth_cell(rec, left_hot, selected)}{_EXPLORER_GAP}"
        f"{cyan}{engine_str}{C.RESET}{_EXPLORER_GAP}"
        f"{yellow}{tier_str}{C.RESET}{_EXPLORER_GAP}"
        f"{blue}{model_str}{C.RESET}"
    )


def _active_header() -> str:
    return _explorer_header("LEFT")


def _active_query_text(a: Dict[str, Any]) -> str:
    p_text = (a.get("prompt") or "").strip()
    if a.get("source") == "agent" and not p_text:
        return (a.get("tty") or f"pid {a.get('pid')}") or "(running)"
    return p_text


def _active_row(a: Dict[str, Any], selected: bool) -> str:
    return _explorer_row(
        a,
        selected,
        glyph="🟢",
        name_color=C.BOLD_GREEN if selected else C.RESET,
        left_hot=True,
    )


def _history_header() -> str:
    return _explorer_header("FINISHED")


def _history_row(r: Dict[str, Any], selected: bool) -> str:
    return _explorer_row(
        r,
        selected,
        glyph="⚪",
        name_color=C.BOLD if selected else C.RESET,
        left_hot=False,
    )


def _delete_confirm_message(session_id: str, query: str = "", active: bool = False) -> str:
    label = (session_id or "")[:8] or "session"
    q_disp = f' ("{query[:28]}...")' if query else ""
    if active:
        return (
            f"\r\033[2K\033[1;33m⚠️  Session '{label}' is still running. "
            f"Kill it and delete it{q_disp}? [y/N]: \033[0m"
        )
    return (
        f"\r\033[2K\033[1;33m⚠️  Are you sure you want to delete session '{label}'{q_disp}? [y/N]: \033[0m"
    )


def _delete_targets_for_item(item: Dict[str, Any]) -> List[str]:
    data = item.get("data") or {}
    targets: List[str] = []
    for key in ("chat_id", "full_id", "uuid"):
        val = str(data.get(key) or "").strip()
        if val and val not in targets:
            targets.append(val)
    sid = str(item.get("id") or data.get("session") or "").strip()
    if sid and sid not in targets:
        targets.append(sid)
    return targets


def kill_active_session_record(data: Dict[str, Any], kill_tmux=None) -> None:
    data = data or {}
    if data.get("source") == "agent" and data.get("pid"):
        try:
            os.kill(int(data["pid"]), 15)
        except ProcessLookupError:
            pass
        except Exception:
            pass
        return
    name = data.get("session")
    if not name:
        return
    if kill_tmux is None:
        from router.process import kill_session as kill_tmux
    kill_tmux(name)


def _preview_session_turns(sel: Dict[str, Any], last_turns: int = DEFAULT_RESUME_LAST_TURNS) -> None:
    """Print audit + last N user turns for an explorer row. Never aborts attach."""
    data = sel.get("data") or {}
    seen = set()
    for raw in (
        data.get("chat_id"),
        data.get("full_id"),
        data.get("resumed_from"),
        data.get("session"),
        sel.get("id"),
    ):
        target = str(raw or "").strip()
        if not target or target in seen:
            continue
        seen.add(target)
        if show_session(target, last_turns=last_turns, resuming=True, missing_ok=True):
            return


def interactive_explorer() -> int:
    import contextlib
    import io
    import termios
    import tty
    import time
    import shutil
    try:
        from router.process import attach_session, get_running_sessions, kill_session, tick_session_clocks
    except ImportError:
        get_running_sessions = lambda: []
        kill_session = lambda s: 0
        attach_session = lambda s, **_k: 0
        tick_session_clocks = lambda sessions, now=None: sessions or []

    fd = sys.stdin.fileno()
    view_mode = "main"
    history_filter = "main"
    selected_idx = 0
    scroll_offset = 0
    prev_lines = 0
    history_cache: Optional[List[Dict[str, Any]]] = None
    history_cache_full = False
    explorer_tty = None

    def invalidate_history() -> None:
        nonlocal history_cache, history_cache_full
        history_cache = None
        history_cache_full = False

    def history(limit: Optional[int] = None) -> List[Dict[str, Any]]:
        nonlocal history_cache, history_cache_full
        if history_cache is not None:
            if limit is None:
                if not history_cache_full:
                    history_cache = get_all_history_records(strict=False)
                    history_cache_full = True
                return history_cache
            if history_cache_full or len(history_cache) >= limit:
                return history_cache[:limit]
        records = get_all_history_records(limit=limit, strict=False)
        history_cache = records
        history_cache_full = limit is None
        return records if limit is None else records[:limit]

    def confirm_delete_prompt(session_id: str, query: str = "", active: bool = False) -> bool:
        sys.stdout.write(_delete_confirm_message(session_id, query, active=active))
        sys.stdout.flush()
        old_attr = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            ch = sys.stdin.read(1)
            confirmed = ch in ("y", "Y")
            if confirmed:
                sys.stdout.write(f"\r\033[2K\033[1;32m✅ Session '{session_id[:8]}' deleted.\033[0m")
                sys.stdout.flush()
                time.sleep(0.3)
            else:
                sys.stdout.write(f"\r\033[2K\033[1;30mDeletion canceled.\033[0m")
                sys.stdout.flush()
                time.sleep(0.2)
            sys.stdout.write("\r\033[2K")
            sys.stdout.flush()
            return confirmed
        except Exception:
            return False
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_attr)

    def wait_for_return(prompt_msg: str = "") -> str:
        sys.stdout.write(f"\n{C.GRAY}{'─' * 80}{C.RESET}\n")
        msg = prompt_msg or (
            f"{C.BOLD}[Enter/Space]{C.RESET} Return to explorer   "
            f"{C.BOLD}[d]{C.RESET} Delete   "
            f"{C.BOLD}[q/Ctrl+C]{C.RESET} Exit   "
            f"{C.BOLD}[r]{C.RESET}esume"
        )
        sys.stdout.write(f" {msg}: ")
        sys.stdout.flush()
        old_attr = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            while True:
                ch = sys.stdin.read(1)
                if ch in ("\r", "\n", " "):
                    sys.stdout.write("\n")
                    sys.stdout.flush()
                    return "return"
                elif ch in ("q", "Q", "\x03", "\x04"):
                    sys.stdout.write("\n")
                    sys.stdout.flush()
                    return "quit"
                elif ch in ("d", "D"):
                    sys.stdout.write("\n")
                    sys.stdout.flush()
                    return "delete"
                elif ch in ("r", "R"):
                    sys.stdout.write("\n")
                    sys.stdout.flush()
                    return "resume"
        except KeyboardInterrupt:
            sys.stdout.write("\n")
            sys.stdout.flush()
            return "quit"
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_attr)

    try:
        explorer_tty = termios.tcgetattr(fd)
        tty.setcbreak(fd)
        iflag = termios.tcgetattr(fd)
        iflag[0] &= ~(termios.ICRNL | termios.INLCR | termios.IGNCR)
        termios.tcsetattr(fd, termios.TCSADRAIN, iflag)

        while True:
            term_cols, term_rows = shutil.get_terminal_size((80, 24))
            term_cols = max(40, term_cols)
            term_rows = max(14, term_rows)
            rule_w = max(20, term_cols - 1)

            buf = []
            items = []
            active: List[Dict[str, Any]] = []

            if view_mode == "main":
                active = tick_session_clocks(get_running_sessions())
                active_main = [a for a in active if explorer_is_main_depth(a)]
                active_sub = [a for a in active if explorer_is_sub_depth(a)]
                active_keys = set()
                for a in active:
                    active_keys.add(str(a.get("session") or "")[:8].lower())
                    cid = str(a.get("chat_id") or "")
                    if cid:
                        active_keys.add(cid[:8].lower())
                recent = take_recent_main_history(history(limit=64), active_keys, limit=5)

                for a in active_main:
                    items.append({"type": "active", "id": a["session"], "data": a})
                for a in active_sub:
                    items.append({"type": "active", "id": a["session"], "data": a})
                for r in recent:
                    items.append({"type": "history", "id": r["uuid"], "data": r})
                items.append({"type": "switch_full", "id": "full", "label": "[h] View all past sessions (full table)"})

                if selected_idx >= len(items):
                    selected_idx = max(0, len(items) - 1)

                buf.append(f"{C.BOLD}{'=' * rule_w}{C.RESET}")
                buf.append(f" {C.BOLD}⚡ AROUTER & ASESSIONS WORKSPACE EXPLORER{C.RESET}")
                buf.append(f"{C.BOLD}{'=' * rule_w}{C.RESET}")

                if not active_main and not active_sub:
                    buf.append(f" {C.GRAY}(No active sessions running){C.RESET}")
                else:
                    if active_main:
                        buf.append(f" {C.BOLD}[● ACTIVE MAIN SESSIONS]{C.RESET}")
                        buf.append(_active_header())
                        for idx, a in enumerate(active_main):
                            selected = idx == selected_idx
                            buf.append(_active_row(a, selected))
                            if selected:
                                buf.extend(_query_follow_lines(_active_query_text(a), rule_w))
                        if active_sub:
                            buf.append("")
                    if active_sub:
                        buf.append(f" {C.BOLD}[● ACTIVE SUB-SESSIONS]{C.RESET}")
                        buf.append(_active_header())
                        start_sub = len(active_main)
                        for idx, a in enumerate(active_sub):
                            selected = (start_sub + idx) == selected_idx
                            buf.append(_active_row(a, selected))
                            if selected:
                                buf.extend(_query_follow_lines(_active_query_text(a), rule_w))

                buf.append("")
                buf.append(f" {C.BOLD}[○ RELEVANT HISTORY (Last Main 5)]{C.RESET}")
                buf.append(_history_header())
                if not recent:
                    buf.append(f"   {C.GRAY}(No recent session history){C.RESET}")
                else:
                    hist_start = len(active_main) + len(active_sub)
                    for idx, r in enumerate(recent):
                        selected = (hist_start + idx) == selected_idx
                        buf.append(_history_row(r, selected))
                        if selected:
                            buf.extend(_query_follow_lines(r.get("query", ""), rule_w))

                buf.append("")
                buf.append(f" {C.BOLD}[OPTIONS & BUTTONS]{C.RESET}")
                btn_start = len(active_main) + len(active_sub) + len(recent)
                for idx in range(btn_start, len(items)):
                    is_sel = (idx == selected_idx)
                    prefix = f" {C.CYAN}❯{C.RESET} " if is_sel else "   "
                    color = C.BOLD_CYAN if is_sel else C.RESET
                    buf.append(f"{prefix}{color}{items[idx]['label']}{C.RESET}")

                buf.append(f"{C.GRAY}{'─' * rule_w}{C.RESET}")
                buf.append(f" {C.BOLD}Keys:{C.RESET} [↑/↓] Nav  [Enter/r] Resume  [o] Full log  [d] Del  [k] Kill  [q] Quit")
                buf.append(f"{C.BOLD}{'=' * rule_w}{C.RESET}")

            else:  # view_mode == "full"
                all_records = filter_explorer_records(history(), history_filter)
                for r in all_records:
                    items.append({"type": "full_history", "id": r["uuid"], "data": r})
                items.append({"type": "switch_main", "id": "main", "label": "[b] Back to main explorer"})

                if selected_idx >= len(items):
                    selected_idx = max(0, len(items) - 1)

                max_visible = 20
                rec_count = len(all_records)

                if selected_idx < rec_count:
                    if selected_idx < scroll_offset:
                        scroll_offset = selected_idx
                    elif selected_idx >= scroll_offset + max_visible:
                        scroll_offset = selected_idx - max_visible + 1
                else:
                    scroll_offset = max(0, rec_count - max_visible)

                if history_filter == "sub":
                    full_title = f"PAST SUB-SESSIONS ({rec_count})"
                elif history_filter == "all":
                    full_title = f"ALL PAST SESSIONS ({rec_count} total)"
                else:
                    full_title = f"PAST MAIN SESSIONS ({rec_count})"

                buf.append(f"{C.BOLD}{'=' * rule_w}{C.RESET}")
                buf.append(f" {C.BOLD}⚡ AROUTER & ASESSIONS — {full_title}{C.RESET}")
                buf.append(f"{C.BOLD}{'=' * rule_w}{C.RESET}")
                buf.append(_history_header())

                if not all_records:
                    buf.append(f"   {C.GRAY}(No historical sessions found){C.RESET}")
                else:
                    visible_slice = all_records[scroll_offset : scroll_offset + max_visible]
                    for idx_rel, r in enumerate(visible_slice):
                        real_idx = scroll_offset + idx_rel
                        selected = real_idx == selected_idx
                        buf.append(_history_row(r, selected))
                        if selected:
                            buf.extend(_query_follow_lines(r.get("query", ""), rule_w))

                buf.append("")
                buf.append(f" {C.BOLD}[OPTIONS & BUTTONS]{C.RESET}")
                btn_start = rec_count
                for idx in range(btn_start, len(items)):
                    is_sel = (idx == selected_idx)
                    prefix = f" {C.CYAN}❯{C.RESET} " if is_sel else "   "
                    color = C.BOLD_CYAN if is_sel else C.RESET
                    buf.append(f"{prefix}{color}{items[idx]['label']}{C.RESET}")

                buf.append(f"{C.GRAY}{'─' * rule_w}{C.RESET}")
                buf.append(f" {C.BOLD}Keys:{C.RESET} [↑/↓] Nav  [←] All  [→] Sub  [Enter/r] Resume  [o] Full log  [d] Del  [b] Back  [q] Quit")
                buf.append(f"{C.BOLD}{'=' * rule_w}{C.RESET}")

            # Clip to terminal width so wrapped rows cannot desync the CUP rewind.
            buf = [clip_visible(line, rule_w) for line in buf]
            # Rewind and erase previous frame in place, then draw clean buffer
            content = "\n".join(f"\r\033[2K{line}" for line in buf)
            if prev_lines > 0:
                sys.stdout.write(f"\r\033[{prev_lines}A\033[J")
            sys.stdout.write(content + "\n")
            sys.stdout.flush()
            prev_lines = physical_rows(buf, term_cols)

            def _clear_frame() -> None:
                nonlocal prev_lines
                if prev_lines > 0:
                    sys.stdout.write(f"\r\033[{prev_lines}A\033[J")
                    sys.stdout.flush()
                    prev_lines = 0

            def _restore_explorer_tty() -> None:
                if explorer_tty is not None:
                    try:
                        termios.tcsetattr(fd, termios.TCSADRAIN, explorer_tty)
                    except Exception:
                        pass

            def _reenter_explorer_tty() -> None:
                tty.setcbreak(fd)
                iflag_inner = termios.tcgetattr(fd)
                iflag_inner[0] &= ~(termios.ICRNL | termios.INLCR | termios.IGNCR)
                termios.tcsetattr(fd, termios.TCSADRAIN, iflag_inner)
                try:
                    termios.tcflush(fd, termios.TCIFLUSH)
                except Exception:
                    pass

            def _tracked_resume_from_item(sel: Dict[str, Any]) -> None:
                from router.process import resume_tracked_session
                full_id = sel["data"].get("full_id") or sel["id"]
                _clear_frame()
                _restore_explorer_tty()
                try:
                    banner = _build_resume_preview_banner(full_id, last_turns=DEFAULT_RESUME_LAST_TURNS)
                    resume_tracked_session(
                        full_id,
                        watchdog="8h",
                        detach=False,
                        skip_history_replay=True,
                        preview_banner=banner,
                    )
                finally:
                    invalidate_history()
                    _reenter_explorer_tty()

            def _attach_or_explain_active(sel: Dict[str, Any]) -> str:
                data = sel.get("data") or {}
                if data.get("source") == "agent":
                    _clear_frame()
                    tty_name = data.get("tty") or f"pid {data.get('pid')}"
                    print(
                        f"ℹ️  Session '{data.get('session')}' is already live on {tty_name}.\n"
                        f"   It is a foreground `agent` process (not arouter tmux).\n"
                        f"   Open it from asessions resume next time for tmux + 8h watchdog."
                    )
                    return wait_for_return(
                        f"{C.BOLD}[Enter/Space]{C.RESET} Return to explorer   "
                        f"{C.BOLD}[q]{C.RESET} Quit"
                    )
                _clear_frame()
                _restore_explorer_tty()
                try:
                    attach_session(sel["id"], wait_followup=False)
                finally:
                    invalidate_history()
                    _reenter_explorer_tty()
                return "return"

            def _open_transcript(sel: Dict[str, Any]) -> None:
                _clear_frame()
                data = sel.get("data") or {}
                is_active = sel.get("type") == "active"
                shown_ok = False
                for candidate in (sel.get("id"), data.get("chat_id"), data.get("full_id"), data.get("session")):
                    target = str(candidate or "").strip()
                    if target and show_session(target, missing_ok=True):
                        shown_ok = True
                        break
                if not shown_ok:
                    log_path = str(data.get("log_file") or "").strip()
                    if log_path and Path(log_path).is_file():
                        audit = _load_raw_log_session_audit(log_path, str(sel.get("id") or data.get("session") or "session"))
                        _print_audit_header(audit)
                        _print_dialogue(audit["dialogue"])
                    else:
                        print(f"No log or transcript output recorded yet for '{sel.get('id')}'.")
                prompt = (
                    f"{C.BOLD}[Enter/Space]{C.RESET} Return to explorer   "
                    f"{C.BOLD}[d]{C.RESET} Delete session   "
                    f"{C.BOLD}[q/Ctrl+C]{C.RESET} Quit   "
                    f"{C.BOLD}[r]{C.RESET}esume"
                )
                action = wait_for_return(prompt)
                if action == "delete":
                    q_t = data.get("query") or data.get("prompt") or ""
                    if confirm_delete_prompt(sel["id"], q_t, active=is_active):
                        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                            if is_active:
                                kill_active_session_record(data, kill_tmux=kill_session)
                            targets = _delete_targets_for_item(sel)
                            if targets:
                                delete_sessions(targets, force=True)
                        invalidate_history()
                elif action == "quit":
                    sys.stdout.write("\n")
                    sys.stdout.flush()
                    sys.exit(0)
                elif action == "resume":
                    if is_active:
                        if _attach_or_explain_active(sel) == "quit":
                            sys.exit(0)
                    else:
                        _tracked_resume_from_item(sel)

            k = read_explorer_key(
                fd,
                timeout=next_explorer_tick_wait(seconds_visible=active_seconds_visible(active)),
            )
            if not k:
                continue
            if k in ("\x1b[A", "w"):
                selected_idx = max(0, selected_idx - 1)
            elif k in ("\x1b[B", "s"):
                selected_idx = min(len(items) - 1, selected_idx + 1)
            elif k in ("\r", "\n"):
                sel_item = items[selected_idx]
                if sel_item["type"] == "active":
                    if _attach_or_explain_active(sel_item) == "quit":
                        sys.exit(0)
                    continue
                elif sel_item["type"] in ("history", "full_history"):
                    _tracked_resume_from_item(sel_item)
                    continue
                elif sel_item["type"] == "switch_full":
                    view_mode = "full"
                    history_filter = "main"
                    selected_idx = 0
                    scroll_offset = 0
                    continue
                elif sel_item["type"] == "switch_main":
                    view_mode = "main"
                    history_filter = "main"
                    selected_idx = 0
                    scroll_offset = 0
                    continue
                elif sel_item["type"] == "quit":
                    sys.stdout.write("\n")
                    sys.stdout.flush()
                    sys.exit(0)
            elif k in ("r", "R"):
                sel_item = items[selected_idx]
                if sel_item["type"] == "active":
                    if _attach_or_explain_active(sel_item) == "quit":
                        sys.exit(0)
                elif sel_item["type"] in ("history", "full_history"):
                    _tracked_resume_from_item(sel_item)
            elif k in ("o", "O"):
                sel_item = items[selected_idx]
                if sel_item["type"] in ("history", "full_history", "active"):
                    _open_transcript(sel_item)
            elif k in ("d", "D"):
                sel_item = items[selected_idx]
                if sel_item["type"] in ("history", "full_history", "active"):
                    data = sel_item.get("data") or {}
                    q_t = data.get("query") or data.get("prompt") or ""
                    active = sel_item["type"] == "active"
                    if confirm_delete_prompt(sel_item["id"], q_t, active=active):
                        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                            if active:
                                kill_active_session_record(data, kill_tmux=kill_session)
                            targets = _delete_targets_for_item(sel_item)
                            if targets:
                                delete_sessions(targets, force=True)
                        invalidate_history()
                    continue
            elif k in ("k", "K"):
                sel_item = items[selected_idx]
                if sel_item["type"] == "active":
                    data = sel_item.get("data") or {}
                    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                        kill_active_session_record(data, kill_tmux=kill_session)
                    time.sleep(0.3)
                    continue
            elif k in ("h", "H"):
                view_mode = "full"
                history_filter = "main"
                selected_idx = 0
                scroll_offset = 0
                continue
            elif k == "\x1b[C":
                if view_mode == "full":
                    history_filter = "sub"
                    selected_idx = 0
                    scroll_offset = 0
                continue
            elif k == "\x1b[D":
                if view_mode == "full":
                    history_filter = "all"
                    selected_idx = 0
                    scroll_offset = 0
                continue
            elif k in ("b", "B", "\x1b"):
                if view_mode != "main":
                    view_mode = "main"
                    history_filter = "main"
                    selected_idx = 0
                    scroll_offset = 0
                continue
            elif k in ("q", "Q", "\x03"):
                sys.stdout.write("\n")
                sys.stdout.flush()
                sys.exit(0)
    except KeyboardInterrupt:
        sys.stdout.write("\n")
        sys.stdout.flush()
        return 0
    finally:
        if explorer_tty is not None:
            try:
                termios.tcsetattr(fd, termios.TCSADRAIN, explorer_tty)
            except Exception:
                pass


def print_sessions_help() -> None:
    help_text = """
CURSOR AGENT SESSIONS (asessions) - Help & Telemetry Reference
======================================================================
Usage: asessions [options]
       asessions <session_id | label | row_#> [--summary] [--last N] [--markdown]
       asessions --label <label> [--summary]
       asessions --resume <session_id | label> [--last N] [-d] [-t dur]
       asessions <session_id> --depth
       asessions rm [-f] [--dry-run] <session_id | row_#> [session_id...]

Commands & Modes:
  asessions                     Launch interactive workspace explorer
  asessions --list, -l          Display static session history table
  asessions <id | label | #>    View full formatted dialogue & tool calls
  asessions <id> --markdown     Phone-readable markdown transcript (Telegram log attach)
  asessions --label <label>     View transcript by arouter label (not Cursor title)
  asessions <id | #> --summary  View metadata, duration, and token economics
  asessions <id> --depth        Print user/agent/tool turn totals only (not --timeout)
  asessions --resume <id|label> Tracked resume (tmux + ACTIVE, default watchdog 8h)
  asessions rm <id | #...>      Delete session transcripts and sqlite records
  asessions --help, -h          Show this help overview
  asessions --guide             Operator / LLM usage guide
  asessions --readme            Maintainer extension contract

Identity:
  NAME    Cursor chat title (explorer NAME column)
  LABEL   arouter tmux/metadata tag (--label; aliases -n / --name)
  TIER    cheap|balanced|smart|auto, agent (live), or none (resumed agent)

Interactive Explorer Controls:
  [Enter] / [r]                 Resume (audit + last 3 turns, then live Agent) / attach active
  [o]                           Open full session transcript without resuming
  [h]                           Past main sessions table (unlabeled / L0 / L1)
  [→] / [←]                     Full table: sub-sessions (L2+) / all sessions together
  [d]                           Delete highlighted session (with confirmation)
  [k]                           Kill highlighted active session
  [q] / [Ctrl+C]                Quit explorer and return to shell prompt

Resume options:
  -t, --timeout <dur>           Watchdog (same as arouter: 30, 45m, 2h, 1d, off)
  -d, --detach                  Spawn in tmux without attaching
  -L, --last N                  User turns to open before resume (default 3; --last all for every turn)
  --depth                       Print turn totals only (use this, not -t / --turns)
  --label <tag>                 Resolve by arouter label (aliases -n / --name)

Options:
  --label <tag>                 Resolve by arouter label (skip UUID match)
  -L, --last N                  Limit printed user turns (view default: all)
  --depth                       Turn totals only
  --markdown, --md              Print markdown instead of the TTY dump
  -f, --force                   Bypass confirmation prompt on delete
  --dry-run                     Preview files to be deleted without removing (rm only)
                                (asessions rm -n is dry-run, not label)
======================================================================
"""
    print(help_text.strip())


def _is_resume_invocation(args: List[str]) -> bool:
    if not args:
        return False
    if args[0].lower() in ("resume", "--resume"):
        return True
    return any(a == "--resume" or a.startswith("--resume=") for a in args)


def _take_last_turns_flag(args: List[str], i: int) -> tuple:
    a = args[i]
    if a in ("-L", "--last"):
        if i + 1 >= len(args):
            raise ValueError("Usage: asessions --last N")
        return parse_last_turns(args[i + 1]), i + 2
    if a.startswith("--last="):
        return parse_last_turns(a.split("=", 1)[1]), i + 1
    raise ValueError(f"Error: Unknown option '{a}'.")


def _run_resume_command(args: List[str]) -> int:
    from core.duration import parse_duration

    detach = False
    watchdog = "8h"
    name_only = False
    name_target = None
    last_turns: Optional[int] = DEFAULT_RESUME_LAST_TURNS
    positionals: List[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        al = a.lower()
        if al in ("resume", "--resume"):
            i += 1
            continue
        if a.startswith("--resume="):
            positionals.append(a.split("=", 1)[1])
            i += 1
            continue
        if al in ("-d", "--detach"):
            detach = True
            i += 1
            continue
        if al in ("-L", "--last") or a.startswith("--last="):
            try:
                last_turns, i = _take_last_turns_flag(args, i)
            except ValueError as exc:
                print(str(exc), file=sys.stderr)
                return 1
            continue
        if al in ("-t", "--timeout"):
            if i + 1 >= len(args):
                print("Usage: asessions --resume <id|label> [--last N] [-d] [-t dur]", file=sys.stderr)
                return 1
            watchdog = parse_duration(args[i + 1])
            i += 2
            continue
        if a.startswith("--timeout="):
            watchdog = parse_duration(a.split("=", 1)[1])
            i += 1
            continue
        if al in ("--label", "-n", "--name"):
            if i + 1 >= len(args) or args[i + 1].startswith("-"):
                print("Usage: asessions --resume --label <label> [--last N] [-d] [-t dur]", file=sys.stderr)
                return 1
            name_only = True
            name_target = args[i + 1]
            i += 2
            continue
        if a.startswith("--label=") or a.startswith("--name="):
            name_only = True
            name_target = a.split("=", 1)[1]
            i += 1
            continue
        if a.startswith("-"):
            print(f"Error: Unknown option '{a}'.", file=sys.stderr)
            return 1
        positionals.append(a)
        i += 1

    if not name_only and len(positionals) >= 2:
        extra = positionals[-1]
        try:
            last_turns = parse_last_turns(extra)
            positionals = positionals[:-1]
        except ValueError:
            pass

    target = name_target if name_only else (positionals[0] if positionals else None)
    if not target:
        print("Usage: asessions --resume <id|label> [--last N] [-d] [-t dur]", file=sys.stderr)
        return 1
    return resume_cursor_session(
        target,
        detach=detach,
        watchdog=watchdog,
        name_only=name_only,
        last_turns=last_turns,
    )


def main() -> None:
    try:
        args = sys.argv[1:]
        if any(a.lower() in ("--help", "-h", "help") for a in args):
            print_sessions_help()
            sys.exit(0)
        if any(a.lower() == "--guide" for a in args) or (args and args[0].lower() == "guide"):
            from core.docs import print_tool_doc
            sys.exit(print_tool_doc("asessions", "guide"))
        if any(a.lower() == "--readme" for a in args) or (args and args[0].lower() == "readme"):
            from core.docs import print_tool_doc
            sys.exit(print_tool_doc("asessions", "readme"))

        if any(a.lower() in ("--list", "-l", "list") for a in args):
            list_sessions()
            sys.exit(0)

        if _is_resume_invocation(args):
            sys.exit(_run_resume_command(args))

        if not args:
            if sys.stdin.isatty() and sys.stdout.isatty():
                sys.exit(interactive_explorer())
            list_sessions()
            sys.exit(0)

        cmd = args[0].lower()
        if cmd in ("rm", "del", "delete"):
            targets = []
            force = False
            dry_run = False
            for a in args[1:]:
                if a in ("-f", "--force"):
                    force = True
                elif a in ("-n", "--dry-run"):
                    # Keep -n as dry-run under rm for backward compatibility.
                    dry_run = True
                else:
                    targets.append(a)
            if not targets:
                print("Usage: asessions rm [-f] [--dry-run|-n] <session_id|#_index> [session_id...]")
                sys.exit(1)
            delete_sessions(targets, dry_run=dry_run, force=force)
            sys.exit(0)

        summary_flag = False
        depth_only = False
        markdown = False
        last_turns = None
        name_only = False
        name_target = None
        positionals = []
        i = 0
        while i < len(args):
            a = args[i]
            if a in ("--summary", "-s", "summary"):
                summary_flag = True
                i += 1
                continue
            if a in ("--markdown", "--md", "markdown"):
                markdown = True
                i += 1
                continue
            if a in ("--depth", "depth"):
                depth_only = True
                i += 1
                continue
            if a in ("-L", "--last") or a.startswith("--last="):
                try:
                    last_turns, i = _take_last_turns_flag(args, i)
                except ValueError as exc:
                    print(str(exc), file=sys.stderr)
                    sys.exit(1)
                continue
            if a in ("--label", "-n", "--name"):
                if i + 1 >= len(args) or args[i + 1].startswith("-"):
                    print("Usage: asessions --label <label> [--summary]")
                    sys.exit(1)
                name_only = True
                name_target = args[i + 1]
                i += 2
                continue
            if a.startswith("--label=") or a.startswith("--name="):
                name_only = True
                name_target = a.split("=", 1)[1]
                if not name_target:
                    print("Usage: asessions --label=<label> [--summary]")
                    sys.exit(1)
                i += 1
                continue
            if a.startswith("-"):
                print(f"Error: Unknown option '{a}'.")
                sys.exit(1)
            positionals.append(a)
            i += 1

        filtered = [p for p in positionals if p.lower() != "depth"]
        if any(p.lower() == "depth" for p in positionals):
            depth_only = True
        target = name_target if name_only else (filtered[0] if filtered else None)
        if not target:
            if depth_only:
                print("Usage: asessions <session_id | label> --depth", file=sys.stderr)
                sys.exit(1)
            list_sessions()
            sys.exit(0)

        show_session(
            target,
            summary_only=summary_flag,
            name_only=name_only,
            last_turns=last_turns,
            depth_only=depth_only,
            markdown=markdown,
        )
    except (KeyboardInterrupt, BrokenPipeError):
        # Prevent Python stack trace when piping into head / less
        try:
            sys.stdout.flush()
        except Exception:
            pass
        sys.exit(0)


if __name__ == "__main__":
    main()
