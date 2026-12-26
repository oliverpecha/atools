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
    parse_grok_question,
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


_PENDING_LAUNCH: Dict[str, Any] = {}

_ACTIVE_README_MSG_ID: int = 0

_PENDING_LAUNCH_TTL_S = _FLEET_TIMEOUTS.pending_launch_ttl_s

_REMOVED_BATCHES: Dict[str, List[Dict[str, str]]] = {}

_FLEET_OPTIONS_TTL_S = _FLEET_TIMEOUTS.fleet_options_ttl_s

_EMPTY_SWEEP_TTL_S = _FLEET_TIMEOUTS.empty_sweep_ttl_s

_README_CARD_TTL_S = _FLEET_TIMEOUTS.readme_card_ttl_s

_SPAWN_ERROR_TTL_S = _FLEET_TIMEOUTS.spawn_error_ttl_s

def _live_timer(name: str, local_override: float, default_val: float) -> float:
    if local_override != default_val:
        return float(local_override)
    return float(getattr(_commands_facade().load_fleet_timeouts(), name))

def _store_removed_batch(entries: List[Dict[str, Any]]) -> str:
    batch_id = str(int(_commands_facade().time.time() * 1000))[-8:]
    items: List[Dict[str, str]] = []
    for item in entries[:_commands_facade()._SESSIONS_PICK_CAP]:
        sess = str(item.get("session") or "").strip()
        if not sess:
            continue
        items.append(
            {
                "session": sess,
                "sha": str(item.get("sha") or "-")[:8],
                "query": _commands_facade()._sessions_query_of(str(item.get("user") or "")),
            }
        )
    if len(_commands_facade()._REMOVED_BATCHES) > 20:
        for old_k in list(_commands_facade()._REMOVED_BATCHES.keys())[:-10]:
            _commands_facade()._REMOVED_BATCHES.pop(old_k, None)
    _commands_facade()._REMOVED_BATCHES[batch_id] = items
    return batch_id

def _format_removed_resume_picker(batch_id: str) -> Tuple[str, List[List[Dict[str, str]]]]:
    items = _commands_facade()._REMOVED_BATCHES.get(batch_id) or []
    if not items:
        return "No removed sessions available to resume.", [[{"text": "✖️ close", "callback_data": "fleetopt:close"}]]
    lines: List[str] = ["▶️ **Resume Removed Session**", ""]
    row: List[Dict[str, str]] = []
    kb: List[List[Dict[str, str]]] = []
    for n, item in enumerate(items, 1):
        label = _commands_facade()._clip_tg(_commands_facade()._display_session(item["session"]), _commands_facade()._SESSIONS_LABEL_W)
        cap = _commands_facade()._KEYCAP.get(n, str(n))
        lines.append(f"{cap} **{label}**")
        if item.get("query"):
            lines.append(item["query"])
        lines.append("")
        row.append({"text": str(n), "callback_data": f"remgo:{batch_id}:{n}"[:64]})
        if len(row) >= _commands_facade()._SESSIONS_BTN_ROW:
            kb.append(row)
            row = []
    if row:
        kb.append(row)
    kb.append([{"text": "✖️ close", "callback_data": "fleetopt:close"}])
    lines.append("Tap a number to resume its topic.")
    return "\n".join(lines).strip(), kb

def _load_router_engines_cfg() -> Dict[str, Dict[str, str]]:
    from core.config import ROUTER_CONFIG_PATH

    try:
        data = _commands_facade().json.loads(ROUTER_CONFIG_PATH.read_text(encoding="utf-8"))
        engines = data.get("engines")
        if isinstance(engines, dict) and engines:
            out: Dict[str, Dict[str, str]] = {}
            for eng, tiers in engines.items():
                if isinstance(tiers, dict):
                    out[str(eng)] = {str(k): str(v) for k, v in tiers.items()}
            if out:
                return out
    except Exception:
        pass
    return {
        "goose": {"cheap": "cheap", "balanced": "balanced", "smart": "smart"},
        "grok": {"cheap": "default", "balanced": "balanced", "smart": "smart"},
    }

def _guide_msg_id_path() -> Path:
    from fleet.state import session_meta_dir

    return session_meta_dir() / "arouter-fleet.guide_msg_id"

def _load_guide_msg_id() -> int:
    try:
        return int(_commands_facade()._guide_msg_id_path().read_text(encoding="utf-8").strip())
    except Exception:
        return 0

def _save_guide_msg_id(mid: int) -> None:
    try:
        p = _commands_facade()._guide_msg_id_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"{int(mid)}\n", encoding="utf-8")
    except Exception:
        pass

def post_general_readme_card(*, pin: bool = False) -> int:
    """Delete previous #General Guide (if any) and post a fresh one at the bottom."""
    from fleet.cards import format_general_readme_card
    from fleet.transports.telegram.keyboards import build_general_readme_keyboard

    old_mid = _commands_facade()._load_guide_msg_id()
    if old_mid > 0:
        try:
            from fleet.notify import delete_telegram_message

            if delete_telegram_message(old_mid):
                from fleet.transports.telegram.topic_store import prune_topic_message_id
                from fleet.state import session_meta_dir

                prune_topic_message_id(
                    _commands_facade().FLEET_SESSION_NAME,
                    old_mid,
                    meta_dir_fn=session_meta_dir,
                )
        except Exception:
            pass
    text = format_general_readme_card()
    kb = build_general_readme_keyboard()
    mid = _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
        _commands_facade().FLEET_SESSION_NAME,
        "-",
        text,
        extra={"mode": "system", "category": "lifecycle_controls", "general_group": "guide", "keyboard": kb, "disable_notification": True},
    )
    mid_i = mid if isinstance(mid, int) and not isinstance(mid, bool) else 0
    if mid_i > 0:
        _commands_facade()._save_guide_msg_id(mid_i)
    if pin and mid_i > 0:
        try:
            from fleet.notify import pin_telegram_message

            _commands_facade()._tg_hook("pin_telegram_message", pin_telegram_message)(mid_i)
        except Exception:
            pass
    return mid_i

def bump_general_guide() -> int:
    """Ensure #General Guide is always the last card posted after General bursts."""
    return _commands_facade().post_general_readme_card(pin=False)

def _load_router_modes_cfg() -> Dict[str, Dict[str, str]]:
    try:
        from router.config import load_modes_config

        return load_modes_config()
    except Exception:
        return {
            "zero": {"label": "🆓 zero mode", "tier": "cheap", "engine": "goose", "model": "nvidia:mistralai/mistral-large-4-1t-a52b", "description": "Free NVIDIA Mistral on Goose"},
            "pennies": {"label": "🪙 pennies mode", "tier": "cheap", "engine": "grok", "model": "default", "description": "Grok CLI default low-cost routing"},
            "drink": {"label": "🥤 drink mode", "tier": "balanced", "engine": "grok", "model": "grok-4.7", "description": "Grok 4.7 balanced coding"},
            "lunch": {"label": "🌮 lunch mode", "tier": "smart", "engine": "goose", "model": "gemini-3.8-flash", "description": "Goose Gemini Neon smart reasoning"},
            "expert": {"label": "🎓 expert mode", "tier": "manual", "engine": "", "model": "", "description": "Manual engine & tier selection"},
        }

def _build_mode_picker() -> Tuple[str, List[List[Dict[str, str]]]]:
    modes = _commands_facade()._load_router_modes_cfg()
    text = (
        "⚡ **Starting New Session**\n"
        "──────\n"
        "Choose a mode that reflects the budget you are allowing to this agent:"
    )
    order = ("expert", "lunch", "drink", "pennies", "zero")
    kb: List[List[Dict[str, str]]] = []
    for key in order:
        if key in modes:
            lbl = str(modes[key].get("label") or key)
            kb.append([{"text": lbl, "callback_data": f"new:mode:{key}"[:64]}])
    kb.append([{"text": "✖️ cancel", "callback_data": "new:cancel"}])
    return text, kb

def _build_modes_readme_card() -> Tuple[str, List[List[Dict[str, str]]]]:
    modes = _commands_facade()._load_router_modes_cfg()
    lines = [
        "🎨 **Modes**",
        "Modes pair a budget level with a concrete engine and model.",
        "──────",
    ]
    for key in ("zero", "pennies", "drink", "lunch", "expert"):
        m = modes.get(key)
        if not m:
            continue
        lbl = str(m.get("label") or key)
        eng = str(m.get("engine") or "").strip()
        mod = str(m.get("model") or "").strip()
        desc = str(m.get("description") or "").strip()
        detail = f"`{eng}/{mod}`" if (eng and mod) else "manual engine & tier"
        lines.append(f"• {lbl}: {detail}" + (f" — {desc}" if desc else ""))
    kb = [
        [
            {"text": "◀️ back", "callback_data": "new:back"},
            {"text": "✖️ cancel", "callback_data": "new:cancel"},
        ]
    ]
    return "\n".join(lines), kb

def _build_engine_picker() -> Tuple[str, List[List[Dict[str, str]]]]:
    engines = list(_commands_facade()._load_router_engines_cfg().keys())
    text = "⚡ **Starting New Session**\nStep 2/4 — Choose an **engine**:"
    row = [{"text": eng, "callback_data": f"new:eng:{eng}"[:64]} for eng in engines]
    kb = [
        row,
        [
            {"text": "◀️ back", "callback_data": "new:back"},
            {"text": "✖️ cancel", "callback_data": "new:cancel"},
        ],
    ]
    return text, kb

def _build_tier_picker(engine: str) -> Tuple[str, List[List[Dict[str, str]]]]:
    engines = _commands_facade()._load_router_engines_cfg()
    tiers_map = engines.get(engine) or {"cheap": "", "balanced": "", "smart": ""}
    tier_order = [t for t in ("cheap", "balanced", "smart") if t in tiers_map] or list(tiers_map.keys())
    lines = ["⚡ **Starting New Session**", f"Engine: `{engine}`", "Step 3/4 — Choose a **tier**:"]
    for t in tier_order:
        model = str(tiers_map.get(t) or "").strip()
        if model:
            lines.append(f"• `{t}` → `{model}`")
    row = [{"text": t, "callback_data": f"new:tier:{engine}:{t}"[:64]} for t in tier_order]
    kb = [
        row,
        [
            {"text": "◀️ back", "callback_data": "new:mode:expert"},
            {"text": "✖️ cancel", "callback_data": "new:cancel"},
        ],
    ]
    return "\n".join(lines), kb

def _build_label_wait_card(step_x: int, step_y: int, back_cb: str) -> Tuple[str, List[List[Dict[str, str]]]]:
    text = (
        "⚡ **Starting New Session**\n"
        "──────\n"
        f"Step {step_x}/{step_y} • Give session a label (send message)"
    )
    kb = [
        [{"text": "⏭️ skip", "callback_data": "new:skip"}],
        [
            {"text": "◀️ back", "callback_data": back_cb[:64]},
            {"text": "✖️ cancel", "callback_data": "new:cancel"},
        ],
    ]
    return text, kb

def _resolve_engine_tier_cmd(
    engine: str,
    tier: str,
    name: str,
    prompt: str = "",
    *,
    model: str = "",
) -> List[str]:
    arouter = _commands_facade().shutil.which("arouter") or "/root/atools/bin/arouter"
    cmd = [arouter, "--detach", "--label", name]
    if engine:
        cmd.extend(["--engine", engine])
    if model:
        cmd.extend(["--model", model])
    elif tier:
        cmd.append(tier)
    if prompt:
        cmd.append(prompt)
    return cmd

def _sanitize_session_label(raw: str) -> str:
    cleaned = _commands_facade().re.sub(r"[^A-Za-z0-9._-]+", "-", (raw or "").strip()).strip("-.")
    return cleaned[:48]

def has_pending_general_launch(now: Optional[float] = None) -> bool:
    if not _commands_facade()._PENDING_LAUNCH:
        return False
    ts = _commands_facade().time.time() if now is None else float(now)
    created = float(_commands_facade()._PENDING_LAUNCH.get("ts") or 0.0)
    if created <= 0 or (ts - created) > _commands_facade()._live_timer('pending_launch_ttl_s', _commands_facade()._PENDING_LAUNCH_TTL_S, _commands_facade()._FLEET_TIMEOUTS.pending_launch_ttl_s):
        _commands_facade()._PENDING_LAUNCH.clear()
        return False
    return bool(_commands_facade()._PENDING_LAUNCH.get("engine") and (_commands_facade()._PENDING_LAUNCH.get("tier") or _commands_facade()._PENDING_LAUNCH.get("model")))

def _spawn_pending_general_session(label_override: str = "", message_id: Optional[int] = None) -> str:
    engine = str(_commands_facade()._PENDING_LAUNCH.get("engine") or "").strip()
    tier = str(_commands_facade()._PENDING_LAUNCH.get("tier") or "cheap").strip()
    model = str(_commands_facade()._PENDING_LAUNCH.get("model") or "").strip()
    mode = str(_commands_facade()._PENDING_LAUNCH.get("mode") or tier).strip()
    picker_mid = _commands_facade()._PENDING_LAUNCH.get("msg_id")
    _commands_facade()._PENDING_LAUNCH.clear()

    clean_lbl = _commands_facade()._sanitize_session_label(label_override)
    name = clean_lbl or f"tg-{mode}-{int(_commands_facade().time.time())}"
    argv = _commands_facade()._resolve_engine_tier_cmd(engine, tier, name, "", model=model)
    spec_label = f"{engine}/{model or tier}"
    if isinstance(picker_mid, int) and picker_mid > 0:
        try:
            from fleet.notify import edit_telegram_message

            _commands_facade()._tg_hook("edit_telegram_message", edit_telegram_message)(
                picker_mid,
                f"⏳ **Starting session** `{name}` (`{spec_label}`)…",
                keyboard=[],
            )
        except Exception:
            pass
    err_kb = [[{"text": "✖️ close", "callback_data": "fleetopt:close"}]]
    try:
        res = _commands_facade().subprocess.run(argv, capture_output=True, text=True, check=False, timeout=_commands_facade().load_fleet_timeouts().spawn_cmd_timeout_s)
        if res.returncode == 0:
            try:
                _commands_facade().invalidate_sessions_cache()
            except Exception:
                pass
            _commands_facade()._WATCH_STATE.setdefault(name, {})
            stdout_txt = str(getattr(res, "stdout", "") or "")
            m_cid = _commands_facade().re.search(r"canonical ID:\s*([A-Za-z0-9_-]+)", stdout_txt)
            spawn_sha = m_cid.group(1)[:8] if m_cid else "-"

            try:
                rec = _commands_facade()._sessions_topic_meta(name, spawn_sha)
                tid = int(rec.get("thread_id") or 0)
                if tid and _commands_facade()._topic_deeplink(tid):
                    _commands_facade()._send_open_topic_banner(
                        name,
                        spawn_sha,
                        f"⚡ Started `{_commands_facade()._display_session(name)}`",
                        thread_id=tid,
                    )
            except Exception:
                pass
            return f"spawned {engine}/{tier}:{name}"
        err = (res.stderr or res.stdout or "").strip().splitlines()
        hint = err[-1] if err else f"exit {res.returncode}"
        _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
            _commands_facade().FLEET_SESSION_NAME,
            "-",
            f"⚠️ **Failed to spawn** `{name}` (`{spec_label}`)\n{hint}",
            extra={"mode": "system", "category": "error_approval", "keyboard": err_kb},
        )
        return f"spawn failed {engine}/{tier}:{name}: {hint}"
    except Exception as exc:
        _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
            _commands_facade().FLEET_SESSION_NAME,
            "-",
            f"⚠️ **Failed to spawn** `{name}` (`{spec_label}`)\n{exc}",
            extra={"mode": "system", "category": "error_approval", "keyboard": err_kb},
        )
        return f"spawn failed {engine}/{tier}:{name}: {exc}"
    finally:
        if isinstance(picker_mid, int) and picker_mid > 0:
            try:
                from fleet.notify import delete_telegram_message

                delete_telegram_message(picker_mid)
            except Exception:
                pass
        _commands_facade()._delete_slash_command_msg(message_id)

def handle_pending_general_prompt(text: str, message_id: Optional[int] = None) -> str:
    """Consume a plain-text #General label message for the active interactive session picker."""
    if not _commands_facade().has_pending_general_launch():
        return "unhandled"
    label_raw = (text or "").strip()
    if not label_raw:
        return "unhandled"
    return _commands_facade()._spawn_pending_general_session(label_override=label_raw, message_id=message_id)

def format_live_screen_body(session: str) -> str:
    rec = None
    try:
        from router.process import load_session_metadata
        rec = load_session_metadata(session) if session else None
    except Exception:
        rec = None
    try:
        from sessions.live_window import format_live_screen_preview
        ans = format_live_screen_preview(session, rec, max_lines=30, max_chars=2400)
    except Exception:
        pane = _commands_facade()._tg_hook("capture_pane", _commands_facade().capture_pane)(session) or ""
        cleaned_lines = [ln.rstrip() for ln in pane.splitlines()]
        while cleaned_lines and not cleaned_lines[-1]:
            cleaned_lines.pop()
        tail = "\n".join(cleaned_lines[-35:]).strip()
        ans = tail[-2400:] if tail else "(session pane no longer active)"
    label = _commands_facade()._display_session(session) if session else "fleet"
    stamp = _commands_facade().time.strftime("%H:%M:%S", _commands_facade().time.gmtime())
    return f"📺 **Live Screen · {label}** · `{stamp} UTC`\n──────\n{ans}"
