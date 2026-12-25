"""CLI: actl gc — conservative Option C log and session-ledger garbage collection."""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from actl.errors import UsageError
from actl.ids import validate_session_name, validate_sprint_tag
from actl.layout import ROLES, Layout
from actl.seq import read_state, state_lock
from actl.sprint import load_graph_defaults, load_sprint_toml

_DURATION_RE = re.compile(r"(\d+)(s|m|h)?\Z")
_EXIT_RE = re.compile(r"-?\d+\Z")
_DEFAULT_WALL = "45m"
_WALL_GRACE_S = 60
Probe = Callable[[str], bool]


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("gc", help="Garbage-collect expired session logs and ledgers")
    p.add_argument("--older-than", type=int, default=30, metavar="DAYS")
    p.add_argument("--sprint", default=None)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=handler)


def handler(args: argparse.Namespace, layout: Layout) -> int:
    if args.older_than < 0:
        raise UsageError("--older-than must be a non-negative integer")
    if args.sprint is not None and not validate_sprint_tag(args.sprint):
        raise UsageError(f"Invalid sprint tag: {args.sprint!r}")
    report = run_gc(
        layout,
        older_than_days=int(args.older_than),
        sprint=args.sprint,
        dry_run=bool(args.dry_run),
    )
    if args.json:
        print(json.dumps(report, sort_keys=True))
    else:
        mode = "dry-run" if report["dry_run"] else "gc"
        print(f"{mode}: deleted={report['deleted']} retained={report['retained']}")
        for item in report["items"]:
            print(f"{item['decision']}\t{item['reason']}\t{item['path']}")
    return 0


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_duration(text: str) -> int:
    m = _DURATION_RE.fullmatch(str(text).strip())
    if not m:
        raise ValueError(f"bad duration: {text!r}")
    n = int(m.group(1))
    unit = m.group(2) or "s"
    return n * {"": 1, "s": 1, "m": 60, "h": 3600}[unit]


def _probe_systemd(session_name: str) -> bool:
    try:
        proc = subprocess.run(
            ["systemctl", "is-active", "--quiet", f"arouter-sbx-{session_name}.service"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return True


def _probe_tmux(session_name: str) -> bool:
    try:
        proc = subprocess.run(
            ["tmux", "has-session", "-t", f"={session_name}"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return True


def _ledger_root(layout: Layout, tag: str) -> Path:
    return layout.root / "sprints" / layout.repo / tag / "runs-sessions"


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _parse_started_at(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return _as_utc(parsed)


def _wall_clock_s(layout: Layout, tag: str, role: str | None) -> int:
    wall = _DEFAULT_WALL
    try:
        sprint = load_sprint_toml(layout, tag)
        hard = sprint.get("hard_cap") or {}
        if role and isinstance(hard.get(role), dict) and hard[role].get("wall_clock"):
            wall = str(hard[role]["wall_clock"])
        elif isinstance(hard.get("implementer"), dict) and hard["implementer"].get("wall_clock"):
            wall = str(hard["implementer"]["wall_clock"])
    except (OSError, ValueError, FileNotFoundError):
        try:
            defaults = load_graph_defaults()
            hard = defaults.get("hard_cap") or {}
            if role and isinstance(hard.get(role), dict) and hard[role].get("wall_clock"):
                wall = str(hard[role]["wall_clock"])
            elif isinstance(hard.get("implementer"), dict):
                wall = str(hard["implementer"].get("wall_clock") or _DEFAULT_WALL)
        except (OSError, ValueError, FileNotFoundError):
            wall = _DEFAULT_WALL
    try:
        return _parse_duration(wall)
    except ValueError:
        return _parse_duration(_DEFAULT_WALL)


def _read_exit_ok(path: Path) -> bool | None:
    """True if valid exit, False if malformed/unreadable, None if missing."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return False
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return False
    return bool(_EXIT_RE.fullmatch(text))


def _session_files(layout: Layout, tag: str, session_name: str) -> list[tuple[str | None, Path, Path]]:
    found: list[tuple[str | None, Path, Path]] = []
    ledger = _ledger_root(layout, tag)
    if ledger.is_dir() and not ledger.is_symlink():
        for role in ROLES:
            role_dir = ledger / role
            json_path = role_dir / f"{session_name}.json"
            if json_path.exists() or json_path.is_symlink():
                found.append((role, json_path, role_dir / f"{session_name}.exit"))
    logs = layout.logs_dir(tag)
    json_path = logs / f"{session_name}.json"
    if json_path.exists() or json_path.is_symlink():
        found.append((None, json_path, logs / f"{session_name}.exit"))
    return found


def session_activity(
    layout: Layout,
    tag: str,
    session_name: str,
    *,
    now_utc: datetime | None = None,
    systemd_probe: Probe | None = None,
    tmux_probe: Probe | None = None,
) -> tuple[bool, str | None]:
    now = _as_utc(now_utc or _utcnow())
    systemd = systemd_probe or _probe_systemd
    tmux = tmux_probe or _probe_tmux
    if systemd(session_name):
        return True, "active_systemd_unit"
    if tmux(session_name):
        return True, "active_tmux_session"

    files = _session_files(layout, tag, session_name)
    if not files:
        logs_exit = layout.logs_dir(tag) / f"{session_name}.exit"
        ledger = _ledger_root(layout, tag)
        extra_exits = [logs_exit]
        if ledger.is_dir() and not ledger.is_symlink():
            extra_exits.extend(ledger / role / f"{session_name}.exit" for role in ROLES)
        for exit_path in extra_exits:
            status = _read_exit_ok(exit_path)
            if status is False:
                return True, "malformed_ledger"
        return False, None

    for role, json_path, exit_path in files:
        if json_path.is_symlink():
            return True, "malformed_ledger"
        try:
            raw = json_path.read_text(encoding="utf-8")
            doc = json.loads(raw)
        except (OSError, UnicodeError, json.JSONDecodeError):
            return True, "malformed_ledger"
        if not isinstance(doc, dict):
            return True, "malformed_ledger"
        exit_status = _read_exit_ok(exit_path)
        if exit_status is False:
            return True, "malformed_ledger"
        if exit_status is True:
            continue
        started = _parse_started_at(doc.get("started_at"))
        if started is None:
            return True, "malformed_ledger"
        if now < started:
            return True, "clock_skew"
        age_s = (now - started).total_seconds()
        if age_s < (_wall_clock_s(layout, tag, role) + _WALL_GRACE_S):
            return True, "pending_exit_within_wall_clock"
    return False, None


def is_active_session(
    layout: Layout,
    tag: str,
    session_name: str,
    *,
    now_utc: datetime | None = None,
    systemd_probe: Probe | None = None,
    tmux_probe: Probe | None = None,
) -> bool:
    active, _reason = session_activity(
        layout,
        tag,
        session_name,
        now_utc=now_utc,
        systemd_probe=systemd_probe,
        tmux_probe=tmux_probe,
    )
    return active


def _contained(path: Path, root: Path) -> bool:
    try:
        resolved = path.resolve()
        root_resolved = root.resolve()
    except OSError:
        return False
    return resolved == root_resolved or resolved.is_relative_to(root_resolved)


def _symlink_escapes(path: Path, root: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return True
    if not stat.S_ISLNK(st.st_mode):
        parent = path.parent
        try:
            if parent.exists() and not _contained(parent, root):
                return True
        except OSError:
            return True
        return False
    try:
        target = path.resolve()
    except OSError:
        return True
    return not _contained(target, root)


def _iter_files(root: Path, boundary: Path) -> list[tuple[Path, str | None]]:
    items: list[tuple[Path, str | None]] = []
    if not root.exists() and not root.is_symlink():
        return items
    if root.is_symlink() and _symlink_escapes(root, boundary):
        items.append((root, "symlink_escape_rejected"))
        return items
    if root.is_symlink():
        items.append((root, "symlink_escape_rejected"))
        return items
    if not root.is_dir():
        items.append((root, None))
        return items
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        keep: list[str] = []
        for name in sorted(dirnames):
            child = current / name
            if child.is_symlink():
                reason = "symlink_escape_rejected" if _symlink_escapes(child, boundary) else None
                items.append((child, reason or "symlink_escape_rejected"))
            else:
                keep.append(name)
        dirnames[:] = keep
        for name in sorted(filenames):
            child = current / name
            if child.is_symlink() and _symlink_escapes(child, boundary):
                items.append((child, "symlink_escape_rejected"))
            elif child.is_symlink():
                items.append((child, "symlink_escape_rejected"))
            else:
                items.append((child, None))
    return items


def _session_name_for(path: Path) -> str | None:
    stem = path.name
    for suffix in (".json", ".exit", ".log"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    if validate_session_name(stem):
        return stem
    return None


def _mtime_utc(path: Path) -> datetime | None:
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)


def _discover_tags(layout: Layout) -> list[str]:
    tags: set[str] = set()
    for root in (layout.root / "sprints" / layout.repo, layout.records / layout.repo):
        if not root.is_dir() or root.is_symlink():
            continue
        for child in root.iterdir():
            if child.is_dir() and not child.is_symlink() and validate_sprint_tag(child.name):
                tags.add(child.name)
    return sorted(tags)


def _item(path: Path, decision: str, reason: str, sprint: str) -> dict[str, str]:
    return {
        "path": str(path),
        "decision": decision,
        "reason": reason,
        "sprint": sprint,
    }


def _retain_all(paths: list[Path], reason: str, sprint: str) -> list[dict[str, str]]:
    return [_item(p, "retained", reason, sprint) for p in paths]


def gc_sprint(
    layout: Layout,
    tag: str,
    *,
    older_than_days: int,
    dry_run: bool,
    now_utc: datetime | None = None,
    systemd_probe: Probe | None = None,
    tmux_probe: Probe | None = None,
) -> list[dict[str, str]]:
    now = _as_utc(now_utc or _utcnow())
    cutoff_s = float(older_than_days) * 86400.0
    logs = layout.logs_dir(tag)
    ledger = _ledger_root(layout, tag)
    decisions: list[dict[str, str]] = []

    with state_lock(layout, tag):
        candidates: list[tuple[Path, Path, str | None]] = []
        for path, forced in _iter_files(logs, logs):
            candidates.append((path, logs, forced))
        if ledger.exists() or ledger.is_symlink():
            for path, forced in _iter_files(ledger, ledger):
                candidates.append((path, ledger, forced))
        candidates.sort(key=lambda t: str(t[0]))

        try:
            state = read_state(layout, tag)
        except (OSError, ValueError, FileNotFoundError):
            return _retain_all([p for p, _b, _f in candidates], "malformed_ledger", tag)

        if state.get("status") == "running":
            return _retain_all([p for p, _b, _f in candidates], "sprint_running", tag)

        activity: dict[str, tuple[bool, str | None]] = {}
        for path, _boundary, _forced in candidates:
            name = _session_name_for(path)
            if name and name not in activity:
                activity[name] = session_activity(
                    layout,
                    tag,
                    name,
                    now_utc=now,
                    systemd_probe=systemd_probe,
                    tmux_probe=tmux_probe,
                )

        for path, boundary, forced in candidates:
            if forced == "symlink_escape_rejected" or (
                path.is_symlink() and _symlink_escapes(path, boundary)
            ):
                decisions.append(_item(path, "retained", "symlink_escape_rejected", tag))
                continue
            if path.is_symlink():
                decisions.append(_item(path, "retained", "symlink_escape_rejected", tag))
                continue
            name = _session_name_for(path)
            if name and activity.get(name, (False, None))[0]:
                reason = activity[name][1] or "malformed_ledger"
                decisions.append(_item(path, "retained", reason, tag))
                continue
            mtime = _mtime_utc(path)
            if mtime is None:
                decisions.append(_item(path, "retained", "malformed_ledger", tag))
                continue
            age_s = (now - mtime).total_seconds()
            if age_s < 0:
                decisions.append(_item(path, "retained", "clock_skew", tag))
                continue
            if age_s < cutoff_s:
                decisions.append(_item(path, "retained", "newer_than_cutoff", tag))
                continue
            if dry_run:
                decisions.append(_item(path, "deleted", "expired", tag))
                continue
            try:
                if path.is_symlink() or not _contained(path, boundary):
                    decisions.append(_item(path, "retained", "symlink_escape_rejected", tag))
                    continue
                os.unlink(path)
                decisions.append(_item(path, "deleted", "expired", tag))
            except OSError:
                decisions.append(_item(path, "retained", "malformed_ledger", tag))
    decisions.sort(key=lambda d: (d["sprint"], d["path"]))
    return decisions


def run_gc(
    layout: Layout,
    *,
    older_than_days: int = 30,
    sprint: str | None = None,
    dry_run: bool = False,
    now_utc: datetime | None = None,
    systemd_probe: Probe | None = None,
    tmux_probe: Probe | None = None,
) -> dict[str, Any]:
    if older_than_days < 0:
        raise UsageError("--older-than must be a non-negative integer")
    if sprint is not None:
        if not validate_sprint_tag(sprint):
            raise UsageError(f"Invalid sprint tag: {sprint!r}")
        tags = [sprint]
        if not layout.sprint_dir(sprint).is_dir():
            raise UsageError(f"Sprint dir missing: {sprint}")
    else:
        tags = _discover_tags(layout)

    items: list[dict[str, str]] = []
    for tag in tags:
        if not layout.sprint_dir(tag).is_dir():
            continue
        items.extend(
            gc_sprint(
                layout,
                tag,
                older_than_days=older_than_days,
                dry_run=dry_run,
                now_utc=now_utc,
                systemd_probe=systemd_probe,
                tmux_probe=tmux_probe,
            )
        )
    items.sort(key=lambda d: (d["sprint"], d["path"]))
    deleted = sum(1 for i in items if i["decision"] == "deleted")
    retained = sum(1 for i in items if i["decision"] != "deleted")
    return {
        "ok": True,
        "dry_run": dry_run,
        "older_than": older_than_days,
        "deleted": deleted,
        "retained": retained,
        "items": items,
    }
