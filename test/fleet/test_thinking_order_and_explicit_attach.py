from unittest import mock

from fleet.core import watcher
from fleet.transports.telegram import attachments


def test_thinking_topic_update_precedes_thought_message():
    order = []
    sess_state = {}
    telemetry = {"sha": "abc12345", "user_turns": 1}

    with (
        mock.patch("fleet.state.outbox_has", return_value=False),
        mock.patch("fleet.state.outbox_record"),
        mock.patch("fleet.state.turn_already_notified", return_value=False),
        mock.patch(
            "fleet.core.watcher._emit_kind_feedback",
            side_effect=lambda s, st, ts, k: order.append(("topic_phase", k)),
        ),
        mock.patch(
            "fleet.notify.send_telegram",
            side_effect=lambda s, sha, body, extra=None: order.append(("send_telegram", (extra or {}).get("footer"))) or True,
        ),
    ):
        ok = watcher._emit_status_card("s1", "Plan: check calc.py", sess_state, telemetry, "pretool", "ev1")

    assert ok is True
    assert order == [("topic_phase", "pretool"), ("send_telegram", "💭 Thought")]


def test_collect_turn_attachments_explicit_only_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("ATOOLS_TG_AUTO_ATTACH_PATHS", raising=False)
    meta = tmp_path / "meta"
    meta.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    mentioned = work / "calc.py"
    mentioned.write_text("x = 1\n", encoding="utf-8")
    explicit = work / "report.txt"
    explicit.write_text("ok\n", encoding="utf-8")
    (meta / "s1.json").write_text(f'{{"cwd": "{work}"}}', encoding="utf-8")

    # Without .tg_attach sidecar, mentioning calc.py must NOT auto-attach
    got = attachments.collect_turn_attachments("s1", f"Fixed `{mentioned}`.", meta_dir_fn=lambda: meta)
    assert got == []

    # With explicit .tg_attach sidecar, only the explicit file is attached
    (meta / "s1.tg_attach").write_text(f"{explicit}\n", encoding="utf-8")
    got2 = attachments.collect_turn_attachments("s1", f"Fixed `{mentioned}`.", meta_dir_fn=lambda: meta)
    assert [p.resolve() for p in got2] == [explicit.resolve()]
