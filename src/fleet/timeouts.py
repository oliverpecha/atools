"""Centralized, hot-reloading timeout/TTL config for fleet sessions & transports.

Single config file: ``~/.atools/timers.json`` (or ``ATOOLS_TIMERS_CONFIG``).
Supports ``//`` and ``/* ... */`` comments so it is easy to edit in nano.

Resolution order (highest precedence first):
1. Environment variables: ``ATOOLS_FLEET_<KEY_UPPER>`` (plus legacy ``ATOOLS_TOPIC_TTL_HOURS``).
2. Dedicated timers file: ``~/.atools/timers.json`` (grouped ``ui``, ``daemon``, ``transport`` or flat).
3. Schema defaults in ``DEFAULT_TIMEOUTS`` (only for keys not present in ``timers.json``).

Error handling:
- No fallback to ``arouter-config.json``.
- ``load_fleet_timeouts(strict=True)`` / ``validate_timers_file()`` raises ``TimersConfigError``.
- In live runtime (``strict=False``), a broken ``timers.json`` preserves the last known good
  ``FleetTimeouts`` in memory, logs the exact line/column error, and notifies ``#General`` once
  per broken save until fixed.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.config import ROUTER_CONFIG_PATH

# Optional explicit override path (tests/callers). When None, resolves to
# $ATOOLS_TIMERS_CONFIG if set, otherwise sibling `timers.json` next to ROUTER_CONFIG_PATH.
TIMERS_CONFIG_PATH: Optional[Path] = None


class TimersConfigError(ValueError):
    """Raised when timers.json cannot be parsed or contains invalid timer values."""


TIMER_GROUPS: Dict[str, Tuple[str, ...]] = {
    "ui": (
        "kill_autoclose_s",
        "session_panel_ttl_s",
        "session_panel_safety_s",
        "fleet_options_ttl_s",
        "readme_card_ttl_s",
        "empty_sweep_ttl_s",
        "spawn_error_ttl_s",
        "pending_launch_ttl_s",
        "reaction_delay_s",
        "topic_ttl_hours",
    ),
    "daemon": (
        "daemon_loop_sleep_s",
        "daemon_poll_timeout_s",
        "daemon_autoclose_poll_timeout_s",
        "daemon_reconcile_interval_s",
        "daemon_watch_interval_during_autoclose_s",
    ),
    "transport": (
        "http_default_timeout_s",
        "http_fast_timeout_s",
        "http_typing_timeout_s",
        "http_topic_create_timeout_s",
        "http_attachment_upload_timeout_s",
        "http_file_lookup_timeout_s",
        "spawn_cmd_timeout_s",
        "slash_cmd_timeout_s",
        "tmux_cmd_timeout_s",
        "debrief_cmd_timeout_s",
    ),
}

TIMER_GROUP_HEADERS: Dict[str, str] = {
    "ui": "Lifecycle & Ephemeral UI TTLs (seconds, except topic_ttl_hours)",
    "daemon": "Fleet Daemon Loop & Telegram Polling Cadence (seconds)",
    "transport": "Telegram HTTP & Subprocess Command Timeouts (seconds)",
}

TIMER_COMMENTS: Dict[str, str] = {
    # ui
    "kill_autoclose_s": "Countdown before a killed/let-go topic is deleted (bar + abort window)",
    "session_panel_ttl_s": "Auto-delete lifetime for /sessions picker cards in #General",
    "session_panel_safety_s": "Grace buffer when retiring/deleting session panels",
    "fleet_options_ttl_s": "Auto-delete lifetime for #General Options menu & removed-session picker",
    "readme_card_ttl_s": "Auto-delete lifetime for transient readme cards (Topics/Engines/Tiers/Sessions)",
    "empty_sweep_ttl_s": "Auto-delete lifetime for 'No inactive topics to remove.' notice",
    "spawn_error_ttl_s": "Auto-delete lifetime for #General picker spawn failure notices",
    "pending_launch_ttl_s": "How long Step 3 of the interactive picker waits for your prompt (5m)",
    "reaction_delay_s": "Delay before posting acknowledgment emoji reaction on received/pinned msgs",
    "topic_ttl_hours": "Hours of inactivity before an exited, unstarred topic is auto-removed (<=0 disables)",
    # daemon
    "daemon_loop_sleep_s": "Idle pause between main run_fleet() loop ticks when no countdown is active",
    "daemon_poll_timeout_s": "Telegram getUpdates long-poll timeout during normal operation",
    "daemon_autoclose_poll_timeout_s": "Shorter getUpdates poll timeout during active kill/let-go countdown",
    "daemon_reconcile_interval_s": "Interval between reconcile_forum_topics() sweeps",
    "daemon_watch_interval_during_autoclose_s": "Throttled watch_turns_once() interval while in 1s countdown mode",
    # transport
    "http_default_timeout_s": "Standard HTTP timeout for Telegram Bot API calls (sendMessage, etc.)",
    "http_fast_timeout_s": "Shorter HTTP timeout for quick API mutations (edit/delete/pin)",
    "http_typing_timeout_s": "Fast timeout for sendChatAction ('typing' indicator)",
    "http_topic_create_timeout_s": "Longer HTTP timeout for createForumTopic calls",
    "http_attachment_upload_timeout_s": "HTTP timeout for uploading files/attachments to Telegram",
    "http_file_lookup_timeout_s": "HTTP timeout for Telegram getFile lookups on incoming attachments",
    "spawn_cmd_timeout_s": "Subprocess timeout for 'arouter --detach' from the #General picker",
    "slash_cmd_timeout_s": "Subprocess timeout for slash-command launches (/cheap, /balanced, /smart)",
    "tmux_cmd_timeout_s": "Subprocess timeout for tmux and supervisor control commands",
    "debrief_cmd_timeout_s": "Short subprocess timeout for session debrief lookups",
}


@dataclass(frozen=True)
class FleetTimeouts:
    # --- ui: Lifecycle & Ephemeral UI TTLs (seconds, except topic_ttl_hours) ---
    kill_autoclose_s: float = 10.0
    session_panel_ttl_s: float = 40.0
    session_panel_safety_s: float = 2.0
    fleet_options_ttl_s: float = 30.0
    readme_card_ttl_s: float = 40.0
    empty_sweep_ttl_s: float = 10.0
    spawn_error_ttl_s: float = 16.0
    pending_launch_ttl_s: float = 300.0
    reaction_delay_s: float = 1.0
    topic_ttl_hours: float = 3.0

    # --- daemon: Daemon & Polling Cadence ---
    daemon_loop_sleep_s: float = 2.0
    daemon_poll_timeout_s: int = 2
    daemon_autoclose_poll_timeout_s: int = 1
    daemon_reconcile_interval_s: float = 15.0
    daemon_watch_interval_during_autoclose_s: float = 2.0

    # --- transport: Transport HTTP & Subprocess Timeouts (seconds) ---
    http_default_timeout_s: float = 8.0
    http_fast_timeout_s: float = 5.0
    http_typing_timeout_s: float = 2.0
    http_topic_create_timeout_s: float = 25.0
    http_attachment_upload_timeout_s: float = 60.0
    http_file_lookup_timeout_s: float = 12.0
    spawn_cmd_timeout_s: float = 60.0
    slash_cmd_timeout_s: float = 30.0
    tmux_cmd_timeout_s: float = 10.0
    debrief_cmd_timeout_s: float = 3.0


DEFAULT_TIMEOUTS = FleetTimeouts()

_FIELD_TYPES: Dict[str, type] = {
    f.name: (int if f.type == "int" else float) for f in fields(FleetTimeouts)
}

# mtime cache: path_str -> (mtime_ns, size, parsed_flat_dict)
_FILE_CACHE: Dict[str, Tuple[int, int, Dict[str, Any]]] = {}
# Last known good flat overrides per path (kept if user saves broken JSON in nano)
_LAST_GOOD_OVERRIDES: Dict[str, Dict[str, Any]] = {}
# Dedupe error notifications per (path_str, mtime_ns, size)
_REPORTED_ERRORS: Dict[str, Tuple[int, int]] = {}
# Optional hook for tests or custom reporters: fn(path: Path, err_msg: str) -> None
_ERROR_REPORTER: Optional[Callable[[Path, str], None]] = None


def timers_config_path() -> Path:
    """Resolve the active timers.json path."""
    if TIMERS_CONFIG_PATH is not None:
        return Path(TIMERS_CONFIG_PATH)
    env_p = os.environ.get("ATOOLS_TIMERS_CONFIG")
    if env_p and env_p.strip():
        return Path(os.path.expanduser(env_p.strip()))
    return Path(ROUTER_CONFIG_PATH).parent / "timers.json"


def strip_json_comments(text: str) -> str:
    """Strip // line comments and /* ... */ block comments while preserving string literals and newlines."""
    out: List[str] = []
    i = 0
    n = len(text)
    in_str = False
    esc = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                if text[i] == "\n":
                    out.append("\n")
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _flatten_and_validate(raw: Any, path: Path) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise TimersConfigError(f"{path}: root JSON value must be an object")
    out: Dict[str, Any] = {}
    for k, v in raw.items():
        if isinstance(v, dict):
            if k not in TIMER_GROUPS:
                raise TimersConfigError(f"{path}: unknown timer group {k!r}")
            for sub_k, sub_v in v.items():
                if sub_k not in _FIELD_TYPES:
                    raise TimersConfigError(f"{path}: unknown timer key {k}.{sub_k!r}")
                out[sub_k] = _cast_value(sub_k, sub_v, path)
        elif k in _FIELD_TYPES:
            out[k] = _cast_value(k, v, path)
        else:
            raise TimersConfigError(f"{path}: unknown timer key {k!r}")
    return out


def _cast_value(key: str, val: Any, path: Path) -> Any:
    if isinstance(val, bool) or val is None:
        raise TimersConfigError(f"{path}: invalid value for {key!r}: {val!r}")
    cast = _FIELD_TYPES[key]
    try:
        return cast(val)
    except (TypeError, ValueError) as exc:
        raise TimersConfigError(f"{path}: invalid value for {key!r}: {val!r}") from exc


def _report_timers_error(path: Path, sig: Tuple[int, int], msg: str) -> None:
    key = str(path)
    if _REPORTED_ERRORS.get(key) == sig:
        return
    _REPORTED_ERRORS[key] = sig
    if _ERROR_REPORTER is not None:
        try:
            _ERROR_REPORTER(path, msg)
        except Exception:
            pass
        return
    try:
        from fleet.supervisor import _fleet_log

        _fleet_log(f"timers.json error ({path}): {msg}")
    except Exception:
        pass
    try:
        from fleet.notify import send_telegram

        send_telegram(
            "arouter-fleet",
            "-",
            f"⚠️ **`{path.name}` error** — keeping previous valid timers until fixed:\n`{msg}`",
            extra={"mode": "system", "category": "lifecycle_controls", "ttl_s": 30.0},
        )
    except Exception:
        pass


def _read_timers_file(path: Path, *, strict: bool = False) -> Dict[str, Any]:
    key = str(path)
    try:
        st = path.stat()
    except OSError:
        _FILE_CACHE.pop(key, None)
        _REPORTED_ERRORS.pop(key, None)
        return {}
    sig = (st.st_mtime_ns, st.st_size)
    cached = _FILE_CACHE.get(key)
    if cached is not None and cached[0] == sig[0] and cached[1] == sig[1]:
        return cached[2]
    try:
        text = path.read_text(encoding="utf-8")
        cleaned = strip_json_comments(text)
        loaded = json.loads(cleaned)
        parsed = _flatten_and_validate(loaded, path)
    except Exception as exc:
        if isinstance(exc, json.JSONDecodeError):
            err_msg = f"line {exc.lineno}, col {exc.colno}: {exc.msg}"
        else:
            err_msg = str(exc)
        if strict:
            raise TimersConfigError(f"{path}: {err_msg}") from exc
        _report_timers_error(path, sig, err_msg)
        return dict(_LAST_GOOD_OVERRIDES.get(key) or {})
    _FILE_CACHE[key] = (sig[0], sig[1], parsed)
    _LAST_GOOD_OVERRIDES[key] = dict(parsed)
    _REPORTED_ERRORS.pop(key, None)
    return parsed


def format_commented_timers_json(t: Optional[FleetTimeouts] = None) -> str:
    """Render the grouped 25-key timers.json with inline // comments for nano editing."""
    src = t or DEFAULT_TIMEOUTS
    lines: List[str] = [
        "// arouter-fleet timers & timeouts (~/.atools/timers.json)",
        "//",
        "// HOW TO APPLY CHANGES:",
        "//   1. Edit values below and save (in nano: Ctrl+O, Enter, Ctrl+X).",
        "//   2. Live reload: 'ui' and 'daemon' timers apply automatically on the next",
        "//      button click or daemon tick (~2s) — NO service restart needed.",
        "//   3. Validate syntax after editing:",
        '//        PYTHONPATH=/root/atools/src python3 -c "from fleet.timeouts import validate_timers_file; print(validate_timers_file())"',
        "//   4. Force immediate reload (or apply env overrides):",
        "//        systemctl --user restart arouter-fleet.service",
        "//   5. Optional env override: ATOOLS_FLEET_<KEY_UPPER> (e.g. ATOOLS_FLEET_KILL_AUTOCLOSE_S=12).",
        "{",
    ]
    group_items = list(TIMER_GROUPS.items())
    for g_idx, (group, keys) in enumerate(group_items):
        header = TIMER_GROUP_HEADERS.get(group, group)
        lines.append(f"  // === {group}: {header} ===")
        lines.append(f'  "{group}": {{')
        for k_idx, k in enumerate(keys):
            val = json.dumps(getattr(src, k))
            comma = "," if k_idx < len(keys) - 1 else ""
            comment = TIMER_COMMENTS.get(k, "")
            if comment:
                lines.append(f"    // {comment}")
            lines.append(f'    "{k}": {val}{comma}')
        g_comma = "," if g_idx < len(group_items) - 1 else ""
        lines.append(f"  }}{g_comma}")
        if g_idx < len(group_items) - 1:
            lines.append("")
    lines.append("}")
    return "\n".join(lines) + "\n"


def write_default_timers_file(path: Optional[Path] = None, *, overwrite: bool = False) -> Path:
    """Write commented 25-key timers.json (preserves existing valid values when overwrite=False)."""
    target = Path(path) if path is not None else timers_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    effective = DEFAULT_TIMEOUTS
    if not overwrite and target.exists():
        existing = _read_timers_file(target, strict=True)
        kwargs = {f.name: getattr(DEFAULT_TIMEOUTS, f.name) for f in fields(FleetTimeouts)}
        kwargs.update(existing)
        effective = FleetTimeouts(**kwargs)
    content = format_commented_timers_json(effective)
    tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(target)
    _FILE_CACHE.pop(str(target), None)
    return target


def validate_timers_file(path: Optional[Path] = None) -> FleetTimeouts:
    """Strictly parse and validate timers.json, raising TimersConfigError on any issue."""
    target = Path(path) if path is not None else timers_config_path()
    parsed = _read_timers_file(target, strict=True)
    kwargs = {f.name: getattr(DEFAULT_TIMEOUTS, f.name) for f in fields(FleetTimeouts)}
    kwargs.update(parsed)
    return FleetTimeouts(**kwargs)


def load_fleet_timeouts(
    cfg: Optional[Dict[str, Any]] = None,
    *,
    strict: bool = False,
) -> FleetTimeouts:
    """Return effective FleetTimeouts from timers.json + env overrides (no arouter-config.json fallback)."""
    overrides = _read_timers_file(timers_config_path(), strict=strict)
    # Honor explicit in-memory cfg dict ONLY if a caller/test passed one directly
    if isinstance(cfg, dict):
        tg = (cfg.get("notify") or {}).get("telegram") if isinstance(cfg.get("notify"), dict) else None
        if not isinstance(tg, dict) and isinstance(cfg.get("telegram"), dict):
            tg = cfg.get("telegram")
        if isinstance(tg, dict) and tg.get("topic_ttl_hours") is not None and "topic_ttl_hours" not in overrides:
            try:
                overrides["topic_ttl_hours"] = float(tg["topic_ttl_hours"])
            except (TypeError, ValueError):
                pass
    kwargs: Dict[str, Any] = {}
    for f in fields(FleetTimeouts):
        name = f.name
        cast = _FIELD_TYPES[name]
        val: Any = getattr(DEFAULT_TIMEOUTS, name)
        if name in overrides and overrides[name] is not None:
            val = cast(overrides[name])
        env_key = f"ATOOLS_FLEET_{name.upper()}"
        env_raw = os.environ.get(env_key)
        if env_raw is None and name == "topic_ttl_hours":
            env_raw = os.environ.get("ATOOLS_TOPIC_TTL_HOURS")
        if env_raw is not None and str(env_raw).strip() != "":
            try:
                val = cast(env_raw)
            except (TypeError, ValueError):
                if strict:
                    raise TimersConfigError(f"Invalid env var {env_key}={env_raw!r}")
        kwargs[name] = val
    return FleetTimeouts(**kwargs)


def get_timeout(name: str, cfg: Optional[Dict[str, Any]] = None, *, strict: bool = False) -> float:
    """Lookup a single configured timeout by field name."""
    t = load_fleet_timeouts(cfg=cfg, strict=strict)
    if not hasattr(t, name):
        raise KeyError(f"Unknown fleet timeout: {name!r}")
    return getattr(t, name)
