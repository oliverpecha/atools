"""arouter fleet daemon: 2s turn watcher + Telegram control plane.

Polls active tmux agent sessions every ~2s. When a transcript's last role is
assistant and the pane looks idle at a Cursor follow-up prompt for >= idle_grace
seconds, calls router.notify.notify_turn_ready (idempotent via .turn_stamp).

Between watcher ticks, long-polls Telegram getUpdates (short timeout) so swipe
replies, inline callbacks (diff/tools/kill), and slash commands share one loop.
Unconfigured telegram/bark/url is a fast no-op; the loops still run.
"""

from __future__ import annotations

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

_HEADER_RE = re.compile(r"\[\s*([^|\]]+?)\s*\|\s*([^\]]+?)\s*\]")


def pane_looks_idle_at_followup(pane_text: str) -> bool:
    """True when captured pane looks like Cursor CLI waiting at a follow-up prompt."""
    if not pane_text:
        return False
    lines = [ln.rstrip() for ln in pane_text.splitlines()]
    nonempty = [ln for ln in lines if ln.strip()]
    if not nonempty:
        return False

    tail = nonempty[-8:]
    last_stripped = nonempty[-1].strip()
    last_lstrip = last_stripped.lstrip()
    tail_lower = "\n".join(tail).lower()

    # Prompt glyphs on the last non-empty line → idle regardless of older output.
    if (
        last_lstrip.startswith("❯")
        or last_lstrip.startswith("›")
        or last_lstrip.startswith("»")
        or last_lstrip == ">"
        or last_lstrip.startswith("> ")
        or re.match(r"^>\s*$", last_stripped)
    ):
        return True

    # Busy/spinner markers on the final line(s) → still streaming.
    end = nonempty[-2:]
    end_joined = "\n".join(end)
    end_lower = end_joined.lower()
    spinner_chars = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏", "◐", "◓", "◑", "◒")
    if any(ch in end_joined for ch in spinner_chars):
        return False
    for word in ("thinking", "generating", "streaming", "working", "running"):
        if word in end_lower:
            return False

    for hint in _IDLE_HINTS:
        if hint in tail_lower:
            return True

    for ln in reversed(tail):
        s = ln.strip()
        if s in (">", "❯") or s.startswith("❯") or re.match(r"^>\s*$", s):
            return True

    return False


def capture_pane(session_name: str) -> str:
    """Capture tmux pane text; return empty string on error."""
    if not session_name or not shutil.which("tmux"):
        return ""
    try:
        res = subprocess.run(
            ["tmux", "capture-pane", "-p", "-t", session_name],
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
    """Local turn fingerprint (notify_turn_ready owns durable idempotency)."""
    tel = telemetry or {}
    last_msg = tel.get("last_msg") or ""
    if not isinstance(last_msg, str):
        last_msg = str(last_msg)
    return "|".join(
        [
            str(tel.get("sha") or ""),
            str(tel.get("assistant_turns") or 0),
            str(tel.get("mtime") or 0),
            str(tel.get("last_role") or ""),
            last_msg[:80],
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
    idle_grace: float = 3.0,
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

        telemetry = _get_telemetry(session)
        last_role = (telemetry.get("last_role") or "").strip()
        idle = last_role == "assistant" and pane_looks_idle_at_followup(capture_pane(session))

        sess_state = state.setdefault(session, {})
        if not idle:
            sess_state.pop("idle_since", None)
            sess_state.pop("notified_fp", None)
            sess_state.pop("fp", None)
            continue

        fp = fingerprint_turn(telemetry)
        if sess_state.get("fp") != fp:
            sess_state["fp"] = fp
            sess_state["idle_since"] = ts
            sess_state.pop("notified_fp", None)

        if sess_state.get("idle_since") is None:
            sess_state["idle_since"] = ts

        if (ts - float(sess_state["idle_since"])) < float(idle_grace):
            continue

        if sess_state.get("notified_fp") == fp:
            continue

        _notify_turn(session, telemetry)
        sess_state["notified_fp"] = fp
        notified.append(session)

    # Drop state for sessions that disappeared.
    for stale in list(state.keys()):
        if stale not in seen:
            state.pop(stale, None)

    return notified


def parse_session_sha_header(text: str) -> tuple[str | None, str | None]:
    """Parse first ``[session | sha]`` header; whitespace-flexible."""
    if not text:
        return None, None
    m = _HEADER_RE.search(text)
    if not m:
        return None, None
    session = m.group(1).strip() or None
    sha = m.group(2).strip() or None
    return session, sha


def inject_live_reply(session_name: str, text: str) -> bool:
    """Type ``text`` into a live tmux session and press Enter."""
    if not session_name or not shutil.which("tmux"):
        return False
    try:
        r1 = subprocess.run(
            ["tmux", "send-keys", "-t", session_name, "-l", "--", text],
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
    """Spawn detached ``agent --resume`` for an exited session."""
    if not text:
        return False
    resolved = full_id
    if not resolved:
        tel = _get_telemetry(sha)
        resolved = tel.get("full_id") or sha
    if not resolved:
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
        return True
    except Exception:
        return False


def handle_swipe_reply(session_name: str, sha: str, text: str) -> str:
    """Swipe-to-Reply: live inject or resume spawn."""
    active = list_active_tmux_sessions()
    if session_name in active:
        inject_live_reply(session_name, text)
        return "live"
    spawn_resume_reply(sha, text)
    return "resume"


def _send_telegram(session_name: str, sha: str, text: str) -> bool:
    try:
        from router.notify import send_telegram

        return bool(send_telegram(session_name, sha, text))
    except Exception:
        return False


def _git_diff_excerpt(session: str, sha: str, cap: int = 3500) -> str:
    cwd = None
    tel = _get_telemetry(session) or _get_telemetry(sha)
    cand = (tel.get("cwd") or "").strip()
    if cand and os.path.isdir(cand):
        cwd = cand
    try:
        res = subprocess.run(
            ["git", "diff"],
            capture_output=True,
            text=True,
            check=False,
            cwd=cwd or None,
            timeout=20,
        )
        out = (res.stdout or "") + (("\n" + res.stderr) if res.stderr else "")
        out = out.strip() or "(no diff)"
    except Exception as exc:
        out = f"(git diff failed: {exc})"
    if len(out) > cap:
        out = out[: cap - 1].rstrip() + "…"
    return out


def handle_callback(data: str) -> str:
    """Handle inline keyboard callback_data; return action name."""
    raw = (data or "").strip()
    if not raw:
        return "unknown"

    if raw.startswith("diff:"):
        rest = raw[5:]
        parts = rest.split(":", 1)
        session = parts[0] if parts else ""
        sha = parts[1] if len(parts) > 1 else ""
        body = _git_diff_excerpt(session, sha)
        _send_telegram(session or "fleet", sha or "-", body)
        return "diff"

    if raw.startswith("tools:"):
        rest = raw[6:]
        parts = rest.split(":", 1)
        session = parts[0] if parts else ""
        sha = parts[1] if len(parts) > 1 else ""
        tel = _get_telemetry(session) or _get_telemetry(sha)
        tools = tel.get("recent_tools") or []
        if isinstance(tools, list):
            tools_s = ", ".join(str(t) for t in tools) if tools else "(none)"
        else:
            tools_s = str(tools)
        last_msg = tel.get("last_msg") or ""
        body = f"tools: {tools_s}\n\n{last_msg}".strip()
        _send_telegram(session or "fleet", sha or "-", body)
        return "tools"

    if raw.startswith("kill:"):
        session = raw[5:].strip()
        if session:
            try:
                kill_session(session)
            except Exception:
                pass
        return "kill"

    return "unknown"


def _resolve_tier_cmd(tier: str, name: str, prompt: str) -> List[str]:
    wrapper = {"cheap": "acheap", "balanced": "abalanced", "smart": "asmart"}.get(tier, "")
    if wrapper:
        path = shutil.which(wrapper)
        if path:
            return [path, "-d", "-n", name, prompt]
    arouter = shutil.which("arouter") or "/usr/local/bin/arouter"
    return [arouter, "-d", "-n", name, tier, prompt]


def handle_slash(command: str, args: str) -> str:
    """Handle Telegram slash commands; return a short status string."""
    cmd = (command or "").strip().lstrip("/").split("@", 1)[0].lower()
    arg = (args or "").strip()

    if cmd == "ps":
        try:
            sessions = get_running_sessions()
        except Exception:
            sessions = []
        if not sessions:
            text = "No active arouter sessions."
        else:
            lines = ["SESSION | TIER | MODEL | ELAPSED"]
            for s in sessions:
                lines.append(
                    f"{s.get('session', '-')} | {s.get('tier', '-')} | "
                    f"{s.get('model', '-')} | {s.get('elapsed', '-')}"
                )
            text = "\n".join(lines)
        _send_telegram(FLEET_SESSION_NAME, "-", text)
        return f"ps: {len(sessions)} sessions"

    if cmd in ("cheap", "balanced", "smart"):
        if not arg:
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
                return f"spawned {cmd}:{name}"
            err = (res.stderr or res.stdout or "").strip().splitlines()
            hint = err[-1] if err else f"exit {res.returncode}"
            return f"spawn failed {cmd}:{name}: {hint}"
        except Exception as exc:
            return f"spawn failed {cmd}:{name}: {exc}"

    if cmd == "kill":
        session = arg.split()[0] if arg else ""
        if not session:
            return "usage: /kill <session>"
        try:
            code = kill_session(session)
        except Exception as exc:
            return f"kill failed: {exc}"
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
    """Route one Telegram update; locked to configured chat_id when set."""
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
        if session and sha and isinstance(text, str) and text.strip():
            return handle_swipe_reply(session, sha, text)
        return "swipe:unparsed"

    return "unhandled"


def poll_telegram_once(offset: int, timeout: int = 25) -> int:
    """Long-poll getUpdates; return new offset. No network if unconfigured."""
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
        # timeout arg is long-poll server-side; client wait a bit longer.
        with urllib.request.urlopen(req, timeout=max(10, int(timeout) + 10)) as resp:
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
    """Combined turn watcher + Telegram poller loop."""
    offset = 0
    sleep_for = float(loop_sleep)
    while True:
        started = time.time()
        try:
            watch_turns_once()
        except Exception:
            pass
        # Short getUpdates so the watcher stays responsive (~2s cadence).
        tg_timeout = max(1, min(5, int(sleep_for)))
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
    """True if the arouter-fleet tmux session exists."""
    try:
        return FLEET_SESSION_NAME in list_active_tmux_sessions()
    except Exception:
        return False


def start_fleet() -> bool:
    """Start fleet daemon in tmux if not already running."""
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
    """Kill the arouter-fleet tmux session."""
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
