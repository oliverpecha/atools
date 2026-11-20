"""Transport-agnostic fleet daemon loop and CLI entrypoint."""

from __future__ import annotations

import os
import sys
import time
from typing import Any, Dict

from router.fleet.core.reconciler import reconcile_forum_topics
from router.fleet.supervisor import _fleet_log
from router.fleet.transports.telegram import (
    _load_tg_offset,
    _save_tg_offset,
    _register_bot_commands,
    _tg_token,
    poll_telegram_once,
)
from router.fleet.core.watcher import _WATCH_STATE, watch_turns_once


def _tg_hook(name: str, default):
    mod = sys.modules.get("router.fleet")
    if mod is not None:
        return getattr(mod, name, default)
    return default


def run_fleet(loop_sleep: float = 2.0) -> None:
    _tg_hook("_fleet_log", _fleet_log)(f"daemon pid={os.getpid()} unbuffered=1")
    offset = _tg_hook("_load_tg_offset", _load_tg_offset)()
    # Restart must not replay the last 100 topic messages as follow-ups.
    if offset <= 0:
        try:
            offset = _tg_hook("poll_telegram_once", poll_telegram_once)(0, timeout=0, apply=False)
            _save_tg_offset(offset)
        except Exception:
            pass
    sleep_for = float(loop_sleep)
    while True:
        started = time.time()
        try:
            _tg_hook("watch_turns_once", watch_turns_once)()
        except Exception:
            pass
        tg_timeout = max(1, min(3, int(sleep_for)))
        try:
            offset = _tg_hook("poll_telegram_once", poll_telegram_once)(offset, timeout=tg_timeout)
            if offset:
                _save_tg_offset(offset)
        except Exception:
            pass
        elapsed = time.time() - started
        remain = sleep_for - elapsed
        if remain > 0:
            time.sleep(remain)




def main() -> None:
    _tg_hook("run_fleet", run_fleet)()


if __name__ == "__main__":
    main()
