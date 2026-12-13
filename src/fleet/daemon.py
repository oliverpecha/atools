"""Transport-agnostic fleet daemon loop and CLI entrypoint."""

from __future__ import annotations

import os
import sys
import time
from typing import List, Optional

from fleet.core.reconciler import reconcile_forum_topics
from fleet.core.watcher import _WATCH_STATE, watch_turns_once
from fleet.supervisor import _fleet_log
from fleet.transports import Transport, default_transports, set_active_transports


def _tg_hook(name: str, default):
    mod = sys.modules.get("fleet")
    if mod is not None:
        return getattr(mod, name, default)
    return default


def _on_session_started(payload: dict) -> None:
    from fleet.notify import announce_session_started

    announce_session_started(
        str(payload.get("session") or ""),
        str(payload.get("prompt") or ""),
        origin=str(payload.get("origin") or ""),
        resumed_from=str(payload.get("resumed_from") or ""),
    )


def _on_user_turn(payload: dict) -> None:
    from fleet.notify import mirror_user_turn_if_needed

    mirror_user_turn_if_needed(
        str(payload.get("session") or ""),
        str(payload.get("text") or ""),
        sha=str(payload.get("sha") or ""),
        launch=bool(payload.get("launch")),
    )


def _on_session_finished(payload: dict) -> None:
    from fleet.notify import notify_session_finished

    notify_session_finished(str(payload.get("session") or ""))


def _on_empty_turn_exhausted(payload: dict) -> None:
    import json
    from fleet import notify

    session = str(payload.get("session") or "")
    retries = int(payload.get("retries") or 0)
    if not session:
        return
    cfg = notify._load_notify_cfg()
    token, chat_id = notify._telegram_creds(cfg)
    if not token or not chat_id:
        return
    body = {
        "chat_id": chat_id,
        "text": f"⚠️ [{session}] Goose returned an empty assistant turn ({retries}x retries exhausted) — paused at prompt.",
    }
    tid = notify.dedicated_topic_id(session)
    if tid:
        body["message_thread_id"] = int(tid)
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    raw = notify._post(
        url,
        json.dumps(body).encode("utf-8"),
        {"Content-Type": "application/json; charset=utf-8"},
        timeout=8.0,
    )
    if not tid:
        try:
            from fleet.transports.telegram.api import telegram_message_id
            from fleet.transports.telegram.general_consolidator import compact_general_summary
            mid = telegram_message_id(raw)
            if mid:
                notify.remember_topic_message(
                    "arouter-fleet",
                    mid,
                    thread_id=0,
                    meta={"group": "ops_error", "summary": compact_general_summary(body["text"], group="ops_error")},
                )
        except Exception:
            pass


def register_fleet_hooks() -> None:
    """Idempotently wire fleet notification handlers into router.hooks."""
    from router.hooks import register_hook

    register_hook("session_started", _on_session_started)
    register_hook("user_turn", _on_user_turn)
    register_hook("session_finished", _on_session_finished)
    register_hook("empty_turn_exhausted", _on_empty_turn_exhausted)


def run_fleet(
    loop_sleep: Optional[float] = None,
    transports: Optional[List[Transport]] = None,
    max_ticks: Optional[int] = None,
) -> None:
    """Main fleet loop: poll all active transports, watch agent turns, reconcile topics."""
    from fleet.timeouts import load_fleet_timeouts

    t_cfg = load_fleet_timeouts()
    register_fleet_hooks()
    active_transports = list(transports) if transports is not None else default_transports()
    set_active_transports(active_transports)
    log = _tg_hook("_fleet_log", _fleet_log)
    names = ", ".join(getattr(t, "name", type(t).__name__) for t in active_transports)
    ttl_env = os.environ.get("ATOOLS_TOPIC_TTL_HOURS") or os.environ.get("ATOOLS_FLEET_TOPIC_TTL_HOURS")
    log(
        f"fleet daemon starting (pid={os.getpid()}, transports=[{names}], "
        f"topic_ttl_hours={t_cfg.topic_ttl_hours}, ttl_env={ttl_env!r})"
    )
    if t_cfg.topic_ttl_hours <= 0:
        log("WARNING: topic_ttl_hours <= 0; idle forum topic auto-sweep is DISABLED")

    for transport in active_transports:
        try:
            transport.start()
        except Exception as exc:
            log(f"transport {getattr(transport, 'name', transport)} start error: {exc}")

    last_reconcile = 0.0
    last_watch = 0.0
    last_general_consolidate = 0.0
    ticks = 0
    while True:
        t_cfg = load_fleet_timeouts()
        effective_sleep = t_cfg.daemon_loop_sleep_s if loop_sleep is None else float(loop_sleep)
        autoclose_active = False
        try:
            from fleet.notify import has_pending_autoclose

            autoclose_active = bool(has_pending_autoclose())
        except Exception:
            autoclose_active = False

        poll_to = (
            t_cfg.daemon_autoclose_poll_timeout_s
            if autoclose_active
            else t_cfg.daemon_poll_timeout_s
        )
        for transport in active_transports:
            try:
                transport.poll_tick(timeout=poll_to)
            except Exception as exc:
                log(f"transport {getattr(transport, 'name', transport)} poll error: {exc}")

        try:
            from fleet.notify import (
                finalize_ephemeral_messages,
                finalize_killed_topics,
                has_pending_autoclose,
            )

            finalize_ephemeral_messages()
            finalize_killed_topics()
            autoclose_active = bool(has_pending_autoclose())
        except Exception:
            pass

        now = time.time()
        if (not autoclose_active) or (now - last_watch >= t_cfg.daemon_watch_interval_during_autoclose_s):
            t_w0 = time.monotonic()
            try:
                wt_fn = _tg_hook("watch_turns_once", watch_turns_once)
                try:
                    wt_fn(state=_WATCH_STATE, reconcile=False)
                except TypeError:
                    wt_fn(state=_WATCH_STATE)
            except Exception as exc:
                log(f"watch_turns_once error: {exc}")
            dt_w = time.monotonic() - t_w0
            if dt_w >= 5.0:
                log(f"slow daemon phase=watch duration={dt_w:.2f}s")
            last_watch = now

        now = time.time()
        if (not autoclose_active) and (now - last_reconcile >= t_cfg.daemon_reconcile_interval_s):
            t_r0 = time.monotonic()
            try:
                _tg_hook("reconcile_forum_topics", reconcile_forum_topics)(now=now, state=_WATCH_STATE)
            except Exception as exc:
                log(f"reconcile_forum_topics error: {exc}")
            dt_r = time.monotonic() - t_r0
            if dt_r >= 5.0:
                log(f"slow daemon phase=reconcile duration={dt_r:.2f}s")
            last_reconcile = now
            from fleet.transports.telegram.general_consolidator import general_consolidate_interval_s
            if now - last_general_consolidate >= general_consolidate_interval_s():
                try:
                    from fleet.notify import consolidate_expiring_general_messages
                    _tg_hook(
                        "consolidate_expiring_general_messages",
                        consolidate_expiring_general_messages,
                    )(now=now)
                except Exception as exc:
                    log(f"consolidate_expiring_general_messages error: {exc}")
                last_general_consolidate = now

        ticks += 1
        if max_ticks is not None and ticks >= max_ticks:
            break
        if autoclose_active:
            # Fast 1s countdown cadence (poll_tick already waited up to 1s)
            continue
        if effective_sleep > 0:
            time.sleep(effective_sleep)


def main() -> None:
    _tg_hook("run_fleet", run_fleet)()


if __name__ == "__main__":
    main()
