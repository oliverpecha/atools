from __future__ import annotations
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from fleet.engines.pane import (
    _approval_overlay_live,
    _followup_composer_visible,
    _question_overlay_live,
    composer_ready_for_inject,
    composer_ready_for_steer,
    extract_pane_answer,
    pane_looks_idle_at_followup,
    parse_cursor_question,
)
from fleet.core.reconciler import reconcile_forum_topics
from fleet.supervisor import FLEET_SESSION_NAME, _fleet_log
from fleet.transports import broadcast_message
from fleet.engines.tmux_io import (
    _session_alive_for_inject,
    _tmux_send_hex,
    capture_pane,
    clear_live_composer,
    inject_live_reply,
    inject_question_overlay,
    inject_steer_reply,
)
from fleet.core.watcher import (
    _WATCH_STATE,
    _get_telemetry,
    _is_goose_session,
    _session_engine,
    _set_topic_phase,
    fingerprint_turn,
)
from router.process import (
    get_running_sessions,
    kill_session,
    list_active_tmux_sessions,
    load_session_metadata,
)
from fleet.timeouts import DEFAULT_TIMEOUTS as _FLEET_TIMEOUTS, load_fleet_timeouts

def _commands_facade():
    mod = sys.modules.get("fleet.core.commands")
    if mod is None:
        import fleet.core.commands as mod
    return mod


def _normalize_telegram_cli_text(raw: str) -> str:
    """Normalize mobile/desktop smart quotes and smart-dash flags without mangling prose."""
    text = (raw or "").strip()
    if not text:
        return ""
    text = text.translate(
        str.maketrans(
            {
                "\u201c": '"',
                "\u201d": '"',
                "\u201e": '"',
                "\u201f": '"',
                "\u2018": "'",
                "\u2019": "'",
                "\u201a": "'",
                "\u201b": "'",
            }
        )
    )
    # Convert leading em-dash / en-dash / minus directly attached to a flag name (e.g. —label -> --label)
    text = _commands_facade().re.sub(r"(^|\s)[\u2014\u2013\u2212](?=[A-Za-z][A-Za-z0-9_-]*)", r"\1--", text)
    return text

def _tokenize_telegram_launch_args(raw: str) -> List[str]:
    norm = _commands_facade()._normalize_telegram_cli_text(raw)
    if not norm:
        return []
    try:
        tokens = _commands_facade().shlex.split(norm)
    except ValueError:
        tokens = norm.split()
    return [t for t in tokens if t]

def _resolve_tier_cmd(tier: str, name: str, prompt: str) -> List[str]:
    arouter = _commands_facade().shutil.which("arouter") or "/root/atools/bin/arouter"
    tokens = _commands_facade()._tokenize_telegram_launch_args(prompt)
    if not tokens:
        return [arouter, "--detach", "--name", name, tier]
    return [arouter, "--detach", "--name", name, tier, *tokens]

def _delete_slash_command_msg(message_id: Optional[int]) -> None:
    if isinstance(message_id, int) and message_id > 0:
        try:
            from fleet.notify import delete_telegram_message

            delete_telegram_message(int(message_id))
        except Exception:
            pass

def handle_slash(
    command: str,
    args: str,
    message_id: Optional[int] = None,
    thread_id: Optional[int] = None,
) -> str:
    cmd = (command or "").strip().lstrip("/").split("@", 1)[0].lower()
    arg = (args or "").strip()

    if cmd in (
        "remove_all_topics",
        "remove-all-topics",
        "remove_inactive_topics",
        "remove-inactive-topics",
        "nuke_topics",
        "cleartopics",
        "ps",
        "sessions",
        "topics",
        "cheap",
        "balanced",
        "smart",
        "garbage-collector",
        "garbage_collector",
        "gc",
        "gctopics",
        "kill",
    ):
        _commands_facade()._delete_slash_command_msg(message_id)

    if cmd in ("thoughts", "thinking"):
        from fleet.notify import (
            forward_thinking_enabled,
            global_forward_thinking_enabled,
            resolve_session_by_topic,
            set_global_forward_thinking,
            set_topic_forward_thinking,
            topic_forward_thinking_override,
        )

        target_sess = ""
        if isinstance(thread_id, int) and thread_id > 1:
            target_sess = resolve_session_by_topic(thread_id) or ""

        low_arg = arg.lower()
        if not target_sess:
            if low_arg in ("on", "1", "true", "enable"):
                val = set_global_forward_thinking(True)
            elif low_arg in ("off", "0", "false", "disable", "mute"):
                val = set_global_forward_thinking(False)
            elif low_arg in ("toggle", ""):
                val = set_global_forward_thinking(not global_forward_thinking_enabled())
            else:
                val = global_forward_thinking_enabled()
            _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                _commands_facade().FLEET_SESSION_NAME,
                "-",
                f"💭 Global silent thinking cards: **{'ON' if val else 'OFF'}**.",
                extra={"mode": "system", "category": "lifecycle_controls", "disable_notification": True},
            )
            return f"thoughts:global:{'on' if val else 'off'}"

        if low_arg in ("on", "1", "true", "enable"):
            set_topic_forward_thinking(target_sess, True)
        elif low_arg in ("off", "0", "false", "disable", "mute"):
            set_topic_forward_thinking(target_sess, False)
        elif low_arg in ("default", "reset", "inherit"):
            set_topic_forward_thinking(target_sess, None)
        elif low_arg in ("toggle", ""):
            set_topic_forward_thinking(target_sess, not forward_thinking_enabled(target_sess))
        eff = forward_thinking_enabled(target_sess)
        ovr = topic_forward_thinking_override(target_sess)
        scope_note = "topic override" if isinstance(ovr, bool) else "inherits #General"
        _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
            target_sess,
            "-",
            f"💭 Silent thinking cards for `{target_sess}`: **{'ON' if eff else 'OFF'}** ({scope_note}).",
            extra={"mode": "status", "category": "lifecycle_controls", "disable_notification": True, "keyboard": []},
        )
        return f"thoughts:topic:{'on' if eff else 'off'}"

    if cmd in ("clear", "cls"):
        from fleet.notify import (
            clear_forum_topic_messages,
            delete_telegram_message,
            resolve_session_by_topic,
            schedule_telegram_message_delete,
        )
        target_sess = _commands_facade().FLEET_SESSION_NAME
        if isinstance(thread_id, int) and thread_id > 1:
            resolved = resolve_session_by_topic(thread_id)
            if resolved:
                target_sess = resolved
        extra_ids = [int(message_id)] if isinstance(message_id, int) and message_id > 0 else []
        deleted = clear_forum_topic_messages(target_sess, extra_ids=extra_ids)
        if target_sess == _commands_facade().FLEET_SESSION_NAME:
            _commands_facade().post_general_readme_card(pin=False)
        return f"clear: {deleted}"

    if cmd in ("readme", "help"):
        _commands_facade()._delete_slash_command_msg(message_id)
        _commands_facade().post_general_readme_card(pin=False)
        return "readme"

    if cmd in ("remove_all_topics", "remove-all-topics", "nuke_topics", "cleartopics"):
        import fleet.cards as _cards_mod
        from fleet.notify import (
            delete_all_forum_topics,
            delete_telegram_message,
            load_topics_registry,
            session_user_and_ready_excerpts,
        )
        if isinstance(message_id, int) and message_id > 0:
            try:
                delete_telegram_message(int(message_id))
            except Exception:
                pass
        pre_topics = (load_topics_registry().get("topics") or {}) if callable(load_topics_registry) else {}
        tid_meta: Dict[int, Dict[str, Any]] = {}
        for name, rec in list(pre_topics.items()):
            if not isinstance(rec, dict):
                continue
            try:
                tid = int(rec.get("thread_id") or 0)
            except (TypeError, ValueError):
                tid = 0
            if tid > 1:
                tid_meta[tid] = {
                    "session": str(rec.get("session") or name),
                    "sha": str(rec.get("sha") or "-")[:8],
                }
        removed_tids = delete_all_forum_topics(include_kept=True)
        try:
            facade = _commands_facade()
            list_fn = facade._tg_hook(
                "list_active_tmux_sessions",
                getattr(facade, "list_active_tmux_sessions", None),
            )
            kill_fn = facade._tg_hook(
                "kill_session",
                getattr(facade, "kill_session", None),
            )
            if callable(list_fn) and callable(kill_fn):
                active_now = set(list_fn() or [])
                for _tid in (removed_tids or []):
                    _sess = str((tid_meta.get(int(_tid)) or {}).get("session") or "").strip()
                    if _sess and _sess in active_now:
                        try:
                            kill_fn(_sess)
                        except Exception:
                            pass
        except Exception:
            pass
        if not removed_tids:
            _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                _commands_facade().FLEET_SESSION_NAME,
                "-",
                "No forum topics to remove.",
                extra={
                    "mode": "system",
                    "category": "lifecycle_controls",
                    "ttl_s": _commands_facade()._live_timer(
                        "empty_sweep_ttl_s",
                        _commands_facade()._EMPTY_SWEEP_TTL_S,
                        _commands_facade()._FLEET_TIMEOUTS.empty_sweep_ttl_s,
                    ),
                },
            )
            return "remove_all_topics: 0"
        removed_entries: List[Dict[str, Any]] = []
        for tid in removed_tids:
            info = tid_meta.get(int(tid)) or {"session": f"topic-{tid}", "sha": "-"}
            sess = info["session"]
            try:
                user_ex, ready_ex = session_user_and_ready_excerpts(sess)
            except Exception:
                user_ex, ready_ex = "", ""
            removed_entries.append(
                {
                    "session": sess,
                    "sha": info["sha"],
                    "user": user_ex,
                    "ready": ready_ex,
                }
            )
        batch_id = _commands_facade()._store_removed_batch(removed_entries)
        n_rem = len(removed_entries)
        all_header = f"🗑️ All {n_rem} {'topic has' if n_rem == 1 else 'topics have'} been removed."
        fmt_all = getattr(_cards_mod, "format_removed_all_summary_chunks", None)
        if callable(fmt_all):
            summary_chunks = fmt_all(
                removed_entries,
                display_label_fn=_commands_facade()._display_session,
            )
        else:
            raw_chunks = _cards_mod.format_removed_inactive_summary_chunks(
                removed_entries,
                display_label_fn=_commands_facade()._display_session,
            )
            summary_chunks = []
            nl = chr(10)
            for idx, chunk in enumerate(raw_chunks):
                if idx == 0 and nl in chunk:
                    summary_chunks.append(all_header + nl + chunk.split(nl, 1)[1])
                elif idx == 0:
                    summary_chunks.append(all_header)
                else:
                    summary_chunks.append(chunk)
        for idx, chunk in enumerate(summary_chunks):
            extra_rem: Dict[str, Any] = {"mode": "system", "category": "lifecycle_controls"}
            if idx == len(summary_chunks) - 1:
                extra_rem["keyboard"] = [[{"text": "options", "callback_data": f"remopts:{batch_id}"[:64]}]]
            _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                _commands_facade().FLEET_SESSION_NAME,
                "-",
                chunk,
                extra=extra_rem,
            )
        _commands_facade().bump_general_guide()
        return f"remove_all_topics: {len(removed_tids)}"

    if cmd in ("remove_inactive_topics", "remove-inactive-topics"):
        from fleet.cards import format_removed_inactive_summary_chunks
        from fleet.notify import (
            delete_forum_topic,
            load_topics_registry,
            session_user_and_ready_excerpts,
        )

        running_names = {
            str(e.get("session") or e.get("name") or "")
            for e in (_commands_facade()._tg_hook("get_running_sessions", _commands_facade().get_running_sessions)() or [])
            if isinstance(e, dict)
        }
        try:
            from router.process import list_active_tmux_sessions
            running_names |= set(list_active_tmux_sessions() or [])
        except Exception:
            pass
        topics = (load_topics_registry().get("topics") or {})
        removed_entries: List[Dict[str, Any]] = []
        for name, rec in list(topics.items()):
            if not isinstance(rec, dict):
                continue
            sess = str(rec.get("session") or name)
            if not sess or sess == _commands_facade().FLEET_SESSION_NAME or sess in running_names:
                continue
            if str(rec.get("state") or "") == "purged" or rec.get("keep"):
                continue
            try:
                if delete_forum_topic(sess):
                    try:
                        user_ex, ready_ex = session_user_and_ready_excerpts(sess)
                    except Exception:
                        user_ex, ready_ex = "", ""
                    removed_entries.append(
                        {
                            "session": sess,
                            "sha": str(rec.get("sha") or "-")[:8],
                            "user": user_ex,
                            "ready": ready_ex,
                        }
                    )
            except Exception:
                pass
        if not removed_entries:
            _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                _commands_facade().FLEET_SESSION_NAME,
                "-",
                "No inactive topics to remove.",
                extra={
                    "mode": "system",
                    "category": "lifecycle_controls",
                    "ttl_s": _commands_facade()._live_timer("empty_sweep_ttl_s", _commands_facade()._EMPTY_SWEEP_TTL_S, _commands_facade()._FLEET_TIMEOUTS.empty_sweep_ttl_s),
                },
            )
            return "remove_inactive_topics: 0"
        batch_id = _commands_facade()._store_removed_batch(removed_entries)
        summary_chunks = format_removed_inactive_summary_chunks(
            removed_entries,
            display_label_fn=_commands_facade()._display_session,
        )
        for idx, chunk in enumerate(summary_chunks):
            extra_rem: Dict[str, Any] = {"mode": "system", "category": "lifecycle_controls"}
            if idx == len(summary_chunks) - 1:
                extra_rem["keyboard"] = [[{"text": "options", "callback_data": f"remopts:{batch_id}"[:64]}]]
            _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                _commands_facade().FLEET_SESSION_NAME,
                "-",
                chunk,
                extra=extra_rem,
            )
        _commands_facade().bump_general_guide()
        try:
            _commands_facade().invalidate_sessions_cache()
        except Exception:
            pass
        return f"remove_inactive_topics: {len(removed_entries)}"

    if cmd in ("ps", "sessions", "topics"):
        return _commands_facade().handle_sessions_query(arg)

    if cmd in ("cheap", "balanced", "smart", "acheap", "abalanced", "asmart"):
        tier = cmd[1:] if cmd.startswith("a") else cmd
        if not arg:
            _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(_commands_facade().FLEET_SESSION_NAME, "-", f"Usage: /{cmd} <prompt>", extra={"mode": "system"})
            return f"usage: /{cmd} <prompt>"
        name = f"tg-{tier}-{int(_commands_facade().time.time())}"
        argv = _commands_facade()._resolve_tier_cmd(tier, name, arg)
        try:
            res = _commands_facade().subprocess.run(
                argv,
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            if res.returncode == 0:
                try:
                    _commands_facade().invalidate_sessions_cache()
                except Exception:
                    pass
                stdout_txt = str(getattr(res, "stdout", "") or "")
                m_sess = _commands_facade().re.search(r"Detached session '([^']+)' spawned", stdout_txt)
                resolved_name = m_sess.group(1).strip() if m_sess else name
                m_cid = _commands_facade().re.search(r"canonical ID:\s*([A-Za-z0-9_-]+)", stdout_txt)
                spawn_sha = m_cid.group(1)[:8] if m_cid else "-"
                m_prompt = _commands_facade().re.search(r"\[arouter\] Prompt:\s*(.+)", stdout_txt)
                resolved_prompt = m_prompt.group(1).strip() if m_prompt else arg
                # Record user prompt in state & user_stamp so the initial prompt shows once at the top of the new topic
                sess_state = _commands_facade()._WATCH_STATE.setdefault(resolved_name, {})
                sess_state["last_tg_user_prompt"] = resolved_prompt
                from fleet.notify import remember_user_prompt, send_chat_action

                remember_user_prompt(resolved_name, resolved_prompt)
                send_chat_action(resolved_name, action="typing")
                try:
                    rec = _commands_facade()._sessions_topic_meta(resolved_name, spawn_sha)
                    tid = int(rec.get("thread_id") or 0)
                    if tid and _commands_facade()._topic_deeplink(tid):
                        _commands_facade()._send_open_topic_banner(
                            resolved_name,
                            spawn_sha,
                            f"⚡ Started `{_commands_facade()._display_session(resolved_name)}`",
                            thread_id=tid,
                        )
                except Exception:
                    pass
                return f"spawned {tier}:{resolved_name}"
            err = (res.stderr or res.stdout or "").strip().splitlines()
            hint = err[-1] if err else f"exit {res.returncode}"
            _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(_commands_facade().FLEET_SESSION_NAME, "-", f"⚠️ Failed to spawn {name}: {hint}", extra={"mode": "system"})
            return f"spawn failed {cmd}:{name}: {hint}"
        except Exception as exc:
            return f"spawn failed {cmd}:{name}: {exc}"

    if cmd == "topics":
        try:
            from fleet.notify import load_topics_registry

            topics = (load_topics_registry().get("topics") or {})
        except Exception:
            topics = {}
        now_ts = _commands_facade().time.time()
        open_lines: List[str] = []
        closed_lines: List[str] = []
        for name in sorted(topics, key=lambda n: str(n)):
            rec = topics.get(name)
            if not isinstance(rec, dict):
                continue
            st = str(rec.get("state") or "?")
            if st == "purged":
                continue
            keep = " 📌" if rec.get("keep") else ""
            ref = rec.get("last_active_at") or rec.get("closed_at") or rec.get("created_at") or 0
            try:
                dt = max(0.0, now_ts - float(ref))
            except (TypeError, ValueError):
                dt = 0.0
            if dt < 3600:
                age = f"{int(dt // 60)}m"
            elif dt < 86400:
                age = f"{dt / 3600:.1f}h"
            else:
                age = f"{dt / 86400:.1f}d"
            line = f"• {name} [{st}]{keep} · {age}"
            if st in ("working", "ready"):
                open_lines.append(line)
            else:
                closed_lines.append(line)
        parts = ["📂 Forum Topics", "Open:"]
        parts.extend(open_lines or ["(none)"])
        parts.append("Closed:")
        parts.extend(closed_lines or ["(none)"])
        _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(_commands_facade().FLEET_SESSION_NAME, "-", "\n".join(parts), extra={"mode": "system"})
        return "topics"

    if cmd in ("garbage-collector", "garbage_collector", "gc", "gctopics"):
        try:
            summary = _commands_facade()._tg_hook("reconcile_forum_topics", _commands_facade().reconcile_forum_topics)()
        except Exception as exc:
            _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(_commands_facade().FLEET_SESSION_NAME, "-", f"⚠️ Garbage Collector failed: {exc}", extra={"mode": "system"})
            return "garbage-collector failed"
        text = (
            f"♻️ Garbage Collector: closed {len(summary.get('closed') or [])}, "
            f"purged {len(summary.get('purged') or [])}, "
            f"reopened {len(summary.get('reopened') or [])}"
        )
        _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(_commands_facade().FLEET_SESSION_NAME, "-", text, extra={"mode": "system"})
        try:
            _commands_facade().invalidate_sessions_cache()
        except Exception:
            pass
        return "garbage-collector"

    if cmd == "kill":
        session = arg.split()[0] if arg else ""
        if not session:
            _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(_commands_facade().FLEET_SESSION_NAME, "-", "Usage: /kill <session>", extra={"mode": "system"})
            return "usage: /kill <session>"
        try:
            code = _commands_facade()._tg_hook("kill_session", _commands_facade().kill_session)(session)
            # close_forum_topic permanently disabled
        except Exception as exc:
            return f"kill failed: {exc}"
        if code == 0:
            try:
                from fleet.notify import begin_telegram_kill
                begin_telegram_kill(session)
            except Exception:
                pass
            try:
                _commands_facade().invalidate_sessions_cache()
            except Exception:
                pass
        msg = f"🛑 `{session}` was killed." if code == 0 else f"⚠️ Kill status {code}: `{session}`"
        _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(_commands_facade().FLEET_SESSION_NAME, "-", msg, extra={"mode": "system"})
        return f"killed {session}" if code == 0 else f"kill status {code}: {session}"

    return f"unknown command: /{cmd}"

_BOT_COMMANDS: List[Dict[str, str]] = [
    {"command": "sessions", "description": "List active & recent sessions"},
    {"command": "cheap", "description": "Spawn cheap tier session [--label X] [--timeout 1h]"},
    {"command": "balanced", "description": "Spawn balanced tier session [--label X] [--timeout 1h]"},
    {"command": "smart", "description": "Spawn smart tier session [--label X] [--timeout 1h]"},
    {"command": "clear", "description": "Clear General topic bot messages"},
    {"command": "remove_all_topics", "description": "Remove all session forum topics"},
    {"command": "remove_inactive_topics", "description": "Remove inactive forum topics (keeps active sessions)"},
    {"command": "gc", "description": "Run garbage collector on stale sessions"},
    {"command": "kill", "description": "Kill a running session by label"},
]

def sync_bot_commands() -> bool:
    """Register slash commands so Telegram autocompletes when you type /."""
    import json
    from fleet.notify import _load_notify_cfg, _post, _telegram_creds

    cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    if not token:
        return False
    url = f"https://api.telegram.org/bot{token}/setMyCommands"
    headers = {"Content-Type": "application/json; charset=utf-8"}
    scopes: List[Optional[Dict[str, Any]]] = [None, {"type": "all_group_chats"}]
    if chat_id:
        scopes.append({"type": "chat", "chat_id": chat_id})
    ok = False
    for scope in scopes:
        payload: Dict[str, Any] = {"commands": _commands_facade()._BOT_COMMANDS}
        if scope:
            payload["scope"] = scope
        try:
            _post(url, json.dumps(payload).encode("utf-8"), headers, timeout=8.0)
            ok = True
        except Exception:
            pass
    return ok

def parse_slash_spawn_args(arg: str) -> tuple[str, str, str]:
    """Parse `/balanced [--label name] [--timeout 1h] prompt` into (label, timeout, prompt)."""
    import shlex

    raw = (arg or "").strip()
    if not raw:
        return "", "", ""
    try:
        tokens = shlex.split(raw, posix=True)
    except ValueError:
        tokens = raw.split()
    label = ""
    timeout = ""
    prompt_parts: List[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("-l", "--label", "-n", "--name") and i + 1 < len(tokens):
            label = tokens[i + 1]
            i += 2
            continue
        if tok.startswith("--label=") or tok.startswith("--name="):
            label = tok.split("=", 1)[1]
            i += 1
            continue
        if tok in ("-t", "--timeout") and i + 1 < len(tokens):
            timeout = tokens[i + 1]
            i += 2
            continue
        if tok.startswith("--timeout="):
            timeout = tok.split("=", 1)[1]
            i += 1
            continue
        prompt_parts.append(tok)
        i += 1
    return label.strip(), timeout.strip(), " ".join(prompt_parts).strip()
