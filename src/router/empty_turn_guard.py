"""Provider-agnostic empty-turn ('out 0' / '[]') execution recovery for arouter Goose sessions."""
import os
import re
import sqlite3
import subprocess
import sys
import time

MAX_RETRIES = int(os.environ.get("ATOOLS_EMPTY_TURN_MAX_RETRIES", "2") or "2")
POLL_SECONDS = float(os.environ.get("ATOOLS_EMPTY_TURN_POLL_S", "5") or "5")
IDLE_CONFIRM_POLLS = 2
NUDGE_TEXT = (
    "Your previous turn returned an empty response. "
    "Continue executing your task from where you left off."
)

_OUT_ZERO_RE = re.compile(r"out\s+0\)", re.IGNORECASE)
_COST_LINE_RE = re.compile(r"Cost:\s*\$[0-9.]+\s+USD\s*\([^\n]*out\s+\d+\)", re.IGNORECASE)
_GOOSE_SID_RE = re.compile(r"\b(\d{8}_\d+)\b")
_GOOSE_DB_PATH = os.environ.get(
    "GOOSE_SESSIONS_DB",
    os.path.expanduser("~/.local/share/goose/sessions/sessions.db"),
)


def _capture_pane(session: str) -> str:
    try:
        res = subprocess.run(
            ["tmux", "capture-pane", "-t", session, "-p", "-S", "-14"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        return res.stdout if res.returncode == 0 else ""
    except Exception:
        return ""


def _find_goose_session_id(session: str) -> str:
    """Extract Goose session_id (e.g. 20261119_6) from tmux scrollback."""
    try:
        res = subprocess.run(
            ["tmux", "capture-pane", "-t", session, "-p", "-S", "-"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if res.returncode == 0 and res.stdout:
            matches = _GOOSE_SID_RE.findall(res.stdout)
            if matches:
                return matches[0]
    except Exception:
        pass
    return ""


def _db_last_turn_empty_sig(goose_sid: str) -> str:
    """Return a signature if the latest DB message for goose_sid is assistant: [], else ''."""
    if not goose_sid or not os.path.exists(_GOOSE_DB_PATH):
        return ""
    try:
        con = sqlite3.connect(f"file:{_GOOSE_DB_PATH}?mode=ro", uri=True, timeout=2.0)
        try:
            cur = con.cursor()
            cur.execute(
                "SELECT id, role, content_json FROM messages "
                "WHERE session_id = ? ORDER BY id DESC LIMIT 1",
                (goose_sid,),
            )
            row = cur.fetchone()
            if row and row[1] == "assistant" and (row[2] or "").strip() == "[]":
                return f"db_empty:{goose_sid}:{row[0]}"
        finally:
            con.close()
    except Exception:
        pass
    return ""


def _looks_empty_turn_idle(pane: str, goose_sid: str = "") -> str:
    """Return a signature string if pane is idle at '> ' right after an empty assistant turn, else ''."""
    if not pane:
        return ""
    lines = [ln.rstrip() for ln in pane.splitlines() if ln.strip()]
    if not lines:
        return ""
    # Confirm interactive prompt is waiting for input (not actively streaming)
    last_lines = lines[-3:]
    if not any(ln.strip() == ">" or ln.strip().startswith("> Enter to send") for ln in last_lines):
        return ""
    try:
        from router.fleet.engines.pane import extract_pane_error

        if extract_pane_error(pane):
            return ""
    except Exception:
        pass
    tail = "\n".join(lines[-8:])
    if _OUT_ZERO_RE.search(tail):
        m = _COST_LINE_RE.search(tail)
        return m.group(0) if m else tail[-80:]
    # Fallback: provider billed reasoning tokens (e.g. out 20) but saved assistant: []
    if _COST_LINE_RE.search(tail) and goose_sid:
        return _db_last_turn_empty_sig(goose_sid)
    return ""


def _send_nudge(session: str) -> bool:
    try:
        subprocess.run(["tmux", "send-keys", "-t", session, "-l", NUDGE_TEXT], check=True, timeout=3)
        time.sleep(0.15)
        subprocess.run(["tmux", "send-keys", "-t", session, "Enter"], check=True, timeout=3)
        return True
    except Exception:
        return False



def _notify_exhausted(session: str, retries: int) -> None:
    try:
        import json
        from router import notify
        cfg = notify._load_notify_cfg()
        token, chat_id = notify._telegram_creds(cfg)
        if not token or not chat_id:
            return
        payload = {
            "chat_id": chat_id,
            "text": f"⚠️ [{session}] Goose returned an empty assistant turn ({retries}x retries exhausted) — paused at prompt.",
        }
        tid = notify.dedicated_topic_id(session)
        if tid:
            payload["message_thread_id"] = int(tid)
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        notify._post(
            url,
            json.dumps(payload).encode("utf-8"),
            {"Content-Type": "application/json; charset=utf-8"},
            timeout=8.0,
        )
    except Exception:
        pass


def main() -> int:
    if len(sys.argv) < 2 or MAX_RETRIES <= 0:
        return 0
    session = sys.argv[1]
    seen_sig = ""
    stable_hits = 0
    retries_for_sig = 0
    alerted_sig = ""
    total_retries = 0
    goose_sid = sys.argv[2] if len(sys.argv) >= 3 else ""

    while total_retries < MAX_RETRIES * 3:
        time.sleep(POLL_SECONDS)
        pane = _capture_pane(session)
        if not pane:
            # Session likely exited
            return 0
        if not goose_sid:
            goose_sid = _find_goose_session_id(session)
        sig = _looks_empty_turn_idle(pane, goose_sid)
        if not sig:
            stable_hits = 0
            continue
        if sig != seen_sig:
            seen_sig = sig
            stable_hits = 1
            retries_for_sig = 0
            continue
        stable_hits += 1
        if stable_hits < IDLE_CONFIRM_POLLS:
            continue
        if retries_for_sig >= MAX_RETRIES:
            if alerted_sig != sig:
                _notify_exhausted(session, retries_for_sig)
                alerted_sig = sig
            continue
        if _send_nudge(session):
            retries_for_sig += 1
            total_retries += 1
            stable_hits = 0
            time.sleep(POLL_SECONDS * 2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
