"""Push a finished or turn-ready arouter session to phones/desktops (Bark, Telegram, ntfy/webhook).

WI-TOOLS-18 UX Features:
- Message-First Layout: puts the assistant's actual response first and a compact status bar at the bottom.
- No [session | sha] chrome: identity lives in the compact footer (and the Forum Topic tab).
- Markdown → Telegram HTML so bold/code/links render on the phone.
- Full User + Assistant Turn Mirroring: mirrors CLI/SSH user prompts ('👤 ...') into the session's topic thread.
- Auto-Chunking: splits long responses (>3600 chars) into sequential messages instead of truncating the middle.
- Dynamic Forum Topic Status Icons: chip uses sticker glyphs; title is
  `{name} · {status}` with no emoji in the name (vibing, ready, Finished).
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from core.config import ROUTER_CONFIG_PATH

# Depth is encoded only in the arouter label (session id / --label). Telegram has no
# separate label field. -L{n} with n > 1 stays off Telegram; -L0, -L1, and labels
# without the suffix (including default sha / arun-*) still transmit.
_LABEL_DEPTH_RE = re.compile(r"-L(\d+)$")
# Visible titles/headers drop -Ln and a trailing Ln segment (html2L2 → html2).
_LEVEL_DISPLAY_RE = re.compile(r"(?:-L\d+|L\d+)$")

# Forum list chip must be a getForumTopicIconStickers glyph. Telegram has no
# ⏳/🔐/👤/🔄 stickers, so those statuses use the closest chip in the set.
_FORUM_ICON_STICKER_EMOJI = {
    "✅": "✅",
    "🧠": "🧠",
    "✍️": "✍️",
    "💻": "💻",
    "🏁": "🏁",
    "‼️": "‼️",
    "❗️": "❗️",
    "⏳": "☕️",  # Processing (hourglass is not a forum sticker)
    "🔐": "🪪",  # Approval (lock is not a forum sticker)
    "👤": "🗣",  # VPS / CLI user turn
    "📱": "📱",  # Phone / Telegram user turn
    "🔄": "📣",  # Reopened
    "⚡️": "⚡️",  # Started / launch chip
    "💡": "🪪",  # old Approval callers
    "🟢": "✅",
    "💭": "🧠",
    "🖥": "💻",
    "🚨": "‼️",
    "⚠️": "❗️",
    "🛑": "‼️",  # Killed
    "🚀": "🚀",  # Launch
    "🏴‍☠️": "🏴‍☠️",  # Hijacked / watchdog timeout
    "📍": "⭐️",  # starred (no 📌/📍 forum sticker)
    "📌": "⭐️",
    "⭐️": "⭐️",
    "⭐": "⭐️",
}
_FORUM_ICON_COLOR_GREEN = 9367192  # 0x8EEE98
_forum_icon_id_cache: Optional[Dict[str, str]] = None


def _forum_topic_icon_ids(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """emoji → custom_emoji_id for forum topic chips (cached)."""
    global _forum_icon_id_cache
    if _forum_icon_id_cache is not None:
        return _forum_icon_id_cache
    out: Dict[str, str] = {}
    if cfg is None:
        cfg = _load_notify_cfg()
    token, _chat = _telegram_creds(cfg)
    if not token:
        _forum_icon_id_cache = out
        return out
    url = f"https://api.telegram.org/bot{token}/getForumTopicIconStickers"
    try:
        raw = _post(url, b"{}", {"Content-Type": "application/json; charset=utf-8"}, timeout=5.0)
        data = json.loads(raw.decode("utf-8", errors="replace"))
        for sticker in data.get("result") or []:
            if not isinstance(sticker, dict):
                continue
            em = str(sticker.get("emoji") or "")
            cid = str(sticker.get("custom_emoji_id") or "")
            if em and cid and em not in out:
                out[em] = cid
    except Exception:
        pass
    _forum_icon_id_cache = out
    return out


def _forum_icon_custom_emoji_id(status_icon: str, cfg: Optional[Dict[str, Any]] = None) -> Optional[str]:
    sticker_emoji = _FORUM_ICON_STICKER_EMOJI.get(status_icon) or status_icon
    ids = _forum_topic_icon_ids(cfg)
    return ids.get(sticker_emoji) or ids.get(status_icon)


def launch_forum_icon_and_suffix(origin: str = "") -> Tuple[str, str]:
    """Chip prefers ⚡️ when Telegram exposes it; tab suffix stays Phone/VPS."""
    phone = str(origin or "").strip().lower() == "telegram"
    suffix = "Phone" if phone else "VPS"
    fallback = "📱" if phone else "👤"
    if _forum_icon_custom_emoji_id("⚡️"):
        return "⚡️", suffix
    if _forum_icon_custom_emoji_id("🚀"):
        return "🚀", suffix
    return fallback, suffix


def format_launch_header(session_name: str, source: str = "vps") -> str:
    shown = display_session_label(session_name)
    phone = str(source or "").strip().lower() == "phone"
    origin_bit = "Phone📱" if phone else "VPS ☁️"
    return f"{origin_bit}\n{shown} • started ⚡️"


def format_launch_prompt_body(prompt: str) -> str:
    inner = _strip_wrapping_quotes(prompt)
    quoted = f"“{inner}”" if inner else ""
    if quoted:
        return f"👤\n{quoted}"
    return "👤"


def format_launch_card(session_name: str, prompt: str, source: str = "vps") -> str:
    head = format_launch_header(session_name, source)
    body = format_launch_prompt_body(prompt)
    return f"{head}\n──────\n{body}".strip()


def format_vps_followup_card(prompt: str) -> str:
    inner = _strip_wrapping_quotes(prompt)
    quoted = f'"{inner}"' if inner else '""'
    return f"VPS ☁️\n──────\n👤\n{quoted}"


def session_run_seconds(session_name: str) -> float:
    try:
        from router.process import load_session_metadata

        meta = load_session_metadata(session_name) or {}
        start = float(meta.get("start_time") or 0.0)
        if start > 0:
            return max(0.0, time.time() - start)
    except Exception:
        pass
    return 0.0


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


def format_hijacked_card(session_name: str, elapsed_s: float = 0.0) -> str:
    from core.duration import format_pretty_span

    shown = display_session_label(session_name)
    span = format_pretty_span(elapsed_s) if elapsed_s > 0 else "its watchdog"
    return (
        f"🏴‍☠️ **{shown}** was hijacked at the end of **{span}**.\n\n"
        "Resume by sending a follow-up message."
    )


def label_depth_level(session_name: str) -> Optional[int]:
    """Return n when the arouter label ends with -Ln; otherwise None."""
    m = _LABEL_DEPTH_RE.search(str(session_name or "").strip())
    if not m:
        return None
    return int(m.group(1))


def telegram_transmit_allowed(session_name: str) -> bool:
    """Gate Forum Topics / TG posts by arouter label. -L{n} with n > 1 → False; -L0/-L1/untagged transmit."""
    sname = str(session_name or "").strip()
    if sname.startswith("test-proof-"):
        return False
    level = label_depth_level(sname)
    if level is not None and level > 1:
        return False
    try:
        from router.process import load_session_metadata
        meta = load_session_metadata(sname) or {}
        if isinstance(meta, dict):
            if meta.get("notify_disabled"):
                return False
            cwd = str(meta.get("cwd") or "")
            if "/pytest-of-" in cwd:
                return False
    except Exception:
        pass
    return True


def display_session_label(session_name: str) -> str:
    """User-facing session name without arouter level tags (-L1, L2, …)."""
    raw = str(session_name or "").strip()
    if not raw:
        return ""
    stripped = _LEVEL_DISPLAY_RE.sub("", raw).rstrip("-_")
    return stripped or raw


def forum_topic_title(session_name: str, icon: str = "", suffix: str = "") -> str:
    """Forum tab text: `{name} · {status}`. Chip emoji is `icon_custom_emoji_id` only."""
    _ = icon
    name = display_session_label(session_name)
    su = (suffix or "").strip()
    if name and su:
        title = f"{name} · {su}"
    else:
        title = name or su
    return title[:120]


def initial_vps_prompt_to_mirror(
    *,
    origin: str = "",
    resumed_from: str = "",
    launch_prompt: str = "",
    last_user_msg: str = "",
    user_turns: int = 0,
    last_role: str = "",
    last_assistant_msg: str = "",
    assistant_turns: int = 0,
) -> str:
    """Launch query for a brand-new VPS session, else empty (fleet restart baseline).

    Still returns the launch text when the assistant already started answering.
    Fleet restart of later turns is skipped via user_turns > 1; duplicates are
    skipped by ``_user_prompt_recorded``. Telegram-origin and resume stay empty.
    """
    _ = last_role
    _ = last_assistant_msg
    _ = assistant_turns
    if str(origin or "").strip().lower() == "telegram":
        return ""
    if str(resumed_from or "").strip():
        return ""
    try:
        turns = int(user_turns or 0)
    except (TypeError, ValueError):
        turns = 0
    if turns > 1:
        return ""
    launch = str(launch_prompt or "").strip()
    last = str(last_user_msg or "").strip()
    if not launch and not last:
        return ""
    if last and launch and not _prompts_match(last, launch):
        return ""
    return last or launch


def _load_notify_cfg() -> Dict[str, Any]:
    cfg: Dict[str, Any] = {}
    try:
        if ROUTER_CONFIG_PATH.exists():
            data = json.loads(ROUTER_CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                nested = data.get("notify")
                if isinstance(nested, dict):
                    cfg.update(nested)
                if data.get("notify_url") and not (cfg.get("url") or "").strip():
                    cfg["url"] = data.get("notify_url")
    except Exception:
        pass

    env_url = (os.environ.get("ATOOLS_NOTIFY_URL") or "").strip()
    if env_url:
        cfg["url"] = env_url
    env_token = (os.environ.get("ATOOLS_NOTIFY_TOKEN") or "").strip()
    if env_token:
        cfg["token"] = env_token

    env_bark = (os.environ.get("ATOOLS_BARK_URL") or "").strip()
    if env_bark:
        bark = cfg.get("bark")
        if isinstance(bark, dict):
            bark = dict(bark)
            bark["url"] = env_bark
            cfg["bark"] = bark
        else:
            cfg["bark"] = env_bark

    env_tg_token = (os.environ.get("ATOOLS_TG_BOT_TOKEN") or "").strip()
    env_tg_chat = (os.environ.get("ATOOLS_TG_CHAT_ID") or "").strip()
    if env_tg_token or env_tg_chat:
        tg = cfg.get("telegram")
        tg = dict(tg) if isinstance(tg, dict) else {}
        if env_tg_token:
            tg["bot_token"] = env_tg_token
        if env_tg_chat:
            tg["chat_id"] = env_tg_chat
        cfg["telegram"] = tg

    return cfg


def _bark_url(bark: Any) -> str:
    if isinstance(bark, str):
        return bark.strip()
    if not isinstance(bark, dict):
        return ""
    url = (bark.get("url") or "").strip()
    if not url:
        return ""
    device_key = (bark.get("device_key") or bark.get("key") or "").strip()
    if device_key:
        tail = url.rstrip("/").rsplit("/", 1)[-1]
        if tail != device_key:
            url = url.rstrip("/") + "/" + device_key
    return url


def _telegram_creds(cfg: Dict[str, Any]) -> tuple[str, str]:
    tg = cfg.get("telegram")
    if not isinstance(tg, dict):
        return "", ""
    token = (tg.get("bot_token") or tg.get("token") or "").strip()
    chat_id = tg.get("chat_id")
    chat = str(chat_id).strip() if chat_id is not None else ""
    return token, chat


def _configured(cfg: Optional[Dict[str, Any]] = None) -> bool:
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    if cfg is None:
        cfg = _load_notify_cfg()
    if (cfg.get("url") or "").strip():
        return True
    if _bark_url(cfg.get("bark")):
        return True
    token, chat = _telegram_creds(cfg)
    return bool(token and chat)


def _stamp_path(session_name: str) -> Path:
    from router.process import get_exit_path

    p = get_exit_path(session_name).with_suffix(".notified")
    if p.parent.is_dir():
        return p
    return _session_meta_dir() / f"{session_name}.notified"


def _session_meta_dir() -> Path:
    env_dir = os.environ.get("ATOOLS_SESSION_DIR")
    if env_dir:
        return Path(env_dir)
    from sessions.storage import get_sessions_root
    return get_sessions_root()


def _turn_stamp_path(session_name: str) -> Path:
    return _session_meta_dir() / f"{session_name}.turn_stamp"


def _origin_path(session_name: str) -> Path:
    return _session_meta_dir() / f"{session_name}.origin"


def _killed_path(session_name: str) -> Path:
    return _session_meta_dir() / f"{session_name}.killed"


KILL_AUTOCLOSE_S = 5.0
SESSION_PANEL_TTL_S = 60.0
SESSION_PANEL_SAFETY_S = 2.0
REACTION_DELAY_S = 1.0
_AUTOCLOSE_PENDING_STATES = ("killed", "letting_go")


def set_session_origin(session_name: str, origin: str) -> None:
    raw = str(origin or "").strip().lower()
    if not session_name or not raw:
        return
    path = _origin_path(session_name)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(raw + "\n", encoding="utf-8")
    except Exception:
        pass


def get_session_origin(session_name: str) -> str:
    if session_name:
        try:
            path = _origin_path(session_name)
            if path.is_file():
                return path.read_text(encoding="utf-8").strip().lower()
        except Exception:
            pass
    return str(os.environ.get("ATOOLS_SESSION_ORIGIN") or "").strip().lower()


def is_session_killed(session_name: str) -> bool:
    if not session_name:
        return False
    rec = get_topic_record(session_name) or {}
    if str(rec.get("state") or "") == "killed":
        return True
    try:
        return _killed_path(session_name).is_file()
    except Exception:
        return False


def mark_session_killed(session_name: str) -> None:
    if not session_name:
        return
    path = _killed_path(session_name)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("1\n", encoding="utf-8")
    except Exception:
        pass


def clear_session_killed(session_name: str) -> None:
    if not session_name:
        return
    try:
        _killed_path(session_name).unlink()
    except Exception:
        pass


def _user_stamp_path(session_name: str) -> Path:
    return _session_meta_dir() / f"{session_name}.user_stamp"


def _topic_path(session_name: str) -> Path:
    return _session_meta_dir() / f"{session_name}.tg_topic"


def _topics_registry_path() -> Path:
    return _session_meta_dir() / "arouter-fleet.topics.json"


def _topic_ttl_seconds(cfg: Optional[Dict[str, Any]] = None) -> float:
    """Hours → seconds. Env ATOOLS_TOPIC_TTL_HOURS wins; <= 0 disables auto-purge."""
    hours: Optional[float] = None
    env_raw = os.environ.get("ATOOLS_TOPIC_TTL_HOURS")
    if env_raw is not None and str(env_raw).strip() != "":
        try:
            hours = float(env_raw)
        except (TypeError, ValueError):
            hours = None
    if hours is None:
        if cfg is None:
            cfg = _load_notify_cfg()
        tg = cfg.get("telegram") if isinstance(cfg, dict) else None
        raw = tg.get("topic_ttl_hours") if isinstance(tg, dict) else None
        try:
            hours = float(raw) if raw is not None else 3.0
        except (TypeError, ValueError):
            hours = 3.0
    if hours <= 0:
        return 0.0
    return float(hours) * 3600.0


def _file_mtime(path: Path) -> float:
    try:
        if path.is_file():
            return float(path.stat().st_mtime)
    except Exception:
        pass
    return 0.0


def session_last_activity_ts(session_name: str) -> float:
    """Last conversational activity, not adoption/.tg_topic/log-pipe stamps."""
    if not session_name:
        return 0.0
    conv: List[float] = []
    transcript_mtime = 0.0
    try:
        from sessions.reader import get_session_turn_telemetry

        tel = get_session_turn_telemetry(session_name) or {}
        sha = str(tel.get("sha") or "")
        full_id = str(tel.get("full_id") or "")
        chat_id = ""
        meta_path = _session_meta_dir() / f"{session_name}.json"
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(meta, dict):
                    chat_id = str(meta.get("chat_id") or meta.get("resumed_from") or "")
            except Exception:
                chat_id = ""
        matched = bool(
            (sha and (session_name == sha or session_name.startswith(sha) or sha.startswith(session_name)))
            or (
                full_id
                and (
                    session_name == full_id
                    or session_name.startswith(full_id[:8])
                    or full_id.startswith(session_name)
                )
            )
            or (chat_id and sha and (chat_id.startswith(sha) or sha.startswith(chat_id[:8])))
            or (chat_id and full_id and (full_id.startswith(chat_id) or chat_id.startswith(full_id[:8])))
        )
        transcript_mtime = float(tel.get("mtime") or 0.0) if matched else 0.0
        if transcript_mtime > 0:
            conv.append(transcript_mtime)
    except Exception:
        transcript_mtime = 0.0

    mt = _file_mtime(_session_meta_dir() / f"{session_name}.turn_stamp")
    if mt > 0:
        conv.append(mt)
    meta_path = _session_meta_dir() / f"{session_name}.json"
    if meta_path.is_file():
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                start = float(data.get("start_time") or 0.0)
                if start > 0:
                    conv.append(start)
        except Exception:
            pass
    try:
        from router.process import load_session_metadata
        cmeta = load_session_metadata(session_name) or {}
        cstart = float(cmeta.get("start_time") or 0.0)
        if cstart > 0:
            conv.append(cstart)
    except Exception:
        pass
    if conv:
        return max(conv)

    fallback: List[float] = []
    exit_mtime = _file_mtime(_session_meta_dir() / f"{session_name}.exit")
    if exit_mtime <= 0:
        try:
            from router.process import get_exit_path
            exit_mtime = _file_mtime(get_exit_path(session_name))
        except Exception:
            exit_mtime = 0.0
    if exit_mtime > 0:
        fallback.append(exit_mtime)
    json_mtime = _file_mtime(meta_path)
    if json_mtime <= 0:
        try:
            from router.process import get_metadata_path
            json_mtime = _file_mtime(get_metadata_path(session_name))
        except Exception:
            json_mtime = 0.0
    if json_mtime > 0:
        fallback.append(json_mtime)
    try:
        from router.process import get_log_path

        log_mtime = _file_mtime(get_log_path(session_name))
        if log_mtime > 0:
            fallback.append(log_mtime)
    except Exception:
        pass
    if fallback:
        return max(fallback)
    topic_mtime = _file_mtime(_topic_path(session_name))
    if exit_mtime > 0 and topic_mtime > 0:
        return min(topic_mtime, exit_mtime)
    return topic_mtime


def clamp_stale_topic_timestamps(session_name: str, rec: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """If registry stamps are newer than filesystem activity, pull them back to real mtime."""
    if rec is None:
        rec = get_topic_record(session_name)
    if not isinstance(rec, dict) or not session_name:
        return dict(rec) if isinstance(rec, dict) else {}
    rec = dict(rec)
    activity = session_last_activity_ts(session_name)
    if activity <= 0:
        return rec
    fields: Dict[str, Any] = {}
    for key in ("last_active_at", "closed_at"):
        raw = rec.get(key)
        if raw is None or raw == "":
            continue
        try:
            val = float(raw)
        except (TypeError, ValueError):
            continue
        if val > activity + 60.0:
            fields[key] = activity
            rec[key] = activity
    if fields:
        upsert_topic_record(session_name, **fields)
    return rec


def load_topics_registry() -> Dict[str, Any]:
    path = _topics_registry_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            topics = data.get("topics")
            if not isinstance(topics, dict):
                data["topics"] = {}
            return data
    except Exception:
        pass
    return {"topics": {}}


def save_topics_registry(data: Dict[str, Any]) -> None:
    path = _topics_registry_path()
    payload = data if isinstance(data, dict) else {"topics": {}}
    if not isinstance(payload.get("topics"), dict):
        payload["topics"] = {}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


def get_topic_record(session_name: str) -> Optional[Dict[str, Any]]:
    if not session_name:
        return None
    rec = (load_topics_registry().get("topics") or {}).get(session_name)
    return dict(rec) if isinstance(rec, dict) else None


def upsert_topic_record(session_name: str, **fields: Any) -> Dict[str, Any]:
    if not session_name:
        return {}
    data = load_topics_registry()
    topics = data.setdefault("topics", {})
    rec = topics.get(session_name)
    now = time.time()
    if not isinstance(rec, dict):
        rec = {
            "session": session_name,
            "thread_id": 0,
            "sha": "",
            "full_id": "",
            "state": "working",
            "exit_code": None,
            "keep": False,
            "created_at": now,
            "last_active_at": now,
            "closed_at": None,
        }
    rec.update(fields)
    rec["session"] = session_name
    topics[session_name] = rec
    save_topics_registry(data)
    return dict(rec)


def _sync_tg_topic_file(session_name: str, thread_id: int) -> None:
    if not session_name or not thread_id:
        return
    tpath = _topic_path(session_name)
    try:
        tpath.parent.mkdir(parents=True, exist_ok=True)
        tpath.write_text(f"{int(thread_id)}\n", encoding="utf-8")
    except Exception:
        pass


def _ensure_topic_registry(session_name: str, thread_id: int, **extra: Any) -> None:
    if not session_name or not thread_id:
        return
    rec = get_topic_record(session_name)
    fields: Dict[str, Any] = {"thread_id": int(thread_id)}
    if rec is None:
        fields["state"] = extra.get("state") or "working"
        fields["created_at"] = time.time()
        fields["last_active_at"] = time.time()
    elif int(rec.get("thread_id") or 0) != int(thread_id):
        fields["thread_id"] = int(thread_id)
    fields.update(extra)
    upsert_topic_record(session_name, **fields)


def _aliases_for_thread(thread_id: int) -> List[str]:
    names: List[str] = []
    try:
        tid = int(thread_id)
    except (TypeError, ValueError):
        return names
    if tid <= 0:
        return names
    meta = _session_meta_dir()
    if meta.is_dir():
        for p in meta.glob("*.tg_topic"):
            try:
                if int(p.read_text(encoding="utf-8").strip()) == tid:
                    names.append(p.name[: -len(".tg_topic")])
            except Exception:
                continue
    for name, rec in (load_topics_registry().get("topics") or {}).items():
        if not isinstance(rec, dict):
            continue
        try:
            if int(rec.get("thread_id") or 0) == tid:
                names.append(str(rec.get("session") or name))
        except (TypeError, ValueError):
            continue
    seen: set[str] = set()
    out: List[str] = []
    for n in names:
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return out


def _user_prompt_hash(text: str) -> str:
    norm = re.sub(r"\s+", " ", (text or "").strip())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def _outbox_path(session_name: str) -> Path:
    return _session_meta_dir() / f"{session_name}.outbox"


_OUTBOX_CACHE: Dict[str, set] = {}


def bubble_fingerprint(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


def outbox_has(session: str, event_id: str) -> bool:
    """True when this (session, event_id) was already delivered."""
    if not session or not event_id:
        return False
    path = _outbox_path(session)
    key = str(path)
    ids = _OUTBOX_CACHE.get(key)
    if ids is None:
        ids = set()
        try:
            if path.is_file():
                for line in path.read_text(encoding="utf-8").splitlines():
                    item = line.strip()
                    if item:
                        ids.add(item)
        except Exception:
            pass
        _OUTBOX_CACHE[key] = ids
    if event_id in ids:
        return True
    parts = event_id.split(":")
    if len(parts) >= 4 and parts[0] in ("ready", "pretool", "draft"):
        ev_sha = parts[1]
        suffix = ":" + ":".join(parts[2:])
        prefix = parts[0] + ":"
        for existing in ids:
            if existing.startswith(prefix) and existing.endswith(suffix):
                ex_parts = existing.split(":")
                ex_sha = ex_parts[1] if len(ex_parts) >= 4 else ""
                if ev_sha in ("", "-", "None") or ex_sha in ("", "-", "None"):
                    return True
    return False


def outbox_record(session: str, event_id: str) -> None:
    """Append event_id after a successful send. No-op if already recorded."""
    if not session or not event_id:
        return
    if outbox_has(session, event_id):
        return
    path = _outbox_path(session)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fp:
            fp.write(event_id + "\n")
        _OUTBOX_CACHE.setdefault(str(path), set()).add(event_id)
    except Exception:
        pass


def ready_outbox_id(telemetry: Dict[str, Any]) -> str:
    tel = telemetry or {}
    sha = str(tel.get("sha") or "")
    user_turns = tel.get("user_turns") or 0
    bubbles = tel.get("turn_bubbles")
    if isinstance(bubbles, list) and bubbles:
        final = str(bubbles[-1] or "")
    else:
        final = str(tel.get("last_msg") or "")
    return f"ready:{sha}:{user_turns}:{bubble_fingerprint(final.strip())}"


def dedicated_topic_id(session_name: str) -> Optional[int]:
    """Return the per-session Forum Topic id written to *.tg_topic, if any."""
    if not session_name:
        return None
    tpath = _topic_path(session_name)
    if tpath.is_file():
        try:
            val = int(tpath.read_text(encoding="utf-8").strip())
        except Exception:
            val = 0
        if val > 0:
            _ensure_topic_registry(session_name, val)
            return val
    rec = get_topic_record(session_name)
    if rec and rec.get("state") != "purged":
        try:
            val = int(rec.get("thread_id") or 0)
        except (TypeError, ValueError):
            val = 0
        if val > 0:
            _sync_tg_topic_file(session_name, val)
            return val
    return None


def _is_dedicated_topic(session_name: str, thread_id: Any) -> bool:
    if thread_id is None or thread_id == "":
        return False
    stored = dedicated_topic_id(session_name)
    if stored is None:
        return False
    try:
        return int(thread_id) == stored
    except (TypeError, ValueError):
        return False


def _prompts_match(a: str, b: str) -> bool:
    na = re.sub(r"\s+", " ", (a or "").strip())
    nb = re.sub(r"\s+", " ", (b or "").strip())
    if not na or not nb:
        return False
    if na == nb:
        return True
    return len(na) > 40 and len(nb) > 40 and (na in nb or nb in na)


def remember_user_prompt(session_name: str, user_text: str) -> bool:
    """Record that this prompt is already in Telegram (sent by us, or typed there)."""
    clean_u = (user_text or "").strip()
    if not session_name or not clean_u:
        return False
    ustamp = _user_stamp_path(session_name)
    try:
        ustamp.parent.mkdir(parents=True, exist_ok=True)
        ustamp.write_text(_user_prompt_hash(clean_u) + "\n", encoding="utf-8")
        return True
    except Exception:
        return False


def launch_prompt_already_mirrored(session_name: str) -> bool:
    """True when this session already posted its VPS launch prompt."""
    if not session_name:
        return False
    try:
        return _user_stamp_path(session_name).is_file()
    except Exception:
        return False


def _user_turn_claim_path(session_name: str, user_text: str) -> Path:
    return _session_meta_dir() / f"{session_name}.user_turn.{_user_prompt_hash(user_text)}"


def claim_user_prompt(session_name: str, user_text: str) -> bool:
    """Atomically claim a VPS prompt so spawn and fleet cannot both post it."""
    clean_u = (user_text or "").strip()
    if not session_name or not clean_u:
        return False
    if _user_prompt_recorded(session_name, clean_u):
        return False
    marker = _user_turn_claim_path(session_name, clean_u)
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(marker), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        os.write(fd, b"1\n")
        os.close(fd)
    except FileExistsError:
        return False
    except Exception:
        return False
    remember_user_prompt(session_name, clean_u)
    return True


def release_user_prompt(session_name: str, user_text: str) -> None:
    """Drop a failed claim so a later tick can post the same VPS prompt."""
    clean_u = (user_text or "").strip()
    if not session_name or not clean_u:
        return
    try:
        _user_turn_claim_path(session_name, clean_u).unlink()
    except Exception:
        pass
    ustamp = _user_stamp_path(session_name)
    try:
        if ustamp.is_file() and ustamp.read_text(encoding="utf-8").strip() == _user_prompt_hash(clean_u):
            ustamp.unlink()
    except Exception:
        pass


def _user_prompt_recorded(session_name: str, user_text: str) -> bool:
    clean_u = (user_text or "").strip()
    if not clean_u:
        return True
    if launch_prompt_already_mirrored(session_name):
        ustamp = _user_stamp_path(session_name)
        try:
            stored = ustamp.read_text(encoding="utf-8").strip()
        except Exception:
            stored = ""
        if stored == _user_prompt_hash(clean_u):
            return True
        # Different later VPS turn — fall through to hash marker.
    try:
        return _user_turn_claim_path(session_name, clean_u).is_file()
    except Exception:
        return False


def _turn_fingerprint(telemetry: Dict[str, Any]) -> str:
    sha = str(telemetry.get("sha") or "")
    last_msg = str(telemetry.get("last_msg") or "")
    if last_msg:
        msg_part = hashlib.sha256(last_msg.encode("utf-8")).hexdigest()[:16]
    else:
        msg_part = ""
    try:
        user_turns = int(telemetry.get("user_turns") or 0)
    except (TypeError, ValueError):
        user_turns = 0
    if user_turns > 0:
        blob = f"{sha}|u{user_turns}|{msg_part}"
    else:
        blob = f"{sha}|{msg_part}"
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def turn_already_notified(session_name: str, telemetry: Dict[str, Any]) -> bool:
    """True when this answer was already sent as Ready (survives fleet restart)."""
    try:
        stamp = _turn_stamp_path(session_name)
        if not stamp.is_file():
            return False
        return stamp.read_text(encoding="utf-8").strip() == _turn_fingerprint(telemetry or {})
    except Exception:
        return False


def _excerpt(text: str, limit: int = 3400) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    if len(raw) <= limit:
        return raw
    if limit >= 1000:
        head_len = 450
        tail_len = limit - head_len - 40
        head = raw[:head_len].rstrip()
        tail = raw[-tail_len:].lstrip()
        return f"{head}\n\n… [middle truncated] …\n\n{tail}"
    return "…" + raw[-(limit - 1) :].lstrip()


def _utf16_len(text: str) -> int:
    """Telegram message limits are counted in UTF-16 code units, not Python chars."""
    return len((text or "").encode("utf-16-le")) // 2


def _split_utf16(text: str, max_chars: int) -> List[str]:
    parts: List[str] = []
    buf: List[str] = []
    n = 0
    for ch in text:
        cl = 1 if ord(ch) <= 0xFFFF else 2
        if n + cl > max_chars and buf:
            parts.append("".join(buf))
            buf = [ch]
            n = cl
        else:
            buf.append(ch)
            n += cl
    if buf:
        parts.append("".join(buf))
    return parts or [""]


def _chunk_text(text: str, max_chars: int = 3600) -> List[str]:
    """Split long text on line boundaries so full tables/logs arrive intact across 1-3 messages."""
    raw = (text or "").strip()
    if not raw:
        return [""]
    if _utf16_len(raw) <= max_chars:
        return [raw]
    chunks: List[str] = []
    current: List[str] = []
    cur_len = 0
    for line in raw.splitlines():
        line_len = _utf16_len(line)
        if line_len > max_chars:
            if current:
                chunks.append("\n".join(current))
                current = []
                cur_len = 0
            chunks.extend(_split_utf16(line, max_chars))
            continue
        # +1 for the newline that join() will reinsert
        if current and cur_len + 1 + line_len > max_chars:
            chunks.append("\n".join(current))
            current = [line]
            cur_len = line_len
        else:
            if current:
                cur_len += 1 + line_len
            else:
                cur_len = line_len
            current.append(line)
    if current:
        chunks.append("\n".join(current))
    # Cap at 4 chunks max so runaway logs don't flood Telegram
    if len(chunks) > 4:
        return chunks[:1] + ["… [middle chunks omitted] …"] + chunks[-2:]
    return chunks


def _notify_fail(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {msg}\n"
    env = (os.environ.get("ATOOLS_LOG_DIR") or "").strip()
    path = Path(env) / "arouter-fleet.log" if env else (Path.home() / ".atools" / "logs" / "arouter-fleet.log")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fp:
            fp.write(line)
    except Exception:
        pass


TOPIC_LEDGER_PATH = Path("/var/log/atools/telegram_topics_ledger.jsonl")


def _is_pytest_running() -> bool:
    return bool(os.environ.get("PYTEST_CURRENT_TEST") or "pytest" in sys.modules)


def _append_topic_ledger(
    event: str,
    chat_id: str,
    thread_id: int,
    session_name: str,
    title: str = "",
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    """Append-only host ledger of every real Telegram Forum Topic created/deleted."""
    custom_ledger = os.environ.get("ATOOLS_TOPIC_LEDGER_PATH")
    if _is_pytest_running() and not custom_ledger:
        return
    ledger_file = Path(custom_ledger or TOPIC_LEDGER_PATH)
    sha = ""
    full_id = ""
    canonical_id = ""
    meta_path = ""
    router_cfg_snapshot: Dict[str, Any] = {}
    try:
        from router.process import load_session_metadata
        meta = load_session_metadata(session_name) if session_name else {}
        if not isinstance(meta, dict):
            meta = {}
        sroot = _session_meta_dir()
        cdirs = [d for d in sroot.iterdir() if d.is_dir() and (d.name == session_name or d.name.startswith(session_name + "-"))] if sroot.is_dir() and session_name else []
        if not cdirs and session_name:
            try:
                from router.process import _find_canonical_dirs_by_label
                cdirs = [d for d in _find_canonical_dirs_by_label(session_name) if d.is_dir()]
            except Exception:
                pass
        if cdirs:
            cdirs.sort(key=lambda x: x.stat().st_mtime)
            canonical_id = cdirs[-1].name
            mfile = cdirs[-1] / "meta.json"
            meta_path = str(mfile)
            if not meta and mfile.is_file():
                try:
                    loaded = json.loads(mfile.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        meta = loaded
                except Exception:
                    pass
        full_id = str(meta.get("id") or meta.get("chat_id") or meta.get("goose_session_id") or canonical_id or "")
        if not meta_path and full_id and (sroot / full_id / "meta.json").is_file():
            meta_path = str(sroot / full_id / "meta.json")
            if not canonical_id:
                canonical_id = full_id
        suffix_sha = canonical_id[len(session_name) + 1:] if (canonical_id and session_name and canonical_id.startswith(session_name + "-")) else ""
        sha = str(meta.get("sha") or suffix_sha or (full_id[:8] if full_id else ""))
        from router.config import load_tier_config
        tcfg = load_tier_config()
        router_cfg_snapshot = {
            "config_path": str(os.environ.get("ATOOLS_CONFIG") or ROUTER_CONFIG_PATH),
            "engine": str(meta.get("engine") or tcfg.get("default_engine") or "cursor"),
            "tier": str(meta.get("tier") or ""),
            "model": str(meta.get("model") or ""),
            "watchdog_timeout": str(meta.get("watchdog_timeout") or ""),
            "tiers": {k: tcfg.get(k) for k in ("cheap", "balanced", "smart") if k in tcfg},
        }
    except Exception:
        pass
    record: Dict[str, Any] = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "epoch": round(time.time(), 3),
        "event": event,
        "chat_id": str(chat_id),
        "thread_id": int(thread_id),
        "session": str(session_name),
        "canonical_id": canonical_id or full_id or str(session_name),
        "sha": sha,
        "full_id": full_id,
        "meta_path": meta_path,
        "router_config": router_cfg_snapshot,
        "title": str(title),
        "pid": os.getpid(),
        "session_dir": str(_session_meta_dir()),
    }
    if extra:
        record.update(extra)
    try:
        ledger_file.parent.mkdir(parents=True, exist_ok=True)
        with ledger_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=False) + "\n")
            fh.flush()
    except Exception:
        pass


def cross_check_ledger_sessions(chat_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Cross-check unclosed ledger topics against canonical /var/log/atools/sessions and registry."""
    unclosed = load_unclosed_ledger_topics(chat_id=chat_id)
    reg_topics = (load_topics_registry().get("topics") or {})
    live_tmux: Set[str] = set()
    try:
        from router.process import list_active_tmux_sessions
        live_tmux = set(list_active_tmux_sessions())
    except Exception:
        pass

    sroot = _session_meta_dir()
    report: List[Dict[str, Any]] = []
    for tid, rec in sorted(unclosed.items()):
        sess = str(rec.get("session") or "")
        cid = str(rec.get("canonical_id") or "")
        cdirs = [d for d in sroot.iterdir() if d.is_dir() and (d.name == sess or d.name.startswith(sess + "-") or (cid and d.name == cid))] if sroot.is_dir() and (sess or cid) else []
        if not cdirs and sess:
            try:
                from router.process import _find_canonical_dirs_by_label
                cdirs = [d for d in _find_canonical_dirs_by_label(sess) if d.is_dir()]
            except Exception:
                pass
        if cdirs:
            cdirs.sort(key=lambda x: x.stat().st_mtime)
            if not cid:
                cid = cdirs[-1].name
        mpath_str = str(rec.get("meta_path") or "")
        has_meta = bool((cdirs and (cdirs[-1] / "meta.json").is_file()) or (cid and (sroot / cid / "meta.json").is_file()) or (mpath_str and Path(mpath_str).is_file()))
        in_reg = sess in reg_topics
        is_live = sess in live_tmux
        status = "BOUND_LIVE" if is_live else ("BOUND_EXITED" if (has_meta or in_reg) else "ORPHANED_NO_SESSION")
        rcfg = rec.get("router_config") if isinstance(rec.get("router_config"), dict) else {}
        report.append({
            "thread_id": tid,
            "session": sess,
            "canonical_id": cid or "-",
            "sha": str(rec.get("sha") or "-"),
            "engine": str(rcfg.get("engine") or "-"),
            "tier": str(rcfg.get("tier") or "-"),
            "model": str(rcfg.get("model") or "-"),
            "router_config": rcfg,
            "in_registry": in_reg,
            "has_canonical_meta": has_meta,
            "status": status,
            "created": str(rec.get("ts") or ""),
        })
    return report


def load_unclosed_ledger_topics(chat_id: Optional[str] = None) -> Dict[int, Dict[str, Any]]:
    """Return {thread_id: latest_created_record} for topics not yet confirmed deleted in the ledger."""
    ledger_file = Path(os.environ.get("ATOOLS_TOPIC_LEDGER_PATH") or TOPIC_LEDGER_PATH)
    active: Dict[int, Dict[str, Any]] = {}
    if not ledger_file.is_file():
        return active
    try:
        for line in ledger_file.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if not isinstance(rec, dict):
                continue
            if chat_id and str(rec.get("chat_id") or "") != str(chat_id):
                continue
            tid = int(rec.get("thread_id") or 0)
            if tid <= 1:
                continue
            ev = str(rec.get("event") or "")
            if ev == "created":
                active[tid] = rec
            elif ev in ("deleted", "invalid"):
                active.pop(tid, None)
    except Exception:
        pass
    return active


def delete_all_forum_topics(
    include_kept: bool = True,
    pace_seconds: float = 0.65,
    cfg: Optional[Dict[str, Any]] = None,
) -> List[int]:
    """Delete ALL known forum topics across registry, *.tg_topic files, and permanent ledger at a client-safe pace."""
    if cfg is None:
        cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    if not token or not chat_id:
        return []

    # 1. Gather all known (thread_id -> session_name) from registry, *.tg_topic, and ledger
    tid_to_sess: Dict[int, str] = {}
    reg = load_topics_registry()
    topics = reg.get("topics") if isinstance(reg.get("topics"), dict) else {}
    keep_sessions: Set[str] = set()
    for name, rec in list(topics.items()):
        if not isinstance(rec, dict):
            continue
        sess = str(rec.get("session") or name)
        if not include_kept and rec.get("keep"):
            keep_sessions.add(sess)
            continue
        try:
            from router.process import list_active_tmux_sessions
            if sess in list_active_tmux_sessions():
                keep_sessions.add(sess)
                continue
        except Exception:
            pass
        try:
            tid = int(rec.get("thread_id") or 0)
        except (TypeError, ValueError):
            tid = 0
        if tid > 1:
            tid_to_sess[tid] = sess

    meta = _session_meta_dir()
    if meta.is_dir():
        for p in meta.glob("*.tg_topic"):
            sess = p.name[: -len(".tg_topic")]
            if not include_kept and sess in keep_sessions:
                continue
            try:
                tid = int(p.read_text(encoding="utf-8").strip())
            except Exception:
                tid = 0
            if tid > 1:
                tid_to_sess.setdefault(tid, sess)

    for tid, lrec in load_unclosed_ledger_topics(chat_id=chat_id).items():
        sess = str(lrec.get("session") or "")
        if not include_kept and sess in keep_sessions:
            continue
        if tid > 1:
            tid_to_sess.setdefault(tid, sess)

    url = f"https://api.telegram.org/bot{token}/deleteForumTopic"
    headers = {"Content-Type": "application/json; charset=utf-8"}
    deleted_tids: List[int] = []

    for tid in sorted(tid_to_sess.keys(), reverse=True):
        sess = tid_to_sess[tid]
        payload = json.dumps({"chat_id": chat_id, "message_thread_id": tid}).encode("utf-8")
        for attempt in range(3):
            try:
                _post(url, payload, headers, timeout=8.0)
                _append_topic_ledger("deleted", str(chat_id), tid, sess, extra={"reason": "delete_all_topics"})
                deleted_tids.append(tid)
                if pace_seconds > 0:
                    time.sleep(pace_seconds)
                break
            except urllib.error.HTTPError as exc:
                body = ""
                try:
                    body = exc.read().decode("utf-8", "replace")
                except Exception:
                    pass
                if exc.code == 429:
                    try:
                        wait_s = float(json.loads(body).get("parameters", {}).get("retry_after", 5))
                    except Exception:
                        wait_s = 5.0
                    time.sleep(wait_s + 0.5)
                    continue
                if "TOPIC_ID_INVALID" in body or "TOPIC_DELETED" in body:
                    _append_topic_ledger("invalid", str(chat_id), tid, sess, extra={"reason": "already_gone"})
                break
            except urllib.error.URLError as exc:
                reason = str(getattr(exc, "reason", "") or exc)
                if "TOPIC_ID_INVALID" in reason or "TOPIC_DELETED" in reason:
                    _append_topic_ledger("invalid", str(chat_id), tid, sess, extra={"reason": "already_gone"})
                break
            except Exception:
                break

        # Clean local *.tg_topic & mark purged in registry
        for alias in _aliases_for_thread(tid) + ([sess] if sess else []):
            if not alias:
                continue
            try:
                _topic_path(alias).unlink(missing_ok=True)
            except Exception:
                pass
            upsert_topic_record(alias, thread_id=tid, state="purged")

    return deleted_tids


def purge_unclosed_ledger_topics(
    keep_sessions: Optional[Set[str]] = None,
    pace_seconds: float = 0.6,
    cfg: Optional[Dict[str, Any]] = None,
) -> List[int]:
    """Delete all unclosed topics tracked in the permanent ledger at a client-safe pace."""
    if cfg is None:
        cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    if not token or not chat_id:
        return []
    keep = set(keep_sessions or set())
    unclosed = load_unclosed_ledger_topics(chat_id=chat_id)
    purged: List[int] = []
    url = f"https://api.telegram.org/bot{token}/deleteForumTopic"
    headers = {"Content-Type": "application/json; charset=utf-8"}
    for tid in sorted(unclosed.keys(), reverse=True):
        rec = unclosed[tid]
        sess = str(rec.get("session") or "")
        if sess and sess in keep:
            continue
        payload = json.dumps({"chat_id": chat_id, "message_thread_id": tid}).encode("utf-8")
        try:
            _post(url, payload, headers, timeout=8.0)
            _append_topic_ledger("deleted", chat_id, tid, sess, extra={"reason": "ledger_purge"})
            purged.append(tid)
            if pace_seconds > 0:
                time.sleep(pace_seconds)
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", "replace")
            except Exception:
                pass
            if "TOPIC_ID_INVALID" in body or "TOPIC_DELETED" in body:
                _append_topic_ledger("invalid", chat_id, tid, sess, extra={"reason": "already_gone"})
        except urllib.error.URLError as exc:
            reason = str(getattr(exc, "reason", "") or exc)
            if "TOPIC_ID_INVALID" in reason or "TOPIC_DELETED" in reason:
                _append_topic_ledger("invalid", chat_id, tid, sess, extra={"reason": "already_gone"})
        except Exception:
            pass
    return purged


def _post(url: str, body: bytes, headers: Dict[str, str], timeout: float = 8.0) -> bytes:
    if "api.telegram.org" in url and _is_pytest_running():
        if os.environ.get("ATOOLS_ALLOW_LIVE_TG_IN_PYTEST") != "1":
            raise urllib.error.URLError("Live api.telegram.org calls are blocked under pytest")
    req = urllib.request.Request(url, data=body, method="POST")
    for k, v in headers.items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except Exception:
        return raw
    if isinstance(data, dict) and data.get("ok") is False:
        desc = str(data.get("description") or "telegram ok=false")
        raise urllib.error.URLError(desc)
    return raw


def _telegram_message_id(raw: bytes) -> Optional[int]:
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
        mid = (data.get("result") or {}).get("message_id")
        return int(mid) if mid else None
    except Exception:
        return None


def edit_telegram_reply_markup(
    message_id: int,
    keyboard: Optional[List[List[Dict[str, str]]]] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        mid = 0
    if mid <= 0:
        return False
    if cfg is None:
        cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/editMessageReplyMarkup"
    payload: Dict[str, Any] = {"chat_id": chat_id, "message_id": mid}
    if keyboard:
        payload["reply_markup"] = {"inline_keyboard": keyboard}
    try:
        _post(
            url,
            json.dumps(payload).encode("utf-8"),
            {"Content-Type": "application/json; charset=utf-8"},
            timeout=5.0,
        )
        return True
    except Exception:
        return False


def delete_telegram_message(message_id: int, cfg: Optional[Dict[str, Any]] = None) -> bool:
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        return False
    if mid <= 0:
        return False
    if cfg is None:
        cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/deleteMessage"
    payload = {"chat_id": chat_id, "message_id": mid}
    try:
        _post(url, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json; charset=utf-8"}, timeout=5.0)
        return True
    except Exception:
        return False


_MAX_TOPIC_MSG_IDS = 4000
_MAX_TG_ATTACH_BYTES = 49 * 1024 * 1024
_MAX_TG_ATTACH_COUNT = 8
_MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
_BACKTICK_RE = re.compile(r"`([^`]+)`")
_ABS_PATH_RE = re.compile(r"(/(?:[^\s`'\"<>]+)+)")


def _topic_msgs_path(session_name: str) -> Path:
    return _session_meta_dir() / f"{session_name}.tg_msgs"


def load_topic_message_records(session_name: str) -> List[Dict[str, int]]:
    if not session_name:
        return []
    try:
        data = json.loads(_topic_msgs_path(session_name).read_text(encoding="utf-8"))
    except Exception:
        return []
    rows: List[Any]
    if isinstance(data, dict) and isinstance(data.get("messages"), list):
        rows = data["messages"]
    elif isinstance(data, dict) and isinstance(data.get("ids"), list):
        threads = data.get("threads") if isinstance(data.get("threads"), dict) else {}
        rows = [{"id": item, "thread": threads.get(str(item), 0)} for item in data["ids"]]
    elif isinstance(data, list):
        rows = data
    else:
        return []
    out: List[Dict[str, int]] = []
    seen: Set[int] = set()
    for item in rows:
        if isinstance(item, dict):
            try:
                mid = int(item.get("id") or 0)
                thread = int(item.get("thread") or 0)
            except (TypeError, ValueError):
                continue
        else:
            try:
                mid = int(item)
            except (TypeError, ValueError):
                continue
            thread = 0
        if mid > 0 and mid not in seen:
            seen.add(mid)
            out.append({"id": mid, "thread": thread if thread > 0 else 0})
    return out


def load_topic_message_ids(session_name: str) -> List[int]:
    return [row["id"] for row in load_topic_message_records(session_name)]


def save_topic_message_records(session_name: str, rows: List[Dict[str, int]]) -> None:
    if not session_name:
        return
    uniq: List[Dict[str, int]] = []
    seen: Set[int] = set()
    for item in rows or []:
        try:
            mid = int(item.get("id") or 0)
            thread = int(item.get("thread") or 0)
        except (TypeError, ValueError, AttributeError):
            continue
        if mid > 0 and mid not in seen:
            seen.add(mid)
            uniq.append({"id": mid, "thread": thread if thread > 0 else 0})
    if len(uniq) > _MAX_TOPIC_MSG_IDS:
        uniq = uniq[-_MAX_TOPIC_MSG_IDS:]
    try:
        path = _topic_msgs_path(session_name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"messages": uniq}) + "\n", encoding="utf-8")
    except Exception:
        pass


def save_topic_message_ids(session_name: str, ids: List[int]) -> None:
    existing = {row["id"]: row.get("thread", 0) for row in load_topic_message_records(session_name)}
    rows = [{"id": int(mid), "thread": int(existing.get(int(mid), 0) or 0)} for mid in ids]
    save_topic_message_records(session_name, rows)


def remember_topic_message(
    session_name: str,
    message_id: int,
    thread_id: Optional[int] = None,
) -> None:
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        return
    if not session_name or mid <= 0:
        return
    thread = 0
    if thread_id is not None:
        try:
            thread = int(thread_id)
        except (TypeError, ValueError):
            thread = 0
        if thread < 0:
            thread = 0
    rows = load_topic_message_records(session_name)
    for row in rows:
        if row["id"] == mid:
            if thread_id is not None:
                row["thread"] = thread
                save_topic_message_records(session_name, rows)
            return
    rows.append({"id": mid, "thread": thread})
    save_topic_message_records(session_name, rows)


def delete_telegram_messages(
    message_ids: List[int],
    cfg: Optional[Dict[str, Any]] = None,
) -> int:
    """Batch-delete Telegram messages; returns how many deletes succeeded."""
    cleaned: List[int] = []
    seen: Set[int] = set()
    for item in message_ids or []:
        try:
            mid = int(item)
        except (TypeError, ValueError):
            continue
        if mid > 0 and mid not in seen:
            seen.add(mid)
            cleaned.append(mid)
    if not cleaned:
        return 0
    if cfg is None:
        cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    if not token or not chat_id:
        return 0
    deleted = 0
    headers = {"Content-Type": "application/json; charset=utf-8"}
    for i in range(0, len(cleaned), 100):
        chunk = cleaned[i : i + 100]
        url = f"https://api.telegram.org/bot{token}/deleteMessages"
        payload = {"chat_id": chat_id, "message_ids": chunk}
        try:
            _post(url, json.dumps(payload).encode("utf-8"), headers, timeout=8.0)
            deleted += len(chunk)
            continue
        except Exception:
            pass
        for mid in chunk:
            if delete_telegram_message(mid, cfg=cfg):
                deleted += 1
    return deleted


def _topic_owned_message_ids() -> Set[int]:
    owned: Set[int] = set()
    meta = _session_meta_dir()
    names: Set[str] = set()
    if meta.is_dir():
        for path in meta.glob("*.tg_msgs"):
            name = path.name[: -len(".tg_msgs")]
            if name and name not in ("arouter-fleet", "notify-test", "fleet"):
                names.add(name)
    for name in names:
        try:
            skip = int(dedicated_topic_id(name) or 0)
        except (TypeError, ValueError):
            skip = 0
        if skip > 0:
            owned.add(skip)
        for row in load_topic_message_records(name):
            owned.add(int(row["id"]))
    return owned


def clear_forum_topic_messages(
    session_name: str,
    extra_ids: Optional[List[int]] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> int:
    """Delete tracked messages in a Forum Topic tab; keep the topic itself."""
    if not session_name:
        return 0
    if cfg is None:
        cfg = _load_notify_cfg()
    extras: List[int] = []
    for extra in extra_ids or []:
        try:
            mid = int(extra)
        except (TypeError, ValueError):
            continue
        if mid > 0:
            extras.append(mid)
    general = session_name in ("arouter-fleet", "notify-test", "fleet")
    if general:
        skip_owned = _topic_owned_message_ids()
        wipe: List[int] = []
        seen: Set[int] = set()
        for row in load_topic_message_records(session_name):
            mid = int(row["id"])
            thread = int(row.get("thread") or 0)
            if mid in skip_owned or thread > 1:
                continue
            if mid not in seen:
                seen.add(mid)
                wipe.append(mid)
        for row in _load_ephemeral_messages():
            try:
                mid = int(row.get("id") or 0)
            except (TypeError, ValueError):
                continue
            if mid > 0 and mid not in skip_owned and mid not in seen:
                seen.add(mid)
                wipe.append(mid)
        for mid in extras:
            if mid not in skip_owned and mid not in seen:
                seen.add(mid)
                wipe.append(mid)
        deleted = delete_telegram_messages(wipe, cfg=cfg)
        remaining = [row for row in load_topic_message_records(session_name) if row["id"] not in seen]
        save_topic_message_records(session_name, remaining)
        if deleted:
            keep_eph = []
            wiped = set(wipe)
            for row in _load_ephemeral_messages():
                if int(row.get("id") or 0) not in wiped:
                    keep_eph.append(row)
            _save_ephemeral_messages(keep_eph)
        return deleted
    skip = 0
    try:
        skip = int(dedicated_topic_id(session_name) or 0)
    except (TypeError, ValueError):
        skip = 0
    recs = load_topic_message_records(session_name)
    have = {row["id"] for row in recs}
    for mid in extras:
        if mid not in have:
            recs.append({"id": mid, "thread": skip})
            have.add(mid)
    wipe = [row["id"] for row in recs if row["id"] != skip]
    deleted = delete_telegram_messages(wipe, cfg=cfg)
    wiped = set(wipe) if deleted >= len(wipe) else set()
    remaining = [row for row in recs if row["id"] not in wiped]
    save_topic_message_records(session_name, remaining)
    return deleted


def _tg_attach_path(session_name: str) -> Path:
    return _session_meta_dir() / f"{session_name}.tg_attach"


def _session_cwd(session_name: str) -> str:
    try:
        from router.process import load_session_metadata
        cmeta = load_session_metadata(session_name) or {}
        ccwd = str(cmeta.get("cwd") or "").strip()
        if ccwd and os.path.isdir(ccwd):
            return ccwd
    except Exception:
        pass
    meta = _session_meta_dir() / f"{session_name}.json"
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
        cwd = str((data or {}).get("cwd") or "").strip()
        if cwd and os.path.isdir(cwd):
            return cwd
    except Exception:
        pass
    return os.getcwd()


def _safe_attach_file(path: Path) -> Optional[Path]:
    try:
        resolved = path.expanduser().resolve()
    except Exception:
        return None
    if not resolved.is_file() or resolved.is_symlink():
        try:
            if not resolved.is_file():
                return None
        except Exception:
            return None
    parts = {p.lower() for p in resolved.parts}
    if parts & {"proc", "sys", "dev"}:
        return None
    try:
        size = resolved.stat().st_size
    except Exception:
        return None
    if size <= 0 or size > _MAX_TG_ATTACH_BYTES:
        return None
    return resolved


def _consume_attach_sidecar(session_name: str) -> List[Path]:
    path = _tg_attach_path(session_name)
    if not path.is_file():
        return []
    try:
        raw = path.read_text(encoding="utf-8")
    except Exception:
        return []
    try:
        path.unlink()
    except Exception:
        pass
    out: List[Path] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        found = _safe_attach_file(Path(line))
        if found:
            out.append(found)
    return out


def extract_attachment_paths(text: str, cwd: Optional[str] = None) -> List[Path]:
    """Local files mentioned in assistant text (markdown, backticks, absolute paths)."""
    blob = str(text or "")
    if not blob.strip():
        return []
    base = Path(cwd) if cwd and os.path.isdir(cwd) else Path.cwd()
    candidates: List[str] = []
    for match in _MD_LINK_RE.finditer(blob):
        candidates.append(match.group(1).strip())
    for match in _BACKTICK_RE.finditer(blob):
        candidates.append(match.group(1).strip())
    for match in _ABS_PATH_RE.finditer(blob):
        candidates.append(match.group(1).strip())
    out: List[Path] = []
    seen: Set[str] = set()
    for raw in candidates:
        token = raw.split()[0] if raw else ""
        if not token or "://" in token or token.startswith("mailto:"):
            continue
        token = token.strip(".,);]\"'")
        path = Path(token)
        if not path.is_absolute():
            path = base / token
        found = _safe_attach_file(path)
        if not found:
            continue
        key = str(found)
        if key in seen:
            continue
        seen.add(key)
        out.append(found)
        if len(out) >= _MAX_TG_ATTACH_COUNT:
            break
    return out


def collect_turn_attachments(session_name: str, text: str) -> List[Path]:
    files = _consume_attach_sidecar(session_name)
    seen = {str(p) for p in files}
    for path in extract_attachment_paths(text, cwd=_session_cwd(session_name)):
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        files.append(path)
        if len(files) >= _MAX_TG_ATTACH_COUNT:
            break
    return files[:_MAX_TG_ATTACH_COUNT]


def _encode_multipart(
    fields: Dict[str, str],
    filename: str,
    data: bytes,
    content_type: str,
    field: str = "document",
) -> Tuple[bytes, str]:
    boundary = f"----atools{os.urandom(8).hex()}"
    chunks: List[bytes] = []
    for name, value in fields.items():
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8")
        )
        chunks.append(str(value).encode("utf-8") + b"\r\n")
    safe_name = filename.replace('"', "_").replace("\r", "_").replace("\n", "_")
    chunks.append(f"--{boundary}\r\n".encode("utf-8"))
    chunks.append(
        (
            f'Content-Disposition: form-data; name="{field}"; filename="{safe_name}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8")
    )
    chunks.append(data)
    chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def send_telegram_document(
    session_name: str,
    path: Path,
    caption: str = "",
    extra: Optional[Dict[str, Any]] = None,
) -> bool:
    cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    if not token or not chat_id:
        return False
    extra = extra or {}
    mode = str(extra.get("mode") or "turn")
    skip_topic = mode in ("system", "ps") or session_name in (
        "arouter-fleet",
        "notify-test",
        "fleet",
    )
    if not skip_topic and not telegram_transmit_allowed(session_name):
        return False
    thread_id = extra.get("message_thread_id")
    if thread_id is None and not skip_topic:
        thread_id = get_or_create_forum_topic(session_name, cfg=cfg)
    if not skip_topic and not thread_id:
        return False
    found = _safe_attach_file(Path(path))
    if not found:
        return False
    try:
        data = found.read_bytes()
    except Exception:
        return False
    ctype = mimetypes.guess_type(found.name)[0] or "application/octet-stream"
    fields: Dict[str, str] = {"chat_id": str(chat_id)}
    if thread_id:
        fields["message_thread_id"] = str(int(thread_id))
    cap = str(caption or found)[:1024]
    if cap:
        fields["caption"] = cap
    body, content_type = _encode_multipart(fields, found.name, data, ctype)
    url = f"https://api.telegram.org/bot{token}/sendDocument"
    try:
        raw = _post(url, body, {"Content-Type": content_type}, timeout=60.0)
    except Exception as exc:
        _notify_fail(f"sendDocument failed session={session_name} err={exc}")
        return False
    mid = _telegram_message_id(raw)
    if mid:
        remember_topic_message(session_name, mid, thread_id=thread_id)
    return True


def send_telegram_documents(
    session_name: str,
    sha: str,
    paths: List[Path],
    extra: Optional[Dict[str, Any]] = None,
) -> int:
    sent = 0
    extra = extra or {}
    for path in paths:
        resolved = _safe_attach_file(Path(path)) or Path(path)
        cap = str(resolved)
        if send_telegram_document(session_name, path, caption=cap, extra=extra):
            sent += 1
    return sent


def _get_bytes(url: str, timeout: float = 20.0) -> bytes:
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def save_inbound_telegram_file(
    file_id: str,
    dest_name: str,
    session_name: str,
    cfg: Optional[Dict[str, Any]] = None,
) -> Optional[Path]:
    """Download a Telegram file into the session inbox; return local path."""
    file_id = str(file_id or "").strip()
    if not file_id:
        return None
    if cfg is None:
        cfg = _load_notify_cfg()
    token, _chat = _telegram_creds(cfg)
    if not token:
        return None
    url = f"https://api.telegram.org/bot{token}/getFile"
    headers = {"Content-Type": "application/json; charset=utf-8"}
    try:
        raw = _post(url, json.dumps({"file_id": file_id}).encode("utf-8"), headers, timeout=12.0)
        data = json.loads(raw.decode("utf-8", errors="replace"))
        file_path = str(((data.get("result") or {}).get("file_path") or "")).strip()
    except Exception:
        return None
    if not file_path:
        return None
    safe = os.path.basename(dest_name or file_path) or "attachment"
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", safe)[:120]
    folder = telegram_inbound_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / safe
        if dest.exists():
            stem, suffix = dest.stem, dest.suffix
            dest = folder / f"{stem}_{session_name or 'general'}_{int(time.time())}{suffix}"
        blob = _get_bytes(f"https://api.telegram.org/file/bot{token}/{file_path}")
        dest.write_bytes(blob)
        return dest.resolve()
    except Exception:
        return None


def telegram_inbound_dir() -> Path:
    env = (os.environ.get("ATOOLS_TG_INBOX") or "").strip()
    if env:
        return Path(env)
    return Path("/home/syncer/Sync/fleet")


def ingest_telegram_media(message: Dict[str, Any], session_name: str) -> str:
    """Persist inbound Telegram files and return text to inject, or empty."""
    if not isinstance(message, dict):
        return ""
    session = session_name or "arouter-fleet"
    items: List[Tuple[str, str]] = []
    doc = message.get("document")
    if isinstance(doc, dict) and doc.get("file_id"):
        items.append((str(doc.get("file_id")), str(doc.get("file_name") or "document")))
    photos = message.get("photo")
    if isinstance(photos, list) and photos:
        best = photos[-1] if isinstance(photos[-1], dict) else {}
        if best.get("file_id"):
            items.append((str(best.get("file_id")), "photo.jpg"))
    for key, default in (
        ("video", "video.mp4"),
        ("audio", "audio"),
        ("voice", "voice.ogg"),
        ("animation", "animation.gif"),
    ):
        blob = message.get(key)
        if isinstance(blob, dict) and blob.get("file_id"):
            items.append((str(blob.get("file_id")), str(blob.get("file_name") or default)))
    if not items:
        return ""
    lines: List[str] = []
    for file_id, name in items[:_MAX_TG_ATTACH_COUNT]:
        saved = save_inbound_telegram_file(file_id, name, session)
        if saved:
            lines.append(str(Path(saved).resolve()))
    if not lines:
        return ""
    joined = "\n".join(lines)
    return f"[Telegram attachment]\n{joined}"


def _ephemeral_messages_path() -> Path:
    return _session_meta_dir() / "tg_ephemeral.json"


def _load_ephemeral_messages() -> List[Dict[str, Any]]:
    path = _ephemeral_messages_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    rows = data.get("messages") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return []
    out: List[Dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            mid = int(row.get("id") or 0)
            delete_at = float(row.get("delete_at") or 0.0)
        except (TypeError, ValueError):
            continue
        if mid > 0:
            item = {
                "id": mid,
                "delete_at": delete_at,
                "kind": str(row.get("kind") or "panel"),
            }
            if row.get("emoji"):
                item["emoji"] = str(row.get("emoji"))
            out.append(item)
    return out


def _save_ephemeral_messages(rows: List[Dict[str, Any]]) -> None:
    path = _ephemeral_messages_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"messages": rows}, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass


def schedule_telegram_message_delete(
    message_id: int,
    delay_s: float,
    *,
    kind: str = "panel",
    now: Optional[float] = None,
) -> None:
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        return
    if mid <= 0:
        return
    ts = time.time() if now is None else float(now)
    delete_at = ts + max(0.0, float(delay_s))
    rows = _load_ephemeral_messages()
    found = False
    want_kind = str(kind or "panel")
    for row in rows:
        if int(row.get("id") or 0) != mid:
            continue
        if str(row.get("kind") or "panel") != want_kind:
            continue
        found = True
        prev = float(row.get("delete_at") or 0.0)
        row["delete_at"] = delete_at if prev <= 0 else min(prev, delete_at)
        row["kind"] = want_kind
    if not found:
        rows.append({"id": mid, "delete_at": delete_at, "kind": want_kind})
    _save_ephemeral_messages(rows)


def schedule_telegram_reaction(
    message_id: int,
    emoji: str = "⚡",
    delay_s: Optional[float] = None,
    *,
    now: Optional[float] = None,
) -> None:
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        return
    if mid <= 0:
        return
    ts = time.time() if now is None else float(now)
    delay = REACTION_DELAY_S if delay_s is None else float(delay_s)
    fire_at = ts + max(0.0, delay)
    want = str(emoji or "⚡").replace("\uFE0F", "") or "⚡"
    rows = _load_ephemeral_messages()
    found = False
    for row in rows:
        if int(row.get("id") or 0) != mid:
            continue
        if str(row.get("kind") or "") != "react":
            continue
        found = True
        row["emoji"] = want
        prev = float(row.get("delete_at") or 0.0)
        if prev <= 0:
            row["delete_at"] = fire_at
    if not found:
        rows.append({"id": mid, "delete_at": fire_at, "kind": "react", "emoji": want})
    _save_ephemeral_messages(rows)


def note_sessions_panel(message_id: int, ttl_s: Optional[float] = None, now: Optional[float] = None) -> None:
    delay = SESSION_PANEL_TTL_S if ttl_s is None else float(ttl_s)
    schedule_telegram_message_delete(message_id, delay, kind="panel", now=now)


def retire_sessions_panels(delay_s: Optional[float] = None, now: Optional[float] = None) -> None:
    delay = SESSION_PANEL_SAFETY_S if delay_s is None else float(delay_s)
    ts = time.time() if now is None else float(now)
    rows = _load_ephemeral_messages()
    if not rows:
        return
    for row in rows:
        if str(row.get("kind") or "panel") != "panel":
            continue
        prev = float(row.get("delete_at") or 0.0)
        soon = ts + max(0.0, delay)
        row["delete_at"] = soon if prev <= 0 else min(prev, soon)
    _save_ephemeral_messages(rows)


def finalize_ephemeral_messages(now: Optional[float] = None) -> List[int]:
    ts = time.time() if now is None else float(now)
    rows = _load_ephemeral_messages()
    keep: List[Dict[str, Any]] = []
    gone: List[int] = []
    for row in rows:
        try:
            mid = int(row.get("id") or 0)
            delete_at = float(row.get("delete_at") or 0.0)
        except (TypeError, ValueError):
            continue
        if mid <= 0:
            continue
        if delete_at > 0 and ts >= delete_at:
            kind = str(row.get("kind") or "panel")
            try:
                if kind == "react":
                    react_to_message(mid, emoji=str(row.get("emoji") or "⚡"))
                else:
                    delete_telegram_message(mid)
            except Exception:
                pass
            gone.append(mid)
        else:
            keep.append(row)
    _save_ephemeral_messages(keep)
    return gone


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


def get_or_create_forum_topic(
    session_name: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    icon: str = "⏳",
    suffix: str = "vibing",
) -> Optional[int]:
    if not session_name or session_name in ("arouter-fleet", "notify-test", "fleet"):
        return None
    if not telegram_transmit_allowed(session_name):
        return None
    tpath = _topic_path(session_name)
    if tpath.is_file():
        try:
            val = int(tpath.read_text(encoding="utf-8").strip())
            if val > 0:
                _ensure_topic_registry(session_name, val)
                return val
        except Exception:
            pass
    rec = get_topic_record(session_name)
    if rec and rec.get("state") != "purged":
        try:
            existing = int(rec.get("thread_id") or 0)
        except (TypeError, ValueError):
            existing = 0
        if existing > 0:
            _sync_tg_topic_file(session_name, existing)
            return existing

    if cfg is None:
        cfg = _load_notify_cfg()
    tg = cfg.get("telegram")
    if not isinstance(tg, dict):
        return None

    static_topic = tg.get("topic_id") or tg.get("message_thread_id")
    if static_topic is not None and not tg.get("auto_topics"):
        try:
            return int(static_topic)
        except (ValueError, TypeError):
            return None

    token, chat_id = _telegram_creds(cfg)
    if not token or not chat_id:
        return None

    auto_topics = tg.get("auto_topics")
    if auto_topics is False:
        return None
    if not auto_topics and not str(chat_id).startswith("-100"):
        return None

    import fcntl

    lock_path = _session_meta_dir() / f"{session_name}.tg_topic.lock"
    lock_fh = None
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_fh = lock_path.open("w", encoding="utf-8")
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)

        # Double-check after acquiring per-session lock so concurrent spawn + daemon never mint 2 topics
        if tpath.is_file():
            try:
                val = int(tpath.read_text(encoding="utf-8").strip())
                if val > 0:
                    _ensure_topic_registry(session_name, val)
                    return val
            except Exception:
                pass
        rec2 = get_topic_record(session_name)
        if rec2 and rec2.get("state") != "purged":
            try:
                existing2 = int(rec2.get("thread_id") or 0)
            except (TypeError, ValueError):
                existing2 = 0
            if existing2 > 0:
                _sync_tg_topic_file(session_name, existing2)
                return existing2

        url = f"https://api.telegram.org/bot{token}/createForumTopic"
        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "name": forum_topic_title(session_name, icon, suffix),
            "icon_color": _FORUM_ICON_COLOR_GREEN,
        }
        custom = _forum_icon_custom_emoji_id(icon, cfg)
        if custom:
            payload["icon_custom_emoji_id"] = custom
        try:
            raw = _post(
                url,
                json.dumps(payload).encode("utf-8"),
                {"Content-Type": "application/json; charset=utf-8"},
                timeout=25.0,
            )
        except Exception as exc:
            sys.stderr.write(
                f"[arouter notify] createForumTopic failed for {session_name!r} (chat={chat_id}): {exc}\n"
            )
            raise
        data = json.loads(raw.decode("utf-8", errors="replace"))
        thread_id = (data.get("result") or {}).get("message_thread_id")
        if isinstance(thread_id, int) and thread_id > 0:
            _append_topic_ledger(
                "created",
                str(chat_id),
                thread_id,
                session_name,
                title=str(payload.get("name") or ""),
            )
            tpath.parent.mkdir(parents=True, exist_ok=True)
            tpath.write_text(f"{thread_id}\n", encoding="utf-8")
            upsert_topic_record(
                session_name,
                thread_id=thread_id,
                state="working",
                closed_at=None,
                last_active_at=time.time(),
            )
            return thread_id
    except Exception:
        pass
    finally:
        if lock_fh is not None:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
                lock_fh.close()
            except Exception:
                pass
    return None


def announce_session_started(
    session_name: str,
    prompt: str = "",
    *,
    origin: str = "",
    resumed_from: str = "",
) -> bool:
    """Create the Forum Topic and post the VPS launch prompt as soon as arouter spawns."""
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    if not session_name or session_name in ("arouter-fleet", "notify-test", "fleet"):
        return False
    if not telegram_transmit_allowed(session_name):
        return False
    rf = str(resumed_from or "").strip()
    if rf:
        try:
            bind_resumed_topic(session_name, rf)
        except Exception:
            pass
    origin_s = str(origin or "").strip().lower() or get_session_origin(session_name)
    if origin_s:
        set_session_origin(session_name, origin_s)
    clean = str(prompt or "").strip()
    tg_origin = origin_s == "telegram"
    if clean and not rf:
        icon, suffix = launch_forum_icon_and_suffix(origin_s)
        source = "phone" if tg_origin else "vps"
    else:
        icon, suffix = ("⏳", "vibing")
        source = "vps"
    tid = get_or_create_forum_topic(session_name, icon=icon, suffix=suffix)
    if not tid:
        _notify_fail(f"announce_session_started no forum thread session={session_name}")
        return False
    if rf:
        return True
    if not clean:
        return True
    # Write topic ID file immediately so mirror_user_turn_if_needed finds it without delay
    _sync_tg_topic_file(session_name, tid)
    _ensure_topic_registry(session_name, tid, state="working")
    if not claim_user_prompt(session_name, clean):
        return True
    # Post initial launch card
    card = format_launch_card(session_name, clean, source=source)
    ok = send_telegram(session_name, "-", card, extra={"mode": "user_turn"})
    if not ok:
        release_user_prompt(session_name, clean)
        return False
    return True


def update_forum_topic_status(session_name: str, icon: str = "✅", suffix: str = "", cfg: Optional[Dict[str, Any]] = None) -> bool:
    """Update Forum Topic title (text only) and chip (sticker emoji)."""
    thread_id = dedicated_topic_id(session_name)
    if not thread_id:
        tpath = _topic_path(session_name)
        if not tpath.is_file():
            return False
        try:
            thread_id = int(tpath.read_text(encoding="utf-8").strip())
        except Exception:
            return False
        if thread_id <= 0:
            return False
    if cfg is None:
        cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    if not token or not chat_id:
        return False
    label = forum_topic_title(session_name, icon, suffix)
    url = f"https://api.telegram.org/bot{token}/editForumTopic"
    payload: Dict[str, Any] = {
        "chat_id": chat_id,
        "message_thread_id": thread_id,
        "name": label[:120],
    }
    custom = _forum_icon_custom_emoji_id(icon, cfg)
    if custom:
        payload["icon_custom_emoji_id"] = custom

    def _record_state() -> None:
        rec = get_topic_record(session_name) or {}
        state = rec.get("state") or "working"
        if icon in ("✅", "🟢"):
            state = "ready"
        elif icon in ("⏳", "⚡️", "🧠", "✍️", "💻", "🔐", "💡", "👤", "📱", "🔄", "💭", "🖥", "🚀"):
            state = "working"
        elif icon in ("⚠️", "❗️") or str(suffix or "").strip().lower() == "error":
            state = "error" if state != "purged" else state
        elif icon in ("🏁", "‼️", "🚨", "🛑", "🏴‍☠️"):
            state = "closed" if state != "purged" else state
        upsert_topic_record(session_name, thread_id=thread_id, last_active_at=time.time(), state=state)

    try:
        _post(url, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json; charset=utf-8"}, timeout=5.0)
        _record_state()
        return True
    except urllib.error.HTTPError as exc:
        # Same title already set — still sync local registry.
        try:
            err_body = exc.read().decode("utf-8", "replace")
        except Exception:
            err_body = ""
        if exc.code == 400 and "TOPIC_NOT_MODIFIED" in err_body:
            _record_state()
            return True
        return False
    except Exception:
        return False


def send_chat_action(session_name: str, action: str = "typing", cfg: Optional[Dict[str, Any]] = None) -> bool:
    """Send 'typing' only inside a dedicated per-session topic (never the shared chat)."""
    thread_id = dedicated_topic_id(session_name)
    if thread_id is None:
        return False
    if cfg is None:
        cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    if not token or not chat_id:
        return False
    payload: Dict[str, Any] = {
        "chat_id": chat_id,
        "action": action,
        "message_thread_id": thread_id,
    }
    url = f"https://api.telegram.org/bot{token}/sendChatAction"
    try:
        # Keep short: fleet may refresh typing every ~4s while busy.
        _post(url, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json; charset=utf-8"}, timeout=2.0)
        return True
    except Exception:
        return False


# Telegram only accepts this closed reaction set. ⚡ must be U+26A1 (no VS16).
_REACTION_EMOJI = ("⚡", "🔥", "👍", "👀", "❤", "🎉")


def react_to_message(message_id: int, emoji: str = "⚡", cfg: Optional[Dict[str, Any]] = None) -> bool:
    """Place a native emoji reaction on an incoming prompt (user / VPS / phone)."""
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        mid = 0
    if mid <= 0:
        return False
    if cfg is None:
        cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    if not token or not chat_id:
        return False
    wanted = str(emoji or "⚡").replace("\uFE0F", "")
    tried: List[str] = []
    for cand in (wanted, *_REACTION_EMOJI):
        if not cand or cand in tried:
            continue
        tried.append(cand)
        url = f"https://api.telegram.org/bot{token}/setMessageReaction"
        payload = {
            "chat_id": chat_id,
            "message_id": mid,
            "reaction": [{"type": "emoji", "emoji": cand}],
        }
        try:
            _post(
                url,
                json.dumps(payload).encode("utf-8"),
                {"Content-Type": "application/json; charset=utf-8"},
                timeout=5.0,
            )
            return True
        except Exception:
            continue
    return False


def pin_telegram_message(message_id: int, cfg: Optional[Dict[str, Any]] = None) -> bool:
    """Pin an incoming prompt in its Forum Topic (disable_notification to skip pin spam)."""
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        mid = 0
    if mid <= 0:
        return False
    if cfg is None:
        cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/pinChatMessage"
    payload = {
        "chat_id": chat_id,
        "message_id": mid,
        "disable_notification": True,
    }
    try:
        _post(
            url,
            json.dumps(payload).encode("utf-8"),
            {"Content-Type": "application/json; charset=utf-8"},
            timeout=5.0,
        )
        return True
    except Exception:
        return False


def acknowledge_incoming_message(
    message_id: int,
    emoji: str = "⚡",
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    """Pin now; react after REACTION_DELAY_S so the ack doesn't land instantly."""
    del cfg
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        mid = 0
    if mid <= 0:
        return False
    pin_telegram_message(mid)
    schedule_telegram_reaction(mid, emoji=emoji)
    return True


def close_forum_topic(session_name: str, icon: str = "🏁", cfg: Optional[Dict[str, Any]] = None) -> bool:
    # TOPIC CLOSING IS PERMANENTLY DISABLED BY DESIGN
    return False
    thread_id = dedicated_topic_id(session_name)
    if thread_id is None:
        rec = get_topic_record(session_name)
        try:
            thread_id = int((rec or {}).get("thread_id") or 0) or None
        except (TypeError, ValueError):
            thread_id = None
    if not thread_id:
        return False
    if cfg is None:
        cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    ok = False
    if token and chat_id:
        update_forum_topic_status(session_name, icon=icon, cfg=cfg)
        url = f"https://api.telegram.org/bot{token}/closeForumTopic"
        payload = {"chat_id": chat_id, "message_thread_id": thread_id}
        try:
            _post(url, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json; charset=utf-8"})
            ok = True
        except Exception:
            ok = False
    rec = get_topic_record(session_name) or {}
    upsert_topic_record(
        session_name,
        thread_id=thread_id,
        state="closed",
        closed_at=rec.get("closed_at") or time.time(),
        last_active_at=rec.get("last_active_at") or time.time(),
    )
    return ok


def reopen_forum_topic(
    session_name: str,
    icon: str = "🔄",
    suffix: str = "Reopened",
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    if not telegram_transmit_allowed(session_name):
        return False
    thread_id = dedicated_topic_id(session_name)
    if thread_id is None:
        rec = get_topic_record(session_name)
        try:
            thread_id = int((rec or {}).get("thread_id") or 0) or None
        except (TypeError, ValueError):
            thread_id = None
    if not thread_id:
        return False
    if cfg is None:
        cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    ok = False
    if token and chat_id:
        url = f"https://api.telegram.org/bot{token}/reopenForumTopic"
        payload = {"chat_id": chat_id, "message_thread_id": thread_id}
        try:
            _post(url, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json; charset=utf-8"})
            ok = True
        except Exception:
            ok = False
    _sync_tg_topic_file(session_name, thread_id)
    upsert_topic_record(
        session_name,
        thread_id=thread_id,
        state="working",
        closed_at=None,
        last_active_at=time.time(),
    )
    update_forum_topic_status(session_name, icon=icon, suffix=suffix, cfg=cfg)
    return ok


def delete_forum_topic(session_name: str, cfg: Optional[Dict[str, Any]] = None) -> bool:
    thread_id = dedicated_topic_id(session_name)
    if thread_id is None:
        rec = get_topic_record(session_name)
        try:
            thread_id = int((rec or {}).get("thread_id") or 0) or None
        except (TypeError, ValueError):
            thread_id = None
    if not thread_id:
        for ltid, lrec in load_unclosed_ledger_topics().items():
            if str(lrec.get("session") or "") == session_name and ltid > 1:
                thread_id = ltid
    if not thread_id:
        return False
    if cfg is None:
        cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    ok = False
    if token and chat_id:
        url = f"https://api.telegram.org/bot{token}/deleteForumTopic"
        payload = {"chat_id": chat_id, "message_thread_id": thread_id}
        try:
            _post(url, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json; charset=utf-8"})
            ok = True
            _append_topic_ledger("deleted", str(chat_id), int(thread_id), session_name)
        except Exception as exc:
            err_s = str(exc)
            if "TOPIC_ID_INVALID" in err_s or "TOPIC_DELETED" in err_s:
                _append_topic_ledger("invalid", str(chat_id), int(thread_id), session_name)
            ok = False
    aliases = _aliases_for_thread(thread_id)
    if session_name not in aliases:
        aliases.append(session_name)
    for alias in aliases:
        tpath = _topic_path(alias)
        try:
            if tpath.is_file():
                tpath.unlink()
        except Exception:
            pass
        upsert_topic_record(alias, thread_id=thread_id, state="purged")
    return ok


def purge_deep_level_topics(cfg: Optional[Dict[str, Any]] = None) -> List[str]:
    """Swipe Telegram Forum Topics for labels ending -L{n} with n > 1.

    Leaves -L1 and non-level labels alone. Marks registry rows purged even when
    Telegram delete fails so fleet stops reopening them.
    """
    if cfg is None:
        cfg = _load_notify_cfg()
    purged: List[str] = []
    seen: set[str] = set()
    names: List[str] = []
    for name, rec in (load_topics_registry().get("topics") or {}).items():
        if isinstance(rec, dict):
            names.append(str(rec.get("session") or name))
        else:
            names.append(str(name))
    meta = _session_meta_dir()
    if meta.is_dir():
        for p in meta.glob("*.tg_topic"):
            names.append(p.name[: -len(".tg_topic")])
    for session in names:
        if not session or session in seen:
            continue
        seen.add(session)
        if telegram_transmit_allowed(session):
            continue
        rec = get_topic_record(session) or {}
        if str(rec.get("state") or "") == "purged" and not _topic_path(session).is_file():
            try:
                tid = int(rec.get("thread_id") or 0)
            except (TypeError, ValueError):
                tid = 0
            if tid <= 0:
                continue
        try:
            delete_forum_topic(session, cfg=cfg)
        except Exception:
            upsert_topic_record(session, state="purged")
            tpath = _topic_path(session)
            try:
                if tpath.is_file():
                    tpath.unlink()
            except Exception:
                pass
        purged.append(session)
    return purged


def _exit_code_int(rec: Optional[Dict[str, Any]]) -> Optional[int]:
    raw = (rec or {}).get("exit_code")
    try:
        if raw is None or raw == "":
            return None
        return int(raw)
    except (TypeError, ValueError):
        return None


def topic_tab_icon_suffix(
    rec: Optional[Dict[str, Any]] = None,
    *,
    keep: Optional[bool] = None,
) -> Tuple[str, str]:
    """Chip + tab suffix. Starred topics are ⭐️ starred — Hijacked/Finished drop off."""
    rec = rec or {}
    state = str(rec.get("state") or "closed")
    kept = bool(rec.get("keep") if keep is None else keep)
    code = _exit_code_int(rec)
    if state == "working":
        icon, base = "⏳", "vibing"
    elif state == "ready":
        icon, base = "✅", "ready"
    elif code in (124, 137):
        icon, base = "🏴‍☠️", "Hijacked"
    else:
        icon, base = "🏁", "Finished"
    if kept:
        return "⭐️", "starred"
    return icon, base


def set_topic_keep(
    session_name: str,
    keep: Optional[bool] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    rec = get_topic_record(session_name)
    thread_id = dedicated_topic_id(session_name)
    if thread_id is None and rec:
        try:
            thread_id = int(rec.get("thread_id") or 0) or None
        except (TypeError, ValueError):
            thread_id = None
    if rec is None and not thread_id:
        return False
    if str((rec or {}).get("state") or "") == "letting_go":
        cancel_let_go_autoclose(session_name)
        rec = get_topic_record(session_name) or rec
    if rec is not None and _exit_code_int(rec) is None:
        try:
            from router.process import read_exit_code

            code = read_exit_code(session_name)
        except Exception:
            code = None
        if code is not None:
            upsert_topic_record(session_name, exit_code=code)
            rec = dict(rec)
            rec["exit_code"] = code
    current = bool((rec or {}).get("keep"))
    new_keep = (not current) if keep is None else bool(keep)
    names = _aliases_for_thread(thread_id) if thread_id else [session_name]
    if session_name not in names:
        names.append(session_name)
    for name in names:
        fields: Dict[str, Any] = {"keep": new_keep}
        if thread_id:
            fields["thread_id"] = thread_id
        upsert_topic_record(name, **fields)
    rec = get_topic_record(session_name) or {}
    icon, suffix = topic_tab_icon_suffix(rec, keep=new_keep)
    update_forum_topic_status(session_name, icon=icon, suffix=suffix, cfg=cfg)
    return True


def bind_resumed_topic(
    new_session: str,
    resumed_from: str,
    cfg: Optional[Dict[str, Any]] = None,
) -> Optional[int]:
    rf = (resumed_from or "").strip()
    if not new_session or not rf:
        return None
    if not telegram_transmit_allowed(new_session):
        return None
    found_tid: Optional[int] = None
    data = load_topics_registry()
    best_ts = -1.0
    for name, rec in (data.get("topics") or {}).items():
        if not isinstance(rec, dict) or rec.get("state") == "purged":
            continue
        session = str(rec.get("session") or name)
        sha = str(rec.get("sha") or "")
        full_id = str(rec.get("full_id") or "")
        matched = (
            session == rf
            or (sha and (sha == rf or sha == rf[:8] or rf.startswith(sha)))
            or (full_id and (full_id == rf or full_id.startswith(rf) or rf.startswith(full_id)))
        )
        if not matched:
            continue
        try:
            tid = int(rec.get("thread_id") or 0)
        except (TypeError, ValueError):
            continue
        if tid <= 0:
            continue
        ts = float(rec.get("last_active_at") or rec.get("created_at") or 0.0)
        if ts >= best_ts:
            found_tid = tid
            best_ts = ts
    if found_tid is None:
        tpath = _topic_path(rf)
        if tpath.is_file():
            try:
                tid = int(tpath.read_text(encoding="utf-8").strip())
                if tid > 0:
                    found_tid = tid
            except Exception:
                found_tid = None
        if found_tid is None:
            file_id = dedicated_topic_id(rf)
            if file_id:
                found_tid = file_id
    if not found_tid:
        return None
    _sync_tg_topic_file(new_session, found_tid)
    upsert_topic_record(
        new_session,
        thread_id=found_tid,
        state="working",
        closed_at=None,
        last_active_at=time.time(),
        sha=rf[:8],
        full_id=rf if len(rf) > 8 else "",
    )
    reopen_forum_topic(new_session, cfg=cfg)
    return found_tid


def resolve_session_by_topic(thread_id: int) -> Optional[str]:
    if not thread_id or thread_id <= 0:
        return None
    try:
        tid = int(thread_id)
    except (TypeError, ValueError):
        return None
    best_name: Optional[str] = None
    best_ts = -1.0
    for name, rec in (load_topics_registry().get("topics") or {}).items():
        if not isinstance(rec, dict) or rec.get("state") == "purged":
            continue
        try:
            if int(rec.get("thread_id") or 0) != tid:
                continue
        except (TypeError, ValueError):
            continue
        ts = float(rec.get("last_active_at") or rec.get("created_at") or 0.0)
        if ts >= best_ts:
            best_name = str(rec.get("session") or name)
            best_ts = ts
    meta_dir = _session_meta_dir()
    if meta_dir.is_dir():
        for p in meta_dir.glob("*.tg_topic"):
            try:
                val = int(p.read_text(encoding="utf-8").strip())
            except Exception:
                continue
            if val != tid:
                continue
            name = p.name[: -len(".tg_topic")]
            rec = get_topic_record(name)
            if rec and rec.get("state") != "purged":
                ts = float(rec.get("last_active_at") or rec.get("created_at") or 0.0)
                if ts >= best_ts:
                    best_name = name
                    best_ts = ts
            elif best_name is None:
                best_name = name
    return best_name


def build_purged_topic_keyboard(session_name: str, sha: str = "-") -> List[List[Dict[str, str]]]:
    sha_s = sha or "-"
    return [
        [
            {"text": "▶️ reopen", "callback_data": f"reopen:{session_name}:{sha_s}"[:64]},
            {"text": "📜 see log", "callback_data": f"log:{session_name}:{sha_s}"[:64]},
            {"text": "📋 all sessions", "callback_data": "sessions:all"},
        ]
    ]


def build_kill_autoclose_keyboard(session_name: str, sha: str = "-") -> List[List[Dict[str, str]]]:
    sha_s = sha or "-"
    return [[{"text": "▶️ reopen", "callback_data": f"reopen:{session_name}:{sha_s}"[:64]}]]


def build_let_go_autoclose_keyboard(session_name: str) -> List[List[Dict[str, str]]]:
    return [[{"text": "✋ abort", "callback_data": f"abort:{session_name}"[:64]}]]


def session_user_and_ready_excerpts(session_name: str) -> Tuple[str, str]:
    user = ""
    ready = ""
    try:
        from sessions.reader import get_session_turn_telemetry

        tel = get_session_turn_telemetry(session_name) or {}
        user = str(tel.get("last_user_msg") or "").strip()
        if str(tel.get("last_role") or "").strip() == "assistant":
            ready = _strip_legacy_turn_chrome(str(tel.get("last_msg") or "")).strip()
    except Exception:
        tel = {}
    if not user:
        try:
            from router.process import load_session_metadata

            meta = load_session_metadata(session_name) or {}
            user = str(meta.get("prompt") or meta.get("followup") or "").strip()
        except Exception:
            pass
    return user, ready


_WRAP_QUOTES_RE = re.compile(
    r"^[\s]*[\"“”«»„‟](.+?)[\"“”«»„‟][\s]*$",
    re.S,
)


def _strip_wrapping_quotes(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    m = _WRAP_QUOTES_RE.match(raw)
    return (m.group(1).strip() if m else raw).strip()


def _md_quote_block(text: str) -> str:
    lines = (text or "—").splitlines() or ["—"]
    return "\n".join(f"> {ln}" if ln.strip() else ">" for ln in lines)


def format_kill_autoclose_card() -> str:
    secs = int(KILL_AUTOCLOSE_S)
    return (
        f"⏱ **Auto-close in {secs}s**\n"
        "This topic will be deleted unless you reopen it."
    )


def format_let_go_autoclose_card() -> str:
    secs = int(KILL_AUTOCLOSE_S)
    return (
        f"💨 **Letting go in {secs}s**\n"
        "This topic will be removed unless you abort."
    )


def format_killed_topic_closed_card(
    session_name: str,
    user: str = "",
    ready: str = "",
) -> str:
    shown = display_session_label(session_name)
    user_bit = _strip_wrapping_quotes(_excerpt(user, limit=800)) if user else ""
    ready_bit = _excerpt(strip_tui_chrome_lines(ready or ""), limit=1200) if ready else ""
    if not ready_bit and ready:
        ready_bit = _excerpt(ready, limit=1200)
    parts = [
        f"`{shown}` • removed after kill 🪦",
        "",
        "👤 last request",
        _md_quote_block(user_bit or "—"),
        "",
        "✅ last ready",
        _md_quote_block(ready_bit or "—"),
    ]
    return "\n".join(parts).strip()


def format_let_go_topic_closed_card(
    session_name: str,
    user: str = "",
    ready: str = "",
) -> str:
    shown = display_session_label(session_name)
    user_bit = _strip_wrapping_quotes(_excerpt(user, limit=800)) if user else ""
    ready_bit = _excerpt(strip_tui_chrome_lines(ready or ""), limit=1200) if ready else ""
    if not ready_bit and ready:
        ready_bit = _excerpt(ready, limit=1200)
    parts = [
        f"`{shown}` • let go 💨",
        "",
        "👤 last request",
        _md_quote_block(user_bit or "—"),
        "",
        "✅ last ready",
        _md_quote_block(ready_bit or "—"),
    ]
    return "\n".join(parts).strip()


def begin_telegram_kill(session_name: str, sha: str = "-") -> bool:
    """Rename to Killed, post a 5s auto-close warning in-topic, and skip Finished."""
    if not session_name:
        return False
    mark_session_killed(session_name)
    sha_s = str(sha or "-")
    if sha_s in ("", "-"):
        try:
            from sessions.reader import get_session_turn_telemetry

            tel = get_session_turn_telemetry(session_name) or {}
            sha_s = str(tel.get("sha") or "-")
        except Exception:
            sha_s = "-"
    upsert_topic_record(
        session_name,
        state="killed",
        close_kind="kill",
        kill_close_at=time.time() + KILL_AUTOCLOSE_S,
        closed_at=time.time(),
        last_active_at=time.time(),
    )
    update_forum_topic_status(session_name, icon="‼️", suffix="Killed")
    upsert_topic_record(
        session_name,
        state="killed",
        close_kind="kill",
        kill_close_at=time.time() + KILL_AUTOCLOSE_S,
    )
    shown = display_session_label(session_name)
    return bool(
        send_telegram(
            session_name,
            sha_s,
            format_kill_autoclose_card(),
            extra={
                "mode": "status",
                "footer": f"Killed ‼️ · {shown}",
                "keyboard": build_kill_autoclose_keyboard(session_name, sha_s),
            },
        )
    )


def cancel_kill_autoclose(session_name: str) -> None:
    clear_session_killed(session_name)
    upsert_topic_record(
        session_name,
        state="working",
        close_kind=None,
        kill_close_at=None,
        closed_at=None,
        last_active_at=time.time(),
    )


def cancel_let_go_autoclose(session_name: str) -> None:
    rec = get_topic_record(session_name) or {}
    prev = str(rec.get("resume_state") or "closed")
    if prev in _AUTOCLOSE_PENDING_STATES:
        prev = "closed"
    upsert_topic_record(
        session_name,
        state=prev,
        close_kind=None,
        kill_close_at=None,
        last_active_at=time.time(),
    )


def begin_telegram_let_go(session_name: str, sha: str = "-") -> bool:
    """5s abort window, then delete the Forum Topic and recap in General."""
    if not session_name:
        return False
    rec = get_topic_record(session_name) or {}
    prev = str(rec.get("state") or "closed")
    if prev in _AUTOCLOSE_PENDING_STATES:
        prev = str(rec.get("resume_state") or "closed")
        if prev in _AUTOCLOSE_PENDING_STATES:
            prev = "closed"
    sha_s = str(sha or rec.get("sha") or "-")
    if sha_s in ("", "-"):
        try:
            from sessions.reader import get_session_turn_telemetry

            tel = get_session_turn_telemetry(session_name) or {}
            sha_s = str(tel.get("sha") or "-")
        except Exception:
            sha_s = "-"
    upsert_topic_record(
        session_name,
        state="letting_go",
        close_kind="letgo",
        resume_state=prev,
        kill_close_at=time.time() + KILL_AUTOCLOSE_S,
        last_active_at=time.time(),
        sha=sha_s if sha_s not in ("", "-") else rec.get("sha") or "",
    )
    shown = display_session_label(session_name)
    return bool(
        send_telegram(
            session_name,
            sha_s,
            format_let_go_autoclose_card(),
            extra={
                "mode": "status",
                "footer": f"Letting go 💨 · {shown}",
                "keyboard": build_let_go_autoclose_keyboard(session_name),
            },
        )
    )


def notify_topic_closed_from_kill(
    session_name: str,
    sha: str = "-",
) -> bool:
    """General card after a killed topic is deleted: last user + last ready + reopen."""
    user, ready = session_user_and_ready_excerpts(session_name)
    sha_s = str(sha or "-")
    return bool(
        send_telegram(
            "arouter-fleet",
            sha_s,
            format_killed_topic_closed_card(session_name, user=user, ready=ready),
            extra={
                "mode": "system",
                "keyboard": build_purged_topic_keyboard(session_name, sha_s),
            },
        )
    )


def notify_topic_closed_from_let_go(
    session_name: str,
    sha: str = "-",
) -> bool:
    """General card after a let-go topic is deleted: last user + last ready + reopen."""
    user, ready = session_user_and_ready_excerpts(session_name)
    sha_s = str(sha or "-")
    return bool(
        send_telegram(
            "arouter-fleet",
            sha_s,
            format_let_go_topic_closed_card(session_name, user=user, ready=ready),
            extra={
                "mode": "system",
                "keyboard": build_purged_topic_keyboard(session_name, sha_s),
            },
        )
    )


def finalize_killed_topics(now: Optional[float] = None) -> List[str]:
    """Delete kill/let-go topics whose abort window elapsed; card General after delete."""
    ts = time.time() if now is None else float(now)
    deleted: List[str] = []
    data = load_topics_registry()
    topics = data.get("topics") or {}
    for name, rec in list(topics.items()):
        if not isinstance(rec, dict):
            continue
        session = str(rec.get("session") or name)
        state = str(rec.get("state") or "")
        kind = str(rec.get("close_kind") or "")
        if state not in _AUTOCLOSE_PENDING_STATES and kind not in ("kill", "letgo"):
            continue
        try:
            close_at = float(rec.get("kill_close_at") or 0.0)
        except (TypeError, ValueError):
            close_at = 0.0
        if close_at <= 0 or ts < close_at:
            continue
        sha = str(rec.get("sha") or "-")
        ok = False
        try:
            ok = bool(delete_forum_topic(session))
        except Exception:
            ok = False
        if ok:
            try:
                if state == "letting_go" or kind == "letgo":
                    notify_topic_closed_from_let_go(session, sha=sha)
                else:
                    notify_topic_closed_from_kill(session, sha=sha)
            except Exception:
                pass
            deleted.append(session)
    return deleted


def notify_topic_purged(
    session_name: str,
    sha: str = "-",
    inactive_seconds: float = 0.0,
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    """Post a General-topic card after an inactive Forum Topic is deleted."""
    del cfg
    hours = max(0.0, float(inactive_seconds or 0.0)) / 3600.0
    sha_s = str(sha or "-")
    sha_bit = f" · `{sha_s[:8]}`" if sha_s and sha_s not in ("-", "") else ""
    text = (
        f"🧹 Deleted inactive topic `{display_session_label(session_name)}`"
        f"{sha_bit} (idle {hours:.1f}h)."
    )
    return send_telegram(
        "arouter-fleet",
        sha_s or "-",
        text,
        extra={
            "mode": "system",
            "keyboard": build_purged_topic_keyboard(session_name, sha_s or "-"),
        },
    )


_MAX_TURNS_PROMPT_RE = re.compile(
    r"I've reached the maximum number of actions I can do without user input\.?\s*Would you like me to continue\?",
    re.I,
)


def is_max_turns_prompt_text(text: str) -> bool:
    return bool(_MAX_TURNS_PROMPT_RE.search(str(text or "")))


def build_max_turns_keyboard(session_name: str, sha: str = "-") -> List[List[Dict[str, str]]]:
    sha_s = str(sha or "-")
    return [
        [
            {"text": "▶️ Continue (Yes)", "callback_data": f"maxturns:yes:{session_name}"[:64]},
            {"text": "🛠 Debrief", "callback_data": f"tools:{session_name}:{sha_s}"[:64]},
            {"text": "🛑 Kill", "callback_data": f"kill:{session_name}"[:64]},
        ]
    ]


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

    if last_note:
        parts.append("")
        parts.append("💭 **Last Agent Note:**")
        parts.append(_md_quote_block(last_note))

    parts.append("")
    parts.append("Tap **▶️ Continue (Yes)** below (or reply `Yes`) to grant another turn batch.")
    return "\n".join(parts).strip()


def build_ready_options_menu(
    session_name: str,
    sha: str = "-",
) -> List[List[Dict[str, str]]]:
    sha_s = str(sha or "-")
    return [
        [
            {"text": "log", "callback_data": f"log:{session_name}:{sha_s}"[:64]},
            {"text": "tools", "callback_data": f"tools:{session_name}:{sha_s}"[:64]},
            {"text": "kill", "callback_data": f"kill:{session_name}"},
            {"text": "star", "callback_data": f"star:{session_name}"},
        ]
    ]


def build_context_keyboard(
    session_name: str,
    sha: str,
    mode: str = "turn",
    telemetry: Optional[Dict[str, Any]] = None,
) -> List[List[Dict[str, str]]]:
    if mode in ("system", "none", "status", "user_turn") or session_name == "arouter-fleet":
        if mode == "ps":
            return [[{"text": "🔄 refresh", "callback_data": "sessions:all"}]]
        return []

    sha_s = str(sha or "-")
    if mode == "spawn":
        return [[{"text": "🛑 kill", "callback_data": f"kill:{session_name}"}]]

    if mode == "finished":
        return [
            [
                {"text": "starred ⭐️", "callback_data": f"star:{session_name}"},
                {
                    "text": "options",
                    "callback_data": f"opts:{session_name}:{sha_s}"[:64],
                },
                {"text": "let go 💨", "callback_data": f"letgo:{session_name}"},
            ]
        ]

    del telemetry
    return [
        [
            {
                "text": "options",
                "callback_data": f"opts:{session_name}:{sha_s}"[:64],
            }
        ]
    ]


def format_telegram_header(session_name: str, sha: str, mode: str = "turn", in_topic: bool = False) -> str:
    """Visible [session | sha] chrome is never used; identity belongs in the footer / topic tab."""
    return ""


def format_turn_message_first(
    answer_text: str,
    status_footer: str,
    header: str = "",
) -> str:
    """Message body with optional header (above) and/or compact status footer (below)."""
    core = _strip_legacy_turn_chrome(answer_text or "")
    footer = (status_footer or "").strip()
    head = (header or "").strip()
    parts: List[str] = []
    if head:
        parts.append(f"{head}\n──────")
    if core:
        parts.append(core)
    if footer:
        parts.append(f"──────\n{footer}")
    return "\n\n".join(parts).strip()


_LEGACY_TURN_PREFIX_RE = re.compile(
    r"^(?:🟢\s*)?Turn complete[^\n]*swipe-reply[^\n]*\n+",
    re.I,
)
_LEGACY_BRACKET_HEADER_RE = re.compile(
    r"^\[\s*[^|\]]+(?:\s*\|\s*[^\]]+)?\s*\]\s*\n+",
)


_NOISE_ONLY_RE = re.compile(r"^[\s▎▍▌▋▊▉█│┃┤├┌┐└┘─━═•·.]+$")
_TOOL_HEADER_RE = re.compile(
    r"^(?:Edited|Read|Grepped|Globbed|Searched|Listed|Monitored)\s+\S+",
    re.I,
)
_TOOL_TRACE_RE = re.compile(
    r"^(?:"
    r"(?:WebSearch|WebFetch|Read|Grep|Glob|Shell|CallDynamicTool|GetDynamicTools|"
    r"Wrote|StrReplace|Ran(?!\s+into\s+this\s+error\b))\b.*"
    r"|Found\s+\d+\s+references?"
    r")$",
    re.I,
)
_ACTIVITY_SUMMARY_RE = re.compile(
    r"^(?:"
    r"(?:Read|Edited|Grepped|Globbed|Searched|Listed|Monitored)"
    r"(?:,\s*(?:read|edited|grepped|globbed|searched|listed|monitored))+\b.*"
    r"|…?\s*\d+\s+earlier items hidden.*"
    r")$",
    re.I,
)
_HUD_LINE_RE = re.compile(
    r"^(?:"
    r".*\bAuto-review\b.*"
    r"|.*\d+(?:\.\d+)?%\s*·.*"
    r"|.*\d+\s+files?\s+edited.*"
    r"|~\s*"
    r"|Grok\s+[\d.]+\s+\w+.*"
    r"|>\s*Enter to send\s*·\s*Ctrl\+J newline.*"
    r"|Enter to send\s*·\s*Ctrl\+J newline.*"
    r"|[━╌─]+\s+\d+%\s+\d+(?:\.\d+)?[kKmM]?/\d+(?:\.\d+)?[kKmM]?.*"
    r"|⏱\s*\d+[ms].*"
    r")$",
    re.I,
)
_TOOL_PAYLOAD_RE = re.compile(
    r"['\"]type['\"]\s*:\s*['\"]tool_use['\"]",
    re.I,
)
_READY_FOOTER_LINE_RE = re.compile(
    r"^(?:🟢|✅)\s*Ready\b.*·",
    re.I,
)


def strip_tui_chrome_lines(text: str, engine: str = "") -> str:
    """Drop tool-diff carets, HUD, activity summaries, and tool_use dumps from a turn body."""
    eng = str(engine or "").strip().lower()
    chunks: List[str] = []
    buf: List[str] = []
    for ln in (text or "").splitlines():
        s = ln.strip()
        if not s:
            if buf:
                chunks.append("\n".join(buf))
                buf = []
            continue
        if eng == "goose":
            if (
                s.startswith("─")
                or _NOISE_ONLY_RE.match(s)
                or _HUD_LINE_RE.match(s)
                or _READY_FOOTER_LINE_RE.match(s)
            ):
                continue
        elif (
            s.startswith("▎")
            or s.startswith("─")
            or s.startswith("→")
            or s.startswith("❯")
            or _NOISE_ONLY_RE.match(s)
            or _TOOL_HEADER_RE.match(s)
            or _TOOL_TRACE_RE.match(s)
            or _ACTIVITY_SUMMARY_RE.match(s)
            or _HUD_LINE_RE.match(s)
            or _READY_FOOTER_LINE_RE.match(s)
        ):
            continue
        buf.append(ln.rstrip())
    if buf:
        chunks.append("\n".join(buf))
    kept = []
    for chunk in chunks:
        head = chunk.lstrip()[:240]
        if _TOOL_PAYLOAD_RE.search(head) or (head.startswith("{") and "tool_use" in head):
            continue
        kept.append(chunk)
    return "\n\n".join(kept).strip()


def is_usable_turn_text(text: str) -> bool:
    """False only for empty leftovers after TUI chrome is stripped.

    Length is not a signal: ``2``, ``ok``, and ``**2026.**`` are real answers.
    Carets, HUD, tool dumps, and Ready-footer echoes are dropped first.
    """
    body = strip_tui_chrome_lines(text)
    if not body:
        return False
    return not bool(_READY_FOOTER_LINE_RE.match(body.splitlines()[0].strip()))


def _strip_legacy_turn_chrome(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    prev = None
    while prev != raw:
        prev = raw
        raw = _LEGACY_BRACKET_HEADER_RE.sub("", raw)
        raw = _LEGACY_TURN_PREFIX_RE.sub("", raw)
        raw = raw.strip()
    return raw


def _html_esc(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def markdown_to_telegram_html(text: str) -> str:
    """Convert common Markdown (bold/italic/code/links/headings) to Telegram HTML."""
    raw = text or ""
    if not raw:
        return ""
    saved: List[str] = []

    def stash(fragment: str) -> str:
        saved.append(fragment)
        return f"\x00PH{len(saved) - 1}\x00"

    def fence_sub(match: re.Match[str]) -> str:
        body = match.group(1).rstrip("\n")
        return stash(f"<pre><code>{_html_esc(body)}</code></pre>")

    s = re.sub(r"```[^\n`]*\n(.*?)```", fence_sub, raw, flags=re.S)

    def code_sub(match: re.Match[str]) -> str:
        return stash(f"<code>{_html_esc(match.group(1))}</code>")

    s = re.sub(r"`([^`\n]+)`", code_sub, s)

    def link_sub(match: re.Match[str]) -> str:
        href = match.group(2).replace('"', "%22")
        return stash(f'<a href="{_html_esc(href)}">{_html_esc(match.group(1))}</a>')

    s = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", link_sub, s)
    s = re.sub(
        r"^(#{1,6})\s+(.+)$",
        lambda m: stash(f"<b>{_html_esc(m.group(2).strip())}</b>"),
        s,
        flags=re.M,
    )
    s = re.sub(r"^(\s*)[*+-]\s+", r"\1• ", s, flags=re.M)

    def bold_sub(match: re.Match[str]) -> str:
        inner = match.group(1) if match.group(1) is not None else match.group(2)
        return stash(f"<b>{inner}</b>")

    s = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", bold_sub, s)
    s = re.sub(r"~~(.+?)~~", lambda m: stash(f"<s>{m.group(1)}</s>"), s)
    s = re.sub(
        r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)",
        lambda m: stash(f"<i>{m.group(1)}</i>"),
        s,
    )
    s = re.sub(
        r"(?<![A-Za-z0-9_])_(?!_)(.+?)(?<!_)_(?![A-Za-z0-9_])",
        lambda m: stash(f"<i>{m.group(1)}</i>"),
        s,
    )

    def blockquote_sub(match: re.Match[str]) -> str:
        inner_lines = [
            re.sub(r"^>\s?", "", ln) for ln in match.group(0).rstrip("\n").splitlines()
        ]
        inner = "\n".join(inner_lines)
        tag = "blockquote expandable" if len(inner) > 280 else "blockquote"
        return stash(f"<{tag}>{inner}</{tag.split()[0]}>")

    s = re.sub(r"(?:^>\s?.*(?:\n|$))+", blockquote_sub, s, flags=re.M)
    s = _html_esc(s)
    for i in range(len(saved) - 1, -1, -1):
        frag = saved[i]
        for j in range(i - 1, -1, -1):
            if f"\x00PH{j}\x00" in frag:
                frag = frag.replace(f"\x00PH{j}\x00", saved[j])
        s = s.replace(f"\x00PH{i}\x00", frag)
    return s


def send_push(title: str, message: str, extra: Optional[Dict[str, str]] = None) -> bool:
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    cfg = _load_notify_cfg()
    url = (cfg.get("url") or "").strip()
    if not url:
        return False
    token = (cfg.get("token") or "").strip()
    kind = (cfg.get("kind") or os.environ.get("ATOOLS_NOTIFY_KIND") or "").strip().lower()
    extra = extra or {}

    try:
        if kind == "json" or url.rstrip("/").endswith("/json"):
            payload = {"title": title, "message": message, **extra}
            headers = {"Content-Type": "application/json"}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            _post(url, json.dumps(payload).encode("utf-8"), headers)
            return True

        headers = {
            "Title": title[:120],
            "Tags": extra.get("tags", "robot_face"),
            "Priority": extra.get("priority", "default"),
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        _post(url, message.encode("utf-8"), headers)
        return True
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError):
        return False


def send_bark(title: str, message: str, extra: Optional[Dict[str, Any]] = None) -> bool:
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    cfg = _load_notify_cfg()
    url = _bark_url(cfg.get("bark"))
    if not url:
        return False
    extra = extra or {}
    payload: Dict[str, Any] = {
        "title": title,
        "body": _excerpt(message, limit=600),
        "group": extra.get("group", "arouter"),
        "isArchive": extra.get("isArchive", 1),
    }
    if extra.get("copy"):
        payload["copy"] = str(extra["copy"])
    if extra.get("subtitle"):
        payload["subtitle"] = str(extra["subtitle"])
    bark = cfg.get("bark")
    if isinstance(bark, dict):
        for key in ("sound", "icon", "level", "volume", "badge", "category", "call"):
            if key in bark and key not in payload:
                payload[key] = bark[key]
    try:
        headers = {"Content-Type": "application/json; charset=utf-8"}
        _post(url, json.dumps(payload).encode("utf-8"), headers)
        return True
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError):
        return False


def send_telegram(
    session_name: str,
    sha: str,
    text: str,
    extra: Optional[Dict[str, Any]] = None,
) -> bool:
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    if not token or not chat_id:
        return False

    extra = extra or {}
    mode = str(extra.get("mode") or "turn")
    telemetry = extra.get("telemetry")

    thread_id = extra.get("message_thread_id")
    skip_topic = mode in ("system", "ps") or session_name in (
        "arouter-fleet",
        "notify-test",
        "fleet",
    )
    if not skip_topic and not telegram_transmit_allowed(session_name):
        return False
    if thread_id is None and not skip_topic:
        thread_id = get_or_create_forum_topic(session_name, cfg=cfg)
    if not skip_topic and not thread_id:
        _notify_fail(f"send_telegram no forum thread session={session_name}")
        return False

    footer = str(extra.get("footer") or "").strip()
    header = str(extra.get("header") or "").strip()
    body_text = _strip_legacy_turn_chrome(text or "")
    chunks = _chunk_text(body_text, max_chars=3600)
    keyboard = extra.get("keyboard")
    if keyboard is None:
        keyboard = build_context_keyboard(session_name, sha, mode=mode, telemetry=telemetry)

    forced_parse = extra.get("parse_mode")
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    headers = {"Content-Type": "application/json; charset=utf-8"}
    ok = False
    last_mid: Optional[int] = None
    for idx, chunk in enumerate(chunks):
        is_last = idx == len(chunks) - 1
        use_header = header if idx == 0 else ""
        use_footer = footer if is_last else ""
        plain = (
            format_turn_message_first(chunk, use_footer, header=use_header)
            if (use_header or use_footer)
            else chunk
        )
        html_body = markdown_to_telegram_html(plain)
        use_html = bool(html_body) and _utf16_len(html_body) <= 4096
        if forced_parse and forced_parse != "HTML":
            use_html = False
            send_text = plain
            send_mode = str(forced_parse)
        elif use_html:
            send_text = html_body
            send_mode = "HTML"
        else:
            send_text = plain
            send_mode = ""

        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "text": send_text,
            "disable_web_page_preview": True,
        }
        if thread_id:
            payload["message_thread_id"] = int(thread_id)
        if is_last and keyboard:
            payload["reply_markup"] = {"inline_keyboard": keyboard}
        if send_mode:
            payload["parse_mode"] = send_mode
        try:
            raw = _post(url, json.dumps(payload).encode("utf-8"), headers)
            ok = True
            mid = _telegram_message_id(raw)
            if mid:
                last_mid = mid
                remember_topic_message(session_name, mid, thread_id=thread_id)
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            # Telegram often returns HTTP 200 + ok:false (URLError from _post),
            # not HTTP 400. Retry plain text without HTML/keyboard or Ready is lost.
            err = str(getattr(exc, "reason", "") or exc)
            err_body = ""
            if isinstance(exc, urllib.error.HTTPError):
                try:
                    err_body = exc.read().decode("utf-8", "replace") if exc.fp else ""
                except Exception:
                    err_body = ""
            payload.pop("parse_mode", None)
            payload.pop("reply_markup", None)
            payload["text"] = plain
            try:
                raw = _post(url, json.dumps(payload).encode("utf-8"), headers)
                ok = True
                mid = _telegram_message_id(raw)
                if mid:
                    last_mid = mid
                    remember_topic_message(session_name, mid, thread_id=thread_id)
                continue
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError) as exc2:
                _notify_fail(
                    f"sendMessage failed session={session_name} thread={thread_id} "
                    f"err={err} body={err_body[:180]!r} retry={exc2}"
                )
                return False
    if last_mid and mode == "user_turn":
        try:
            acknowledge_incoming_message(last_mid, emoji="⚡", cfg=cfg)
        except Exception:
            pass
    if last_mid:
        return last_mid
    return ok


def mirror_user_turn_if_needed(
    session_name: str,
    user_text: str,
    sha: str = "",
    skip_text: Optional[str] = None,
    set_status: bool = True,
    source: str = "vps",
    launch: bool = False,
) -> bool:
    """Mirror a user prompt (from CLI/SSH/Phone) into the Telegram thread once per turn."""
    clean_u = (user_text or "").strip()
    if not clean_u:
        return False
    # If the user typed this prompt inside Telegram, don't echo it back at them.
    if skip_text and _prompts_match(clean_u, skip_text):
        remember_user_prompt(session_name, clean_u)
        return False
    if not claim_user_prompt(session_name, clean_u):
        return False

    sha_s = str(sha or "").strip()
    phone = str(source or "vps").strip().lower() == "phone"
    header = ""
    if phone:
        header = f"📱 Phone · {display_session_label(session_name)}"
        icon, suffix = "📱", "Phone"
        body = clean_u
    else:
        icon, suffix = "👤", "VPS"
        body = format_vps_followup_card(clean_u)
    if launch:
        header = ""
        body = format_launch_card(
            session_name, clean_u, source="phone" if phone else "vps"
        )
        icon, suffix = launch_forum_icon_and_suffix("telegram" if phone else "")
    if set_status:
        update_forum_topic_status(session_name, icon=icon, suffix=suffix)
    extra: Dict[str, Any] = {"mode": "user_turn"}
    if header:
        extra["header"] = header
    ok = send_telegram(
        session_name,
        sha_s or "-",
        body,
        extra=extra,
    )
    if ok is False:
        release_user_prompt(session_name, clean_u)
        return False
    return True


def notify_turn_ready(session_name: str, telemetry: Dict[str, Any]) -> bool:
    """Notify when a turn is ready for follow-up. Message comes first; status footer comes after."""
    cfg = _load_notify_cfg()
    if not _configured(cfg):
        return False

    telemetry = telemetry or {}
    bubbles = telemetry.get("turn_bubbles")
    if isinstance(bubbles, list) and bubbles:
        source_msg = str(bubbles[-1] or "")
    else:
        source_msg = str(telemetry.get("last_msg") or "")
    eng = str(telemetry.get("engine") or "").strip().lower()
    raw_msg = strip_tui_chrome_lines(_strip_legacy_turn_chrome(source_msg), engine=eng)
    if not is_usable_turn_text(raw_msg):
        return False

    fingerprint = _turn_fingerprint(telemetry)
    stamp = _turn_stamp_path(session_name)
    try:
        if stamp.exists() and stamp.read_text(encoding="utf-8").strip() == fingerprint:
            return False
    except Exception:
        pass

    event_id = ready_outbox_id(telemetry)
    if outbox_has(session_name, event_id):
        return False

    sha = str(telemetry.get("sha") or "")
    is_max_turns = bool(telemetry.get("is_max_turns")) or is_max_turns_prompt_text(raw_msg)
    is_error_turn = (
        bool(telemetry.get("is_error"))
        or "⚠️ **Engine / API Error**" in raw_msg
        or raw_msg.lstrip().startswith("🚨 [")
    )
    custom_keyboard = None
    if is_max_turns:
        raw_msg = format_max_turns_pause_card(session_name, telemetry)
        footer = "⏸️ Max turns reached · awaiting approval"
        tab_icon, tab_suffix = "🔐", "max-turns"
        custom_keyboard = build_max_turns_keyboard(session_name, sha)
    elif is_error_turn:
        smeta: Dict[str, Any] = {}
        try:
            from router.process import load_session_metadata
            smeta = load_session_metadata(session_name) or {}
        except Exception:
            smeta = {}
        err_engine = str(telemetry.get("engine") or smeta.get("engine") or "").strip()
        raw_model = str(smeta.get("model") or telemetry.get("model") or "").strip()
        err_provider = str(telemetry.get("provider") or smeta.get("provider") or "").strip()
        err_model = raw_model
        if ":" in raw_model:
            _p, _m = raw_model.split(":", 1)
            if not err_provider:
                err_provider = _p.strip()
            err_model = _m.strip()
        if not err_provider and err_engine == "goose":
            err_provider = "google"
        err_tier = str(telemetry.get("tier") or smeta.get("tier") or "").strip()
        meta_bits = []
        if err_engine:
            meta_bits.append(f"engine: `{err_engine}`")
        if err_provider:
            meta_bits.append(f"provider: `{err_provider}`")
        if err_model:
            meta_bits.append(f"model: `{err_model}`")
        if err_tier:
            meta_bits.append(f"tier: `{err_tier}`")
        if meta_bits and "provider: `" not in raw_msg:
            meta_line = " · ".join(meta_bits)
            if "⚠️ **Engine / API Error**" in raw_msg:
                raw_msg = raw_msg.replace("⚠️ **Engine / API Error**", f"⚠️ **Engine / API Error**\n{meta_line}", 1)
            else:
                raw_msg = f"{meta_line}\n\n{raw_msg}"
        footer = "❌ Error · turn blocked"
        tab_icon, tab_suffix = "⚠️", "error"
    else:
        try:
            turns = int(telemetry.get("user_turns") or 0)
        except (TypeError, ValueError):
            turns = 0
        if turns <= 0:
            turns = telemetry.get("assistant_turns") or 1
        footer = f"Ready ✅ · turn {turns}"
        tab_icon, tab_suffix = "✅", "ready"

    token, chat_id = _telegram_creds(cfg)
    telegram_ok = False
    tg_allowed = telegram_transmit_allowed(session_name)
    if token and chat_id and tg_allowed:
        # Topic tab flips to Ready (or Error / Max-turns) *before* the body posts.
        update_forum_topic_status(session_name, icon=tab_icon, suffix=tab_suffix, cfg=cfg)
        extra_turn: Dict[str, Any] = {"mode": "turn", "telemetry": telemetry, "footer": footer}
        if custom_keyboard is not None:
            extra_turn["keyboard"] = custom_keyboard
        if not send_telegram(
            session_name,
            sha,
            raw_msg,
            extra=extra_turn,
        ):
            # Roll back the tab if the body never left, so TG isn't stuck on Ready.
            _notify_fail(
                f"ready send false session={session_name} thread={dedicated_topic_id(session_name)}"
            )
            update_forum_topic_status(session_name, icon="⏳", suffix="vibing", cfg=cfg)
            return False
        try:
            send_telegram_documents(
                session_name,
                sha,
                collect_turn_attachments(session_name, raw_msg),
                extra={"mode": "turn"},
            )
        except Exception:
            pass
        telegram_ok = True

    try:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(fingerprint + "\n", encoding="utf-8")
    except Exception:
        pass
    outbox_record(session_name, event_id)
    send_bark(
        f"arouter turn: {session_name}",
        _excerpt(raw_msg, limit=500),
        extra={"copy": f"asessions {sha or session_name}"},
    )
    if (cfg.get("url") or "").strip():
        send_push(
            f"arouter turn: {session_name}",
            _excerpt(raw_msg, limit=700),
            extra={"tags": "speech_balloon", "session": session_name},
        )
    return True


def notify_session_finished(session_name: str, exit_code: Optional[int] = None) -> bool:
    """Idempotent: one push per session after the runner writes .exit. Message first, status footer after."""
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    if is_session_killed(session_name):
        return False
    cfg = _load_notify_cfg()
    if not _configured(cfg):
        return False

    stamp = _stamp_path(session_name)
    flat_stamp = _session_meta_dir() / f"{session_name}.notified"
    try:
        if stamp.exists() or flat_stamp.exists():
            return False
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text("1\n", encoding="utf-8")
    except Exception:
        try:
            flat_stamp.parent.mkdir(parents=True, exist_ok=True)
            flat_stamp.write_text("1\n", encoding="utf-8")
        except Exception:
            pass

    sha = None
    final_msg = None
    telemetry: Dict[str, Any] = {}
    try:
        from sessions.reader import get_session_completion_and_sha, get_session_turn_telemetry

        sha, final_msg = get_session_completion_and_sha(session_name)
        telemetry = get_session_turn_telemetry(session_name) or {}
    except Exception:
        pass

    if not final_msg:
        try:
            from router.process import get_log_path
            from router.fleet.engines.pane import extract_pane_answer
            from core.terminal import _ANSI_ALL_RE

            log_p = get_log_path(session_name)
            if log_p.is_file():
                raw_log = _ANSI_ALL_RE.sub("", log_p.read_text(encoding="utf-8", errors="replace"))
                final_msg = extract_pane_answer(raw_log)
        except Exception:
            pass

    if exit_code is None:
        try:
            from router.process import read_exit_code

            exit_code = read_exit_code(session_name)
        except Exception:
            exit_code = None

    target = sha or session_name
    sha_s = str(sha or "")[:8]
    shown = display_session_label(session_name)
    hijacked = exit_code in (124, 137)
    if hijacked:
        elapsed = session_run_seconds(session_name)
        status = "HIJACKED"
        footer = ""
        topic_icon, topic_suffix = "🏴‍☠️", "Hijacked"
        message_first_body = format_hijacked_card(session_name, elapsed)
    elif exit_code not in (None, 0):
        status = f"exited {exit_code}"
        footer = f"Exited ({exit_code}) · {shown} · {sha_s or target}"
        topic_icon, topic_suffix = "🏁", "Finished"
        message_first_body = ""
    else:
        status = "finished"
        footer = f"Finished 🏁 · {shown} · {sha_s or target}"
        topic_icon, topic_suffix = "🏁", "Finished"
        message_first_body = ""

    turn_stamp = _turn_stamp_path(session_name)
    if (not hijacked) and exit_code in (None, 0) and turn_stamp.exists() and telemetry.get("last_msg"):
        try:
            if turn_stamp.read_text(encoding="utf-8").strip() == _turn_fingerprint(telemetry):
                # Already posted the final turn — leave topic open; icon only.
                update_forum_topic_status(session_name, icon=topic_icon, suffix=topic_suffix, cfg=cfg)
                return True
        except Exception:
            pass

    last_u = telemetry.get("last_user_msg") or ""
    tg_allowed = telegram_transmit_allowed(session_name)
    if last_u and tg_allowed and not hijacked:
        mirror_user_turn_if_needed(session_name, str(last_u), sha=str(sha or ""))

    title = f"arouter {status}: {session_name}"
    if not message_first_body:
        message_first_body = _strip_legacy_turn_chrome(str(final_msg or "")) or (
            f"Session {session_name} {status}.\nOpen with: asessions {target}"
        )

    # Open/delete lifecycle: never close/collapse, and never mint a brand-new topic for an already-exited session.
    has_existing_topic = bool(dedicated_topic_id(session_name) or get_topic_record(session_name))
    if has_existing_topic:
        update_forum_topic_status(session_name, icon=topic_icon, suffix=topic_suffix, cfg=cfg)
    ok = False
    if tg_allowed and has_existing_topic and send_telegram(
        session_name,
        str(sha or ""),
        message_first_body,
        extra={"mode": "finished", "telemetry": telemetry, "footer": footer},
    ):
        ok = True
        try:
            send_telegram_documents(
                session_name,
                str(sha or ""),
                collect_turn_attachments(session_name, message_first_body),
                extra={"mode": "finished"},
            )
        except Exception:
            pass
    if send_bark(
        title,
        _excerpt(message_first_body, limit=500),
        extra={"session": session_name, "copy": f"asessions {target}"},
    ):
        ok = True
    if (cfg.get("url") or "").strip():
        if send_push(
            title,
            f"{message_first_body}\n\n{footer}",
            extra={"tags": "white_check_mark" if exit_code in (None, 0) else "warning", "session": session_name},
        ):
            ok = True
    return ok


def main() -> int:
    import time

    if len(sys.argv) >= 2 and sys.argv[1] in ("--ledger-status", "ledger"):
        rows = cross_check_ledger_sessions()
        print(f"Unclosed ledger topics: {len(rows)}")
        for r in rows:
            print(
                f"  tid={r['thread_id']:<6} session={r['session']:<24} "
                f"cid={r['canonical_id']:<32} engine={r.get('engine','-'):<7} "
                f"tier={r.get('tier','-'):<8} model={r.get('model','-'):<18} "
                f"status={r['status']} created={r['created']}"
            )
        return 0
    if len(sys.argv) >= 2 and sys.argv[1] == "--purge-unclosed":
        purged = purge_unclosed_ledger_topics()
        print(f"Purged {len(purged)} unclosed ledger topics: {purged}")
        return 0
    if len(sys.argv) >= 2 and sys.argv[1] in ("--delete-all-topics", "delete-all-topics"):
        deleted = delete_all_forum_topics(include_kept=True)
        print(f"Deleted {len(deleted)} forum topics: {deleted}")
        return 0
    if len(sys.argv) >= 2 and sys.argv[1] in ("--clear-general", "clear-general"):
        count = clear_forum_topic_messages("arouter-fleet")
        print(f"Cleared {count} messages in General.")
        return 0

    if len(sys.argv) < 2:
        print("Usage: python3 -m router.notify <session> [exit_code]", file=sys.stderr)
        return 2
    session = sys.argv[1]
    code = None
    if len(sys.argv) > 2:
        try:
            code = int(sys.argv[2])
        except ValueError:
            code = None
    time.sleep(0.4)
    notify_session_finished(session, exit_code=code)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
