"""Thin (<250 LOC) read-only ANSI table renderer for qctl status & live."""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from qctl import scheduler

_BAR = "=" * 99
_DIV = "-" * 99


def _ansi(code: str, text: str, color: bool) -> str:
    return f"\033[{code}m{text}\033[0m" if color else text


def _short_id(task_id: str, max_len: int = 30) -> str:
    s = task_id[3:] if task_id.startswith("WI-") else task_id
    parts = s.split("-", 1)
    if len(parts) == 2 and len(parts[1]) >= 6:
        s = parts[1]
    return s if len(s) <= max_len else s[: max_len - 1] + "…"


def _fmt_dur(sec: float) -> str:
    sec_i = max(0, int(sec))
    m, s = divmod(sec_i, 60)
    h, m = divmod(m, 60)
    return f"{h}h{m:02d}m" if h else (f"{m}m{s:02d}s" if m else f"{s}s")


def _parse_iso(ts: Any) -> Optional[float]:
    if not isinstance(ts, str) or not ts.strip():
        return None
    try:
        return datetime.fromisoformat(ts.strip().replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _probe_heavy_lock(lock_path: str = "/tmp/atools-heavy.lock") -> str:
    lp = pathlib.Path(lock_path)
    if not lp.exists():
        return "FREE"
    try:
        target_ino = lp.stat().st_ino
    except OSError:
        return "FREE"
    holder: Optional[Tuple[int, str]] = None
    for fd_dir in pathlib.Path("/proc").glob("[0-9]*/fd"):
        pid_s = fd_dir.parent.name
        try:
            for fd in fd_dir.iterdir():
                try:
                    if fd.stat().st_ino == target_ino:
                        cmdline = (fd_dir.parent / "cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "ignore").strip()
                        name = "pytest" if "pytest" in cmdline else ("cargo" if "cargo" in cmdline else (cmdline.split()[0].rsplit("/", 1)[-1] if cmdline else "proc"))
                        holder = (int(pid_s), name)
                        break
                except OSError:
                    continue
        except OSError:
            continue
        if holder and holder[1] in ("pytest", "cargo"):
            break
    if not holder:
        return "FREE"
    return f"BUSY ({holder[1]} PID {holder[0]})"


def _phase_progress(phase: str, last_line: str) -> Tuple[str, str]:
    p = (phase or "?").lower()
    bisect = "bisect solo" in (last_line or "").lower()
    if p in ("?", "preflight", "init"):
        step = 1
    elif "forge" in p or p == "fanout":
        step = 2
    elif "det_checks" in p or "verifier" in p or "anchor" in p:
        step = 3
    elif "approve" in p or "item" in p:
        step = 4
    elif "gate" in p or "pytest" in p or "integ" in p:
        step = 5
    else:
        step = 3
    filled = round((step / 6) * 10)
    bar = "[" + ("█" * filled) + ("░" * (10 - filled)) + f"] {step}/6"
    label = f"⚠ bisect:{phase.split(':', 1)[-1]}" if bisect else phase[:26]
    return bar, label


def _unmerged_wip_trains(repos: Sequence[str]) -> List[Tuple[str, str, int]]:
    out: List[Tuple[str, str, int]] = []
    for repo in repos:
        if not pathlib.Path(repo).is_dir():
            continue
        refs = subprocess.run(
            ["git", "--no-optional-locks", "-C", repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/wip/"],
            capture_output=True, text=True,
        )
        if refs.returncode != 0:
            continue
        for br in (refs.stdout or "").splitlines():
            br = br.strip()
            if not br or br.startswith("wip/qctl-WI-"):
                continue
            cnt = subprocess.run(
                ["git", "--no-optional-locks", "-C", repo, "rev-list", "--count", f"main..{br}"],
                capture_output=True, text=True,
            )
            if cnt.returncode == 0 and cnt.stdout.strip().isdigit() and int(cnt.stdout.strip()) > 0:
                out.append((pathlib.Path(repo).name, br, int(cnt.stdout.strip())))
    return out


def _collapse_recent_waves(history_path: pathlib.Path, limit: int = 5) -> List[Dict[str, Any]]:
    if not history_path.is_file():
        return []
    events: List[Dict[str, Any]] = []
    for line in history_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if '"WAVE_COMPLETED"' not in line:
            continue
        try:
            ev = json.loads(line)
        except Exception:
            continue
        if ev.get("event") == "WAVE_COMPLETED":
            events.append(ev)
    collapsed: List[Dict[str, Any]] = []
    for ev in reversed(events):
        rc = ev.get("exit_code")
        tkey = tuple(ev.get("tasks") or [])
        if collapsed and rc == 2 and collapsed[-1].get("exit_code") == 2 and tuple(collapsed[-1].get("tasks") or []) == tkey:
            collapsed[-1]["repeat"] = collapsed[-1].get("repeat", 1) + 1
            continue
        item = dict(ev)
        item["repeat"] = 1
        collapsed.append(item)
        if len(collapsed) >= limit:
            break
    return collapsed


def render_dashboard(ctx: scheduler.QueueContext, color: bool = True) -> str:
    now = time.time()
    limits = ctx.load_limits()
    pool = ctx.load_pool()
    paused = ctx.pause_path.is_file()
    running = [t for t in pool if t.get("state") == "running"]
    awaiting = [t for t in pool if t.get("state") == "awaiting_ok"]
    queued = [t for t in pool if t.get("state") in ("queued", "blocked_dependency")]

    used_slots = sum(int(t.get("slots") or 1) for t in running)
    max_slots = int(limits.get("max_slots") or 3)
    cap = int(limits.get("batch_cap") or 3)
    state_str = _ansi("33;1", "🟡 PAUSED", color) if paused else (
        _ansi("32;1", "🟢 ACTIVE", color) if running else _ansi("37;1", "⚪ IDLE", color)
    )

    kit_sums = ctx.code_root / "launchkit" / "SHA256SUMS"
    pin_ok = kit_sums.is_file() and scheduler.sha256_file(kit_sums) == limits.get("pinned_kit_sha256sums")
    pin_badge = _ansi("32", "OK", color) if pin_ok else _ansi("31;1", "DRIFT", color)
    heavy = _probe_heavy_lock()
    heavy_s = _ansi("36;1", heavy, color) if heavy != "FREE" else "FREE"
    ram_mb = next((int(l.split()[1]) // 1024 for l in pathlib.Path("/proc/meminfo").read_text().splitlines() if l.startswith("MemAvailable:")), 0)
    tmp_mb = shutil.disk_usage("/var/tmp").free // (1024 * 1024)

    repos = list(limits.get("allowed_repos") or ["/root/atools"])
    repo_badges = []
    for r in repos:
        if pathlib.Path(r).is_dir():
            ok, why = scheduler.repo_is_clean(ctx, r)
            repo_badges.append(f"{pathlib.Path(r).name}:{'CLEAN' if ok else why.upper()}")

    lines = [
        _BAR,
        f" 🚦 QCTL WAVE ORCHESTRATOR                                       {state_str}  |  SLOTS: {used_slots}/{max_slots} (cap {cap})",
        _BAR,
        f" Health:  KitPin:{pin_badge}  |  HeavyLock:{heavy_s}  |  RAM:{ram_mb}MB  |  /var/tmp:{tmp_mb}MB",
        f" Repos:   {'  |  '.join(repo_badges)}",
        "",
        _ansi("1", f" [🔥 ACTIVE WAVES ({len({t.get('wave_id') for t in running})})]", color),
        _DIV,
    ]
    if not running:
        lines.append("   (idle — no active waves running)")
    else:
        lines.append(f"   {'WAVE':<7} {'TARGET':<22} {'PROGRESS':<16} {'STAGE':<27} {'ELAPSED':<9} {'LEFT':<10}")
        lines.append(_DIV)
        by_wave: Dict[str, List[Dict[str, Any]]] = {}
        for t in running:
            by_wave.setdefault(str(t.get("wave_id") or "?"), []).append(t)
        for wid, wtasks in by_wave.items():
            short_w = wid.rsplit("-", 1)[-1][:6]
            repo_n = pathlib.Path(str(wtasks[0].get("repo") or "")).name
            bref = str(wtasks[0].get("base_ref") or "main")
            out_dir = ctx.campaigns_dir / "_waves" / wid / "output" / wid
            tel = scheduler.read_wave_telemetry(out_dir) if out_dir.is_dir() else {"phase": "?", "items": {}, "last_line": ""}
            bar, stage_lbl = _phase_progress(str(tel.get("phase") or "?"), str(tel.get("last_line") or ""))
            started_ep = min((_parse_iso(t.get("started_at")) or now) for t in wtasks)
            elapsed = max(0.0, now - started_ep)
            est = max(int(t.get("est_sec") or 1200) for t in wtasks)
            left_s = f"~{_fmt_dur(est - elapsed)}" if elapsed <= est else _ansi("33", f"+{_fmt_dur(elapsed - est)} over", color)
            lines.append(f" ❯ {short_w:<7} {f'{repo_n}→{bref}'[:22]:<22} {bar:<16} {stage_lbl:<27} {_fmt_dur(elapsed):<9} {left_s}")
            items_map = tel.get("items") or {}
            for idx, t in enumerate(wtasks):
                branch_glyph = "└─" if idx == len(wtasks) - 1 else "├─"
                tid = str(t.get("id") or "")
                iphase = str(items_map.get(tid) or tel.get("phase") or "?")[:26]
                mode = "auto-wip" if bref.startswith("wip/") else "manual-main"
                lines.append(f"     {branch_glyph} P{t.get('priority', 2)} {_short_id(tid, 28):<28} {iphase:<28} [{mode}]")

    trains = _unmerged_wip_trains(repos)
    lines.extend(["", _ansi("1", " [🛂 FOREMAN ESCALATIONS & RUNWAY]", color), _DIV])
    if not awaiting and not queued and not trains:
        lines.append("   ✨ Runway clear — 0 awaiting approval, 0 queued, 0 unmerged wip/* trains.")
    else:
        for rname, br, ahead in trains:
            lines.append(_ansi("36", f"   🚄 TRAIN READY   {rname}:{br:<26} ({ahead} commit(s) ahead of main -> qctl cutover {br})", color))
        for t in awaiting:
            note = str(t.get("last_note") or "").strip()
            suffix = f" ({note})" if note else ""
            lines.append(_ansi("33;1", f"   🔑 AWAITING OK   P{t.get('priority', 2)} {_short_id(str(t.get('id')), 32):<32} base={t.get('base_ref')}{suffix}", color))
        for t in queued:
            st = str(t.get("state") or "queued")
            deps = ",".join(_short_id(d, 16) for d in (t.get("depends_on") or []))
            note = f"deps:[{deps}]" if deps else st
            lines.append(f"   ⏳ {st.upper()[:12]:<12}  P{t.get('priority', 2)} {_short_id(str(t.get('id')), 32):<32} base={t.get('base_ref')} ({note})")

    recent = _collapse_recent_waves(ctx.history_path, limit=5)
    lines.extend(["", _ansi("1", " [📦 RECENT WAVES (Last 5, Retry-Collapsed)]", color), _DIV])
    lines.append(f"   {'WAVE':<8} {'UTC':<8} {'OUTCOME':<16} {'ITEMS'}")
    lines.append(_DIV)
    for ev in recent:
        wshort = str(ev.get("wave_id") or "?").rsplit("-", 1)[-1][:6]
        utc_hm = str(ev.get("ts") or "")[11:16] or "--:--"
        rc = ev.get("exit_code")
        rep = int(ev.get("repeat") or 1)
        if rc == 0:
            out_s = _ansi("32", "PASS (EXIT-0)", color)
        elif rc == 10:
            out_s = _ansi("33", "PARTIAL (10)", color)
        elif rc == 2:
            out_s = _ansi("90", f"RETRY-2 (x{rep})" if rep > 1 else "RETRY-2", color)
        else:
            out_s = _ansi("31", f"FAIL (EXIT-{rc})", color)
        names = ", ".join(_short_id(x, 22) for x in (ev.get("tasks") or [])[:3])
        lines.append(f"   {wshort:<8} {utc_hm:<8} {out_s:<16} {names}")

    rejected: List[Dict[str, Any]] = []
    try:
        if ctx.history_path.is_file():
            for raw in ctx.history_path.read_text(encoding="utf-8", errors="replace").splitlines():
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    rec = json.loads(raw)
                except Exception:
                    continue
                if rec.get("event") == "REJECTED":
                    rejected.append(rec)
    except OSError:
        pass
    if rejected:
        lines.extend(["", _ansi("1;31", " [⛔ RECENT REJECTIONS (Last 5)]", color), _DIV])
        for ev in reversed(rejected[-5:]):
            utc_hm = str(ev.get("ts") or "")[11:16] or "--:--"
            who = str(ev.get("workload_id") or ev.get("file") or "?")[:28]
            reason = str(ev.get("reason") or "rejected")
            lines.append(f"   {utc_hm:<8} {who:<28} {_ansi('31', reason, color)}")

    lines.extend([
        _DIV,
        " Supervise: qctl approve <id> | qctl cutover <wip> | qctl with-hold -- <cmd> | qctl recover | --md",
        _BAR,
    ])
    return "\n".join(lines)


def cmd_status(ctx: scheduler.QueueContext, argv: Sequence[str]) -> Optional[int]:
    if "--md" in argv or ("--tui" not in argv and not sys.stdout.isatty()):
        return None
    once = "--once" in argv or not sys.stdout.isatty()
    interval = 2.0
    if "--interval" in argv:
        idx = list(argv).index("--interval")
        if idx + 1 < len(argv):
            interval = max(0.5, float(argv[idx + 1]))
    use_color = "--no-color" not in argv and os.environ.get("NO_COLOR") is None and sys.stdout.isatty()
    alt_screen = (not once) and sys.stdout.isatty()
    last_out: Optional[str] = None
    if alt_screen:
        sys.stdout.write("\033[?1049h")
        sys.stdout.flush()
    try:
        while True:
            out = render_dashboard(ctx, color=use_color)
            last_out = out
            if alt_screen:
                sys.stdout.write("\033[2J\033[H")
            print(out, flush=True)
            if once:
                return 0
            time.sleep(interval)
    except KeyboardInterrupt:
        return 0
    finally:
        if alt_screen:
            sys.stdout.write("\033[?1049l")
            if last_out:
                sys.stdout.write(last_out + ("" if last_out.endswith("\n") else "\n"))
            sys.stdout.flush()


def cmd_live(ctx: scheduler.QueueContext, argv: Sequence[str]) -> Optional[int]:
    return cmd_status(ctx, argv)
