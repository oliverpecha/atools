"""Symbol pool policy: MIA auto-expiry, cooldown, and LRU-jitter selection."""
import datetime
import os
import random

DEFAULT_MIA_HOURS = float(os.environ.get("ABASH_SYMBOL_MIA_HOURS", "24"))
DEFAULT_COOLDOWN_HOURS = float(os.environ.get("ABASH_SYMBOL_COOLDOWN_HOURS", "48"))


def parse_utc(ts: str):
    if not ts:
        return None
    try:
        return datetime.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.timezone.utc
        )
    except ValueError:
        return None


def expire_mia(rows, now_dt, ts: str, mia_hours: float = DEFAULT_MIA_HOURS) -> int:
    cutoff = now_dt - datetime.timedelta(hours=mia_hours)
    expired = 0
    for r in rows:
        if r.get("status") != "ACTIVE":
            continue
        last_dt = parse_utc(r.get("last_used_utc", ""))
        if last_dt is not None and last_dt <= cutoff:
            r["status"] = "MIA"
            r["freed_utc"] = ts
            expired += 1
    return expired


def _symbol_stats(rows, revolver):
    stats = {s: {"last": "", "freed": ""} for s, _ in revolver}
    for r in rows:
        sym = r.get("symbol", "")
        if sym not in stats:
            continue
        lu = r.get("last_used_utc", "")
        fu = r.get("freed_utc", "")
        if lu > stats[sym]["last"]:
            stats[sym]["last"] = lu
        if fu > stats[sym]["freed"]:
            stats[sym]["freed"] = fu
    return stats


def pick_symbol(rows, revolver, now_dt, cooldown_hours: float = DEFAULT_COOLDOWN_HOURS, rng=None) -> str:
    chooser = rng or random
    active_syms = {r["symbol"] for r in rows if r.get("status") == "ACTIVE"}
    stats = _symbol_stats(rows, revolver)
    cool_cutoff = now_dt - datetime.timedelta(hours=cooldown_hours)

    def _in_cooldown(sym: str) -> bool:
        fdt = parse_utc(stats[sym]["freed"])
        return fdt is not None and fdt > cool_cutoff

    eligible = [s for s, _ in revolver if s not in active_syms and not _in_cooldown(s)]
    if not eligible:
        eligible = [s for s, _ in revolver if s not in active_syms]
    if eligible:
        eligible.sort(key=lambda s: (stats[s]["last"], stats[s]["freed"]))
        oldest_half = eligible[: max(1, (len(eligible) + 1) // 2)]
        return chooser.choice(oldest_half)

    active_rows = [r for r in rows if r.get("status") == "ACTIVE"]
    active_rows.sort(key=lambda r: r.get("last_used_utc", ""))
    oldest = active_rows[0]
    oldest["status"] = "MIA"
    oldest["freed_utc"] = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    return oldest["symbol"]
