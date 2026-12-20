import datetime
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src" / "bash"))

from registry_pool import expire_mia, pick_symbol


def _utc(hours_ago: float, base: datetime.datetime) -> str:
    return (base - datetime.timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_expire_mia_marks_idle_rows_and_sets_freed_utc():
    now = datetime.datetime(2026, 12, 20, 22, 0, 0, tzinfo=datetime.timezone.utc)
    now_s = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = [
        {"symbol": "a", "status": "ACTIVE", "last_used_utc": _utc(30, now), "freed_utc": ""},
        {"symbol": "b", "status": "ACTIVE", "last_used_utc": _utc(2, now), "freed_utc": ""},
        {"symbol": "c", "status": "CLOSED", "last_used_utc": _utc(100, now), "freed_utc": _utc(50, now)},
    ]
    assert expire_mia(rows, now, now_s, mia_hours=24) == 1
    assert rows[0]["status"] == "MIA" and rows[0]["freed_utc"] == now_s
    assert rows[1]["status"] == "ACTIVE" and rows[1]["freed_utc"] == ""
    assert rows[2]["status"] == "CLOSED"


def test_pick_symbol_respects_cooldown_and_oldest_half():
    now = datetime.datetime(2026, 12, 20, 22, 0, 0, tzinfo=datetime.timezone.utc)
    revolver = [("s1", "1"), ("s2", "2"), ("s3", "3"), ("s4", "4")]
    rows = [
        {"symbol": "s1", "status": "MIA", "last_used_utc": _utc(10, now), "freed_utc": _utc(1, now)},
        {"symbol": "s2", "status": "CLOSED", "last_used_utc": _utc(200, now), "freed_utc": _utc(100, now)},
        {"symbol": "s3", "status": "CLOSED", "last_used_utc": _utc(150, now), "freed_utc": _utc(60, now)},
        {"symbol": "s4", "status": "CLOSED", "last_used_utc": _utc(50, now), "freed_utc": _utc(50, now)},
    ]
    rng = random.Random(42)
    picks = {pick_symbol(rows, revolver, now, cooldown_hours=48, rng=rng) for _ in range(25)}
    # s1 is in cooldown; oldest half of [s2(200h), s3(150h), s4(50h)] is {s2, s3}
    assert picks.issubset({"s2", "s3"})
    assert "s1" not in picks


def test_pick_symbol_breaks_cooldown_when_pool_exhausted():
    now = datetime.datetime(2026, 12, 20, 22, 0, 0, tzinfo=datetime.timezone.utc)
    revolver = [("s1", "1"), ("s2", "2")]
    rows = [
        {"symbol": "s1", "status": "ACTIVE", "last_used_utc": _utc(10, now), "freed_utc": ""},
        {"symbol": "s2", "status": "ACTIVE", "last_used_utc": _utc(2, now), "freed_utc": ""},
    ]
    assert pick_symbol(rows, revolver, now, cooldown_hours=48) == "s1"
    assert rows[0]["status"] == "MIA"
    assert rows[0]["freed_utc"] == now.strftime("%Y-%m-%dT%H:%M:%SZ")
