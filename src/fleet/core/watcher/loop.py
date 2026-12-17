from __future__ import annotations
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from fleet.engines.pane import (
    _APPROVAL_ACTION_RE,
    _approval_overlay_live,
    _approval_snippet,
    _is_retryable_rate_limit_error,
    _pane_approval_rejected,
    _pane_chrome_excerpt,
    _pane_nonempty_tail,
    _pane_since_prompt,
    _question_overlay_live,
    _question_snippet,
    build_approval_keyboard,
    build_question_keyboard,
    composer_draft_from_pane,
    extract_pane_answer,
    extract_pane_error,
    pane_looks_idle_at_followup,
    parse_cursor_question,
)
from fleet.core.reconciler import reconcile_forum_topics
from fleet.supervisor import FLEET_SESSION_NAME, _fleet_log
from fleet.transports import (
    broadcast_message,
    broadcast_mirror_user_turn,
    broadcast_status,
    broadcast_turn_ready,
    broadcast_typing,
)
from fleet.engines.tmux_io import (
    _clear_stale_composer_draft,
    _dismiss_followups_panel,
    _unstall_approval_prompt,
    capture_pane,
    inject_live_reply,
)
from router.process import get_running_sessions, load_session_metadata

def _watcher_facade():
    mod = sys.modules.get("fleet.core.watcher")
    if mod is None:
        import fleet.core.watcher as mod
    return mod


def _busy_tick(
    session: str,
    sess_state: Dict[str, Any],
    telemetry: Dict[str, Any],
    pane_txt: str,
    user_prompt: str,
    ts: float,
    engine: str = "",
) -> None:
    """Working only when we actually post text; otherwise stay on vibing.

    Grok keeps 📍 Milestone for the rest of the turn after a thought card,
    instead of falling back to vibing on the next quiet tick.
    """
    live_pane = _watcher_facade()._pane_since_prompt(pane_txt, user_prompt)
    posted = False
    posted = _watcher_facade()._emit_approval_status(session, live_pane, sess_state, telemetry) or posted
    posted = _watcher_facade()._emit_question_status(session, live_pane, sess_state, telemetry) or posted
    topic_ready = bool(sess_state.get("topic_ready"))
    if not topic_ready:
        try:
            from fleet.notify import dedicated_topic_id

            if dedicated_topic_id(session) is not None:
                sess_state["topic_ready"] = True
                topic_ready = True
        except Exception:
            topic_ready = True
    if topic_ready:
        posted = _watcher_facade()._emit_native_thoughts(session, sess_state, telemetry) or posted
        posted = _watcher_facade()._emit_plan_status(session, sess_state, telemetry, user_prompt) or posted
    eng = str(engine or "").strip().lower()
    if eng in ("grok", "grok-cli"):
        posted = _watcher_facade()._emit_grok_pane_milestones(session, pane_txt, sess_state, telemetry) or posted
    kind = str(sess_state.get("last_status_kind") or "")
    overlay_live = bool(
        _watcher_facade()._approval_overlay_live(live_pane)
        or _watcher_facade()._question_overlay_live(live_pane)
        or _watcher_facade()._question_overlay_live(pane_txt)
    )
    grok_hold = (
        eng in ("grok", "grok-cli")
        and bool(sess_state.get("grok_milestone_fps"))
        and sess_state.get("grok_milestone_turn") == (telemetry.get("user_turns") or 0)
    )
    if posted and kind in _watcher_facade()._STATUS_PHASE and kind != "thought":
        _watcher_facade()._emit_kind_feedback(session, sess_state, ts, kind)
    elif overlay_live and kind in ("approval", "question"):
        _watcher_facade()._emit_kind_feedback(session, sess_state, ts, kind)
    elif grok_hold:
        _watcher_facade()._emit_kind_feedback(session, sess_state, ts, "milestone")
    else:
        _watcher_facade()._emit_processing_feedback(session, sess_state, ts)

def watch_turns_once(
    now: float | None = None,
    idle_grace: float = 2.5,
    state: dict | None = None,
    reconcile: bool = True,
) -> list:
    if state is None:
        state = _watcher_facade()._WATCH_STATE
    ts = _watcher_facade().time.time() if now is None else float(now)
    notified: List[str] = []
    if reconcile:
        try:
            _watcher_facade()._tg_hook("reconcile_forum_topics", _watcher_facade().reconcile_forum_topics)(now=ts, state=state)
        except Exception as exc:
            _watcher_facade()._fleet_log(f"watch_turns_once reconcile error: {exc}")

    try:
        sessions = _watcher_facade()._tg_hook("get_running_sessions", _watcher_facade().get_running_sessions)()
    except Exception:
        sessions = []

    seen: set[str] = set()
    for entry in sessions:
        if not isinstance(entry, dict):
            continue
        session = entry.get("session") or entry.get("name") or ""
        if not session or session == _watcher_facade().FLEET_SESSION_NAME:
            continue
        seen.add(session)

        try:
            from fleet.notify import telegram_transmit_allowed as _default_tg_allowed
            _allow_watch = _watcher_facade()._tg_hook("telegram_transmit_allowed", _default_tg_allowed)(session)
        except Exception:
            _allow_watch = True
        if not _allow_watch:
            continue
        sess_state = state.setdefault(session, {})
        _watcher_facade()._tg_hook("_hydrate_pending", lambda *a, **k: False)(session, sess_state)
        eng_hint = str(entry.get("engine") or "").strip().lower()
        pane_txt = _watcher_facade()._tg_hook("capture_pane", _watcher_facade().capture_pane)(session)
        if not eng_hint and _watcher_facade()._is_goose_session(session, pane_txt):
            eng_hint = "goose"
        pane_idle = _watcher_facade().pane_looks_idle_at_followup(pane_txt, engine=eng_hint)
        try:
            telemetry = dict(_watcher_facade()._tg_hook("_get_telemetry", _watcher_facade()._get_telemetry)(session, engine=eng_hint) or {})
        except TypeError:
            telemetry = dict(_watcher_facade()._tg_hook("_get_telemetry", _watcher_facade()._get_telemetry)(session) or {})
        if not eng_hint and telemetry.get("engine"):
            eng_hint = str(telemetry.get("engine") or "").strip().lower()
        try:
            cur_user_turns = int(telemetry.get("user_turns") or 0)
        except (TypeError, ValueError):
            cur_user_turns = 0
        init_prompt = str(entry.get("prompt") or "").strip()
        followup = str(entry.get("followup") or "").strip()
        resumed_from = str(entry.get("resumed_from") or "").strip()
        # Resume metadata.prompt is the original launch query, not this turn.
        if not telemetry.get("last_user_msg"):
            if followup:
                telemetry["last_user_msg"] = followup
            elif init_prompt and not resumed_from:
                telemetry["last_user_msg"] = init_prompt
        if sess_state.get("last_tg_user_prompt"):
            telemetry["last_tg_user_prompt"] = sess_state["last_tg_user_prompt"]

        last_role = (telemetry.get("last_role") or "").strip()
        if (
            sess_state.get("armed_user_turns") is not None
            and cur_user_turns > int(sess_state["armed_user_turns"])
            and last_role == "assistant"
            and telemetry.get("turn_bubbles")
        ):
            sess_state.pop("await_change_from", None)
        sess_state["last_seen_user_turns"] = cur_user_turns
        bubbles = telemetry.get("turn_bubbles")
        if isinstance(bubbles, list) and bubbles:
            telemetry["last_msg"] = bubbles[-1]
        tg_prompt = str(sess_state.get("last_tg_user_prompt") or "").strip()
        user_prompt = tg_prompt or str(telemetry.get("last_user_msg") or followup or init_prompt).strip()

        # Mirror VPS user prompts into the session Telegram topic for follow-up turns
        # (initial launch prompt with non-empty entry.prompt is announced at spawn).
        prev_mirrored_turns = sess_state.get("last_mirrored_user_turns")
        sha = str(telemetry.get("sha") or "")
        last_u = str(telemetry.get("last_user_msg") or "").strip()
        if prev_mirrored_turns is None:
            # First tick for this session in this daemon run
            if cur_user_turns > 1 or resumed_from:
                sess_state["last_mirrored_user_turns"] = cur_user_turns
            elif cur_user_turns == 1 and not init_prompt and last_u:
                _watcher_facade()._tg_hook("_mirror_user_prompt", _watcher_facade()._mirror_user_prompt)(session, last_u, sha=sha, skip_text=tg_prompt)
                sess_state["last_mirrored_user_turns"] = 1
            else:
                sess_state["last_mirrored_user_turns"] = 1 if init_prompt else 0
        elif cur_user_turns > prev_mirrored_turns:
            is_vps_turn = (cur_user_turns > 1) or (cur_user_turns == 1 and not init_prompt)
            if is_vps_turn and last_u and not (resumed_from and last_u in (init_prompt, followup)):
                _watcher_facade()._tg_hook("_mirror_user_prompt", _watcher_facade()._mirror_user_prompt)(session, last_u, sha=sha, skip_text=tg_prompt)
            sess_state["last_mirrored_user_turns"] = cur_user_turns

        live_pane = _watcher_facade()._pane_since_prompt(pane_txt, user_prompt)
        overlay = _watcher_facade()._approval_overlay_live(live_pane)
        question = (
            _watcher_facade()._question_overlay_live(live_pane)
            or _watcher_facade()._question_overlay_live(pane_txt)
        )
        if _watcher_facade()._emit_approval_status(session, live_pane, sess_state, telemetry):
            _watcher_facade()._emit_kind_feedback(session, sess_state, ts, "approval")
        if _watcher_facade()._emit_question_status(session, live_pane if _watcher_facade()._question_overlay_live(live_pane) else pane_txt, sess_state, telemetry):
            _watcher_facade()._emit_kind_feedback(session, sess_state, ts, "question")
        if overlay and _watcher_facade()._auto_approve_overlays_enabled():
            _watcher_facade()._unstall_approval_prompt(session, sess_state)
        if overlay and not _watcher_facade()._pane_approval_rejected(live_pane):
            sess_state.pop("idle_since", None)
            _watcher_facade()._busy_tick(session, sess_state, telemetry, pane_txt, user_prompt, ts, engine=eng_hint)
            continue
        if question:
            sess_state.pop("idle_since", None)
            _watcher_facade()._busy_tick(session, sess_state, telemetry, pane_txt, user_prompt, ts, engine=eng_hint)
            continue

        # Detect live CLI/API errors (e.g. rate limits / spending caps) when pane drops back to idle prompt
        pane_err = _watcher_facade().extract_pane_error(pane_txt, prompt=user_prompt, engine=eng_hint) if pane_idle else ""
        if pane_err and (last_role != "assistant" or not str(telemetry.get("last_msg") or "").strip() or "⚠️ **Engine / API Error**" in str(telemetry.get("last_msg") or "")):
            last_role = "assistant"
            telemetry["last_role"] = "assistant"
            telemetry["last_msg"] = pane_err
            telemetry["is_error"] = True
            telemetry["turn_bubbles"] = [pane_err]
            if cur_user_turns <= 0:
                telemetry["user_turns"] = 1
                cur_user_turns = 1

        # Auto-Backoff & Retry on transient API Rate Limit / Spending Cap errors
        err_candidate = str(pane_err or (telemetry.get("last_msg") if telemetry.get("is_error") else "") or "")
        if pane_idle and _watcher_facade()._tg_hook("_is_retryable_rate_limit_error", _watcher_facade()._is_retryable_rate_limit_error)(err_candidate):
            max_rl_retries = int(_watcher_facade().os.environ.get("ATOOLS_RATE_LIMIT_MAX_RETRIES", "5"))
            rl_turn_key = f"u{cur_user_turns}:a{telemetry.get('assistant_turns', 0)}"
            if sess_state.get("rl_turn_key") != rl_turn_key:
                sess_state["rl_turn_key"] = rl_turn_key
                sess_state["rl_retries"] = 0
                sess_state.pop("rl_retry_at", None)
            rl_retries = int(sess_state.get("rl_retries") or 0)
            if rl_retries < max_rl_retries:
                retry_at = sess_state.get("rl_retry_at")
                if retry_at is None:
                    delay_s = _watcher_facade()._RATE_LIMIT_BACKOFF_SCHEDULE[min(rl_retries, len(_watcher_facade()._RATE_LIMIT_BACKOFF_SCHEDULE) - 1)]
                    sess_state["rl_retry_at"] = ts + delay_s
                    _watcher_facade()._tg_hook("_set_topic_phase", _watcher_facade()._set_topic_phase)(session, sess_state, "⏳", f"backoff {int(delay_s)}s ({rl_retries + 1}/{max_rl_retries})")
                    _watcher_facade()._tg_hook("_fleet_log", _watcher_facade()._fleet_log)(f"rate-limit backoff scheduled session={session} attempt={rl_retries + 1}/{max_rl_retries} delay={delay_s}s")
                    continue
                if ts < float(retry_at):
                    continue
                # Backoff timer elapsed: auto-inject continuation prompt
                sess_state.pop("rl_retry_at", None)
                sess_state["rl_retries"] = rl_retries + 1
                retry_prompt = "Continue from where you left off."
                if _watcher_facade()._tg_hook("inject_live_reply", _watcher_facade().inject_live_reply)(session, retry_prompt):
                    _watcher_facade()._tg_hook("_arm_live_followup", lambda *a, **k: False)(sess_state, retry_prompt)
                    _watcher_facade()._tg_hook("_set_topic_phase", _watcher_facade()._set_topic_phase)(session, sess_state, "⏳", "vibing")
                    _watcher_facade()._tg_hook("_fleet_log", _watcher_facade()._fleet_log)(f"rate-limit auto-retry injected session={session} attempt={rl_retries + 1}/{max_rl_retries}")
                    continue

        awaiting_init = False
        try:
            from fleet.notify import is_awaiting_initial_prompt

            awaiting_init = bool(is_awaiting_initial_prompt(session))
        except Exception:
            awaiting_init = False
        if (
            awaiting_init
            and cur_user_turns <= 0
            and not init_prompt
            and not tg_prompt
            and not sess_state.get("await_assistant")
        ):
            sess_state.pop("idle_since", None)
            continue

        is_goose_now = _watcher_facade()._is_goose_session(session, pane_txt)
        is_grok_now = eng_hint in ("grok", "grok-cli")
        goose_boot_only = (
            is_goose_now
            and "0 tokens: in 0, out 0" in (pane_txt or "")
            and "⏱" not in (pane_txt or "")
        )
        if (
            (is_goose_now or is_grok_now)
            and not goose_boot_only
            and pane_idle
            and not telemetry.get("last_msg")
            and last_role != "assistant"
        ):
            scrape_src = live_pane if (is_grok_now and user_prompt) else pane_txt
            scraped_answer = _watcher_facade().extract_pane_answer(scrape_src, prompt=user_prompt, engine=eng_hint)
            if scraped_answer and not _watcher_facade()._is_prompt_echo(scraped_answer, user_prompt):
                last_role = "assistant"
                telemetry["last_role"] = "assistant"
                telemetry["last_msg"] = scraped_answer
                telemetry["turn_bubbles"] = [scraped_answer]
                if cur_user_turns <= 0:
                    telemetry["user_turns"] = 1
                    cur_user_turns = 1
        idle = (last_role == "assistant") and pane_idle
        body_now = str(telemetry.get("last_msg") or "")
        # If awaiting a newly injected turn, wait until user_turns advances past armed_user_turns (when armed_user_turns > 0)
        armed_ut = sess_state.get("armed_user_turns")
        turn_not_advanced = bool(
            sess_state.get("await_assistant")
            and armed_ut is not None
            and int(armed_ut) > 0
            and cur_user_turns <= int(armed_ut)
        )
        if sess_state.get("await_assistant") and (
            not idle or _watcher_facade()._is_prompt_echo(body_now, user_prompt) or not body_now.strip() or turn_not_advanced
        ):
            armed_at = float(sess_state.get("armed_at") or 0.0)
            if pane_idle and armed_at > 0 and (ts - armed_at) > 15.0 and sess_state.get("pending_followups"):
                sess_state.pop("await_assistant", None)
                _watcher_facade()._tg_hook("_flush_pending_followup", lambda *a, **k: False)(session, sess_state, str(telemetry.get("sha") or ""))
            sess_state.pop("idle_since", None)
            _watcher_facade()._busy_tick(session, sess_state, telemetry, pane_txt, user_prompt, ts, engine=eng_hint)
            continue
        if sess_state.get("await_assistant") and idle and not _watcher_facade()._is_prompt_echo(body_now, user_prompt) and not turn_not_advanced:
            sess_state.pop("await_assistant", None)

        if not idle:
            if pane_idle and not sess_state.get("await_assistant"):
                try:
                    _watcher_facade()._tg_hook("_hydrate_pending", lambda *a, **k: None)(session, sess_state)
                except Exception:
                    pass
                if sess_state.get("pending_followups") or sess_state.get("pending_followup"):
                    _watcher_facade()._tg_hook("_flush_pending_followup", lambda *a, **k: False)(
                        session, sess_state, str(telemetry.get("sha") or "")
                    )
            sess_state.pop("idle_since", None)
            _watcher_facade()._busy_tick(session, sess_state, telemetry, pane_txt, user_prompt, ts, engine=eng_hint)
            continue

        fp = _watcher_facade().fingerprint_turn(telemetry)
        force_ready = False
        if sess_state.get("await_change_from") == fp:
            if sess_state.get("notified_fp") != fp:
                force_ready = True
                sess_state.pop("await_change_from", None)
            else:
                _watcher_facade()._emit_processing_feedback(session, sess_state, ts)
                continue
        else:
            sess_state.pop("await_change_from", None)

        from fleet.cards import is_usable_turn_text as _usable_turn
        from fleet.state import outbox_has, ready_outbox_id, turn_already_notified

        still_writing = _watcher_facade()._transcript_still_writing(telemetry, ts)
        ready_id = ready_outbox_id(telemetry)
        if (not still_writing) and (outbox_has(session, ready_id) or turn_already_notified(session, telemetry)):
            sess_state["fp"] = fp
            sess_state["notified_fp"] = fp
            sess_state["topic_phase"] = "✅|ready"
            _watcher_facade()._tg_hook("_flush_pending_followup", lambda *a, **k: False)(session, sess_state, str(telemetry.get("sha") or ""))
            continue

        if sess_state.get("fp") != fp:
            sess_state["fp"] = fp
            sess_state["idle_since"] = ts

        if sess_state.get("idle_since") is None:
            sess_state["idle_since"] = ts

        in_grace = (ts - float(sess_state["idle_since"])) < float(idle_grace)
        if (in_grace or still_writing) and not force_ready:
            _watcher_facade()._emit_processing_feedback(session, sess_state, ts)
            continue

        if sess_state.get("notified_fp") == fp:
            _watcher_facade()._tg_hook("_flush_pending_followup", lambda *a, **k: False)(session, sess_state, str(telemetry.get("sha") or ""))
            continue

        ready_body = str(telemetry.get("last_msg") or "")
        if not _usable_turn(ready_body) or _watcher_facade()._is_prompt_echo(ready_body, user_prompt):
            try:
                _watcher_facade()._tg_hook("_hydrate_pending", lambda *a, **k: None)(session, sess_state)
            except Exception:
                pass
            if sess_state.get("pending_followups") or sess_state.get("pending_followup"):
                _watcher_facade()._tg_hook("_flush_pending_followup", lambda *a, **k: False)(
                    session, sess_state, str(telemetry.get("sha") or "")
                )
            _watcher_facade()._emit_processing_feedback(session, sess_state, ts)
            continue

        try:
            _watcher_facade()._emit_native_thoughts(session, sess_state, telemetry)
        except Exception:
            pass
        if is_grok_now:
            try:
                _watcher_facade()._emit_grok_pane_milestones(session, pane_txt, sess_state, telemetry)
            except Exception:
                pass
        try:
            _watcher_facade()._flush_unposted_milestones_before_ready(session, sess_state, telemetry, user_prompt)
        except Exception:
            pass
        sess_state.pop("topic_working_icon", None)
        sess_state.pop("topic_phase", None)
        if _watcher_facade()._tg_hook("_notify_turn", _watcher_facade()._notify_turn)(session, telemetry):
            sess_state["notified_fp"] = fp
            notified.append(session)
        _watcher_facade()._tg_hook("_flush_pending_followup", lambda *a, **k: False)(session, sess_state, str(telemetry.get("sha") or ""))

    for stale in list(state.keys()):
        if stale not in seen:
            state.pop(stale, None)

    return notified
