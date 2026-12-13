"""Session debrief and max-turns pause card renderers for arouter fleet."""

from __future__ import annotations

import os
import re
import subprocess
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fleet.cards import (
    _md_quote_block,
    _strip_wrapping_quotes,
    is_max_turns_prompt_text,
    session_run_seconds,
    strip_legacy_turn_chrome as _strip_legacy_turn_chrome,
    strip_tui_chrome_lines,
)
from fleet.formatting import excerpt as _excerpt
from fleet.state import get_session_origin, session_meta_dir
from fleet.transports.telegram.attachments import session_cwd as _tg_session_cwd


def _session_cwd(session_name: str) -> str:
    return _tg_session_cwd(session_name, meta_dir_fn=session_meta_dir)


def _git_dirty_count(cwd: Optional[str] = None) -> int:
    work_dir = cwd if (cwd and os.path.isdir(cwd)) else "/root/atools"
    if not os.path.isdir(work_dir):
        return 0
    try:
        res = subprocess.run(
            ["git", "-C", work_dir, "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=False,
            timeout=3,
        )
        if res.returncode != 0:
            return 0
        lines = [ln for ln in (res.stdout or "").splitlines() if ln.strip()]
        return len(lines)
    except Exception:
        return 0


_EXCERPT_CACHE_MAX = 2048
_EXCERPT_CACHE: "OrderedDict[Tuple[str, str], Tuple[Tuple[Any, ...], Tuple[str, str], str]]" = OrderedDict()
_LABEL_CANONICAL: Dict[str, str] = {}


def invalidate_excerpt_cache(session_name: Optional[str] = None) -> None:
    """Drop cached turn excerpts. None clears every session."""
    if session_name is None:
        _EXCERPT_CACHE.clear()
        _LABEL_CANONICAL.clear()
        return
    name = str(session_name)
    for key in [k for k in _EXCERPT_CACHE if k[0] == name]:
        _EXCERPT_CACHE.pop(key, None)
    _LABEL_CANONICAL.pop(name, None)


def _stat_sig(path: Path) -> Tuple[int, int]:
    try:
        st = path.stat()
        return (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return (0, 0)


def _session_excerpt_fingerprint(
    session_name: str,
    *,
    full_id: str = "",
    engine: str = "",
    cached_target: str = "",
) -> Tuple[Any, ...]:
    """O(1) stat fingerprint. Never opens transcripts or SQLite."""
    sroot = Path(os.environ.get("ATOOLS_SESSIONS_ROOT") or "/var/log/atools/sessions")
    fid = str(full_id or _LABEL_CANONICAL.get(session_name) or "").strip()
    cdir = (sroot / fid) if fid else None
    parts: List[Any] = []
    transcript_nonempty = False
    if cdir is not None:
        t_sig = _stat_sig(cdir / "transcript.jsonl")
        transcript_nonempty = t_sig[1] > 0
        parts.extend((t_sig, _stat_sig(cdir / "meta.json"), _stat_sig(cdir / "exit.code")))
    try:
        from fleet.state import session_meta_dir, turn_stamp_path

        meta_dir = Path(session_meta_dir())
        parts.append(bool(turn_stamp_path(session_name, meta_dir_fn=session_meta_dir).exists()))
        parts.append(_stat_sig(meta_dir / f"{session_name}.json"))
    except Exception:
        parts.append(False)
        parts.append((0, 0))
    killed = False
    try:
        from fleet.notify import is_session_killed

        killed = bool(is_session_killed(session_name))
    except Exception:
        killed = False
    parts.append(killed)
    try:
        from fleet.notify import get_topic_record

        _trec = get_topic_record(session_name) or {}
        parts.append(str(_trec.get("last_user_prompt") or "")[:120])
        parts.append(str(_trec.get("last_ready_msg") or "")[:120])
    except Exception:
        parts.append("")
        parts.append("")
    eng = str(engine or "").strip().lower()
    if eng in ("", "goose") or not transcript_nonempty:
        try:
            from sessions.reader.goose import _goose_db_path

            db = _goose_db_path()
            parts.append(_stat_sig(db))
            parts.append(_stat_sig(Path(str(db) + "-wal")))
        except Exception:
            parts.append((0, 0))
            parts.append((0, 0))
        pods = Path(os.environ.get("ATOOLS_PODS_ROOT", "/var/lib/atools/pods"))
        pdb = pods / session_name / "home/.local/share/goose/sessions/sessions.db"
        parts.append(_stat_sig(pdb))
        parts.append(_stat_sig(Path(str(pdb) + "-wal")))
    if cached_target:
        parts.append(_stat_sig(Path(cached_target)))
    try:
        from sessions.reader import get_session_turn_telemetry

        parts.append(id(get_session_turn_telemetry))
    except Exception:
        parts.append(0)
    return tuple(parts)


def _compute_user_and_ready(
    session_name: str,
    *,
    full_id: str = "",
    engine: str = "",
) -> Tuple[str, str, str]:
    user = ""
    ready = ""
    target = ""
    tel: Dict[str, Any] = {}
    try:
        from sessions.reader import get_session_turn_telemetry
        from fleet.state import session_meta_dir, turn_stamp_path

        def _call_tel(selector: str) -> Dict[str, Any]:
            if engine:
                try:
                    return get_session_turn_telemetry(selector, engine=engine) or {}
                except TypeError:
                    return get_session_turn_telemetry(selector) or {}
            return get_session_turn_telemetry(selector) or {}

        fid_clean = str(full_id or "").strip()
        if fid_clean and fid_clean != session_name:
            tel = _call_tel(fid_clean)
            if not (tel.get("last_user_msg") or tel.get("last_msg") or tel.get("target_file")):
                tel = _call_tel(session_name) or tel
        else:
            tel = _call_tel(session_name)
        target = str(tel.get("target_file") or "").strip()
        fid = str(tel.get("full_id") or "").strip()
        if fid:
            _LABEL_CANONICAL.setdefault(session_name, fid)
        user = str(tel.get("last_user_msg") or "").strip()
        if str(tel.get("last_role") or "").strip() == "assistant":
            has_ready_stamp = turn_stamp_path(session_name, meta_dir_fn=session_meta_dir).exists()
            killed_before_ready = False
            try:
                from fleet.notify import is_session_killed

                if is_session_killed(session_name) and not has_ready_stamp:
                    killed_before_ready = True
            except Exception:
                pass
            if not killed_before_ready:
                ready = _strip_legacy_turn_chrome(str(tel.get("last_msg") or "")).strip()
    except Exception:
        tel = {}
    if not user:
        meta: Dict[str, Any] = {}
        try:
            from router.process import load_session_metadata

            meta = load_session_metadata(session_name) or (load_session_metadata(full_id) if full_id else None) or {}
        except Exception:
            meta = {}
        eng_sid = str(meta.get("engine_session_id") or "").strip()
        if eng_sid and eng_sid not in (session_name, str(full_id or "").strip()):
            try:
                from sessions.reader import get_session_turn_telemetry

                tel2 = get_session_turn_telemetry(eng_sid) or {}
                user = str(tel2.get("last_user_msg") or "").strip()
                if not ready and str(tel2.get("last_role") or "").strip() == "assistant":
                    ready = _strip_legacy_turn_chrome(str(tel2.get("last_msg") or "")).strip()
            except Exception:
                pass
        if not user:
            topic_prompt = ""
            try:
                from fleet.notify import get_topic_record

                topic_prompt = str((get_topic_record(session_name) or {}).get("last_user_prompt") or "").strip()
            except Exception:
                topic_prompt = ""
            user = str(meta.get("followup") or topic_prompt or meta.get("prompt") or "").strip()
    if not ready:
        try:
            from fleet.notify import get_topic_record

            ready = str((get_topic_record(session_name) or {}).get("last_ready_msg") or "").strip()
        except Exception:
            pass
    return user, ready, target


def session_user_and_ready_excerpts(
    session_name: str,
    *,
    full_id: str = "",
    engine: str = "",
    use_cache: bool = True,
) -> Tuple[str, str]:
    key = (str(session_name or ""), str(full_id or ""))
    if full_id:
        _LABEL_CANONICAL[str(session_name or "")] = str(full_id)
    if use_cache:
        ent = _EXCERPT_CACHE.get(key)
        if ent is not None:
            stored_fp, excerpts, cached_target = ent
            fp = _session_excerpt_fingerprint(
                session_name,
                full_id=full_id,
                engine=engine,
                cached_target=cached_target,
            )
            if fp == stored_fp:
                _EXCERPT_CACHE.move_to_end(key)
                return excerpts
    user, ready, target = _compute_user_and_ready(session_name, full_id=full_id, engine=engine)
    if use_cache:
        fp = _session_excerpt_fingerprint(
            session_name,
            full_id=full_id,
            engine=engine,
            cached_target=target,
        )
        _EXCERPT_CACHE[key] = (fp, (user, ready), target)
        _EXCERPT_CACHE.move_to_end(key)
        while len(_EXCERPT_CACHE) > _EXCERPT_CACHE_MAX:
            _EXCERPT_CACHE.popitem(last=False)
    return user, ready


def format_session_debrief(session_name: str, sha: str = "-") -> str:
    """Technical session card for options → tools (asessions + runner + Cursor meta)."""
    from core.duration import duration_to_seconds, format_pretty_span

    run: Dict[str, Any] = {}
    try:
        from router.process import load_session_metadata

        run = load_session_metadata(session_name) or {}
    except Exception:
        run = {}
    tel: Dict[str, Any] = {}
    try:
        from sessions.reader import get_session_turn_telemetry

        tel = get_session_turn_telemetry(session_name) or {}
        if not tel.get("sha") and sha and sha not in ("-", ""):
            tel = get_session_turn_telemetry(sha) or tel
    except Exception:
        tel = {}

    name = str(run.get("session") or session_name or "").strip() or "—"
    sha_s = str(tel.get("sha") or sha or run.get("sha") or "").strip()
    if sha_s in ("-",):
        sha_s = ""
    sha_s = sha_s[:8]
    full_id = str(tel.get("full_id") or "").strip()
    model = str(tel.get("model") or run.get("model") or "").strip()
    tier = str(run.get("tier") or "").strip()
    origin = ""
    try:
        origin = get_session_origin(session_name)
    except Exception:
        origin = str(run.get("origin") or "").strip()
    cwd = str(tel.get("cwd") or run.get("cwd") or "").strip()
    approval = ""
    title = ""
    created_utc = ""
    updated_utc = ""
    try:
        from sessions.reader import get_session_meta

        sm = get_session_meta(sha_s or full_id or name) or {}
        approval = str(sm.get("approval_mode") or "").strip()
        title = str(sm.get("title") or "").strip()
        created_utc = str(sm.get("created_utc") or "").strip()
        updated_utc = str(sm.get("updated_utc") or "").strip()
        if not cwd or cwd == "unknown":
            cwd = str(sm.get("cwd") or cwd).strip()
        if (not model or model == "gemini-3.8-flash") and sm.get("model"):
            model = str(sm.get("model") or model)
    except Exception:
        pass

    elapsed_s = session_run_seconds(session_name)
    if elapsed_s <= 0:
        try:
            start = float(run.get("start_time") or 0.0)
            mtime = float(tel.get("mtime") or 0.0)
            if start > 0 and mtime > start:
                elapsed_s = mtime - start
            else:
                elapsed_s = 0.0
        except (TypeError, ValueError):
            elapsed_s = 0.0
    elapsed_bit = format_pretty_span(elapsed_s) if elapsed_s > 0 else "—"

    wd = str(run.get("watchdog") or "").strip()
    cap = duration_to_seconds(wd) if wd else None
    try:
        start = float(run.get("start_time") or 0.0)
    except (TypeError, ValueError):
        start = 0.0
    if cap and start > 0:
        left = max(0.0, (start + cap) - time.time())
        if left <= 0:
            timeout_bit = f"expired ({wd})"
        else:
            timeout_bit = f"{format_pretty_span(left)} left of {wd}"
    elif wd in ("", "0", "off"):
        timeout_bit = "off"
    else:
        timeout_bit = wd or "off"

    carried = "—"
    cache_bit = ""
    fresh_bit = ""
    out_bit = ""
    wire_bit = ""
    cost_bit = ""
    user_n = tel.get("user_turns")
    agent_n = tel.get("assistant_turns")
    tool_n = 0
    dialogue: List[Any] = []
    try:
        from sessions.cli import (
            COMPACTION_START_TURN,
            CONTEXT_PLATEAU_FLOOR,
            CONTEXT_PLATEAU_PEAK,
            _load_session_audit,
        )
        from sessions.reader import _resolve_session_transcript

        fpath, fid = _resolve_session_transcript(session_name)
        if (not fpath or not fid) and sha_s:
            fpath, fid = _resolve_session_transcript(sha_s)
        if fpath and fid:
            audit = _load_session_audit(fpath, fid) or {}
            if not full_id:
                full_id = str(audit.get("full_id") or fid or "")
            carried_n = int(audit.get("total_in") or 0)
            cached_n = int(audit.get("cum_cached") or 0)
            fresh_n = int(audit.get("cum_fresh") or 0)
            out_n = int(audit.get("cum_out") or 0)
            wire_n = int(audit.get("total_tokens") or 0)
            tool_n = int(audit.get("tool_calls") or 0)
            if carried_n:
                carried = f"~{carried_n:,}"
            if cached_n:
                pct = float(audit.get("cache_pct") or 0.0)
                cache_bit = f"~{cached_n:,} ({pct:.0f}%)"
            if fresh_n:
                fresh_bit = f"~{fresh_n:,}"
            if out_n:
                out_bit = f"~{out_n:,}"
            if wire_n:
                wire_bit = f"~{wire_n:,}"
            try:
                cost = float(audit.get("realized_cost") or 0.0)
                if cost > 0:
                    cost_bit = f"~${cost:.2f} heuristic"
            except (TypeError, ValueError):
                cost_bit = ""
            if audit.get("user_turns") is not None:
                user_n = audit.get("user_turns")
            if audit.get("agent_turns") is not None:
                agent_n = audit.get("agent_turns")
            dialogue = list(audit.get("dialogue") or [])
            ameta = audit.get("meta") or {}
            if isinstance(ameta, dict):
                title = title or str(ameta.get("title") or "")
                created_utc = created_utc or str(ameta.get("created_utc") or "")
                updated_utc = updated_utc or str(ameta.get("updated_utc") or "")
        else:
            from sessions.cli import COMPACTION_START_TURN, CONTEXT_PLATEAU_FLOOR, CONTEXT_PLATEAU_PEAK
    except Exception:
        COMPACTION_START_TURN = 32
        CONTEXT_PLATEAU_FLOOR = 62000
        CONTEXT_PLATEAU_PEAK = 86000

    tools = tel.get("recent_tools") or []
    if isinstance(tools, list) and tools:
        tools_s = ", ".join(f"`{t}`" for t in tools)
    else:
        tools_s = "_none this turn_"

    dirty = _git_dirty_count(cwd if cwd and cwd not in ("unknown", "") else None)
    last_user = str(tel.get("last_user_msg") or "").strip()
    resumed = str(run.get("resumed_from") or "").strip()
    exit_code = run.get("exit_code")
    try:
        from router.process import read_exit_code

        got = read_exit_code(session_name)
        if got is not None:
            exit_code = got
    except Exception:
        pass

    def _sec(title_s: str, emoji: str) -> List[str]:
        return ["", "────────", f"{emoji} **{title_s}**", ""]

    lines: List[str] = ["🛠 **debrief**"]
    lines.extend(_sec("identity", "🪪"))
    lines.append(f"session  `{name}`")
    if title and title not in ("N/A", name):
        lines.append(f"title  _{title}_")
    lines.append(f"sha  `{sha_s or '—'}`")
    if full_id:
        lines.append(f"uuid  `{full_id}`")
    model_line = f"model  `{model or '—'}`"
    if tier:
        model_line += f"  ·  {tier}"
    lines.append(model_line)
    if origin:
        lines.append(f"origin  {origin}")

    lines.extend(_sec("clock", "⏱"))
    lines.append(f"elapsed  **{elapsed_bit}**")
    lines.append(f"timeout  **{timeout_bit}**")
    if created_utc and created_utc != "N/A":
        lines.append(f"started  {created_utc}")
    if updated_utc and updated_utc != "N/A":
        lines.append(f"updated  {updated_utc}")

    lines.extend(_sec("tokens", "🎟"))
    lines.append(f"carried  **{carried}**")
    if cache_bit:
        lines.append(f"cache  {cache_bit}")
    if fresh_bit:
        lines.append(f"fresh  {fresh_bit}")
    if out_bit:
        lines.append(f"output  {out_bit}")
    if wire_bit:
        lines.append(f"wire  {wire_bit}")
    if cost_bit:
        lines.append(f"est.  {cost_bit}")
    lines.append(
        f"compaction  peak `{CONTEXT_PLATEAU_PEAK:,}`  ·  floor `{CONTEXT_PLATEAU_FLOOR:,}`  ·  after turn {COMPACTION_START_TURN}"
    )

    lines.extend(_sec("run", "📂"))
    if cwd and cwd not in ("unknown",):
        lines.append(f"cwd  `{cwd}`")
    if dirty:
        lines.append(f"dirty  **{dirty}** files")
    turn_bits = []
    if user_n not in (None, "", 0):
        turn_bits.append(f"{user_n} user")
    if agent_n not in (None, "", 0):
        turn_bits.append(f"{agent_n} agent")
    if tool_n:
        turn_bits.append(f"{tool_n} tool calls")
    if turn_bits:
        lines.append("turns  " + " · ".join(str(x) for x in turn_bits))
    if approval:
        lines.append(f"approval  {approval}")
    if exit_code is not None and str(exit_code) != "":
        lines.append(f"exit  `{exit_code}`")
    if resumed:
        lines.append(f"resumed from  `{resumed}`")
    open_id = full_id or sha_s or name
    lines.append(f"open  `asessions {open_id}`")

    lines.extend(_sec("tools", "🔧"))
    lines.append(tools_s)

    if last_user:
        lines.extend(_sec("last prompt", "👤"))
        lines.append(_md_quote_block(_excerpt(_strip_wrapping_quotes(last_user), limit=600)))

    tail: List[str] = []
    for item in dialogue[-4:]:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            role, text = str(item[0]), str(item[1] or "")
        elif isinstance(item, dict):
            role, text = str(item.get("role") or ""), str(item.get("text") or "")
        else:
            continue
        role_l = role.lower()
        if role_l in ("user",):
            tag = "👤"
        elif role_l in ("agent", "assistant"):
            tag = "🤖"
        elif role_l in ("thought",):
            tag = "💭"
        elif role_l in ("tool",):
            tag = "🔧"
        else:
            tag = "•"
        clip = _excerpt(text, limit=280)
        if clip:
            tail.append(f"{tag} {clip}")
    if tail:
        lines.extend(_sec("transcript tail", "📜"))
        lines.extend(tail)
        lines.append("")
        lines.append(f"_full dump:_ `asessions {open_id}`")

    return "\n".join(lines).strip()


def format_max_turns_pause_card(session_name: str, telemetry: Dict[str, Any]) -> str:
    from core.duration import format_pretty_span

    tel = telemetry or {}
    cwd = str(tel.get("cwd") or _session_cwd(session_name) or "").strip()
    elapsed_s = session_run_seconds(session_name)
    elapsed_bit = format_pretty_span(elapsed_s) if elapsed_s > 0 else "—"
    u_turns = int(tel.get("user_turns") or 0)
    batch_num = max(1, u_turns)
    recent_tools = list(tel.get("recent_tools") or [])
    batch_tools = int(tel.get("batch_tool_calls") or 0)
    total_tools = int(tel.get("total_tool_calls") or 0)
    if batch_tools == 0 and str(tel.get("engine") or "goose").lower() == "goose":
        try:
            from sessions.reader import match_goose_session_for_arouter
            g_rec = match_goose_session_for_arouter(session_name) or {}
            batch_tools = int(g_rec.get("batch_tool_calls") or 0)
            total_tools = int(g_rec.get("total_tool_calls") or 0)
        except Exception:
            pass
    max_turns_val = 0
    try:
        from router.process import load_session_metadata
        smeta = load_session_metadata(session_name) or {}
        if smeta.get("max_turns"):
            max_turns_val = int(smeta["max_turns"])
    except Exception:
        smeta = {}
    if max_turns_val <= 0:
        is_l2 = str((smeta or {}).get("execution_class") or "").upper() == "L2" or bool(
            re.search(r"-L[2-9]\b", session_name)
        )
        if is_l2:
            max_turns_val = 15
        else:
            try:
                from router.config import load_config
                max_turns_val = int((load_config() or {}).get("default_turns") or 50)
            except Exception:
                max_turns_val = 50

    bubbles = [str(b or "").strip() for b in (tel.get("turn_bubbles") or []) if str(b or "").strip()]
    prior_bubbles = [b for b in bubbles if not is_max_turns_prompt_text(b)]
    last_note = ""
    if prior_bubbles:
        last_note = _excerpt(strip_tui_chrome_lines(prior_bubbles[-1], engine=str(tel.get("engine") or "")), limit=700)

    git_lines: List[str] = []
    if cwd and os.path.isdir(cwd):
        try:
            res = subprocess.run(
                ["git", "-C", cwd, "status", "-s"],
                capture_output=True,
                text=True,
                check=False,
                timeout=3,
            )
            if res.returncode == 0 and (res.stdout or "").strip():
                git_lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()][:8]
        except Exception:
            pass

    fence = chr(96) * 3
    tool_bit = f"`{batch_tools}` tool calls"
    if total_tools > batch_tools:
        tool_bit += f" (`{total_tools}` total)"
    parts: List[str] = [
        f"⏸️ **{max_turns_val}-Turn Cap Reached — Awaiting Approval**",
        f"• **Progress:** Batch #{batch_num} · {tool_bit} · elapsed **{elapsed_bit}**",
    ]
    if cwd and cwd != "unknown":
        parts.append(f"• **Worktree:** `{cwd}`")
    if git_lines:
        parts.append("• **Modified Files (`git status -s`):**")
        parts.append(fence + "\n" + "\n".join(git_lines) + "\n" + fence)
    else:
        parts.append("• **Modified Files:** _working tree clean_")

    if recent_tools:
        parts.append("• **Recent Actions:**")
        for t in recent_tools[-5:]:
            parts.append(f"  ◦ `{t}`")

    reasoning_section = ""
    try:
        from fleet.cards import format_approval_reasoning_section
        from fleet.core.watcher import _WATCH_STATE
        from fleet.notify import forward_thinking_enabled

        thoughts_on = bool(forward_thinking_enabled(session_name))
        ws = _WATCH_STATE.get(session_name) or {}
        emitted_cnt = (
            int(ws.get("emitted_thought_count") or 0)
            if ws.get("emitted_thought_turn") == (tel.get("user_turns") or 0)
            else 0
        )
        reasoning_section = format_approval_reasoning_section(
            tel.get("turn_thoughts"),
            tel.get("prev_turn_thoughts"),
            already_emitted_count=emitted_cnt,
            thoughts_enabled=thoughts_on,
        )
    except Exception:
        reasoning_section = ""

    if last_note:
        parts.append("")
        parts.append("📝 **Last Agent Note:**")
        parts.append(_md_quote_block(last_note))

    if reasoning_section:
        parts.append("")
        parts.append(reasoning_section)

    parts.append("")
    parts.append("Tap **▶️ Continue (Yes)** below (or reply `Yes`) to grant another turn batch.")
    return "\n".join(parts).strip()
