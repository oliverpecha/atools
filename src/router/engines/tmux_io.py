"""Pure tmux & process subprocess wrappers for arouter fleet."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
import sys
from router.process import list_active_tmux_sessions, read_exit_code


def _tg_hook(name: str, default):
    mod = sys.modules.get("fleet")
    if mod is not None:
        return getattr(mod, name, default)
    return default


from router.engines.pane import (
    _FOLLOWUPS_PANEL_RE,
    _approval_overlay_live,
    _followup_composer_visible,
    _followups_panel_open,
    _hud_looks_busy,
    _question_overlay_live,
    composer_draft_from_pane,
    composer_ready_for_inject,
    composer_ready_for_steer,
    grok_composer_accepts_followup,
    pane_looks_idle_at_followup,
    parse_cursor_question,
    resolve_question_inject_target,
)


def capture_pane(session_name: str) -> str:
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



def tmux_session_attached(session_name: str) -> bool:
    """True when a human client is attached to this tmux session."""
    if not session_name or not shutil.which("tmux"):
        return False
    try:
        res = subprocess.run(
            ["tmux", "list-clients", "-t", session_name],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        return res.returncode == 0 and bool((res.stdout or "").strip())
    except Exception:
        return False


def _tmux_send_hex(session_name: str, hex_bytes: List[str], timeout: int = 10) -> bool:
    if not hex_bytes:
        return True
    for i in range(0, len(hex_bytes), 120):
        batch = hex_bytes[i : i + 120]
        res = subprocess.run(
            ["tmux", "send-keys", "-t", session_name, "-H", *batch],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
        if res.returncode != 0:
            return False
    return True


def clear_live_composer(session_name: str) -> bool:
    """Erase leftover follow-up text. Cursor Agent ignores Ctrl-U; backspace the draft."""
    if not session_name or not shutil.which("tmux"):
        return False
    try:
        draft = composer_draft_from_pane(_tg_hook("capture_pane", capture_pane)(session_name))
        n = min(2500, max(96, len(draft) + 64))
        if not _tg_hook("_tmux_send_hex", _tmux_send_hex)(session_name, ["7f"] * n):
            return False
        time.sleep(0.05)
        leftover = composer_draft_from_pane(_tg_hook("capture_pane", capture_pane)(session_name))
        if leftover and leftover.lower() not in ("add a follow-up",):
            extra = min(2500, len(leftover) + 128)
            if not _tg_hook("_tmux_send_hex", _tmux_send_hex)(session_name, ["7f"] * extra):
                return False
        return True
    except Exception:
        return False


def _unstall_approval_prompt(session_name: str, sess_state: Optional[Dict[str, Any]] = None) -> bool:
    """Send 'y' only after re-capturing pane and confirming live overlay (never if composer visible)."""
    try:
        fresh = _tg_hook("capture_pane", capture_pane)(session_name)
    except Exception:
        return False
    if _followup_composer_visible(fresh) or not _approval_overlay_live(fresh):
        return False
    ok = _tg_hook("_tmux_send_hex", _tmux_send_hex)(session_name, ["79", "0d"])
    if ok and isinstance(sess_state, dict):
        sess_state["approval_unstalled_at"] = time.time()
    return ok


def _clear_stale_composer_draft(session_name: str, pane_text: Optional[str] = None) -> None:
    """Clear leftover composer draft when safe; NEVER dismiss an active follow-ups steer panel."""
    try:
        pane = pane_text if pane_text is not None else _tg_hook("capture_pane", capture_pane)(session_name)
    except Exception:
        return
    if not pane or _followups_panel_open(pane) or _approval_overlay_live(pane):
        return
    draft = composer_draft_from_pane(pane).strip()
    if draft and draft.lower() not in ("add a follow-up", "add a follow up"):
        clear_live_composer(session_name)


def _dismiss_followups_panel(session_name: str) -> None:
    """Esc out of Cursor's multi-follow-ups steer UI if it is open."""
    try:
        pane = _tg_hook("capture_pane", capture_pane)(session_name)
    except Exception:
        return
    if not _FOLLOWUPS_PANEL_RE.search(pane or ""):
        return
    # Esc cancels the panel ("esc cancel"); repeat once if still visible.
    for _ in range(2):
        _tg_hook("_tmux_send_hex", _tmux_send_hex)(session_name, ["1b"])
        time.sleep(0.08)
        try:
            if not _FOLLOWUPS_PANEL_RE.search(_tg_hook("capture_pane", capture_pane)(session_name) or ""):
                return
        except Exception:
            return


def _tmux_send_keys(session_name: str, *keys: str, literal: bool = False) -> bool:
    cmd = ["tmux", "send-keys", "-t", session_name]
    if literal:
        cmd.append("-l")
    cmd.extend(keys)
    r = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    return r.returncode == 0


def _live_question(session_name: str) -> Dict[str, Any]:
    pane = _tg_hook("capture_pane", capture_pane)(session_name)
    return parse_cursor_question(pane) or {}


def _question_focus_idx(parsed: Dict[str, Any]) -> int:
    opts = [o for o in (parsed.get("options") or []) if isinstance(o, dict)]
    for i, opt in enumerate(opts):
        if opt.get("focused"):
            return i
    return 0


def _option_label(opt: Any) -> str:
    if isinstance(opt, dict):
        return str(opt.get("label") or "").strip()
    return str(opt or "").strip()


def _labels_match(left: str, right: str) -> bool:
    a = (left or "").strip().casefold()
    b = (right or "").strip().casefold()
    if not a or not b:
        return False
    return a == b or a in b or b in a


def _focus_label(parsed: Dict[str, Any]) -> str:
    for opt in (parsed.get("options") or []):
        if isinstance(opt, dict) and opt.get("focused"):
            return _option_label(opt)
    return ""


def _label_selected(parsed: Dict[str, Any], want: str) -> bool:
    for opt in (parsed.get("options") or []):
        if isinstance(opt, dict) and opt.get("selected") and _labels_match(_option_label(opt), want):
            return True
    return False


def _nudge_question_focus(session_name: str, target_idx: int, want_label: str = "") -> bool:
    """Move › one CSI arrow at a time until it sits on the target option."""
    want = (want_label or "").strip()
    for _ in range(16):
        parsed = _live_question(session_name)
        if not parsed:
            return False
        opts = [o for o in (parsed.get("options") or []) if isinstance(o, dict)]
        labels = [_option_label(o) for o in opts]
        cur = _question_focus_idx(parsed)
        focused = _focus_label(parsed)
        if want and focused and _labels_match(focused, want):
            return True
        if not want and cur == target_idx:
            return True
        want_i = next((i for i, lab in enumerate(labels) if want and _labels_match(lab, want)), target_idx)
        if want_i == cur and (not want or _labels_match(labels[cur] if cur < len(labels) else "", want)):
            return True
        hex_keys = ["1b", "5b", "42"] if want_i > cur else ["1b", "5b", "41"]
        if not _tg_hook("_tmux_send_hex", _tmux_send_hex)(session_name, hex_keys):
            key = "Down" if want_i > cur else "Up"
            if not _tmux_send_keys(session_name, key):
                return False
        time.sleep(0.12)
        again = _focus_label(_live_question(session_name))
        if focused and again == focused:
            key = "Down" if want_i > cur else "Up"
            _tmux_send_keys(session_name, key)
            time.sleep(0.12)
    parsed = _live_question(session_name)
    if want:
        return _labels_match(_focus_label(parsed), want)
    return _question_focus_idx(parsed) == target_idx


def inject_question_overlay(session_name: str, choice: str) -> bool:
    """Submit the visible Cursor question: arrow to a choice, or Other then type."""
    if not session_name or not shutil.which("tmux"):
        return False
    payload = " ".join(ln.strip() for ln in (choice or "").splitlines() if ln.strip())
    if not payload:
        return False
    if not _question_overlay_live(_tg_hook("capture_pane", capture_pane)(session_name)):
        return False
    parsed = _live_question(session_name)
    if not parsed:
        return False
    target = resolve_question_inject_target(parsed, payload)
    idx = int(target.get("idx") or 0)
    free = str(target.get("free") or "")
    opts = [o for o in (parsed.get("options") or []) if isinstance(o, dict)]
    want_label = _option_label(opts[idx]) if 0 <= idx < len(opts) else payload
    try:
        if not _nudge_question_focus(session_name, idx, want_label=want_label):
            return False
        if free:
            if not _tmux_send_keys(session_name, free, literal=True):
                return False
            time.sleep(0.12)
            after = _live_question(session_name)
            labels = " ".join(_option_label(o) for o in (after.get("options") or []))
            if payload.casefold()[:12] not in labels.casefold():
                if not _nudge_question_focus(session_name, idx, want_label=want_label):
                    return False
                if not _tmux_send_keys(session_name, free, literal=True):
                    return False
                time.sleep(0.12)
        else:
            if not _tmux_send_keys(session_name, "Space"):
                return False
            time.sleep(0.12)
            checked = _live_question(session_name)
            if not _label_selected(checked, want_label):
                if not _nudge_question_focus(session_name, idx, want_label=want_label):
                    return False
                if not _tmux_send_keys(session_name, "Space"):
                    return False
                time.sleep(0.12)
                if not _label_selected(_live_question(session_name), want_label):
                    return False
        return _tmux_send_keys(session_name, "C-m")
    except Exception:
        return False


def inject_live_reply(session_name: str, text: str) -> bool:
    """Type exactly `text` into an empty follow-up box, then submit."""
    if not session_name or not shutil.which("tmux"):
        return False
    payload = (text or "").strip()
    if not payload:
        return False
    try:
        pane_before = _tg_hook("capture_pane", capture_pane)(session_name)
        if _question_overlay_live(pane_before):
            return inject_question_overlay(session_name, payload)
        if _tg_hook("_is_goose_session", lambda s, p="": False)(session_name, pane_before):
            if not pane_looks_idle_at_followup(pane_before, engine="goose"):
                return False
            flat_payload = " ".join(ln.strip() for ln in payload.splitlines() if ln.strip())
            if not flat_payload:
                return False
            r1 = subprocess.run(
                ["tmux", "send-keys", "-t", session_name, "-l", flat_payload],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            if r1.returncode != 0:
                return False
            time.sleep(0.08)
            r2 = subprocess.run(
                ["tmux", "send-keys", "-t", session_name, "C-m"],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            return r2.returncode == 0
        eng = str(_tg_hook("_session_engine", lambda s: "")(session_name) or "").strip().lower()
        if eng in ("grok", "grok-cli"):
            # The boxed composer takes keys during a turn. Idle is false while
            # the HUD spinner is up, which is exactly when the TUI still accepts
            # a follow-up.
            if not pane_looks_idle_at_followup(pane_before, engine="grok") and not grok_composer_accepts_followup(pane_before):
                return False
            flat_payload = " ".join(ln.strip() for ln in payload.splitlines() if ln.strip())
            if not flat_payload:
                return False
            r1 = subprocess.run(
                ["tmux", "send-keys", "-t", session_name, "-l", flat_payload],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            if r1.returncode != 0:
                return False
            time.sleep(0.08)
            r2 = subprocess.run(
                ["tmux", "send-keys", "-t", session_name, "C-m"],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            return r2.returncode == 0
        # Mid-turn / soft tool-gap inject becomes Cursor "follow-ups" chaining.
        if not composer_ready_for_inject(pane_before, engine=eng):
            _dismiss_followups_panel(session_name)
            return False
        _dismiss_followups_panel(session_name)
        if not clear_live_composer(session_name):
            return False
        pane_clear = _tg_hook("capture_pane", capture_pane)(session_name)
        if not composer_ready_for_inject(pane_clear, engine=eng):
            return False
        leftover = composer_draft_from_pane(pane_clear).strip()
        if leftover.lower() in ("add a follow-up", "add a follow up"):
            leftover = ""
        if leftover:
            # Stale draft — do not append/chain. Caller keeps the TG text queued.
            return False
        r1 = subprocess.run(
            ["tmux", "send-keys", "-t", session_name, "-l", payload],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if r1.returncode != 0:
            return False
        # After typing, refuse Enter if a steer panel or activity HUD appeared.
        pane_mid = _tg_hook("capture_pane", capture_pane)(session_name)
        mid_nonempty = [ln for ln in (pane_mid or "").splitlines() if ln.strip()]
        if _FOLLOWUPS_PANEL_RE.search(pane_mid or "") or _hud_looks_busy(
            "\n".join(mid_nonempty[-14:])
        ):
            _dismiss_followups_panel(session_name)
            clear_live_composer(session_name)
            return False
        r2 = subprocess.run(
            ["tmux", "send-keys", "-t", session_name, "-H", "0d"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        return r2.returncode == 0
    except Exception:
        return False



def _proc_cmdline(pid: int) -> str:
    try:
        raw = Path(f"/proc/{int(pid)}/cmdline").read_bytes()
    except Exception:
        return ""
    return raw.replace(b"\0", b" ").decode("utf-8", "replace").lower()


def _descendant_cmds(pid: int, depth: int = 0, seen: Optional[set] = None) -> str:
    """Concatenate cmdline text for pid and its descendants (cap depth/breadth)."""
    if seen is None:
        seen = set()
    try:
        ipid = int(pid)
    except (TypeError, ValueError):
        return ""
    if ipid <= 1 or ipid in seen or depth > 6:
        return ""
    seen.add(ipid)
    blob = _proc_cmdline(ipid)
    try:
        children = list(Path("/proc").iterdir())
    except Exception:
        return blob
    for proc in children:
        if not proc.name.isdigit():
            continue
        try:
            ppid = int((proc / "stat").read_text().split()[3])
        except Exception:
            continue
        if ppid != ipid:
            continue
        try:
            cpid = int(proc.name)
        except ValueError:
            continue
        blob += " " + _tg_hook("_descendant_cmds", _descendant_cmds)(cpid, depth + 1, seen)
    return blob


def _session_alive_for_inject(session_name: str) -> bool:
    """True only when tmux is up, runner has not exited, and an agent still runs.

    A Forum Topic can outlive the VPS session. If we treated a lingering tmux
    bash wrapper / .exit'd runner as live, Telegram replies would queue forever
    and appear to go nowhere. pane_current_command is often just `bash` (the
    run.sh wrapper) while `timeout`/`agent` are children — walk /proc.
    """
    if not session_name:
        return False
    try:
        active = _tg_hook("list_active_tmux_sessions", list_active_tmux_sessions)()
    except Exception:
        active = {}
    if session_name not in active:
        return False
    try:
        code = _tg_hook("read_exit_code", read_exit_code)(session_name)
    except Exception:
        code = None
    if code is not None:
        return False
    if not shutil.which("tmux"):
        return False
    try:
        res = subprocess.run(
            ["tmux", "list-panes", "-t", session_name, "-F", "#{pane_pid}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=3,
        )
    except Exception:
        return False
    blob = (res.stdout or "").strip()
    if not blob:
        return False
    cmds = ""
    for line in blob.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            cmds += " " + _tg_hook("_descendant_cmds", _descendant_cmds)(int(line))
        except ValueError:
            continue
    # timeout wraps agent; node is the Cursor agent runtime.
    return any(tok in cmds for tok in ("agent", "node", "goose", "timeout"))



def inject_steer_reply(session_name: str, text: str) -> bool:
    """Inject text into an active turn's follow-up box and promote to live steer."""
    if not session_name or not shutil.which("tmux"):
        return False
    payload = (text or "").strip()
    if not payload:
        return False
    try:
        pane_before = _tg_hook("capture_pane", capture_pane)(session_name)
        if not composer_ready_for_steer(pane_before):
            return False
        leftover = composer_draft_from_pane(pane_before).strip()
        if leftover and leftover.lower() not in ("add a follow-up", "add a follow up"):
            return False
        r1 = subprocess.run(
            ["tmux", "send-keys", "-t", session_name, "-l", payload],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if r1.returncode != 0:
            return False
        pane_mid = _tg_hook("capture_pane", capture_pane)(session_name)
        if _approval_overlay_live(pane_mid):
            clear_live_composer(session_name)
            return False
        if not _tg_hook("_tmux_send_hex", _tmux_send_hex)(session_name, ["0d"]):
            return False
        time.sleep(0.15)
        pane_queued = _tg_hook("capture_pane", capture_pane)(session_name) or ""
        if (
            not _approval_overlay_live(pane_queued)
            and "enter steer" in pane_queued.lower()
            and composer_draft_from_pane(pane_queued).strip().lower() in ("", "add a follow-up", "add a follow up")
        ):
            _tg_hook("_tmux_send_hex", _tmux_send_hex)(session_name, ["0d"])
            time.sleep(0.10)
        return True
    except Exception:
        return False

