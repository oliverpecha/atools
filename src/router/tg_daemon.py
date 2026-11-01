"""arouter fleet daemon: 2s turn watcher + Telegram control plane.

Key accuracy guarantees (WI-TOOLS-17):
1. Bottom-Up Latest-Turn Extraction: When scraping a tmux pane, scans upward from
   '-> Add a follow-up' and stops at the last tool-execution / diff block or user
   prompt banner, stripping all '▎+' diff lines, 'Edited/Read/Grepped' tool headers,
   and '... lines hidden · ctrl+o' noise so only the assistant's final answer is sent.
2. Post-Reply Snapshot Guard: When a swipe-reply is injected into a live session,
   records the current fingerprint so the watcher never re-sends the old screen.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from router.process import (
    get_running_sessions,
    kill_session,
    list_active_tmux_sessions,
)

FLEET_SESSION_NAME = "arouter-fleet"

_WATCH_STATE: Dict[str, Dict[str, Any]] = {}

_IDLE_HINTS = (
    "follow-up",
    "add a follow-up",
    "auto-review",
)

_HEADER_RE = re.compile(r"\[\s*([^|\]]+?)(?:\s*\|\s*([^\]]+?))?\s*\]")

# Matches TUI chrome, tool diffs ('▎+'), tool headers ('Edited', 'Read', '$'), and folding hints
_CHROME_DROP_RE = re.compile(
    r"^\s*(?:"
    r"Cursor Agent|v\d{4}\.\d+|Tip:|→\s*Add a follow-up|Auto-review|~/|"
    r"\d+\s+task|Auto\s*·|[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏◐◓◑◒⠠⠛⠰]+|"
    r"▎[+\-\s].*|…\s*truncated.*ctrl\+r.*|…\s*\d+.*hidden.*ctrl\+o.*|"
    r"(?:Edited|Read|Grepped|Globbed|Searched|Monitored)\s+\S+.*|"
    r"\$\s+.*"
    r")$",
    re.I,
)

# Boundary markers indicating tool execution blocks above the final assistant conclusion
_TOOL_BOUNDARY_RE = re.compile(
    r"^\s*(?:"
    r"▎[+\-\s]|…\s*truncated.*ctrl\+r|…\s*\d+.*hidden.*ctrl\+o|"
    r"(?:Edited|Read|Grepped|Globbed)\s+\S+|Monitored background tasks|"
    r"\$\s+\S+"
    r")",
    re.I,
)


def pane_looks_idle_at_followup(pane_text: str) -> bool:
    """True when captured pane looks like Cursor CLI waiting at a follow-up prompt."""
    if not pane_text:
        return False
    lines = [ln.rstrip() for ln in pane_text.splitlines()]
    nonempty = [ln for ln in lines if ln.strip()]
    if not nonempty:
        return False

    tail = nonempty[-10:]
    last_stripped = nonempty[-1].strip()
    last_lstrip = last_stripped.lstrip()
    tail_lower = "\n".join(tail).lower()

    if (
        last_lstrip.startswith("❯")
        or last_lstrip.startswith("›")
        or last_lstrip.startswith("»")
        or last_lstrip == ">"
        or last_lstrip.startswith("> ")
        or re.match(r"^>\s*$", last_stripped)
    ):
        return True

    end = nonempty[-3:]
    end_joined = "\n".join(end)
    end_lower = end_joined.lower()
    spinner_chars = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏", "◐", "◓", "◑", "◒")
    if any(ch in end_joined for ch in spinner_chars):
        return False
    for word in ("thinking", "generating", "streaming", "working", "running"):
        if re.search(rf"\b{word}\b", end_lower):
            return False

    for hint in _IDLE_HINTS:
        if hint in tail_lower:
            return True

    for ln in reversed(tail):
        s = ln.strip()
        if s in (">", "❯") or s.startswith("❯") or re.match(r"^>\s*$", s):
            return True

    return False


def extract_pane_answer(pane_text: str, prompt: str = "") -> str:
    """Extract ONLY the latest assistant response at the bottom of the tmux pane.

    Scans upward from '-> Add a follow-up' so old tool diffs ('▎+'), 'Edited file +N',
    and shell output blocks higher up in scrollback never pollute or crowd out the
    final assistant answer.
    """
    if not pane_text:
        return ""
    raw_lines = [ln.rstrip() for ln in pane_text.splitlines()]

    # 1. Cut everything from '→ Add a follow-up' (or footer HUD) downward
    cut_idx = len(raw_lines)
    for idx in range(len(raw_lines) - 1, -1, -1):
        low = raw_lines[idx].lower()
        if "add a follow-up" in low or "ctrl+c to stop" in low:
            cut_idx = idx
            break
    body_lines = raw_lines[:cut_idx]

    # 2. Scan upward from the bottom to find the last tool/diff block or prompt echo.
    #    Once we have collected non-empty assistant answer lines at the bottom, hitting
    #    a tool boundary ('▎+', 'Edited ...', 'Read ...', 'ctrl+o to expand') means
    #    everything above that point is pre-conclusion tool noise!
    prompt_norm = (prompt or "").strip().lower()
    collected_rev: List[str] = []
    seen_prose = False

    for idx in range(len(body_lines) - 1, -1, -1):
        ln = body_lines[idx]
        s = ln.strip()
        if not s:
            if collected_rev and collected_rev[-1] != "":
                collected_rev.append("")
            continue

        if s.startswith("🚀 [") or s.startswith("ℹ️  [arouter]") or set(s) <= {"─", "═", "-"}:
            if seen_prose:
                break
            continue

        if prompt_norm and s.lower() == prompt_norm:
            if seen_prose:
                break
            continue

        # If we already have substantial prose/table at the bottom and hit a tool/diff line, stop scanning upward!
        if _TOOL_BOUNDARY_RE.match(s):
            if seen_prose and len(collected_rev) >= 2:
                break
            continue

        if _CHROME_DROP_RE.match(s):
            continue

        seen_prose = True
        collected_rev.append(ln)

    cleaned = list(reversed(collected_rev))
    while cleaned and cleaned[0] == "":
        cleaned.pop(0)
    while cleaned and cleaned[-1] == "":
        cleaned.pop()
    return "\n".join(cleaned).strip()


def capture_pane(session_name: str) -> str:
    """Capture tmux pane text (-J joins wrapped lines); return empty string on error."""
    if not session_name or not shutil.which("tmux"):
        return ""
    try:
        res = subprocess.run(
            ["tmux", "capture-pane", "-p", "-J", "-S", "-200", "-t", session_name],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        if res.returncode != 0:
            return ""
        return res.stdout or ""
    except Exception:
        return ""


def fingerprint_turn(telemetry: Optional[Dict[str, Any]]) -> str:
    tel = telemetry or {}
    last_msg = tel.get("last_msg") or ""
    if not isinstance(last_msg, str):
        last_msg = str(last_msg)
    # Hash the FULL message (plus its tail) so a new short reply ('ok') at the bottom always produces a new fingerprint
    msg_hash = hashlib.sha256(last_msg.encode("utf-8")).hexdigest()[:16] if last_msg else ""
    return "|".join(
        [
            str(tel.get("sha") or ""),
            str(tel.get("assistant_turns") or 0),
            str(tel.get("last_role") or ""),
            msg_hash,
        ]
    )


def _get_telemetry(session: str) -> Dict[str, Any]:
    try:
        from sessions.reader import get_session_turn_telemetry

        data = get_session_turn_telemetry(session)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _notify_turn(session: str, telemetry: Dict[str, Any]) -> bool:
    try:
        from router.notify import notify_turn_ready

        return bool(notify_turn_ready(session, telemetry))
    except Exception:
        return False


def watch_turns_once(
    now: float | None = None,
    idle_grace: float = 2.5,
    state: dict | None = None,
) -> list:
    """One watcher tick; return session names notified this tick."""
    if state is None:
        state = _WATCH_STATE
    ts = time.time() if now is None else float(now)
    notified: List[str] = []

    try:
        sessions = get_running_sessions()
    except Exception:
        sessions = []

    seen: set[str] = set()
    for entry in sessions:
        if not isinstance(entry, dict):
            continue
        session = entry.get("session") or entry.get("name") or ""
        if not session or session == FLEET_SESSION_NAME:
            continue
        seen.add(session)

        pane_txt = capture_pane(session)
        pane_idle = pane_looks_idle_at_followup(pane_txt)
        telemetry = dict(_get_telemetry(session) or {})
        last_role = (telemetry.get("last_role") or "").strip()

        # Always extract the clean bottom-up pane answer when the pane is idle at 'Add a follow-up'.
        # If the transcript is missing, stale, or shorter than the rendered pane answer, prefer the clean pane answer!
        if pane_idle:
            scraped = extract_pane_answer(pane_txt, prompt=str(entry.get("prompt") or ""))
            if scraped:
                transcript_msg = str(telemetry.get("last_msg") or "").strip()
                # Prefer scraped pane answer when transcript didn't resolve or doesn't match the bottom of the screen
                if not transcript_msg or (scraped[-80:] not in transcript_msg):
                    telemetry["last_msg"] = scraped
                telemetry["last_role"] = "assistant"
                if not telemetry.get("assistant_turns"):
                    telemetry["assistant_turns"] = 1
                last_role = "assistant"

        idle = (last_role == "assistant") and pane_idle

        sess_state = state.setdefault(session, {})
        if not idle:
            sess_state.pop("idle_since", None)
            continue

        fp = fingerprint_turn(telemetry)
        # If the user just sent a swipe-reply, wait until the fingerprint changes from pre_reply_fp!
        if sess_state.get("await_change_from") == fp:
            continue
        else:
            sess_state.pop("await_change_from", None)

        if sess_state.get("fp") != fp:
            sess_state["fp"] = fp
            sess_state["idle_since"] = ts

        if sess_state.get("idle_since") is None:
            sess_state["idle_since"] = ts

        if (ts - float(sess_state["idle_since"])) < float(idle_grace):
            continue

        if sess_state.get("notified_fp") == fp:
            continue

        _notify_turn(session, telemetry)
        sess_state["notified_fp"] = fp
        notified.append(session)

    for stale in list(state.keys()):
        if stale not in seen:
            state.pop(stale, None)

    return notified


def parse_session_sha_header(text: str) -> tuple[str | None, str | None]:
    if not text:
        return None, None
    m = _HEADER_RE.search(text)
    if not m:
        return None, None
    session = (m.group(1) or "").strip() or None
    sha = (m.group(2) or "").strip() if m.group(2) else "-"
    if session in ("arouter-fleet", "fleet"):
        return None, None
    return session, (sha or "-")


def inject_live_reply(session_name: str, text: str) -> bool:
    if not session_name or not shutil.which("tmux"):
        return False
    try:
        r1 = subprocess.run(
            ["tmux", "send-keys", "-t", session_name, "-l", text],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        r2 = subprocess.run(
            ["tmux", "send-keys", "-t", session_name, "-H", "0d"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        return r1.returncode == 0 and r2.returncode == 0
    except Exception:
        return False


def spawn_resume_reply(sha: str, text: str, full_id: str | None = None) -> bool:
    if not text:
        return False
    resolved = full_id
    if not resolved:
        tel = _get_telemetry(sha)
        resolved = tel.get("full_id") or sha
    if not resolved or resolved == "-":
        return False

    sha8 = (sha or str(resolved))[:8]
    session_name = f"resume-{sha8}-{int(time.time())}"
    agent = shutil.which("agent") or "agent"
    work_dir = "/root/atools"
    try:
        tel = _get_telemetry(sha)
        cwd = (tel.get("cwd") or "").strip()
        if cwd and os.path.isdir(cwd):
            work_dir = cwd
    except Exception:
        pass

    if not shutil.which("tmux"):
        return False

    cmd_str = " ".join(
        shlex.quote(p)
        for p in [agent, "--auto-review", "--trust", "--resume", str(resolved), text]
    )
    try:
        res = subprocess.run(
            [
                "tmux",
                "new-session",
                "-d",
                "-s",
                session_name,
                "-c",
                work_dir,
                cmd_str,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        if res.returncode != 0:
            return False
        subprocess.run(
            ["tmux", "set-option", "-t", session_name, "remain-on-exit", "off"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            from router.process import get_log_path, save_session_metadata

            log_file = get_log_path(session_name)
            log_file.parent.mkdir(parents=True, exist_ok=True)
            log_file.touch(exist_ok=True)
            save_session_metadata(
                session_name,
                "resume",
                "auto",
                "cursor",
                extra={"prompt": text, "resumed_from": str(resolved), "cwd": work_dir},
            )
            subprocess.run(
                ["tmux", "pipe-pane", "-t", session_name, f"cat >> {shlex.quote(str(log_file))}"],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass
        return True
    except Exception:
        return False


def handle_swipe_reply(session_name: str, sha: str, text: str) -> str:
    """Swipe-to-Reply (or Forum Thread Reply): live inject or resume spawn."""
    active = list_active_tmux_sessions()
    if session_name in active:
        # Record current fingerprint before injecting keys so watcher waits for a new response
        sess_state = _WATCH_STATE.setdefault(session_name, {})
        if sess_state.get("fp"):
            sess_state["await_change_from"] = sess_state["fp"]
            sess_state.pop("idle_since", None)
        if inject_live_reply(session_name, text):
            _send_telegram(
                session_name,
                sha,
                f"⚡ Sent follow-up to `{session_name}`.",
                extra={"mode": "spawn"},
            )
        return "live"
    target = sha if (sha and sha != "-") else session_name
    if spawn_resume_reply(target, text):
        _send_telegram(
            session_name,
            sha,
            f"▶️ Resumed `{target[:8]}` with your follow-up.",
            extra={"mode": "spawn"},
        )
    return "resume"


def _send_telegram(
    session_name: str,
    sha: str,
    text: str,
    extra: Optional[Dict[str, Any]] = None,
) -> bool:
    try:
        from router.notify import send_telegram

        return bool(send_telegram(session_name, sha, text, extra=extra))
    except Exception:
        return False


def _git_diff_excerpt(session: str, sha: str, cap: int = 3500) -> str:
    cwd = "/root/atools"
    tel = _get_telemetry(session) or _get_telemetry(sha)
    cand = (tel.get("cwd") or "").strip()
    if cand and os.path.isdir(cand):
        cwd = cand
    try:
        st = subprocess.run(
            ["git", "status", "-sb"],
            capture_output=True,
            text=True,
            check=False,
            cwd=cwd,
            timeout=10,
        )
        df = subprocess.run(
            ["git", "diff", "--stat"],
            capture_output=True,
            text=True,
            check=False,
            cwd=cwd,
            timeout=15,
        )
        out = ((st.stdout or "").strip() + "\n\n" + (df.stdout or "").strip()).strip()
        if not out:
            out = "(working tree clean — no uncommitted changes)"
    except Exception as exc:
        out = f"(git diff failed: {exc})"
    if len(out) > cap:
        out = out[: cap - 1].rstrip() + "…"
    return out


def handle_callback(data: str) -> str:
    raw = (data or "").strip()
    if not raw:
        return "unknown"

    if raw == "ps:refresh":
        handle_slash("ps", "")
        return "ps"

    if raw.startswith("screen:"):
        rest = raw[7:]
        parts = rest.split(":", 1)
        session = parts[0] if parts else ""
        sha = parts[1] if len(parts) > 1 else "-"
        pane = capture_pane(session)
        ans = extract_pane_answer(pane) or (pane.strip()[-1800:] if pane else "(session pane no longer active)")
        _send_telegram(session or "fleet", sha, f"📺 Latest Screen ({session}):\n\n{ans}", extra={"mode": "turn"})
        return "screen"

    if raw.startswith("diff:"):
        rest = raw[5:]
        parts = rest.split(":", 1)
        session = parts[0] if parts else ""
        sha = parts[1] if len(parts) > 1 else ""
        body = _git_diff_excerpt(session, sha)
        _send_telegram(session or "fleet", sha or "-", f"📊 Git Status & Diff:\n{body}", extra={"mode": "turn"})
        return "diff"

    if raw.startswith("tools:"):
        rest = raw[6:]
        parts = rest.split(":", 1)
        session = parts[0] if parts else ""
        sha = parts[1] if len(parts) > 1 else ""
        tel = _get_telemetry(session) or _get_telemetry(sha)
        tools = tel.get("recent_tools") or []
        tools_s = ", ".join(str(t) for t in tools) if isinstance(tools, list) and tools else "(no tool calls recorded)"
        last_msg = tel.get("last_msg") or ""
        body = f"🛠 Recent Tools: {tools_s}\n\n{last_msg}".strip()
        _send_telegram(session or "fleet", sha or "-", body, extra={"mode": "turn", "telemetry": tel})
        return "tools"

    if raw.startswith("kill:"):
        session = raw[5:].strip()
        if session:
            try:
                kill_session(session)
                from router.notify import close_forum_topic
                close_forum_topic(session)
                _send_telegram(FLEET_SESSION_NAME, "-", f"🛑 Terminated session `{session}`.", extra={"mode": "system"})
            except Exception:
                pass
        return "kill"

    return "unknown"


def _resolve_tier_cmd(tier: str, name: str, prompt: str) -> List[str]:
    wrapper = {"cheap": "acheap", "balanced": "abalanced", "smart": "asmart"}.get(tier, "")
    if wrapper:
        path = shutil.which(wrapper) or f"/root/atools/bin/{wrapper}"
        if os.path.exists(path):
            return [path, "-d", "-n", name, prompt]
    arouter = shutil.which("arouter") or "/root/atools/bin/arouter"
    return [arouter, "-d", "-n", name, tier, prompt]


def handle_slash(command: str, args: str) -> str:
    cmd = (command or "").strip().lstrip("/").split("@", 1)[0].lower()
    arg = (args or "").strip()

    if cmd in ("ps", "sessions"):
        try:
            sessions = get_running_sessions()
        except Exception:
            sessions = []
        if not sessions:
            text = "😴 No active arouter sessions running."
        else:
            lines = [f"🟢 Active Sessions ({len(sessions)}):"]
            for s in sessions:
                lines.append(
                    f"• {s.get('session', '-')} ({s.get('tier', '-')} · {s.get('model', '-')} · {s.get('elapsed', '-')})"
                )
            text = "\n".join(lines)
        _send_telegram(FLEET_SESSION_NAME, "-", text, extra={"mode": "ps"})
        return f"ps: {len(sessions)} sessions"

    if cmd in ("cheap", "balanced", "smart"):
        if not arg:
            _send_telegram(FLEET_SESSION_NAME, "-", f"Usage: /{cmd} <prompt>", extra={"mode": "system"})
            return f"usage: /{cmd} <prompt>"
        name = f"tg-{cmd}-{int(time.time())}"
        argv = _resolve_tier_cmd(cmd, name, arg)
        try:
            res = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            if res.returncode == 0:
                _send_telegram(
                    name,
                    "-",
                    f"🚀 Spawned {cmd} session `{name}`:\n{arg}\n\n_(Waiting for first turn…)_",
                    extra={"mode": "spawn"},
                )
                return f"spawned {cmd}:{name}"
            err = (res.stderr or res.stdout or "").strip().splitlines()
            hint = err[-1] if err else f"exit {res.returncode}"
            _send_telegram(FLEET_SESSION_NAME, "-", f"⚠️ Failed to spawn {name}: {hint}", extra={"mode": "system"})
            return f"spawn failed {cmd}:{name}: {hint}"
        except Exception as exc:
            return f"spawn failed {cmd}:{name}: {exc}"

    if cmd == "kill":
        session = arg.split()[0] if arg else ""
        if not session:
            _send_telegram(FLEET_SESSION_NAME, "-", "Usage: /kill <session>", extra={"mode": "system"})
            return "usage: /kill <session>"
        try:
            code = kill_session(session)
            from router.notify import close_forum_topic
            close_forum_topic(session)
        except Exception as exc:
            return f"kill failed: {exc}"
        msg = f"🛑 Killed `{session}`" if code == 0 else f"⚠️ Kill status {code}: `{session}`"
        _send_telegram(FLEET_SESSION_NAME, "-", msg, extra={"mode": "system"})
        return f"killed {session}" if code == 0 else f"kill status {code}: {session}"

    return f"unknown command: /{cmd}"


def _configured_chat_id() -> Optional[str]:
    try:
        from router.notify import _load_notify_cfg

        cfg = _load_notify_cfg() or {}
        tg = cfg.get("telegram") or {}
        if not isinstance(tg, dict):
            return None
        cid = tg.get("chat_id")
        if cid is None or cid == "":
            return None
        return str(cid).strip()
    except Exception:
        return None


def _tg_token() -> str:
    try:
        from router.notify import _load_notify_cfg

        cfg = _load_notify_cfg() or {}
        tg = cfg.get("telegram") or {}
        if not isinstance(tg, dict):
            return ""
        return str(tg.get("bot_token") or tg.get("token") or "").strip()
    except Exception:
        return ""


def _answer_callback_query(callback_query_id: str) -> None:
    token = _tg_token()
    if not token or not callback_query_id:
        return
    url = f"https://api.telegram.org/bot{token}/answerCallbackQuery"
    body = json.dumps({"callback_query_id": callback_query_id}).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=8) as resp:
            resp.read()
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError):
        pass


def route_telegram_update(update: dict) -> str:
    if not isinstance(update, dict):
        return "ignored"

    expected = _configured_chat_id()

    cb = update.get("callback_query")
    if isinstance(cb, dict):
        msg = cb.get("message") or {}
        chat = (msg.get("chat") or {}) if isinstance(msg, dict) else {}
        chat_id = chat.get("id")
        if expected is not None and str(chat_id) != expected:
            return "ignored"
        data = cb.get("data") or ""
        label = handle_callback(str(data))
        _answer_callback_query(str(cb.get("id") or ""))
        return label

    message = update.get("message") or update.get("edited_message")
    if not isinstance(message, dict):
        return "ignored"

    chat = message.get("chat") or {}
    chat_id = chat.get("id") if isinstance(chat, dict) else None
    if expected is not None and str(chat_id) != expected:
        return "ignored"

    text = message.get("text") or message.get("caption") or ""
    if isinstance(text, str) and text.startswith("/"):
        parts = text.split(maxsplit=1)
        command = parts[0]
        args = parts[1] if len(parts) > 1 else ""
        return handle_slash(command, args)

    reply_to = message.get("reply_to_message")
    if isinstance(reply_to, dict):
        header_src = reply_to.get("text") or reply_to.get("caption") or ""
        session, sha = parse_session_sha_header(str(header_src))
        if session and isinstance(text, str) and text.strip():
            return handle_swipe_reply(session, sha or "-", text)

    thread_id = message.get("message_thread_id")
    if isinstance(thread_id, int) and thread_id > 0 and isinstance(text, str) and text.strip():
        from router.notify import resolve_session_by_topic
        topic_sess = resolve_session_by_topic(thread_id)
        if topic_sess:
            tel = _get_telemetry(topic_sess)
            sha = str(tel.get("sha") or "-")
            return handle_swipe_reply(topic_sess, sha, text)

    return "unhandled"


def poll_telegram_once(offset: int, timeout: int = 2) -> int:
    token = _tg_token()
    if not token:
        return offset

    url = f"https://api.telegram.org/bot{token}/getUpdates"
    payload = {
        "offset": int(offset),
        "timeout": int(timeout),
        "allowed_updates": ["message", "callback_query", "edited_message"],
    }
    body = json.dumps(payload).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=max(8, int(timeout) + 6)) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
        return offset

    if not isinstance(data, dict) or not data.get("ok"):
        return offset

    new_offset = int(offset)
    for item in data.get("result") or []:
        if not isinstance(item, dict):
            continue
        try:
            route_telegram_update(item)
        except Exception:
            pass
        uid = item.get("update_id")
        if isinstance(uid, int):
            new_offset = max(new_offset, uid + 1)
    return new_offset


def run_fleet(loop_sleep: float = 2.0) -> None:
    offset = 0
    sleep_for = float(loop_sleep)
    while True:
        started = time.time()
        try:
            watch_turns_once()
        except Exception:
            pass
        tg_timeout = max(1, min(3, int(sleep_for)))
        try:
            offset = poll_telegram_once(offset, timeout=tg_timeout)
        except Exception:
            pass
        elapsed = time.time() - started
        remain = sleep_for - elapsed
        if remain > 0:
            time.sleep(remain)


def main() -> None:
    run_fleet()


def fleet_status() -> bool:
    try:
        return FLEET_SESSION_NAME in list_active_tmux_sessions()
    except Exception:
        return False


def start_fleet() -> bool:
    if fleet_status():
        return True
    if not shutil.which("tmux"):
        return False
    cmd = "PYTHONPATH=src python3 -m router.tg_daemon"
    try:
        res = subprocess.run(
            [
                "tmux",
                "new-session",
                "-d",
                "-s",
                FLEET_SESSION_NAME,
                "-c",
                "/root/atools",
                cmd,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        return res.returncode == 0 and fleet_status()
    except Exception:
        return False


def stop_fleet() -> bool:
    if not shutil.which("tmux"):
        return False
    try:
        res = subprocess.run(
            ["tmux", "kill-session", "-t", FLEET_SESSION_NAME],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        return res.returncode == 0 or not fleet_status()
    except Exception:
        return False


if __name__ == "__main__":
    main()
