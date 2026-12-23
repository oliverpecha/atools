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


def _print_audit_header(audit: Dict[str, Any]) -> None:
    meta = audit["meta"]
    full_id = audit["full_id"]
    print("\n" + _audit_facade().C.BOLD + "═" * 80 + _audit_facade().C.RESET)
    print(f"  {_audit_facade().C.BOLD}SESSION AUDIT:{_audit_facade().C.RESET} {_audit_facade().C.CYAN}{full_id}{_audit_facade().C.RESET}")
    print(_audit_facade().C.BOLD + "═" * 80 + _audit_facade().C.RESET)
    print(f"  {_audit_facade().C.BOLD}Metadata{_audit_facade().C.RESET}")
    print(f"    Session Title:     {meta['title']}")
    print(f"    Dispatched Model:  {_audit_facade().C.CYAN}{meta['model']}{_audit_facade().C.RESET}")
    print(f"    Start Time (UTC):  {meta['created_utc']}")
    print(f"    End Time (UTC):    {meta['updated_utc']}")
    print(f"    Active Wall-Clock: {_audit_facade().C.YELLOW}{meta['duration']}{_audit_facade().C.RESET}")
    print(f"    Workspace Root:    {meta['cwd']}")
    print("  " + _audit_facade().C.GRAY + "─" * 76 + _audit_facade().C.RESET)
    print(f"  {_audit_facade().C.BOLD}Heuristic Wire Reconstruction{_audit_facade().C.RESET} {_audit_facade().C.GRAY}(Tool-Payload & Reasoning Simulation){_audit_facade().C.RESET}")
    print(f"    Cumulative Prompt Context:   ~{audit['total_in']:,} tokens")
    print(f"      Cache Read (Repeated):     ~{audit['cum_cached']:,} tokens ({audit['cache_pct']:.1f}%)")
    print(f"      Fresh Input (Payloads):    ~{audit['cum_fresh']:,} tokens ({100 - audit['cache_pct']:.1f}%)")
    print(f"    Cumulative Output Tokens:    ~{audit['cum_out']:,} tokens")
    print(f"    Total Wire Token Volume:     ~{audit['total_tokens']:,} tokens")
    print("  " + _audit_facade().C.GRAY + "─" * 76 + _audit_facade().C.RESET)
    print(f"  {_audit_facade().C.BOLD}Estimated Realized Billing{_audit_facade().C.RESET} {_audit_facade().C.GRAY}({meta['model']}){_audit_facade().C.RESET}")
    uncached = audit["uncached_cost"]
    absorbed = 100 - (audit["realized_cost"] / uncached * 100 if uncached else 0)
    print(f"    Realized Cost:               {_audit_facade().C.GREEN}~${audit['realized_cost']:.2f}{_audit_facade().C.RESET} {_audit_facade().C.GRAY}(~{audit['plan_pct']:.1f}% of $20/mo plan){_audit_facade().C.RESET}")
    print(f"    Uncached Benchmark:          ~${uncached:.2f} {_audit_facade().C.GRAY}(absorbed {absorbed:.1f}% via caching){_audit_facade().C.RESET}")
    print(f"    Effective Blended Rate:      ~${audit['blended']:.3f} / 1M tokens")
    print("  " + _audit_facade().C.GRAY + "─" * 76 + _audit_facade().C.RESET)
    print(f"  {_audit_facade().C.BOLD}Operational Telemetry{_audit_facade().C.RESET}")
    if audit.get("total_db_messages"):
        print(f"    {_audit_facade().C.BOLD}Goose Memory Assurance:{_audit_facade().C.RESET}     {_audit_facade().C.GREEN}↻ {audit['total_db_messages']} messages ({audit['user_turns']} user turns) stored in Goose history{_audit_facade().C.RESET}")
    print(f"    Turn Accounting:             {audit['user_turns']} user turns | {audit['agent_turns']} agent turns | {audit['tool_calls']} tool calls")
    print(f"    Logged Transcript Text:      ~{int(audit['dialogue_chars'] / 3.7):,} dialogue tokens ({len(audit['dialogue'])} entries)")
    print(_audit_facade().C.BOLD + "═" * 80 + _audit_facade().C.RESET + "\n")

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
        return f"- **{label}**\n\n{_audit_facade()._cli._md_fence(str(args))}"
    if label == "Shell" or "command" in args:
        cmd = str(args.get("command") or "")
        desc = str(args.get("description") or "").strip()
        head = f"- **Shell**" + (f" — {desc}" if desc else "")
        return f"{head}\n\n{_audit_facade()._cli._md_fence(cmd, 'bash')}" if cmd else head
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
    if raw and not _audit_facade()._UUIDISH_RE.match(raw):
        return raw
    fid = str(full_id or raw or "").strip()
    try:
        records = _audit_facade()._cli.load_all_session_names()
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
    title = _audit_facade()._cli._markdown_session_label(str(audit.get("label") or ""), full_id)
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
            heading = "## ⚡ Harness" if _audit_facade()._cli.is_harness_prompt(str(text)) else "## 👤 User"
            lines.append(heading)
            lines.append("")
            lines.extend(_audit_facade()._cli._md_blockquote(str(text)))
            lines.append("")
        elif role == "THOUGHT":
            raw_lines = str(text).splitlines()
            thought_title = raw_lines[0].replace("**", "").strip() if raw_lines else "mulling"
            body = "\n".join(raw_lines[1:]).strip() if len(raw_lines) > 1 else ""
            lines.append(f"## 🧠 Mulling: {thought_title}")
            lines.append("")
            if body:
                lines.extend(_audit_facade()._cli._md_blockquote(body))
                lines.append("")
        elif role == "MILESTONE":
            m_title, m_body = _audit_facade()._parse_milestone_heading_and_body(str(text))
            lines.append(f"## {_audit_facade()._milestone_emoji(m_title)} {m_title}")
            lines.append("")
            if m_body:
                lines.extend(_audit_facade()._cli._md_blockquote(m_body))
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
            lines.append(_audit_facade()._cli.format_tool_markdown(str(t_name), t_args))
            lines.append("")
    return "\n".join(lines).strip() + "\n"

def session_markdown_dump(
    target: str,
    last_turns: Optional[int] = None,
    name_only: bool = False,
) -> str:
    """Return markdown for `asessions <target>` (full dump unless last_turns is set)."""
    fpath, full_id = _audit_facade()._cli.resolve_session_path(target, name_only=name_only)
    if not fpath:
        return ""
    audit = _audit_facade()._cli._load_session_audit(fpath, full_id)
    shown, _n, _total = _audit_facade()._cli.slice_last_user_turns(audit["dialogue"], last_turns)
    sliced = dict(audit)
    sliced["dialogue"] = shown
    sliced["label"] = target
    return _audit_facade()._cli.format_session_markdown(sliced)

def _print_dialogue(dialogue: List[List[str]]) -> None:
    for item in dialogue:
        role, text = item[0], item[1]
        if role == "USER":
            if _audit_facade()._cli.is_harness_prompt(text):
                print(f"\n{_audit_facade().C.MAGENTA}{_audit_facade().C.BOLD}⚡ HARNESS CALLBACK:{_audit_facade().C.RESET}")
                print(_audit_facade().wrap_indent(text, prefix=f"  {_audit_facade().C.GRAY}│{_audit_facade().C.RESET} ") + "\n")
            else:
                print(f"\n{_audit_facade().C.CYAN}{_audit_facade().C.BOLD}👤 USER:{_audit_facade().C.RESET}")
                print(_audit_facade().wrap_indent(text, prefix="  ") + "\n")
        elif role == "THOUGHT":
            lines = text.splitlines()
            title = lines[0].replace("**", "").strip() if lines else ""
            body = "\n".join(lines[1:]).strip() if len(lines) > 1 else ""
            print(f"\n  {_audit_facade().C.GRAY}💭 {_audit_facade().C.BOLD}{title}{_audit_facade().C.RESET}")
            if body:
                print(_audit_facade().wrap_indent(_audit_facade().format_inline_md(body), prefix=f"    {_audit_facade().C.GRAY}│{_audit_facade().C.RESET} "))
        elif role == "MILESTONE":
            m_title, m_body = _audit_facade()._parse_milestone_heading_and_body(text)
            print(f"\n  {_audit_facade().C.CYAN}{_audit_facade()._milestone_emoji(m_title)} {_audit_facade().C.BOLD}{m_title}{_audit_facade().C.RESET}")
            if m_body:
                print(_audit_facade().wrap_indent(_audit_facade().format_inline_md(m_body), prefix=f"    {_audit_facade().C.GRAY}│{_audit_facade().C.RESET} "))
        elif role == "AGENT":
            print(f"\n{_audit_facade().C.GREEN}{_audit_facade().C.BOLD}🤖 AGENT:{_audit_facade().C.RESET}")
            print(_audit_facade().render_markdown(text, base_pad="  ") + "\n")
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
    fpath, full_id = _audit_facade()._cli.resolve_session_path(target_uuid, name_only=name_only)
    if not fpath:
        kind = "name" if name_only else "id/name"
        if missing_ok:
            return False
        print(f"Error: Session {kind} '{target_uuid}' not found.")
        _audit_facade().sys.exit(1)

    audit = _audit_facade()._cli._load_session_audit(fpath, full_id)
    meta = audit["meta"]

    if depth_only:
        print(
            f"{_audit_facade().C.BOLD}SESSION DEPTH{_audit_facade().C.RESET} {_audit_facade().C.CYAN}{full_id}{_audit_facade().C.RESET}\n"
            f"  {audit['user_turns']} user turns | {audit['agent_turns']} agent turns | {audit['tool_calls']} tool calls"
        )
        return True

    shown_dialogue, shown, total = _audit_facade()._cli.slice_last_user_turns(audit["dialogue"], last_turns)
    if markdown:
        md_audit = dict(audit)
        md_audit["dialogue"] = shown_dialogue
        md_audit["label"] = target_uuid
        print(_audit_facade()._cli.format_session_markdown(md_audit), end="")
        return True

    _audit_facade()._cli._print_audit_header(audit)

    if summary_only:
        return True

    if last_turns is not None or resuming:
        print(f"{_audit_facade().C.BOLD}{_audit_facade()._cli.opening_turns_banner(shown, total, resuming=resuming)}{_audit_facade().C.RESET}")
        if resuming:
            print(f"{_audit_facade().C.GRAY}Live history replay is skipped. Use --last N to open more, --last all for the full log, or asessions <id> --depth for totals.{_audit_facade().C.RESET}\n")
        elif shown < total:
            print(f"{_audit_facade().C.GRAY}Use --last N (or omit it) to open more. Totals: asessions {full_id[:8]} --depth{_audit_facade().C.RESET}\n")

    _audit_facade()._cli._print_dialogue(shown_dialogue)

    print("\n" + "─" * 80)
    print(f"✨ {_audit_facade().C.BOLD}Session {full_id[:8]}{_audit_facade().C.RESET} · {_audit_facade().C.CYAN}{meta['model']}{_audit_facade().C.RESET} · {audit['user_turns']} user | {audit['agent_turns']} agent | {audit['tool_calls']} tools · {_audit_facade().C.GREEN}~${audit['realized_cost']:.2f}{_audit_facade().C.RESET}")
    print("─" * 80 + "\n")
    return True
