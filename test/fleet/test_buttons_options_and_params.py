from unittest import mock

from fleet.core import commands
from fleet.transports.telegram import keyboards


def test_keyboards_spawn_has_options_only_and_finished_has_star_label():
    spawn_kb = keyboards.build_context_keyboard("s1", "abcd1234", mode="spawn")
    flat_spawn = [btn for row in spawn_kb for btn in row]
    assert len(flat_spawn) == 1
    assert flat_spawn[0]["text"] == "options"
    assert flat_spawn[0]["callback_data"].startswith("opts:s1:")

    opts_kb = keyboards.build_options_keyboard("s1", "abcd1234")
    assert [b["text"] for b in opts_kb[0]] == ["live", "log", "tools"]
    assert [b["text"] for b in opts_kb[1]] == ["🛑 kill", "star ⭐️"]

    fin_kb = keyboards.build_context_keyboard("s1", "abcd1234", mode="finished")
    flat_fin = [btn for row in fin_kb for btn in row]
    assert any(b["text"] == "star ⭐️" and b["callback_data"] == "star:s1" for b in flat_fin)
    assert not any(b["text"] == "starred ⭐️" for b in flat_fin)

    purged_kb = keyboards.build_purged_topic_keyboard("s1", "abcd1234")
    flat_purged = [btn for row in purged_kb for btn in row]
    assert all("callback_data" in b for b in flat_purged)


def test_opts_expands_in_place_and_params_surfaces_config():
    meta = {
        "id": "64200bfe8c444952bc3abb81f55696bc",
        "label": "s1",
        "engine": "goose",
        "tier": "smart",
        "provider": "google",
        "model": "google:gemini-3.8-flash",
        "execution_class": "L0",
        "watchdog": "1h",
        "kill_grace": "3s",
        "max_turns": 15,
        "status": "running",
        "cwd": "/tmp/work",
    }
    sent = []
    edited = []

    def fake_hook(name, default):
        if name == "_send_telegram":
            return lambda sess, sha, body, extra=None: sent.append((sess, sha, body, extra))
        if name == "edit_telegram_reply_markup":
            return lambda mid, keyboard=None: edited.append((mid, keyboard))
        return default

    with (
        mock.patch.object(commands, "load_session_metadata", return_value=meta),
        mock.patch.object(commands, "_tg_hook", side_effect=fake_hook),
    ):
        assert commands.handle_callback("opts:s1:64200bfe", message_id=777) == "opts"
        assert commands.handle_callback("params:s1:64200bfe") == "params"

    # opts: edited message 777 in-place without sending a duplicate card
    assert len(edited) == 1
    assert edited[0][0] == 777
    flat_ed = [b for row in edited[0][1] for b in row]
    assert any(b["text"] == "live" for b in flat_ed)

    # params: sent the grouped params card
    assert len(sent) == 1
    body = sent[0][2]
    for expected in ("goose", "smart", "google", "gemini-3.8-flash", "1h", "3s", "15", "/tmp/work"):
        assert expected in body


def test_log_callback_sends_markdown_document():
    docs = []

    def fake_hook(name, default):
        if name == "send_telegram_document":
            def _send_doc(sess, path, caption="", extra=None):
                docs.append((sess, path.name, path.read_text(encoding="utf-8"), caption))
                return True
            return _send_doc
        return default

    with (
        mock.patch("sessions.cli.session_markdown_dump", return_value="# Session s1\n\nhello\n"),
        mock.patch("fleet.notify.dedicated_topic_id", return_value=123),
        mock.patch.object(commands, "_tg_hook", side_effect=fake_hook),
    ):
        assert commands.handle_callback("log:s1:abcd1234") == "log"

    assert len(docs) == 1
    assert docs[0][0] == "s1"
    assert docs[0][1] == "s1.md"
    assert "# Session s1" in docs[0][2]


def test_sessions_all_callback_attaches_reopen_buttons():
    sent = []

    def fake_hook(name, default):
        if name == "_send_telegram":
            return lambda sess, sha, body, extra=None: sent.append((sess, sha, body, extra))
        return default

    catalog = {
        "main": [
            {
                "session": "s1",
                "sha": "abcd1234",
                "query": "hello",
                "tier": "cheap",
                "when": "5s",
                "thread_id": 0,
                "open": False,
                "live": True,
                "entry": {"session": "s1", "label": "s1"},
            }
        ],
        "sub": [],
        "history": [],
    }
    with (
        mock.patch.object(commands, "_sessions_catalog", return_value=catalog),
        mock.patch.object(commands, "_tg_hook", side_effect=fake_hook),
    ):
        assert commands.handle_callback("sessions:all") == "sessions"

    assert len(sent) == 1
    flat = [b for _, _, _, ex in sent for row in (ex.get("keyboard") or []) for b in row]
    assert any(b["callback_data"] == "go:1" for b in flat)
    assert any(b["callback_data"] == "sessions:all" for b in flat)
