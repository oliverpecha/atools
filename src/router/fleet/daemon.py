"""Transport-agnostic fleet daemon loop and CLI entrypoint."""

from __future__ import annotations

import os
import sys
import time
from typing import List, Optional

from router.fleet.core.reconciler import reconcile_forum_topics
from router.fleet.core.watcher import _WATCH_STATE, watch_turns_once
from router.fleet.supervisor import _fleet_log
from router.fleet.transports import Transport, default_transports, set_active_transports


def _tg_hook(name: str, default):
    mod = sys.modules.get("router.fleet")
    if mod is not None:
        return getattr(mod, name, default)
    return default


def run_fleet(
    loop_sleep: float = 2.0,
    transports: Optional[List[Transport]] = None,
    max_ticks: Optional[int] = None,
) -> None:
    """Main fleet loop: poll all active transports, watch agent turns, reconcile topics."""
    active_transports = list(transports) if transports is not None else default_transports()
    set_active_transports(active_transports)
    log = _tg_hook("_fleet_log", _fleet_log)
    names = ", ".join(getattr(t, "name", type(t).__name__) for t in active_transports)
    log(f"fleet daemon starting (pid={os.getpid()}, transports=[{names}])")

    for transport in active_transports:
        try:
            transport.start()
        except Exception as exc:
            log(f"transport {getattr(transport, 'name', transport)} start error: {exc}")

    last_reconcile = 0.0
    ticks = 0
    while True:
        for transport in active_transports:
            try:
                transport.poll_tick(timeout=2)
            except Exception as exc:
                log(f"transport {getattr(transport, 'name', transport)} poll error: {exc}")

        try:
            _tg_hook("watch_turns_once", watch_turns_once)(state=_WATCH_STATE)
        except Exception as exc:
            log(f"watch_turns_once error: {exc}")

        now = time.time()
        if now - last_reconcile >= 15.0:
            try:
                _tg_hook("reconcile_forum_topics", reconcile_forum_topics)(now=now, state=_WATCH_STATE)
            except Exception as exc:
                log(f"reconcile_forum_topics error: {exc}")
            last_reconcile = now

        ticks += 1
        if max_ticks is not None and ticks >= max_ticks:
            break
        if loop_sleep > 0:
            time.sleep(loop_sleep)


def main() -> None:
    _tg_hook("run_fleet", run_fleet)()


if __name__ == "__main__":
    main()
