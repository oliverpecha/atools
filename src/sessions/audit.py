"""Session audit loading and rendering for the asessions CLI (split out of sessions/cli.py)."""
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

def is_harness_prompt(txt: str) -> bool:
    t = txt.strip().lower()
    return any(sig in t for sig in [
        "briefly inform the user about the task result",
        "task complete. please summarize",
        "perform any follow-up actions (if needed)",
        "the background task has finished",
    ])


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
    return bool(_MILESTONE_TEXT_RE.match(text or ""))


def _parse_milestone_heading_and_body(text: str) -> tuple[str, str]:
    lines = str(text or "").splitlines()
    if not lines:
        return "Milestone", ""
    first = lines[0].strip()
    m = re.match(r"^(?:[^\w\s*`#]+\s*)*\*\*(?:[^\w\s*`#]+\s*)*(.+?)\*\*(.*)$", first)
    if m:
        title = m.group(1).rstrip(":").strip()
        rest_first = m.group(2).lstrip(" :—-").strip()
        tail_lines = ([rest_first] if rest_first else []) + lines[1:]
        return title or "Milestone", "\n".join(tail_lines).strip()
    m_plain = re.match(
        r"^(?:[^\w\s*`#]+\s*)*(" + _MILESTONE_KEYWORDS + r")\s*:(.*)$",
        first,
        re.I,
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
    return _MILESTONE_EMOJIS.get((title or "").strip().lower(), "📍")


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
                            if _is_milestone_text(txt):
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
                            dialogue.append(["TOOL", _cli.format_tool(t_name, t_in), t_name, t_in])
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
        return _cli._load_goose_session_audit(fpath, full_id)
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
                        g_audit = _cli._load_goose_session_audit(f"goose:{gsid}", full_id)
                        if g_audit.get("user_turns") or g_audit.get("agent_turns") or not is_empty:
                            return g_audit
            except Exception:
                pass
        if is_empty:
            for fallback_log in (fp_obj.parent / "authoritative.log", fp_obj.parent / "console.log"):
                try:
                    if fallback_log.is_file() and fallback_log.stat().st_size > 0:
                        return _cli._load_raw_log_session_audit(str(fallback_log), full_id)
                except OSError:
                    pass
    if str(fpath).endswith((".log", ".txt", "meta.json")):
        return _cli._load_raw_log_session_audit(fpath, full_id)
    meta = _cli.enrich_meta_from_transcript(_cli.get_session_meta(full_id), fpath)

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
                current_context = min(_cli.CONTEXT_PLATEAU_PEAK, current_context + u_toks)
                dialogue.append(["USER", txt])

            elif role in ("assistant", "agent"):
                agent_turns += 1
                raw_txt = str(msg)
                dialogue_chars += len(raw_txt)
                out_toks = max(10, int(len(raw_txt) / 3.7)) + _cli.ESTIMATED_REASONING_PER_TURN
                cum_out += out_toks

                active_ceiling = (
                    _cli.CONTEXT_PLATEAU_PEAK
                    if agent_turns <= _cli.COMPACTION_START_TURN
                    else max(_cli.CONTEXT_PLATEAU_FLOOR, _cli.CONTEXT_PLATEAU_PEAK - int((agent_turns - _cli.COMPACTION_START_TURN) * 550))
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
                            if _is_milestone_text(raw_t):
                                dialogue.append(["MILESTONE", raw_t])
                            else:
                                is_thought = raw_t.startswith("**") and "\n" in raw_t and not raw_t.startswith("###")
                                dialogue.append(["THOUGHT" if is_thought else "AGENT", raw_t])
                        elif b.get("type") in ("tool_use", "tool_call") or "name" in b:
                            tool_calls += 1
                            t_name = b.get("name", "Tool")
                            t_in = b.get("input", b.get("arguments", {}))
                            dialogue.append(["TOOL", _cli.format_tool(t_name, t_in), t_name, t_in])
                            current_context = min(active_ceiling, current_context + _cli.ESTIMATED_TOOL_RETURN_TOKENS)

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
        return f"- **{label}**\n\n{_cli._md_fence(str(args))}"
    if label == "Shell" or "command" in args:
        cmd = str(args.get("command") or "")
        desc = str(args.get("description") or "").strip()
        head = f"- **Shell**" + (f" — {desc}" if desc else "")
        return f"{head}\n\n{_cli._md_fence(cmd, 'bash')}" if cmd else head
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
        records = _cli.load_all_session_names()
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
    title = _cli._markdown_session_label(str(audit.get("label") or ""), full_id)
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
            heading = "## ⚡ Harness" if _cli.is_harness_prompt(str(text)) else "## 👤 User"
            lines.append(heading)
            lines.append("")
            lines.extend(_cli._md_blockquote(str(text)))
            lines.append("")
        elif role == "THOUGHT":
            raw_lines = str(text).splitlines()
            thought_title = raw_lines[0].replace("**", "").strip() if raw_lines else "mulling"
            body = "\n".join(raw_lines[1:]).strip() if len(raw_lines) > 1 else ""
            lines.append(f"## 🧠 Mulling: {thought_title}")
            lines.append("")
            if body:
                lines.extend(_cli._md_blockquote(body))
                lines.append("")
        elif role == "MILESTONE":
            m_title, m_body = _parse_milestone_heading_and_body(str(text))
            lines.append(f"## {_milestone_emoji(m_title)} {m_title}")
            lines.append("")
            if m_body:
                lines.extend(_cli._md_blockquote(m_body))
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
            lines.append(_cli.format_tool_markdown(str(t_name), t_args))
            lines.append("")
    return "\n".join(lines).strip() + "\n"


def session_markdown_dump(
    target: str,
    last_turns: Optional[int] = None,
    name_only: bool = False,
) -> str:
    """Return markdown for `asessions <target>` (full dump unless last_turns is set)."""
    fpath, full_id = _cli.resolve_session_path(target, name_only=name_only)
    if not fpath:
        return ""
    audit = _cli._load_session_audit(fpath, full_id)
    shown, _n, _total = _cli.slice_last_user_turns(audit["dialogue"], last_turns)
    sliced = dict(audit)
    sliced["dialogue"] = shown
    sliced["label"] = target
    return _cli.format_session_markdown(sliced)


def _print_dialogue(dialogue: List[List[str]]) -> None:
    for item in dialogue:
        role, text = item[0], item[1]
        if role == "USER":
            if _cli.is_harness_prompt(text):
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
        elif role == "MILESTONE":
            m_title, m_body = _parse_milestone_heading_and_body(text)
            print(f"\n  {C.CYAN}{_milestone_emoji(m_title)} {C.BOLD}{m_title}{C.RESET}")
            if m_body:
                print(wrap_indent(format_inline_md(m_body), prefix=f"    {C.GRAY}│{C.RESET} "))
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
    fpath, full_id = _cli.resolve_session_path(target_uuid, name_only=name_only)
    if not fpath:
        kind = "name" if name_only else "id/name"
        if missing_ok:
            return False
        print(f"Error: Session {kind} '{target_uuid}' not found.")
        sys.exit(1)

    audit = _cli._load_session_audit(fpath, full_id)
    meta = audit["meta"]

    if depth_only:
        print(
            f"{C.BOLD}SESSION DEPTH{C.RESET} {C.CYAN}{full_id}{C.RESET}\n"
            f"  {audit['user_turns']} user turns | {audit['agent_turns']} agent turns | {audit['tool_calls']} tool calls"
        )
        return True

    shown_dialogue, shown, total = _cli.slice_last_user_turns(audit["dialogue"], last_turns)
    if markdown:
        md_audit = dict(audit)
        md_audit["dialogue"] = shown_dialogue
        md_audit["label"] = target_uuid
        print(_cli.format_session_markdown(md_audit), end="")
        return True

    _cli._print_audit_header(audit)

    if summary_only:
        return True

    if last_turns is not None or resuming:
        print(f"{C.BOLD}{_cli.opening_turns_banner(shown, total, resuming=resuming)}{C.RESET}")
        if resuming:
            print(f"{C.GRAY}Live history replay is skipped. Use --last N to open more, --last all for the full log, or asessions <id> --depth for totals.{C.RESET}\n")
        elif shown < total:
            print(f"{C.GRAY}Use --last N (or omit it) to open more. Totals: asessions {full_id[:8]} --depth{C.RESET}\n")

    _cli._print_dialogue(shown_dialogue)

    print("\n" + "─" * 80)
    print(f"✨ {C.BOLD}Session {full_id[:8]}{C.RESET} · {C.CYAN}{meta['model']}{C.RESET} · {audit['user_turns']} user | {audit['agent_turns']} agent | {audit['tool_calls']} tools · {C.GREEN}~${audit['realized_cost']:.2f}{C.RESET}")
    print("─" * 80 + "\n")
    return True

