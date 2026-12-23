"""Offline unit tests for #General group consolidation, overflow archiving, and >48h bug accounting."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, List

from fleet import cards
from fleet.transports.telegram import general_consolidator as gc
from fleet.transports.telegram import topic_store


def test_overflow_splits_into_archived_digest_card_and_active_digest_preserving_all_items() -> None:
    items = [
        gc.compact_general_summary(
            f"`abench-ModelRun{i:02d}-123456` •\nremoved after 3.0h inactivity 🧹\n\n👤 last request\n> run wave",
            group="removal_recap",
        )
        for i in range(95)
    ]
    archived_cards, active_text, active_items = gc.plan_group_digest_cards(
        "removal_recap", items, max_chars=3500
    )
    assert len(archived_cards) >= 1
    first_arch_text, first_arch_items = archived_cards[0]
    assert len(first_arch_items) >= 30
    assert len(first_arch_text) <= 3500
    assert first_arch_text.startswith("🗄️ **Archived Topic Removals (")
    assert gc.ARCHIVED_FOOTER_NOTE in first_arch_text

    assert len(active_text) <= 3500
    assert active_text.startswith("🧹 **Consolidated Topic Removals (")
    # Every single item is preserved in chronological order across archived + active cards
    reconstructed = [x for _, chunk in archived_cards for x in chunk] + active_items
    assert reconstructed == items


def test_group_consolidation_archive_exemption_guide_refresh_and_48h_bug_anomaly(tmp_path: Path) -> None:
    meta_fn = lambda: tmp_path
    now = 2_000_000_000.0
    t_38h = now - 38.0 * 3600.0
    t_50h = now - 50.0 * 3600.0
    t_5h = now - 5.0 * 3600.0

    # Seed #General records across all categories + one >=48h bug anomaly + one >=48h archived digest
    topic_store.save_topic_message_records(
        "arouter-fleet",
        [
            {"id": 99, "thread": 0, "ts": t_50h, "group": "archived_digest", "archived": True, "is_digest": True},
            {"id": 100, "thread": 0, "ts": t_50h, "group": "removal_recap", "summary": "`stale-bug` (3.0h 🧹)"},
            {"id": 101, "thread": 0, "ts": t_38h, "group": "removal_recap", "summary": "`sess-a` (3.0h 🧹)"},
            {"id": 102, "thread": 0, "ts": t_38h, "group": "removal_recap", "summary": "`sess-b` (killed 🛑)"},
            {"id": 103, "thread": 0, "ts": t_38h, "group": "ops_error", "summary": "⚠️ spawn failed"},
            {"id": 104, "thread": 0, "ts": t_38h, "group": "user", "summary": "👤 stray hello"},
            {"id": 105, "thread": 0, "ts": t_38h, "group": "ephemeral", "summary": "orphaned menu"},
            {"id": 106, "thread": 0, "ts": t_38h, "group": "guide"},
            {"id": 107, "thread": 0, "ts": t_5h, "group": "removal_recap", "summary": "`fresh-sess` (3.0h 🧹)"},
        ],
        meta_dir_fn=meta_fn,
    )
    topic_store.save_topic_message_records(
        "abench-wave1a",
        [
            {"id": 201, "thread": 0, "ts": t_38h, "group": "bench_alert", "summary": "[abench] COMPLETE wave1a: 1 PASS"},
        ],
        meta_dir_fn=meta_fn,
    )

    posted_active: List[Dict[str, Any]] = []
    posted_archived: List[Dict[str, Any]] = []
    deleted_batches: List[List[int]] = []
    logs: List[str] = []
    guide_bumps: List[int] = []
    next_mid = [900]

    def fake_send_digest(group: str, text: str, kept_items: List[str]) -> int:
        mid = next_mid[0]
        next_mid[0] += 1
        posted_active.append({"group": group, "mid": mid, "text": text, "items": list(kept_items)})
        return mid

    def fake_send_archived(group: str, text: str, arch_items: List[str]) -> int:
        mid = next_mid[0]
        next_mid[0] += 1
        posted_archived.append({"group": group, "mid": mid, "text": text, "items": list(arch_items)})
        return mid

    res = gc.consolidate_expiring_general_messages(
        now=now,
        consolidate_age_s=36.0 * 3600.0,
        meta_dir_fn=meta_fn,
        dedicated_topic_id_fn=lambda _s: None,
        send_digest_fn=fake_send_digest,
        send_archived_fn=fake_send_archived,
        delete_messages_fn=lambda ids, cfg=None: deleted_batches.append(list(ids)) or list(ids),
        load_ephemeral_fn=lambda: [{"id": 105, "delete_at": t_38h + 30.0, "kind": "panel"}],
        save_ephemeral_fn=lambda _rows: None,
        load_guide_msg_id_fn=lambda: 106,
        bump_guide_fn=lambda: guide_bumps.append(999) or 999,
        log_fn=logs.append,
    )

    # 3 group-specific active digest cards posted; no overflow yet
    assert [p["group"] for p in posted_active] == ["removal_recap", "bench_alert", "ops_error"]
    assert posted_archived == []
    assert res["archived_cards"] == 0
    assert res["deleted_ephemeral"] == 1

    # Archived card (99) was pruned silently past 48h without triggering a bug anomaly;
    # non-archived card (100) WAS logged + persisted as a bug anomaly.
    flat_deleted = [m for batch in deleted_batches for m in batch]
    assert 99 not in flat_deleted
    assert 100 not in flat_deleted
    assert 107 not in flat_deleted
    assert set(flat_deleted) == {101, 102, 103, 104, 105, 201}
    assert res["anomalies"] == 1
    anoms = topic_store.load_general_expiry_anomalies(meta_dir_fn=meta_fn)
    assert [a["id"] for a in anoms] == [100]
    assert res["guide_refreshed"] is True and guide_bumps == [999]

    # Now test overflow during consolidation with tight max_chars=260 so an archived digest is dropped
    now2 = now + 37.0 * 3600.0
    for k in range(5):
        topic_store.remember_topic_message(
            "arouter-fleet",
            300 + k,
            thread_id=0,
            meta_dir_fn=meta_fn,
            meta={"group": "removal_recap", "summary": f"`overflow-sess-{k}` (3.0h inactivity 🧹)"},
            now=now2 - 38.0 * 3600.0,
        )

    posted_active2: List[Dict[str, Any]] = []
    posted_archived2: List[Dict[str, Any]] = []
    res2 = gc.consolidate_expiring_general_messages(
        now=now2,
        consolidate_age_s=36.0 * 3600.0,
        max_chars=260,
        meta_dir_fn=meta_fn,
        dedicated_topic_id_fn=lambda _s: None,
        send_digest_fn=lambda g, t, items: posted_active2.append({"group": g, "text": t, "items": items}) or (next_mid.__setitem__(0, next_mid[0] + 1) or next_mid[0] - 1),
        send_archived_fn=lambda g, t, items: posted_archived2.append({"group": g, "text": t, "items": items}) or (next_mid.__setitem__(0, next_mid[0] + 1) or next_mid[0] - 1),
        delete_messages_fn=lambda ids, cfg=None: list(ids),
        load_ephemeral_fn=lambda: [],
        save_ephemeral_fn=lambda _r: None,
        load_guide_msg_id_fn=lambda: 999,
        bump_guide_fn=lambda: 1000,
        log_fn=logs.append,
    )
    assert res2["archived_cards"] >= 1
    assert len(posted_archived2) >= 1
    assert all(gc.ARCHIVED_FOOTER_NOTE in a["text"] for a in posted_archived2)
    # Archived cards persisted with archived=True and do NOT cause anomalies after another 50h
    now3 = now2 + 50.0 * 3600.0
    res3 = gc.consolidate_expiring_general_messages(
        now=now3,
        consolidate_age_s=36.0 * 3600.0,
        meta_dir_fn=meta_fn,
        dedicated_topic_id_fn=lambda _s: None,
        send_digest_fn=lambda g, t, items: 0,
        send_archived_fn=lambda g, t, items: 0,
        delete_messages_fn=lambda ids, cfg=None: list(ids),
        load_ephemeral_fn=lambda: [],
        save_ephemeral_fn=lambda _r: None,
        load_guide_msg_id_fn=lambda: 1000,
        bump_guide_fn=lambda: 1001,
        log_fn=logs.append,
    )
    # Only the non-archived active digests from now2 (now 50h old) trigger anomalies, NOT the archived ones
    anoms_after = topic_store.load_general_expiry_anomalies(meta_dir_fn=meta_fn)
    archived_mids_all = set(res2["consolidated_groups"]["removal_recap"]["archived_mids"])
    assert all(a["id"] not in archived_mids_all for a in anoms_after)
    assert res3["anomalies"] >= 1


def test_clear_logs_48h_anomaly_only_for_non_archived_and_keeps_guide_text(tmp_path: Path) -> None:
    meta_fn = lambda: tmp_path
    now = time.time()
    topic_store.save_topic_message_records(
        "arouter-fleet",
        [
            {"id": 499, "thread": 0, "ts": now - 52.0 * 3600.0, "group": "archived_digest", "archived": True},
            {"id": 500, "thread": 0, "ts": now - 52.0 * 3600.0, "group": "bench_alert", "summary": "[abench] old"},
            {"id": 501, "thread": 0, "ts": now - 120.0, "group": "bench_alert", "summary": "[abench] fresh"},
        ],
        meta_dir_fn=meta_fn,
    )
    called: List[List[int]] = []
    deleted = topic_store.clear_forum_topic_messages(
        "arouter-fleet",
        cfg={"telegram": {"bot_token": "T", "chat_id": "1"}},
        meta_dir_fn=meta_fn,
        cfg_loader=lambda: {},
        dedicated_topic_id_fn=lambda _s: None,
        delete_messages_fn=lambda ids, cfg=None: called.append(list(ids)) or list(ids),
        load_ephemeral_fn=lambda: [],
        save_ephemeral_fn=lambda _r: None,
    )
    assert deleted == 1
    assert called == [[501]]
    anoms = topic_store.load_general_expiry_anomalies(meta_dir_fn=meta_fn)
    assert [a["id"] for a in anoms] == [500]
    assert anoms[0]["source"] == "clear"

    guide_text = cards.format_general_readme_card()
    assert "pin" not in guide_text.lower()
    assert "rename" not in guide_text.lower()
