from __future__ import annotations
import hashlib
import json
import math
import threading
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
from fleet.transports.telegram import topics as _tg_topics
from fleet import cards as _fleet_cards
from fleet.debrief import (
    _git_dirty_count,
    format_max_turns_pause_card,
    format_session_debrief,
    session_user_and_ready_excerpts,
)
from core.labels import label_depth_level
from fleet.notifiers.bark import bark_url as _bark_url
from fleet.transports.telegram import api as _tg_api
from fleet import state as _fleet_state
from fleet.timeouts import DEFAULT_TIMEOUTS as _FLEET_TIMEOUTS, load_fleet_timeouts
from fleet.transports.telegram import topic_store as _tg_topic_store
from fleet.formatting import (
    chunk_text as _chunk_text,
    excerpt as _excerpt,
    split_utf16 as _split_utf16,
    utf16_len as _utf16_len,
)
from fleet.transports.telegram import topic_ledger as _tg_topic_ledger
from fleet.transports.telegram import attachments as _tg_attach
from fleet.transports.telegram import ephemeral as _tg_ephem
from fleet.transports.telegram.keyboards import (
    build_context_keyboard,
    build_kill_autoclose_keyboard,
    build_let_go_autoclose_keyboard,
    build_max_turns_keyboard,
    build_purged_topic_keyboard,
    build_ready_options_menu,
)
from fleet.formatting import (
    html_esc as _html_esc,
    markdown_to_telegram_html,
)
from fleet.notifiers.bark import send_bark as _fleet_send_bark
from fleet.notifiers.push import send_push as _fleet_send_push

def _notify_facade():
    mod = sys.modules.get("fleet.notify")
    if mod is None:
        import fleet.notify as mod
    return mod


_MAX_TURNS_PROMPT_RE = re.compile(
    r"I've reached the maximum number of actions I can do without user input\.?\s*Would you like me to continue\?",
    re.I,
)

is_max_turns_prompt_text = _fleet_cards.is_max_turns_prompt_text

format_telegram_header = _fleet_cards.format_telegram_header

format_turn_message_first = _fleet_cards.format_turn_message_first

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

strip_tui_chrome_lines = _fleet_cards.strip_tui_chrome_lines

is_usable_turn_text = _fleet_cards.is_usable_turn_text

_strip_legacy_turn_chrome = _fleet_cards.strip_legacy_turn_chrome

def send_push(title: str, message: str, extra: Optional[Dict[str, str]] = None) -> bool:
    return _fleet_send_push(
        title,
        message,
        extra=extra,
        cfg_loader=_notify_facade()._load_notify_cfg,
        post_fn=_notify_facade()._post,
    )

def send_bark(title: str, message: str, extra: Optional[Dict[str, Any]] = None) -> bool:
    return _fleet_send_bark(
        title,
        message,
        extra=extra,
        cfg_loader=_notify_facade()._load_notify_cfg,
        post_fn=_notify_facade()._post,
        excerpt_fn=_excerpt,
    )

def send_telegram(
    session_name: str,
    sha: str,
    text: str,
    extra: Optional[Dict[str, Any]] = None,
) -> Any:
    return _tg_api.send_telegram(
        session_name,
        sha,
        text,
        extra=extra,
        cfg_loader=_notify_facade()._load_notify_cfg,
        creds_fn=_notify_facade()._telegram_creds,
        transmit_allowed_fn=_notify_facade().telegram_transmit_allowed,
        get_or_create_topic_fn=_notify_facade().get_or_create_forum_topic,
        notify_fail_fn=_notify_facade()._notify_fail,
        strip_legacy_fn=_notify_facade()._strip_legacy_turn_chrome,
        chunk_text_fn=_chunk_text,
        build_keyboard_fn=build_context_keyboard,
        format_turn_fn=_notify_facade().format_turn_message_first,
        md_to_html_fn=markdown_to_telegram_html,
        utf16_len_fn=_utf16_len,
        post_fn=_notify_facade()._post,
        message_id_fn=_notify_facade()._telegram_message_id,
        remember_topic_message_fn=_notify_facade().remember_topic_message,
        acknowledge_fn=_notify_facade().acknowledge_incoming_message,
        schedule_delete_fn=_notify_facade().schedule_telegram_message_delete,
    )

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
    if clean_u.lstrip().startswith(("<system_reminder>", "<user_info>")):
        return False
    if clean_u.lstrip().startswith(("<system_reminder>", "<user_info>")):
        return False
    _notify_facade().clear_awaiting_prompt_card(session_name)
    # If the user typed this prompt inside Telegram, don't echo it back at them.
    if skip_text and _notify_facade()._prompts_match(clean_u, skip_text):
        _notify_facade().remember_user_prompt(session_name, clean_u)
        return False
    if not _notify_facade().claim_user_prompt(session_name, clean_u):
        return False

    sha_s = str(sha or "").strip()
    phone = str(source or "vps").strip().lower() == "phone"
    header = ""
    if phone:
        header = f"📱 Phone · {_notify_facade().display_session_label(session_name)}"
        icon, suffix = "📱", "Phone"
        body = clean_u
    else:
        icon, suffix = "👤", "VPS"
        body = _notify_facade().format_vps_followup_card(clean_u)
    if launch:
        header = ""
        body = _notify_facade().format_launch_card(
            session_name, clean_u, source="phone" if phone else "vps"
        )
        icon, suffix = _notify_facade().launch_forum_icon_and_suffix("telegram" if phone else "")
    if set_status:
        _notify_facade().update_forum_topic_status(session_name, icon=icon, suffix=suffix)
    extra: Dict[str, Any] = {"mode": "user_turn"}
    if header:
        extra["header"] = header
    ok = _notify_facade().send_telegram(
        session_name,
        sha_s or "-",
        body,
        extra=extra,
    )
    if ok is False:
        _notify_facade().release_user_prompt(session_name, clean_u)
        return False
    return True

def notify_turn_ready(session_name: str, telemetry: Dict[str, Any]) -> bool:
    """Notify when a turn is ready for follow-up. Message comes first; status footer comes after."""
    cfg = _notify_facade()._load_notify_cfg()
    if not _notify_facade()._configured(cfg):
        return False

    telemetry = telemetry or {}
    bubbles = telemetry.get("turn_bubbles")
    if isinstance(bubbles, list) and bubbles:
        source_msg = str(bubbles[-1] or "")
    else:
        source_msg = str(telemetry.get("last_msg") or "")
    eng = str(telemetry.get("engine") or "").strip().lower()
    raw_msg = _notify_facade().strip_tui_chrome_lines(_notify_facade()._strip_legacy_turn_chrome(source_msg), engine=eng)
    if not _notify_facade().is_usable_turn_text(raw_msg):
        return False

    fingerprint = _notify_facade()._turn_fingerprint(telemetry)
    stamp = _notify_facade()._turn_stamp_path(session_name)
    try:
        if stamp.exists() and stamp.read_text(encoding="utf-8").strip() == fingerprint:
            return False
    except Exception:
        pass

    event_id = _notify_facade().ready_outbox_id(telemetry)
    if _notify_facade().outbox_has(session_name, event_id):
        return False

    sha = str(telemetry.get("sha") or "")
    is_max_turns = bool(telemetry.get("is_max_turns")) or _notify_facade().is_max_turns_prompt_text(raw_msg)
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
        try:
            _notify_facade().upsert_topic_record(session_name, last_ready_msg=raw_msg[:1500])
        except Exception:
            pass
        try:
            _notify_facade().upsert_topic_record(session_name, last_ready_msg=raw_msg[:1500])
        except Exception:
            pass

    token, chat_id = _notify_facade()._telegram_creds(cfg)
    telegram_ok = False
    tg_allowed = _notify_facade().telegram_transmit_allowed(session_name)
    if token and chat_id and tg_allowed:
        # Topic tab flips to Ready (or Error / Max-turns) *before* the body posts.
        _notify_facade().update_forum_topic_status(session_name, icon=tab_icon, suffix=tab_suffix, cfg=cfg)
        turn_category = "error_approval" if (is_max_turns or is_error_turn) else "transcript"
        extra_turn: Dict[str, Any] = {
            "mode": "turn",
            "category": turn_category,
            "telemetry": telemetry,
            "footer": footer,
        }
        if custom_keyboard is not None:
            extra_turn["keyboard"] = custom_keyboard
        if not _notify_facade().send_telegram(
            session_name,
            sha,
            raw_msg,
            extra=extra_turn,
        ):
            # Roll back the tab if the body never left, so TG isn't stuck on Ready.
            _notify_facade()._notify_fail(
                f"ready send false session={session_name} thread={_notify_facade().dedicated_topic_id(session_name)}"
            )
            _notify_facade().update_forum_topic_status(session_name, icon="⏳", suffix="vibing", cfg=cfg)
            return False
        try:
            _notify_facade().send_telegram_documents(
                session_name,
                sha,
                _notify_facade().collect_turn_attachments(session_name, raw_msg),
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
    _notify_facade().outbox_record(session_name, event_id)
    if tg_allowed:
        _notify_facade().send_bark(
            f"arouter turn: {session_name}",
            _excerpt(raw_msg, limit=500),
            extra={"copy": f"asessions {sha or session_name}"},
        )
        if (cfg.get("url") or "").strip():
            _notify_facade().send_push(
                f"arouter turn: {session_name}",
                _excerpt(raw_msg, limit=700),
                extra={"tags": "speech_balloon", "session": session_name},
            )
    return telegram_ok if not tg_allowed else True

def notify_session_finished(session_name: str, exit_code: Optional[int] = None) -> bool:
    """Idempotent: one push per session after the runner writes .exit. Message first, status footer after."""
    if _notify_facade().os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    if _notify_facade().is_session_killed(session_name):
        return False
    cfg = _notify_facade()._load_notify_cfg()
    if not _notify_facade()._configured(cfg):
        return False

    tg_allowed = _notify_facade().telegram_transmit_allowed(session_name)
    _rec_pre = _notify_facade().get_topic_record(session_name)
    has_existing_topic_pre = bool(
        _notify_facade().dedicated_topic_id(session_name)
        or (isinstance(_rec_pre, dict) and str(_rec_pre.get("state") or "") != "purged" and int(_rec_pre.get("thread_id") or 0) > 0)
    )

    stamp = _notify_facade()._stamp_path(session_name)
    flat_stamp = _notify_facade()._session_meta_dir() / f"{session_name}.notified"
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

    if not tg_allowed and not has_existing_topic_pre:
        return False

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
            from router.engines.pane import extract_pane_answer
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
    shown = _notify_facade().display_session_label(session_name)
    rec = _notify_facade().get_topic_record(session_name) or {}
    is_starred = bool(rec.get("keep"))
    hijacked = exit_code in (124, 137)
    if is_starred and hijacked:
        # Starred topics stay preserved as ⭐️ starred — skip Hijacked status & card.
        _notify_facade().update_forum_topic_status(session_name, icon="⭐️", suffix="starred", cfg=cfg)
        return True
    if hijacked:
        elapsed = _notify_facade().session_run_seconds(session_name)
        status = "HIJACKED"
        footer = ""
        topic_icon, topic_suffix = "🏴‍☠️", "Hijacked"
        message_first_body = _notify_facade().format_hijacked_card(session_name, elapsed)
    elif exit_code not in (None, 0):
        status = f"exited {exit_code}"
        _ftail = sha_s or (target if target not in (shown, session_name) else "")
        footer = f"Exited ({exit_code}) · {shown}" + (f" · {_ftail}" if _ftail else "")
        topic_icon, topic_suffix = "🏁", "Finished"
        message_first_body = ""
    else:
        status = "finished"
        _ftail = sha_s or (target if target not in (shown, session_name) else "")
        footer = f"Finished 🏁 · {shown}" + (f" · {_ftail}" if _ftail else "")
        topic_icon, topic_suffix = "🏁", "Finished"
        message_first_body = ""
    if is_starred:
        topic_icon, topic_suffix = "⭐️", "starred"

    turn_stamp = _notify_facade()._turn_stamp_path(session_name)
    if (not hijacked) and turn_stamp.exists() and telemetry.get("last_msg"):
        try:
            if turn_stamp.read_text(encoding="utf-8").strip() == _notify_facade()._turn_fingerprint(telemetry):
                # Already posted the final turn — leave topic open; icon only.
                _notify_facade().update_forum_topic_status(session_name, icon=topic_icon, suffix=topic_suffix, cfg=cfg)
                return True
        except Exception:
            pass

    last_u = telemetry.get("last_user_msg") or ""
    tg_allowed = _notify_facade().telegram_transmit_allowed(session_name)
    if last_u and tg_allowed and not hijacked:
        _notify_facade().mirror_user_turn_if_needed(session_name, str(last_u), sha=str(sha or ""))

    title = f"arouter {status}: {session_name}"
    if not message_first_body:
        message_first_body = _notify_facade()._strip_legacy_turn_chrome(str(final_msg or "")) or (
            f"Session {session_name} {status}.\nOpen with: asessions {target}"
        )

    # Open/delete lifecycle: never close/collapse, and never mint a brand-new topic for an already-exited or purged session.
    _rec_exit = _notify_facade().get_topic_record(session_name)
    has_existing_topic = bool(
        _notify_facade().dedicated_topic_id(session_name)
        or (isinstance(_rec_exit, dict) and str(_rec_exit.get("state") or "") != "purged" and int(_rec_exit.get("thread_id") or 0) > 0)
    )
    if has_existing_topic:
        _notify_facade().update_forum_topic_status(session_name, icon=topic_icon, suffix=topic_suffix, cfg=cfg)
    ok = False
    if tg_allowed and has_existing_topic and _notify_facade().send_telegram(
        session_name,
        str(sha or ""),
        message_first_body,
        extra={"mode": "finished", "telemetry": telemetry, "footer": footer},
    ):
        ok = True
        try:
            _notify_facade().send_telegram_documents(
                session_name,
                str(sha or ""),
                _notify_facade().collect_turn_attachments(session_name, message_first_body),
                extra={"mode": "finished"},
            )
        except Exception:
            pass
    if tg_allowed:
        if _notify_facade().send_bark(
            title,
            _excerpt(message_first_body, limit=500),
            extra={"session": session_name, "copy": f"asessions {target}"},
        ):
            ok = True
        if (cfg.get("url") or "").strip():
            if _notify_facade().send_push(
                title,
                f"{message_first_body}\n\n{footer}",
                extra={"tags": "white_check_mark" if exit_code in (None, 0) else "warning", "session": session_name},
            ):
                ok = True
    return ok

def main() -> int:
    import time

    if len(sys.argv) >= 2 and sys.argv[1] in ("--ledger-status", "ledger"):
        rows = _notify_facade().cross_check_ledger_sessions()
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
        purged = _notify_facade().purge_unclosed_ledger_topics()
        print(f"Purged {len(purged)} unclosed ledger topics: {purged}")
        return 0
    if len(sys.argv) >= 2 and sys.argv[1] in (
        "--remove-all-topics",
        "remove-all-topics",
        "--delete-all-topics",
        "delete-all-topics",
    ):
        removed = _notify_facade().delete_all_forum_topics(include_kept=True)
        print(f"Removed {len(removed)} forum topics: {removed}")
        return 0
    if len(sys.argv) >= 2 and sys.argv[1] in ("--clear-general", "clear-general"):
        count = _notify_facade().clear_forum_topic_messages("arouter-fleet")
        print(f"Cleared {count} messages in General.")
        return 0

    if len(sys.argv) < 2:
        print("Usage: python3 -m fleet.notify <session> [exit_code]", file=sys.stderr)
        return 2
    session = sys.argv[1]
    code = None
    if len(sys.argv) > 2:
        try:
            code = int(sys.argv[2])
        except ValueError:
            code = None
    time.sleep(0.4)
    _notify_facade().notify_session_finished(session, exit_code=code)
    return 0
