"""WI-TOOLS-15: Bark/Telegram notify + fleet CLI (stdlib http.server mocks only)."""
from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple

import pytest

from helpers import need, need_attr


# ---------------------------------------------------------------------------
# Fixtures / mock HTTP
# ---------------------------------------------------------------------------


@pytest.fixture
def isolate_env(tmp_path, monkeypatch):
    """Point all arouter paths at tmp_path; clear notify env so real config is never used."""
    cfg = tmp_path / "arouter-config.json"
    cfg.write_text("{}\n", encoding="utf-8")
    sess = tmp_path / "sessions"
    logs = tmp_path / "logs"
    sess.mkdir()
    logs.mkdir()

    monkeypatch.setenv("ATOOLS_CONFIG", str(cfg))
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(sess))
    monkeypatch.setenv("ATOOLS_LOG_DIR", str(logs))
    for key in (
        "ATOOLS_BARK_URL",
        "ATOOLS_TG_BOT_TOKEN",
        "ATOOLS_TG_CHAT_ID",
        "ATOOLS_NOTIFY_URL",
        "ATOOLS_NOTIFY_TOKEN",
        "ATOOLS_NOTIFY_KIND",
        "ATOOLS_TOPIC_TTL_HOURS",
        "ATOOLS_NOTIFY_DISABLE",
    ):
        monkeypatch.delenv(key, raising=False)

    # ROUTER_CONFIG_PATH is resolved at import time — rebind on consumers.
    notify = need("router.notify")
    core_cfg = need("core.config")
    monkeypatch.setattr(notify, "ROUTER_CONFIG_PATH", cfg)
    monkeypatch.setattr(core_cfg, "ROUTER_CONFIG_PATH", cfg)

    return {"cfg": cfg, "sess": sess, "logs": logs, "tmp": tmp_path}


def _start_recording_server() -> Tuple[ThreadingHTTPServer, str, List[Dict[str, Any]]]:
    """Bind ThreadingHTTPServer to 127.0.0.1:0; record POST bodies as JSON."""
    records: List[Dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            parsed: Optional[Any] = None
            if raw:
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except Exception:
                    parsed = None
            records.append(
                {
                    "path": self.path,
                    "headers": {k: v for k, v in self.headers.items()},
                    "body": raw,
                    "json": parsed,
                }
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true,"message":"success"}')

        def log_message(self, *_args):  # silence access log
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    base = f"http://{host}:{port}"
    return server, base, records


def _redirect_telegram_posts(notify_mod, base_url: str, monkeypatch) -> None:
    """Rewrite api.telegram.org POSTs onto the local mock server."""
    real_post = notify_mod._post

    def wrapped(url: str, body: bytes, headers: Dict[str, str], timeout: float = 8.0):
        if "api.telegram.org" in url:
            # Keep path after host so handlers can still see /bot…/sendMessage.
            path = url.split("api.telegram.org", 1)[-1]
            url = base_url.rstrip("/") + path
        return real_post(url, body, headers, timeout=timeout)

    monkeypatch.setattr(notify_mod, "_post", wrapped)


# ---------------------------------------------------------------------------
# 1. Unconfigured fast no-op
# ---------------------------------------------------------------------------


def test_unconfigured_fast_noop(isolate_env):
    notify = need("router.notify")
    send_bark = need_attr(notify, "send_bark")
    send_telegram = need_attr(notify, "send_telegram")
    notify_turn_ready = need_attr(notify, "notify_turn_ready")

    t0 = time.perf_counter()
    assert send_bark("t", "m") is False
    assert send_telegram("sess", "sha", "hi") is False
    assert notify_turn_ready("sess", {"sha": "x", "assistant_turns": 1, "last_msg": "m"}) is False
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 50.0, f"unconfigured path took {elapsed_ms:.1f}ms (want <50)"


# ---------------------------------------------------------------------------
# 2. Bark payload
# ---------------------------------------------------------------------------


def test_bark_payload_hits_mock(isolate_env, monkeypatch):
    notify = need("router.notify")
    send_bark = need_attr(notify, "send_bark")

    server, base, records = _start_recording_server()
    try:
        monkeypatch.setenv("ATOOLS_BARK_URL", base + "/push")
        ok = send_bark("Hello Title", "Hello Body", extra={"group": "arouter-test"})
        assert ok is True
        # Allow the request thread a beat.
        deadline = time.time() + 2.0
        while not records and time.time() < deadline:
            time.sleep(0.01)
        assert len(records) == 1
        payload = records[0]["json"]
        assert isinstance(payload, dict)
        assert payload.get("title") == "Hello Title"
        assert payload.get("body") == "Hello Body"
        assert payload.get("group") == "arouter-test"
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# 3. Telegram payload
# ---------------------------------------------------------------------------


def test_telegram_payload_header_and_keyboard(isolate_env, monkeypatch):
    notify = need("router.notify")
    send_telegram = need_attr(notify, "send_telegram")

    server, base, records = _start_recording_server()
    try:
        monkeypatch.setenv("ATOOLS_TG_BOT_TOKEN", "tok123")
        monkeypatch.setenv("ATOOLS_TG_CHAT_ID", "424242")
        isolate_env["sess"].joinpath("my-sess.tg_topic").write_text("42\n", encoding="utf-8")
        _redirect_telegram_posts(notify, base, monkeypatch)

        ok = send_telegram("my-sess", "abcd1234", "turn body here")
        assert ok is True
        deadline = time.time() + 2.0
        while not records and time.time() < deadline:
            time.sleep(0.01)
        assert len(records) == 1
        payload = records[0]["json"]
        assert isinstance(payload, dict)
        assert str(payload.get("chat_id")) == "424242"
        text = payload.get("text") or ""
        assert "[my-sess | abcd1234]" not in text
        assert "turn body here" in text
        assert payload.get("parse_mode") == "HTML"

        markup = payload.get("reply_markup") or {}
        rows = markup.get("inline_keyboard") or []
        assert rows and isinstance(rows[0], list)
        buttons = {b["text"]: b["callback_data"] for b in rows[0]}
        assert "options" in buttons
        assert buttons["options"].startswith("opts:my-sess:abcd1234")
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# 4. .turn_stamp idempotency
# ---------------------------------------------------------------------------


def test_turn_stamp_idempotency(isolate_env, monkeypatch):
    notify = need("router.notify")
    notify_turn_ready = need_attr(notify, "notify_turn_ready")
    sess_dir = isolate_env["sess"]

    server, base, records = _start_recording_server()
    try:
        monkeypatch.setenv("ATOOLS_BARK_URL", base + "/bark")
        telemetry = {
            "sha": "deadbeef",
            "assistant_turns": 2,
            "last_msg": "first reply",
            "mtime": 100.0,
        }
        assert notify_turn_ready("agent-a", telemetry) is True
        deadline = time.time() + 2.0
        while not records and time.time() < deadline:
            time.sleep(0.01)
        assert len(records) >= 1
        first_count = len(records)

        stamp = sess_dir / "agent-a.turn_stamp"
        assert stamp.is_file()
        assert stamp.read_text(encoding="utf-8").strip()

        # Identical telemetry → no second send.
        assert notify_turn_ready("agent-a", telemetry) is False
        assert len(records) == first_count

        # Tool calls bump assistant_turns — that must not send another Ready.
        tel_turns = dict(telemetry)
        tel_turns["assistant_turns"] = 3
        assert notify_turn_ready("agent-a", tel_turns) is False
        assert len(records) == first_count

        # Changing last_msg allows another notify.
        tel_msg = dict(tel_turns)
        tel_msg["last_msg"] = "second reply"
        assert notify_turn_ready("agent-a", tel_msg) is True
        deadline = time.time() + 2.0
        while len(records) <= first_count and time.time() < deadline:
            time.sleep(0.01)
        assert len(records) > first_count
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# 5. Swipe-reply routing
# ---------------------------------------------------------------------------


def test_swipe_reply_live_and_resume(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    handle_swipe_reply = need_attr(tg, "handle_swipe_reply")
    route_telegram_update = need_attr(tg, "route_telegram_update")

    injected: List[Tuple[str, str]] = []
    resumed: List[Tuple[str, str]] = []

    monkeypatch.setattr(tg, "inject_live_reply", lambda s, t: injected.append((s, t)) or True)
    monkeypatch.setattr(tg, "spawn_resume_reply", lambda sha, text, full_id=None: resumed.append((sha, text)) or True)
    monkeypatch.setattr(tg, "capture_pane", lambda _s: "→ Add a follow-up")
    monkeypatch.setattr(tg, "pane_looks_idle_at_followup", lambda _p: True)
    alive = {"ok": True}
    monkeypatch.setattr(tg, "_session_alive_for_inject", lambda _s: alive["ok"])

    # Live session present → inject even if a client is attached.
    monkeypatch.setattr(tg, "list_active_tmux_sessions", lambda: ["live-sess"])
    monkeypatch.setattr(tg, "tmux_session_attached", lambda _s: True)
    assert handle_swipe_reply("live-sess", "abcd1234", "go live") == "live"
    assert injected == [("live-sess", "go live")]
    assert resumed == []

    injected.clear()
    resumed.clear()

    # Session exited → resume spawn.
    alive["ok"] = False
    monkeypatch.setattr(tg, "list_active_tmux_sessions", lambda: [])
    assert handle_swipe_reply("gone-sess", "abcd1234", "go resume") == "resume"
    assert resumed == [("abcd1234", "go resume")]
    assert injected == []

    # route_telegram_update with reply_to header + new text.
    injected.clear()
    resumed.clear()
    alive["ok"] = True
    monkeypatch.setattr(tg, "list_active_tmux_sessions", lambda: ["live-sess"])
    update = {
        "message": {
            "chat": {"id": 99},
            "text": "new follow-up text",
            "reply_to_message": {
                "text": "[live-sess | abcd1234]\n\nprevious assistant turn",
            },
        }
    }
    result = route_telegram_update(update)
    assert result == "live"
    assert injected == [("live-sess", "new follow-up text")]


def test_inject_live_reply_clears_composer_first(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    cmds = []

    def fake_run(cmd, **kwargs):
        cmds.append(cmd)

        class R:
            returncode = 0
            stdout = ""
            stderr = ""

        return R()

    monkeypatch.setattr(tg.subprocess, "run", fake_run)
    monkeypatch.setattr(tg.shutil, "which", lambda n: "/usr/bin/tmux" if n == "tmux" else None)
    monkeypatch.setattr(tg, "capture_pane", lambda _s: "→ Add a follow-up")
    assert tg.inject_live_reply("live-sess", "only this") is True
    hex_cmds = [cmd for cmd in cmds if "-H" in cmd]
    assert any("7f" in cmd for cmd in hex_cmds), cmds
    lit = [cmd for cmd in cmds if "-l" in cmd]
    assert lit and "only this" in lit[0]


def test_composer_draft_from_pane_reads_followup_box():
    tg = need("router.tg_daemon")
    pane = """
🤖 AGENT
hello
  → Test. What is a day of the week that starts by T?
  ctrl+c to stop
  1 task
"""
    assert tg.composer_draft_from_pane(pane) == "Test. What is a day of the week that starts by T?"
    assert tg.composer_draft_from_pane("→ Add a follow-up") == ""


def test_swipe_reply_queues_when_agent_busy(isolate_env, monkeypatch, tmp_path):
    tg = need("router.tg_daemon")
    handle_swipe_reply = need_attr(tg, "handle_swipe_reply")
    injected: List[Tuple[str, str]] = []
    monkeypatch.setattr(tg, "inject_live_reply", lambda s, t: injected.append((s, t)) or True)
    monkeypatch.setattr(tg, "list_active_tmux_sessions", lambda: ["live-sess"])
    monkeypatch.setattr(tg, "_session_alive_for_inject", lambda _s: True)
    monkeypatch.setattr(tg, "capture_pane", lambda _s: "⠋ thinking")
    idle = {"ok": False}
    monkeypatch.setattr(tg, "pane_looks_idle_at_followup", lambda _p: idle["ok"])
    tg._WATCH_STATE.clear()
    assert handle_swipe_reply("live-sess", "abcd1234", "first") == "queued"
    assert handle_swipe_reply("live-sess", "abcd1234", "second") == "queued"
    assert injected == []
    q = tg._WATCH_STATE["live-sess"]["pending_followups"]
    assert q == ["first", "second"]
    # Still busy → flush must not type into the Running pane.
    assert tg._flush_pending_followup("live-sess", tg._WATCH_STATE["live-sess"]) is False
    assert injected == []
    idle["ok"] = True
    monkeypatch.setattr(tg, "capture_pane", lambda _s: "→ Add a follow-up")
    assert tg._flush_pending_followup("live-sess", tg._WATCH_STATE["live-sess"]) is True
    assert injected == [("live-sess", "first")]
    assert tg._WATCH_STATE["live-sess"]["pending_followups"] == ["second"]
    pending = tmp_path / "sessions" / "live-sess.pending_followups"
    assert json.loads(pending.read_text(encoding="utf-8")) == ["second"]
    tg._WATCH_STATE.clear()
    restored: Dict[str, Any] = {}
    tg._hydrate_pending("live-sess", restored)
    assert restored["pending_followups"] == ["second"]


def test_start_fleet_prefers_systemd(isolate_env, monkeypatch, tmp_path):
    tg = need("router.tg_daemon")
    monkeypatch.setenv("HOME", str(tmp_path))
    calls: List[Tuple[str, ...]] = []
    n = {"status": 0}

    def status() -> bool:
        n["status"] += 1
        return n["status"] >= 2

    class _R:
        def __init__(self, code=0, err=""):
            self.returncode = code
            self.stderr = err
            self.stdout = ""

    monkeypatch.setattr(tg, "fleet_status", status)
    monkeypatch.setattr(tg, "_systemctl_user", lambda *a, **k: calls.append(a) or _R())
    monkeypatch.setattr(tg, "_start_fleet_tmux", lambda: False)
    monkeypatch.setattr("router.process.enable_linger", lambda: None)
    assert tg.start_fleet() is True
    assert any(c and c[0] == "enable" for c in calls)
    unit = tmp_path / ".config" / "systemd" / "user" / "arouter-fleet.service"
    assert unit.exists()
    text = unit.read_text(encoding="utf-8")
    assert "Restart=always" in text
    assert "PYTHONUNBUFFERED=1" in text


def test_fleet_log_flushes(isolate_env, tmp_path):
    tg = need("router.tg_daemon")
    tg._fleet_log("crash-line")
    logged = (tmp_path / "logs" / "arouter-fleet.log").read_text(encoding="utf-8")
    assert "crash-line" in logged


# ---------------------------------------------------------------------------
# 6. CLI smoke
# ---------------------------------------------------------------------------


def test_cli_notify_test_unconfigured(isolate_env, monkeypatch, capsys):
    cli = need("router.cli")
    monkeypatch.setattr(sys, "argv", ["arouter", "notify", "test"])
    with pytest.raises(SystemExit) as ei:
        cli.main()
    assert ei.value.code == 0
    out = capsys.readouterr().out
    assert "unconfigured" in out
    assert "bark:" in out
    assert "telegram:" in out
    assert "push:" in out


def test_cli_fleet_status_no_crash(isolate_env, monkeypatch, capsys):
    cli = need("router.cli")
    # Force a deterministic stopped result without depending on real tmux state.
    tg = need("router.tg_daemon")
    monkeypatch.setattr(tg, "fleet_status", lambda: False)
    monkeypatch.setattr(sys, "argv", ["arouter", "fleet", "status"])
    with pytest.raises(SystemExit) as ei:
        cli.main()
    assert ei.value.code == 1
    out = capsys.readouterr().out.strip()
    assert out == "stopped"


def test_cli_help_mentions_notify_and_fleet(isolate_env, monkeypatch, capsys):
    cli = need("router.cli")
    monkeypatch.setattr(sys, "argv", ["arouter", "--help"])
    with pytest.raises(SystemExit) as ei:
        cli.main()
    assert ei.value.code == 0
    out = capsys.readouterr().out
    assert "notify test" in out
    assert "fleet" in out
    assert "ATOOLS_BARK_URL" in out
    assert "ATOOLS_TG_BOT_TOKEN" in out


# ---------------------------------------------------------------------------
# 7. Pane-scrape turn fallback + context-aware buttons + forum topic routing
# ---------------------------------------------------------------------------


def test_extract_pane_answer_and_watcher_fallback(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    sample_pane = """
🚀 [tg-cheap-123] tier: cheap | model: auto | watchdog: 12m
─────────────────────────────────────────────────────────────────────────────
  Cursor Agent
  v2026.10.22
  list the contents of /root/atools

  Contents of /root/atools:
  ┌─────────┬───────────┐
  │ Name    │ Type      │
  ├─────────┼───────────┤
  │ bin/    │ directory │
  └─────────┴───────────┘

  → Add a follow-up                                             ctrl+c to stop
  Auto · 4%                                                        Auto-review
"""
    assert tg.pane_looks_idle_at_followup(sample_pane) is True
    extracted = tg.extract_pane_answer(sample_pane, prompt="list the contents of /root/atools")
    assert "Contents of /root/atools:" in extracted
    assert "bin/" in extracted
    assert "Add a follow-up" not in extracted

    # JSONL is the only Ready body; an idle pane must not fill empty telemetry.
    notified_calls = []
    monkeypatch.setattr(tg, "get_running_sessions", lambda: [{"session": "tg-cheap-123", "prompt": "list the contents of /root/atools"}])
    monkeypatch.setattr(tg, "capture_pane", lambda s: sample_pane)
    monkeypatch.setattr(tg, "_get_telemetry", lambda s: {"sha": None, "last_role": "", "last_msg": None, "assistant_turns": 0})
    monkeypatch.setattr(tg, "_notify_turn", lambda s, tel: notified_calls.append((s, tel)) or True)

    state = {}
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state) == []
    assert tg.watch_turns_once(now=103.0, idle_grace=2.5, state=state) == []
    assert notified_calls == []


def test_followup_arrow_not_in_ready_body(isolate_env):
    tg = need("router.tg_daemon")
    notify = need("router.notify")
    pane = """
Got it — another test. This reply is the Ready body to check against.

  → Another test
  → Add a follow-up                                             ctrl+c to stop
"""
    ans = notify.strip_tui_chrome_lines(tg.extract_pane_answer(pane, prompt="Another test"))
    assert ans.startswith("Got it")
    assert "→" not in ans
    assert "Ready body to check against." in ans
    assert not ans.strip().endswith("Another test")


def test_ready_drops_tool_trace_keeps_conclusion(isolate_env):
    tg = need("router.tg_daemon")
    notify = need("router.notify")
    pane = """
I'll pick a new city, outline a short plan, then research a compact itinerary.

    WebSearch Marrakech travel tips 2026 best time Medina scams Ourika or
              Essaouira day trip
    Found 1 reference

  Plan: four days in Marrakech, sleep in a medina riad near Jemaa el-Fna.
  Day 1 — square and souks.

→ Add a follow-up                                             ctrl+c to stop
"""
    ans = notify.strip_tui_chrome_lines(
        tg.extract_pane_answer(pane, prompt="Test another trip idea")
    )
    assert "WebSearch" not in ans
    assert "Found 1" not in ans
    assert "I'll pick a new city" not in ans
    assert "Day 1" in ans
    assert "Marrakech" in ans


def test_stale_ready_not_reposted_as_working(isolate_env, monkeypatch):
    notify = need("router.notify")
    tg = need("router.tg_daemon")
    old = (
        "Those HUD lines are no longer posted. The topic stays on Processing "
        "until there is real assistant text or Ready. Fleet restarted."
    )
    isolate_env["sess"].joinpath("tg-stale.turn_stamp").write_text(
        notify._turn_fingerprint({"sha": "abcd1234", "last_msg": old}) + "\n",
        encoding="utf-8",
    )
    sent = []
    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{"session": "tg-stale", "prompt": "Test another trip idea"}],
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: "thinking generating files")
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {
            "sha": "abcd1234",
            "last_role": "assistant",
            "last_msg": old,
            "assistant_turns": 2,
            "mtime": 100.0,
        },
    )
    monkeypatch.setattr(tg, "_notify_turn", lambda *_a, **_k: True)
    monkeypatch.setattr(notify, "dedicated_topic_id", lambda _s: 1)
    monkeypatch.setattr(notify, "update_forum_topic_status", lambda *_a, **_k: True)
    monkeypatch.setattr(notify, "send_telegram", lambda *_a, **_k: sent.append("sent") or True)
    monkeypatch.setattr(notify, "send_chat_action", lambda *_a, **_k: None)
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state={}) == []
    assert sent == []


def test_fresh_transcript_stays_processing_not_ready(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    pane = """
Final answer text for this turn only.

→ Add a follow-up                                             ctrl+c to stop
"""
    notified_calls = []
    monkeypatch.setattr(tg, "get_running_sessions", lambda: [{"session": "tg-phase", "prompt": "go"}])
    monkeypatch.setattr(tg, "capture_pane", lambda _s: pane)
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {
            "sha": "abcd1234",
            "last_role": "assistant",
            "last_msg": "Final answer text for this turn only.",
            "assistant_turns": 2,
            "mtime": 102.5,
        },
    )
    monkeypatch.setattr(tg, "_notify_turn", lambda _s, tel: notified_calls.append(tel) or True)
    state = {}
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state) == []
    assert tg.watch_turns_once(now=103.0, idle_grace=2.5, state=state) == []
    assert notified_calls == []
    assert tg.watch_turns_once(now=112.0, idle_grace=2.5, state=state) == ["tg-phase"]
    assert notified_calls[0]["last_msg"].startswith("Final answer")


def test_followup_before_ready_still_sends_answer(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    pane = """
**Plan:** four days in Kyoto.

Day 1 Higashiyama. Day 2 Arashiyama. Day 3 Fushimi Inari. Day 4 Philosopher's Path.

→ Didn’t get the answer in the
"""
    notified_calls = []
    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{"session": "tg-miss", "prompt": "Try another trip idea"}],
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: pane)
    kyoto = (
        "**Plan:** four days in Kyoto.\n\n"
        "Day 1 Higashiyama. Day 2 Arashiyama. Day 3 Fushimi Inari. Day 4 Philosopher's Path."
    )
    tel = {
        "sha": "abcd1234",
        "last_role": "assistant",
        "last_msg": kyoto,
        "turn_bubbles": [
            "I'll pick a different city, sketch a short plan, then research a compact itinerary.",
            kyoto,
        ],
        "assistant_turns": 4,
        "user_turns": 1,
        "mtime": 100.0,
    }
    monkeypatch.setattr(tg, "_get_telemetry", lambda _s: dict(tel))
    monkeypatch.setattr(tg, "_notify_turn", lambda _s, t: notified_calls.append(t) or True)
    fp = tg.fingerprint_turn({"sha": "abcd1234", "last_msg": kyoto, "user_turns": 1})
    state = {
        "tg-miss": {
            "await_assistant": True,
            "await_change_from": fp,
            "last_tg_user_prompt": "Didn’t get the answer in the",
        }
    }
    assert tg.watch_turns_once(now=100.0, idle_grace=8.0, state=state) == ["tg-miss"]
    assert "Kyoto" in notified_calls[0]["last_msg"]


def test_plan_working_card_then_ready(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    sent = []
    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{"session": "tg-plan", "prompt": "fix notify"}],
    )
    monkeypatch.setattr(
        tg,
        "capture_pane",
        lambda _s: "thinking about the approach\nworking on files",
    )
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {
            "sha": "abcd1234",
            "last_role": "assistant",
            "last_msg": "Hypothesis: footer was scraped as the body. Plan: strip it and wait for idle.",
            "assistant_turns": 1,
            "mtime": 50.0,
        },
    )
    monkeypatch.setattr(tg, "_notify_turn", lambda _s, tel: sent.append(("ready", tel.get("last_msg"))) or True)

    import router.notify as notify_mod

    monkeypatch.setattr(
        notify_mod,
        "send_telegram",
        lambda s, sha, txt, extra=None: sent.append((extra or {}, txt)) or True,
    )
    state = {}
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state) == []
    assert sent
    assert sent[0][0].get("footer", "").startswith(("💭 Pre-tool", "💭 Thought"))
    assert "Hypothesis" in sent[0][1]
    assert all(item[0] != "ready" for item in sent if item[0] == "ready" or True)
    assert not any(x == "ready" for x, *_rest in [(i[0] if isinstance(i[0], str) else None,) for i in sent])


def test_growing_draft_footer_not_pretool(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    sent = []
    last_msg = {"v": "I'll pick a new city, outline a short plan, then research a compact itinerary."}
    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{"session": "tg-draft", "prompt": "Test another trip idea"}],
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: "thinking generating files")
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {
            "sha": "abcd1234",
            "last_role": "assistant",
            "last_msg": last_msg["v"],
            "assistant_turns": 1,
            "mtime": 100.0,
        },
    )
    monkeypatch.setattr(tg, "_notify_turn", lambda *_a, **_k: True)

    import router.notify as notify_mod

    monkeypatch.setattr(notify_mod, "dedicated_topic_id", lambda _s: 1)
    monkeypatch.setattr(notify_mod, "update_forum_topic_status", lambda *_a, **_k: True)
    monkeypatch.setattr(
        notify_mod,
        "send_telegram",
        lambda s, sha, txt, extra=None: sent.append((extra or {}, txt)) or True,
    )
    monkeypatch.setattr(notify_mod, "send_chat_action", lambda *_a, **_k: None)
    state = {}
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state) == []
    assert sent[0][0].get("footer", "").startswith(("💭 Pre-tool", "💭 Thought"))
    last_msg["v"] = (
        last_msg["v"] + "\n\nPlan: four days in Marrakech, sleep in a medina riad."
    )
    assert tg.watch_turns_once(now=101.0, idle_grace=2.5, state=state) == []
    assert sent[1][0].get("footer", "").startswith("✍️ Draft")
    assert "Marrakech" in sent[1][1]


def test_new_turn_after_old_plan_is_pretool_not_draft(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    sent = []
    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{"session": "tg-new", "prompt": "Test"}],
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: "thinking generating files")
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {
            "sha": "abcd1234",
            "last_role": "assistant",
            "last_msg": "Got it — Telegram reached this session. Test ok.",
            "assistant_turns": 3,
            "mtime": 100.0,
        },
    )
    monkeypatch.setattr(tg, "_notify_turn", lambda *_a, **_k: True)

    import router.notify as notify_mod

    monkeypatch.setattr(notify_mod, "dedicated_topic_id", lambda _s: 1)
    monkeypatch.setattr(notify_mod, "update_forum_topic_status", lambda *_a, **_k: True)
    monkeypatch.setattr(
        notify_mod,
        "send_telegram",
        lambda s, sha, txt, extra=None: sent.append((extra or {}, txt)) or True,
    )
    monkeypatch.setattr(notify_mod, "send_chat_action", lambda *_a, **_k: None)
    state = {
        "tg-new": {
            "plan_text": "Telegram follow-ups are probably being dropped because this session is attached.",
            "plan_sent_fp": "oldfp",
        }
    }
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state) == []
    assert sent
    assert sent[0][0].get("footer", "").startswith(("💭 Pre-tool", "💭 Thought"))
    assert "Test ok" in sent[0][1]


def test_old_reject_above_new_prompt_is_not_resent(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    sent = []
    pane = """
    WebSearch Melbourne 4 day itinerary Great Ocean Road 2026 laneways User Rejected

→ Test
thinking generating files
"""
    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{"session": "tg-stale-rej", "prompt": "Test"}],
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: pane)
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {
            "sha": "abcd1234",
            "last_role": "assistant",
            "last_msg": "",
            "assistant_turns": 1,
            "mtime": 100.0,
        },
    )
    monkeypatch.setattr(tg, "_notify_turn", lambda *_a, **_k: True)

    import router.notify as notify_mod

    monkeypatch.setattr(notify_mod, "dedicated_topic_id", lambda _s: 1)
    monkeypatch.setattr(notify_mod, "update_forum_topic_status", lambda *_a, **_k: True)
    monkeypatch.setattr(
        notify_mod,
        "send_telegram",
        lambda s, sha, txt, extra=None: sent.append((extra or {}, txt)) or True,
    )
    monkeypatch.setattr(notify_mod, "send_chat_action", lambda *_a, **_k: None)
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state={}) == []
    assert sent == []


def test_old_reject_ignored_when_tg_paste_does_not_match_arrow_line(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    sent = []
    pane = """
    WebSearch Melbourne 4 day itinerary Great Ocean Road 2026 laneways User Rejected

→ Test
thinking generating files
"""
    long_prompt = (
        "Testmy message from this topic.\nTest\n\n"
        "messages that returned to tg below. #1 is old"
    )
    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{"session": "tg-stale-rej2", "prompt": long_prompt}],
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: pane)
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {
            "sha": "abcd1234",
            "last_role": "assistant",
            "last_msg": "",
            "assistant_turns": 1,
            "mtime": 100.0,
            "last_user_msg": long_prompt,
        },
    )
    monkeypatch.setattr(tg, "_notify_turn", lambda *_a, **_k: True)

    import router.notify as notify_mod

    monkeypatch.setattr(notify_mod, "dedicated_topic_id", lambda _s: 1)
    monkeypatch.setattr(notify_mod, "update_forum_topic_status", lambda *_a, **_k: True)
    monkeypatch.setattr(
        notify_mod,
        "send_telegram",
        lambda s, sha, txt, extra=None: sent.append((extra or {}, txt)) or True,
    )
    monkeypatch.setattr(notify_mod, "send_chat_action", lambda *_a, **_k: None)
    state = {"tg-stale-rej2": {"last_tg_user_prompt": long_prompt}}
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state) == []
    assert sent == []


def test_busy_without_text_stays_processing(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    sent = []
    phases = []
    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{"session": "tg-silent", "prompt": "Let's test."}],
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: "thinking generating files")
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {
            "sha": "abcd1234",
            "last_role": "assistant",
            "last_msg": "",
            "assistant_turns": 1,
            "mtime": 100.0,
        },
    )
    monkeypatch.setattr(tg, "_notify_turn", lambda *_a, **_k: sent.append("ready") or True)

    import router.notify as notify_mod

    monkeypatch.setattr(notify_mod, "dedicated_topic_id", lambda _s: 1)
    monkeypatch.setattr(
        notify_mod,
        "update_forum_topic_status",
        lambda s, icon="", suffix="": phases.append(f"{icon} {suffix}"),
    )
    monkeypatch.setattr(
        notify_mod,
        "send_telegram",
        lambda s, sha, txt, extra=None: sent.append((extra or {}, txt)),
    )
    actions = []
    monkeypatch.setattr(notify_mod, "send_chat_action", lambda *_a, **_k: actions.append("type"))
    state = {}
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state) == []
    assert sent == []
    assert phases[-1] == "⏳ Processing"
    assert tg.watch_turns_once(now=106.0, idle_grace=2.5, state=state) == []
    assert actions == ["type"]


def test_working_posts_text_then_returns_to_processing(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    sent = []
    phases = []
    last_msg = {"v": "Hypothesis: silent Working hid the plan. Post the text, then wait."}
    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{"session": "tg-loop", "prompt": "Let's test."}],
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: "thinking generating files")
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {
            "sha": "abcd1234",
            "last_role": "assistant",
            "last_msg": last_msg["v"],
            "assistant_turns": 1,
            "mtime": 100.0,
        },
    )
    monkeypatch.setattr(tg, "_notify_turn", lambda *_a, **_k: sent.append("ready") or True)

    import router.notify as notify_mod

    monkeypatch.setattr(notify_mod, "dedicated_topic_id", lambda _s: 1)
    monkeypatch.setattr(
        notify_mod,
        "update_forum_topic_status",
        lambda s, icon="", suffix="": phases.append(f"{icon} {suffix}"),
    )
    monkeypatch.setattr(
        notify_mod,
        "send_telegram",
        lambda s, sha, txt, extra=None: sent.append((extra or {}, txt)),
    )
    monkeypatch.setattr(notify_mod, "send_chat_action", lambda *_a, **_k: None)
    state = {}
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state) == []
    assert sent and sent[0][0].get("footer", "").startswith(("💭 Pre-tool", "💭 Thought"))
    assert "Hypothesis" in sent[0][1]
    assert phases[-1] in ("💭 Pre-tool", "💭 Thinking")

    assert tg.watch_turns_once(now=101.0, idle_grace=2.5, state=state) == []
    assert phases[-1] == "⏳ Processing"
    assert sum(1 for item in sent if isinstance(item, tuple)) == 1
    assert "ready" not in sent


def test_context_aware_buttons_and_clean_headers(isolate_env):
    notify = need("router.notify")
    assert notify.format_telegram_header("arouter-fleet", "-", mode="ps") == ""
    kb_ps = notify.build_context_keyboard("arouter-fleet", "-", mode="ps")
    assert kb_ps == [[{"text": "🔄 refresh", "callback_data": "sessions:all"}]]

    kb_clean = notify.build_context_keyboard(
        "tg-cheap-1", "abcd1234", mode="turn",
        telemetry={"dirty_files": 0, "recent_tools": []},
    )
    labels = [b["text"] for b in kb_clean[0]]
    assert labels == ["options"]

    kb_dirty = notify.build_context_keyboard(
        "tg-cheap-1", "abcd1234", mode="turn",
        telemetry={"dirty_files": 3, "recent_tools": ["Read", "Write"]},
    )
    labels_dirty = [b["text"] for b in kb_dirty[0]]
    assert labels_dirty == ["options"]


def test_s12_regression_bottom_up_strips_tool_diffs_and_keeps_conclusion(isolate_env):
    tg = need("router.tg_daemon")
    s12_pane = """
    ▎+ 3. src/actl/cmd_doctor.py:21  2 -> 3  (json.dumps(report, indent=2))
    ▎+ 4. src/actl/cmd_doctor.py:27  or -> and
    ▎ … truncated (7 more lines) · ctrl+r to review

    Edited prompt.txt +13
    $ set -u
    … 34 input + 24 output lines hidden · ctrl+o to expand
    Monitored background tasks
    Read atools-wt-d29-r6a/test/actl/_cluster_a_draft.py
    Edited test_s0_gap6_seed20261101.py +315
    ▎+ # Draft D-29 killing tests for seed 20261101180400 (Cursor-S12 R6).

  R6 — 15 dispositions done. STOP. No wip commits, no push, no tag, no merge.
  Decision needed
  Accept 12 REAL GAP + 3 EQUIVALENT (plus the 3 prior).
  Undecided: none of the 15.

  → Add a follow-up                                             ctrl+c to stop
"""
    ans = tg.extract_pane_answer(s12_pane)
    assert "R6 — 15 dispositions done." in ans
    assert "Accept 12 REAL GAP + 3 EQUIVALENT" in ans
    assert "Undecided: none of the 15." in ans
    # Must NOT include the old tool diff noise above the final answer
    assert "Edited prompt.txt" not in ans
    assert "ctrl+o to expand" not in ans
    assert "▎+" not in ans
    assert "▎" not in ans


def test_ignore_tool_caret_scrape_and_skip_empty_ready(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    pane = """
▎
▎+ src/router/notify.py
  → Add a follow-up                                             ctrl+c to stop
"""
    assert tg.extract_pane_answer(pane) == ""
    assert tg.is_usable_turn_text("▎") is False
    assert tg.is_usable_turn_text("ok") is True
    assert tg.is_usable_turn_text("Answer okay") is True
    assert tg.is_usable_turn_text("🟢 Ready · turn 71 · grok-4.6 · tg-message_edit · 5c8ba4c3") is False

    notified_calls = []
    monkeypatch.setattr(tg, "get_running_sessions", lambda: [{"session": "tg-caret", "prompt": "continue"}])
    monkeypatch.setattr(tg, "capture_pane", lambda _s: pane)
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {
            "sha": "5c8ba4c3",
            "last_role": "assistant",
            "last_msg": "**Answer okay** — layout is what we wanted.",
            "assistant_turns": 32,
        },
    )
    monkeypatch.setattr(tg, "_notify_turn", lambda _s, tel: notified_calls.append(tel) or True)
    monkeypatch.setattr(tg, "_mirror_user_prompt", lambda *_a, **_k: None)
    state = {}
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state) == []
    assert tg.watch_turns_once(now=103.0, idle_grace=2.5, state=state) == ["tg-caret"]
    assert notified_calls[0]["last_msg"].startswith("**Answer okay**")

    notified_calls.clear()
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {"sha": "5c8ba4c3", "last_role": "assistant", "last_msg": "▎", "assistant_turns": 33},
    )
    state2 = {}
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state2) == []
    assert tg.watch_turns_once(now=103.0, idle_grace=2.5, state=state2) == []
    assert notified_calls == []


def test_activity_summary_not_in_answer_and_transcript_wins(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    pane = """
Those ▎ cards are tool-diff chrome, not answers. I'll stop the watcher from notifying on that,
and keep Ready messages only when there is real assistant text.

  Read, grepped 4 files, 1 grep
  … 2 earlier items hidden
  → Add a follow-up                                             ctrl+c to stop
"""
    ans = tg.extract_pane_answer(pane)
    assert "tool-diff chrome" in ans
    assert "Read, grepped" not in ans
    assert "earlier items hidden" not in ans

    notified_calls = []
    dirty_pane = pane
    monkeypatch.setattr(tg, "get_running_sessions", lambda: [{"session": "tg-ans", "prompt": "continue"}])
    monkeypatch.setattr(tg, "capture_pane", lambda _s: dirty_pane)
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {
            "sha": "5c8ba4c3",
            "last_role": "assistant",
            "last_msg": "That earlier test run failed because the noop path was too slow. It is already fixed.",
            "assistant_turns": 46,
        },
    )
    monkeypatch.setattr(tg, "_notify_turn", lambda _s, tel: notified_calls.append(tel) or True)
    monkeypatch.setattr(tg, "_mirror_user_prompt", lambda *_a, **_k: None)
    state = {}
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state) == []
    assert tg.watch_turns_once(now=103.0, idle_grace=2.5, state=state) == ["tg-ans"]
    sent = notified_calls[0]["last_msg"]
    assert "already fixed" in sent
    assert "tool-diff chrome" not in sent
    assert "Read, grepped" not in sent
    assert "earlier items hidden" not in sent


def test_strip_tool_json_and_hud_not_ready(isolate_env):
    notify = need("router.notify")
    blob = (
        "{'type': 'tool_use', 'name': 'Shell', 'input': {'command': 'echo hi'}}\n\n"
        "Fleet is restarted. The next Ready card should match the session.\n\n"
        "Grok 4.6 Medium · 57.6% · 3 files edited                                             Auto-review\n"
        "~"
    )
    cleaned = notify.strip_tui_chrome_lines(blob)
    assert "tool_use" not in cleaned
    assert "Fleet is restarted" in cleaned
    assert "Auto-review" not in cleaned
    assert "files edited" not in cleaned
    assert notify.is_usable_turn_text(cleaned) is True
    assert notify.is_usable_turn_text(
        "🟢 Ready · turn 71 · grok-4.6 · tg-message_edit · 5c8ba4c3"
    ) is False
    assert notify.is_usable_turn_text("Grok 4.6 Medium · 57.6% · 3 files edited") is False
    assert notify.is_usable_turn_text("{'type': 'tool_use', 'name': 'Shell', 'input': {}}") is False


def test_reader_drops_tool_use_from_last_msg(isolate_env, tmp_path):
    reader = need("sessions.reader")
    tool = {"type": "tool_use", "name": "Shell", "input": {"command": "ls"}}
    assert reader.clean_text([tool, {"text": "Hello from the agent."}]) == "Hello from the agent."
    assert reader._looks_like_tool_payload(str(tool)) is True


def test_hud_progress_is_not_sent_as_working(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    sent = []
    pane = """
doing work
  Grok 4.6 Medium · 43.6% · 3 files edited                      Run Everything
  ~
"""
    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{"session": "tg-hud", "prompt": "fix notify"}],
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: pane)
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {
            "sha": "abcd1234",
            "last_role": "assistant",
            "last_msg": "",
            "assistant_turns": 1,
            "mtime": 100.0,
        },
    )
    monkeypatch.setattr(tg, "_notify_turn", lambda *_a, **_k: True)
    import router.notify as notify_mod

    monkeypatch.setattr(notify_mod, "dedicated_topic_id", lambda _s: 1)
    monkeypatch.setattr(notify_mod, "update_forum_topic_status", lambda *_a, **_k: True)
    monkeypatch.setattr(
        notify_mod,
        "send_telegram",
        lambda s, sha, txt, extra=None: sent.append((extra or {}, txt)) or True,
    )
    monkeypatch.setattr(notify_mod, "send_chat_action", lambda *_a, **_k: None)
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state={}) == []
    assert sent == []


def test_wi18_message_first_and_no_redundant_header_in_topic(isolate_env, monkeypatch):
    notify = need("router.notify")
    # Inside a forum topic (in_topic=True), header must be empty (no redundant session name)
    assert notify.format_telegram_header("tg-cheap-123", "abcd1234", mode="turn", in_topic=True) == ""
    assert notify.format_telegram_header("tg-cheap-123", "abcd1234", mode="turn", in_topic=False) == ""
    # Message-first formatter puts answer at index 0 and status footer at the end
    formatted = notify.format_turn_message_first(
        "Here is the primary finding.",
        "🟢 Ready for input (Turn #1) · auto",
        header="",
    )
    assert formatted.startswith("Here is the primary finding.")
    assert formatted.endswith("🟢 Ready for input (Turn #1) · auto")

    # Verify user turn mirroring sends '👤 <prompt>' once and deduplicates
    sent = []
    monkeypatch.setattr(notify, "send_telegram", lambda s, sha, txt, extra=None: sent.append((s, txt, extra)) or True)
    assert notify.mirror_user_turn_if_needed("sess-1", "explain router.py", sha="12345678") is True
    assert len(sent) == 1
    assert sent[0][1] == notify.format_vps_followup_card("explain router.py")
    # Second call with same user prompt is suppressed
    assert notify.mirror_user_turn_if_needed("sess-1", "explain router.py", sha="12345678") is False
    # If typed directly in Telegram (skip_text matches), it is suppressed
    assert notify.mirror_user_turn_if_needed("sess-1", "next question", sha="12345678", skip_text="next question") is False


def test_chunk_text_splits_and_caps_utf16(isolate_env):
    notify = need("router.notify")
    chunk = notify._chunk_text
    assert chunk("short") == ["short"]

    lines = [f"line-{i:02d} " + ("x" * 80) for i in range(20)]
    parts = chunk("\n".join(lines), max_chars=400)
    assert len(parts) >= 2
    assert all(notify._utf16_len(p) <= 400 for p in parts)
    assert "line-00" in parts[0]

    huge = "\n".join(f"{i:04d} " + ("y" * 200) for i in range(80))
    capped = chunk(huge, max_chars=300)
    assert len(capped) == 4
    assert "middle chunks omitted" in capped[1]

    grin = "😀" * 10
    assert notify._utf16_len(grin) == 20
    emoji_parts = chunk(grin, max_chars=6)
    assert all(notify._utf16_len(p) <= 6 for p in emoji_parts)


def test_mirror_retries_when_send_fails(isolate_env, monkeypatch):
    notify = need("router.notify")
    attempts: List[str] = []

    def flaky(_s, _sha, txt, extra=None):
        attempts.append(txt)
        return len(attempts) >= 2

    monkeypatch.setattr(notify, "send_telegram", flaky)
    expected_card = notify.format_vps_followup_card("do the thing")
    assert notify.mirror_user_turn_if_needed("sess-1", "do the thing") is False
    assert attempts == [expected_card]
    assert notify.mirror_user_turn_if_needed("sess-1", "do the thing") is True
    assert attempts == [expected_card, expected_card]
    assert notify.mirror_user_turn_if_needed("sess-1", "do the thing") is False
    assert len(attempts) == 2


def test_react_to_message_payload(isolate_env, monkeypatch):
    notify = need("router.notify")
    server, base, records = _start_recording_server()
    try:
        monkeypatch.setenv("ATOOLS_TG_BOT_TOKEN", "tok123")
        monkeypatch.setenv("ATOOLS_TG_CHAT_ID", "424242")
        _redirect_telegram_posts(notify, base, monkeypatch)
        assert notify.react_to_message(99, emoji="🔥") is True
        deadline = time.time() + 2.0
        while not records and time.time() < deadline:
            time.sleep(0.01)
        assert records
        payload = records[0]["json"]
        assert "setMessageReaction" in records[0]["path"]
        assert payload["message_id"] == 99
        assert str(payload.get("chat_id")) == "424242"
        assert payload["reaction"] == [{"type": "emoji", "emoji": "🔥"}]
    finally:
        server.shutdown()
        server.server_close()


def test_shared_topic_has_no_bracket_header(isolate_env, monkeypatch):
    notify = need("router.notify")
    tg = need("router.tg_daemon")
    server, base, records = _start_recording_server()
    try:
        monkeypatch.setenv("ATOOLS_TG_BOT_TOKEN", "tok123")
        monkeypatch.setenv("ATOOLS_TG_CHAT_ID", "424242")
        _redirect_telegram_posts(notify, base, monkeypatch)
        monkeypatch.setattr(notify, "get_or_create_forum_topic", lambda *_a, **_k: 555)
        ok = notify.send_telegram(
            "my-sess",
            "abcd1234",
            "**Headers:** use `code`",
            extra={"mode": "turn", "footer": "🟢 Ready · turn 1 · my-sess · abcd1234"},
        )
        assert ok is True
        payload = records[0]["json"]
        text = payload.get("text") or ""
        assert "[my-sess | abcd1234]" not in text
        assert "Turn complete" not in text
        assert "<b>Headers:</b>" in text
        assert "<code>code</code>" in text
        assert payload.get("parse_mode") == "HTML"
        assert payload.get("message_thread_id") == 555
        assert tg.parse_session_sha_header(text) == ("my-sess", "abcd1234")
    finally:
        server.shutdown()
        server.server_close()


def test_dedicated_topic_omits_header(isolate_env, monkeypatch):
    notify = need("router.notify")
    isolate_env["sess"].joinpath("my-sess.tg_topic").write_text("777\n", encoding="utf-8")
    server, base, records = _start_recording_server()
    try:
        monkeypatch.setenv("ATOOLS_TG_BOT_TOKEN", "tok123")
        monkeypatch.setenv("ATOOLS_TG_CHAT_ID", "424242")
        _redirect_telegram_posts(notify, base, monkeypatch)
        ok = notify.send_telegram("my-sess", "abcd1234", "turn body here", extra={"mode": "turn"})
        assert ok is True
        payload = records[0]["json"]
        text = payload.get("text") or ""
        assert "[my-sess" not in text
        assert "turn body here" in text
        assert payload.get("message_thread_id") == 777
    finally:
        server.shutdown()
        server.server_close()


def test_working_status_stays_in_dedicated_topic(isolate_env, monkeypatch):
    notify = need("router.notify")
    isolate_env["sess"].joinpath("my-sess.tg_topic").write_text("777\n", encoding="utf-8")
    server, base, records = _start_recording_server()
    try:
        monkeypatch.setenv("ATOOLS_TG_BOT_TOKEN", "tok123")
        monkeypatch.setenv("ATOOLS_TG_CHAT_ID", "424242")
        _redirect_telegram_posts(notify, base, monkeypatch)
        ok = notify.send_telegram(
            "my-sess",
            "abcd1234",
            "Hypothesis: trip plan then itinerary.",
            extra={"mode": "none", "footer": "🏃‍♀️ Working"},
        )
        assert ok is True
        payload = records[0]["json"]
        assert payload.get("message_thread_id") == 777
        assert "Hypothesis" in (payload.get("text") or "")
    finally:
        server.shutdown()
        server.server_close()


def test_session_send_does_not_fall_back_to_general(isolate_env, monkeypatch):
    notify = need("router.notify")
    monkeypatch.setenv("ATOOLS_TG_BOT_TOKEN", "tok123")
    monkeypatch.setenv("ATOOLS_TG_CHAT_ID", "424242")
    monkeypatch.setattr(notify, "get_or_create_forum_topic", lambda *_a, **_k: None)
    posted = []
    monkeypatch.setattr(notify, "_post", lambda *a, **k: posted.append(a) or b'{"ok":true}')
    assert notify.send_telegram("my-sess", "abcd", "body", extra={"mode": "status"}) is False
    assert posted == []


def test_failed_ready_does_not_stamp(isolate_env, monkeypatch):
    notify = need("router.notify")
    monkeypatch.setenv("ATOOLS_TG_BOT_TOKEN", "tok123")
    monkeypatch.setenv("ATOOLS_TG_CHAT_ID", "424242")
    monkeypatch.setattr(notify, "send_telegram", lambda *_a, **_k: False)
    telemetry = {"sha": "deadbeef", "assistant_turns": 1, "last_msg": "ready body here"}
    assert notify.notify_turn_ready("agent-a", telemetry) is False
    assert not isolate_env["sess"].joinpath("agent-a.turn_stamp").exists()


def test_auto_review_posts_working_in_topic(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    sent = []
    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{"session": "tg-perm", "prompt": "Test trip"}],
    )
    monkeypatch.setattr(
        tg,
        "capture_pane",
        lambda _s: "Waiting for approval\nAllow this tool?\nWebSearch",
    )
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {
            "sha": "abcd1234",
            "last_role": "assistant",
            "last_msg": "",
            "assistant_turns": 1,
            "user_turns": 1,
            "latest_pending_tool_id": "call_ws_wait",
            "mtime": 100.0,
        },
    )
    monkeypatch.setattr(tg, "_notify_turn", lambda *_a, **_k: True)

    import router.notify as notify_mod

    monkeypatch.setattr(notify_mod, "dedicated_topic_id", lambda _s: 1)
    monkeypatch.setattr(notify_mod, "update_forum_topic_status", lambda *_a, **_k: True)
    monkeypatch.setattr(
        notify_mod,
        "send_telegram",
        lambda s, sha, txt, extra=None: sent.append((extra or {}, txt)) or True,
    )
    monkeypatch.setattr(notify_mod, "send_chat_action", lambda *_a, **_k: None)
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state={}) == []
    assert sent
    assert "permission prompt" in sent[0][1]
    assert sent[0][0].get("footer", "").startswith("🔐 Approval")
    outbox = isolate_env["sess"].joinpath("tg-perm.outbox").read_text(encoding="utf-8")
    assert "approval:abcd1234:call_ws_wait" in outbox


def test_user_rejected_search_notifies_on_idle_pane(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    sent = []
    pane = """
  Plan: four days in Melbourne, base in the CBD.

    WebSearch Melbourne 4 day itinerary Great Ocean Road 2026 laneways User Rejected

  Day 1. Flinders Street, Hosier Lane, NGV.

→ Add a follow-up                                             ctrl+c to stop
"""
    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{"session": "tg-reject", "prompt": "Another trip idea, this time in Australia."}],
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: pane)
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {
            "sha": "abcd1234",
            "last_role": "assistant",
            "last_msg": "Plan: four days in Melbourne, base in the CBD.",
            "assistant_turns": 2,
            "user_turns": 1,
            "approval_events": [
                {"id": "call_ws_1", "tool": "WebSearch", "kind": "rejected"}
            ],
            "mtime": 90.0,
        },
    )
    monkeypatch.setattr(tg, "_notify_turn", lambda *_a, **_k: True)

    import router.notify as notify_mod

    monkeypatch.setattr(notify_mod, "dedicated_topic_id", lambda _s: 1)
    monkeypatch.setattr(notify_mod, "update_forum_topic_status", lambda *_a, **_k: True)
    monkeypatch.setattr(
        notify_mod,
        "send_telegram",
        lambda s, sha, txt, extra=None: sent.append((extra or {}, txt)) or True,
    )
    monkeypatch.setattr(notify_mod, "send_chat_action", lambda *_a, **_k: None)
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state={}) == []
    assert sent
    assert sent[0][0].get("footer", "").startswith("🔐 Approval")
    assert "WebSearch" in sent[0][1]
    assert "rejected" in sent[0][1].lower()


def test_forum_thread_routes_without_header(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    isolate_env["sess"].joinpath("live-sess.tg_topic").write_text("42\n", encoding="utf-8")
    injected: List[Tuple[str, str]] = []
    monkeypatch.setattr(tg, "inject_live_reply", lambda s, t: injected.append((s, t)) or True)
    monkeypatch.setattr(tg, "list_active_tmux_sessions", lambda: ["live-sess"])
    monkeypatch.setattr(tg, "_session_alive_for_inject", lambda _s: True)
    monkeypatch.setattr(tg, "tmux_session_attached", lambda _s: False)
    monkeypatch.setattr(tg, "capture_pane", lambda _s: "→ Add a follow-up")
    monkeypatch.setattr(tg, "pane_looks_idle_at_followup", lambda _p: True)
    monkeypatch.setattr(tg, "_get_telemetry", lambda _s: {"sha": "abcd1234"})
    update = {
        "message": {
            "chat": {"id": 99},
            "message_id": 12,
            "message_thread_id": 42,
            "text": "continue from the topic",
        }
    }
    assert tg.route_telegram_update(update) == "live"
    assert injected == [("live-sess", "continue from the topic")]


def test_resume_does_not_mirror_original_prompt(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    mirrored: List[str] = []
    monkeypatch.setattr(
        tg,
        "_mirror_user_prompt",
        lambda _s, u, sha="", skip_text=None: mirrored.append(u),
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: "")
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {"sha": "abcd1234", "last_role": "user", "last_msg": None},
    )
    monkeypatch.setattr(tg, "_notify_turn", lambda _s, _tel: True)

    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [
            {
                "session": "resume-abcd",
                "prompt": "original launch prompt",
                "resumed_from": "full-id-here",
                "followup": "please continue",
            }
        ],
    )
    tg.watch_turns_once(now=100.0, idle_grace=2.5, state={})
    assert mirrored == []

    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [
            {
                "session": "resume-abcd",
                "prompt": "original launch prompt",
                "resumed_from": "full-id-here",
                "followup": "",
            }
        ],
    )
    tg.watch_turns_once(now=100.0, idle_grace=2.5, state={})
    assert mirrored == []


def test_markdown_to_telegram_html_and_legacy_strip(isolate_env):
    notify = need("router.notify")
    html = notify.markdown_to_telegram_html("**Headers:** and `code` and [docs](https://example.com)")
    assert "<b>Headers:</b>" in html
    nested = notify.markdown_to_telegram_html("**`nested_code`**")
    assert "<b><code>nested_code</code></b>" in nested
    assert "<code>code</code>" in html
    assert '<a href="https://example.com">docs</a>' in html
    stripped = notify._strip_legacy_turn_chrome(
        "[tg-message_edit | 5c8ba4c3]\n\n🟢 Turn complete — swipe-reply to continue:\n\nThe review items"
    )
    assert stripped == "The review items"
    assert "Turn complete" not in stripped
    assert "[" not in stripped


def test_ready_body_is_final_jsonl_bubble_not_pane(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    pane_plain = """
Headers: omitted only when a per-session topic exists
→ Test
→ Add a follow-up                                             ctrl+c to stop
"""
    notified_calls = []
    monkeypatch.setattr(tg, "get_running_sessions", lambda: [{"session": "tg-md-1", "prompt": "review"}])
    monkeypatch.setattr(tg, "capture_pane", lambda _s: pane_plain)
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {
            "sha": "5c8ba4c3",
            "last_role": "assistant",
            "last_msg": "Headers: omitted only when a per-session topic exists",
            "turn_bubbles": [
                "Intro the user does not see on the VPS.",
                "Headers: omitted only when a per-session topic exists",
            ],
            "assistant_turns": 2,
            "user_turns": 1,
        },
    )
    monkeypatch.setattr(tg, "_notify_turn", lambda _s, tel: notified_calls.append(tel) or True)
    monkeypatch.setattr(tg, "_mirror_user_prompt", lambda *_a, **_k: None)
    state = {}
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state) == []
    assert tg.watch_turns_once(now=103.0, idle_grace=2.5, state=state) == ["tg-md-1"]
    sent = notified_calls[0]["last_msg"]
    assert sent.startswith("Headers: omitted")
    assert "Intro the user does not see" not in sent
    assert "→ Test" not in sent


def test_extract_stops_at_current_prompt_and_skips_echo(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    pane = """
Previous user dump about turn 33 and ▎ cards
Those ▎ cards are tool-diff chrome, not answers.

workflow
→ Add a follow-up                                             ctrl+c to stop
"""
    assert tg.extract_pane_answer(pane, prompt="workflow") == ""
    pane2 = """
Older chained prompt that must not appear
workflow
The actual assistant reply for this turn only.
→ Add a follow-up                                             ctrl+c to stop
"""
    ans = tg.extract_pane_answer(pane2, prompt="workflow")
    assert ans == "The actual assistant reply for this turn only."
    assert "Older chained" not in ans
    assert tg._is_prompt_echo("workflow", "workflow") is True

    notified_calls = []
    monkeypatch.setattr(tg, "get_running_sessions", lambda: [{"session": "tg-echo", "prompt": "workflow"}])
    monkeypatch.setattr(tg, "capture_pane", lambda _s: pane)
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {"sha": "5c8ba4c3", "last_role": "assistant", "last_msg": "workflow", "assistant_turns": 71},
    )
    monkeypatch.setattr(tg, "_notify_turn", lambda _s, tel: notified_calls.append(tel) or True)
    state = {"tg-echo": {"last_tg_user_prompt": "workflow", "await_assistant": True}}
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state) == []
    assert tg.watch_turns_once(now=103.0, idle_grace=2.5, state=state) == []
    assert notified_calls == []


def test_leftover_user_rejected_pane_without_jsonl_does_not_emit_approval(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    sent = []
    pane = """
    WebSearch leftover query User Rejected

→ Add a follow-up                                             ctrl+c to stop
"""
    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{"session": "tg-no-jsonl-rej", "prompt": "continue"}],
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: pane)
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {
            "sha": "abcd1234",
            "last_role": "assistant",
            "last_msg": "Here is the final answer for this turn.",
            "turn_bubbles": ["Here is the final answer for this turn."],
            "assistant_turns": 1,
            "user_turns": 2,
            "approval_events": [],
            "mtime": 90.0,
        },
    )
    monkeypatch.setattr(tg, "_notify_turn", lambda *_a, **_k: True)
    import router.notify as notify_mod

    monkeypatch.setattr(notify_mod, "dedicated_topic_id", lambda _s: 1)
    monkeypatch.setattr(notify_mod, "update_forum_topic_status", lambda *_a, **_k: True)
    monkeypatch.setattr(
        notify_mod,
        "send_telegram",
        lambda s, sha, txt, extra=None: sent.append((extra or {}, txt)) or True,
    )
    monkeypatch.setattr(notify_mod, "send_chat_action", lambda *_a, **_k: None)
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state={}) == []
    assert not any(
        isinstance(item, tuple) and str((item[0] or {}).get("footer") or "").startswith("🔐 Approval")
        for item in sent
    )


def test_approval_keyed_by_jsonl_tool_id_survives_restart_and_wording(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    sent = []
    tel = {
        "sha": "abcd1234",
        "last_role": "assistant",
        "last_msg": "",
        "assistant_turns": 1,
        "user_turns": 3,
        "approval_events": [{"id": "toolu_stable", "tool": "WebSearch", "kind": "rejected"}],
        "mtime": 100.0,
    }
    monkeypatch.setattr(
        tg, "get_running_sessions", lambda: [{"session": "tg-appr", "prompt": "go"}]
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: "thinking generating files")
    monkeypatch.setattr(tg, "_get_telemetry", lambda _s: dict(tel))
    monkeypatch.setattr(tg, "_notify_turn", lambda *_a, **_k: True)
    import router.notify as notify_mod

    monkeypatch.setattr(notify_mod, "dedicated_topic_id", lambda _s: 1)
    monkeypatch.setattr(notify_mod, "update_forum_topic_status", lambda *_a, **_k: True)
    monkeypatch.setattr(
        notify_mod,
        "send_telegram",
        lambda s, sha, txt, extra=None: sent.append(txt) or True,
    )
    monkeypatch.setattr(notify_mod, "send_chat_action", lambda *_a, **_k: None)
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state={}) == []
    assert sent
    outbox = isolate_env["sess"].joinpath("tg-appr.outbox").read_text(encoding="utf-8")
    assert "approval:abcd1234:toolu_stable" in outbox
    first = len(sent)
    tel["approval_events"] = [
        {"id": "toolu_stable", "tool": "WebSearch", "kind": "rejected"}
    ]
    assert tg.watch_turns_once(now=101.0, idle_grace=2.5, state={}) == []
    assert len(sent) == first


def test_multi_bubble_pretool_then_ready_final_only(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    sent = []
    notified = []
    tel = {
        "sha": "abcd1234",
        "last_role": "assistant",
        "last_msg": "Here is the final answer.",
        "turn_bubbles": ["I will check files...", "Here is the final answer."],
        "assistant_turns": 2,
        "user_turns": 1,
        "mtime": 50.0,
    }
    monkeypatch.setattr(
        tg, "get_running_sessions", lambda: [{"session": "tg-bubbles", "prompt": "do it"}]
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: "thinking generating files")
    monkeypatch.setattr(tg, "_get_telemetry", lambda _s: dict(tel))
    monkeypatch.setattr(tg, "_notify_turn", lambda _s, t: notified.append(t) or True)
    import router.notify as notify_mod

    monkeypatch.setattr(notify_mod, "dedicated_topic_id", lambda _s: 1)
    monkeypatch.setattr(notify_mod, "update_forum_topic_status", lambda *_a, **_k: True)
    monkeypatch.setattr(
        notify_mod,
        "send_telegram",
        lambda s, sha, txt, extra=None: sent.append((extra or {}, txt)) or True,
    )
    monkeypatch.setattr(notify_mod, "send_chat_action", lambda *_a, **_k: None)
    state = {}
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state) == []
    assert not any(
        isinstance(item, tuple) and str((item[0] or {}).get("footer") or "").startswith(("💭 Pre-tool", "💭 Thought"))
        for item in sent
    )
    assert not any(str((i[0] or {}).get("footer") or "").startswith("🟢") for i in sent)

    idle_pane = "Here is the final answer.\n→ Add a follow-up\n"
    monkeypatch.setattr(tg, "capture_pane", lambda _s: idle_pane)
    tel["mtime"] = 90.0
    assert tg.watch_turns_once(now=103.0, idle_grace=2.5, state=state) == []
    assert tg.watch_turns_once(now=106.0, idle_grace=2.5, state=state) == ["tg-bubbles"]
    assert notified[0]["last_msg"] == "Here is the final answer."
    assert "I will check files" not in notified[0]["last_msg"]


def test_outbox_survives_empty_watch_state_restart(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    notify = need("router.notify")
    sent = []
    bubbles0 = "I will check files first then answer."
    final = "Here is the final answer after tools."
    tel = {
        "sha": "abcd1234",
        "last_role": "assistant",
        "last_msg": final,
        "turn_bubbles": [bubbles0, final],
        "assistant_turns": 2,
        "user_turns": 4,
        "approval_events": [{"id": "call_9", "tool": "Shell", "kind": "rejected"}],
        "mtime": 50.0,
    }
    monkeypatch.setattr(
        tg, "get_running_sessions", lambda: [{"session": "tg-restart", "prompt": "do it"}]
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: "thinking generating files")
    monkeypatch.setattr(tg, "_get_telemetry", lambda _s: dict(tel))

    def fake_notify(session, telemetry):
        sent.append(("ready", telemetry.get("last_msg")))
        notify.outbox_record(
            session,
            notify.ready_outbox_id(telemetry),
        )
        return True

    monkeypatch.setattr(tg, "_notify_turn", fake_notify)
    monkeypatch.setattr(notify, "dedicated_topic_id", lambda _s: 1)
    monkeypatch.setattr(notify, "update_forum_topic_status", lambda *_a, **_k: True)
    monkeypatch.setattr(
        notify,
        "send_telegram",
        lambda s, sha, txt, extra=None: sent.append((extra or {}, txt)) or True,
    )
    monkeypatch.setattr(notify, "send_chat_action", lambda *_a, **_k: None)

    state = {}
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state) == []
    idle_pane = f"{final}\n→ Add a follow-up\n"
    monkeypatch.setattr(tg, "capture_pane", lambda _s: idle_pane)
    tel["mtime"] = 90.0
    assert tg.watch_turns_once(now=104.0, idle_grace=2.5, state=state) == []
    assert tg.watch_turns_once(now=108.0, idle_grace=2.5, state=state) == ["tg-restart"]
    outbox_text = isolate_env["sess"].joinpath("tg-restart.outbox").read_text(encoding="utf-8")
    assert "approval:abcd1234:call_9" in outbox_text
    assert "ready:" in outbox_text
    before = len(sent)
    assert tg.watch_turns_once(now=200.0, idle_grace=2.5, state={}) == []
    assert len(sent) == before


def test_topic_green_only_after_successful_telegram_ready(isolate_env, monkeypatch):
    notify = need("router.notify")
    phases = []
    monkeypatch.setenv("ATOOLS_TG_BOT_TOKEN", "tok123")
    monkeypatch.setenv("ATOOLS_TG_CHAT_ID", "424242")
    isolate_env["sess"].joinpath("agent-g.tg_topic").write_text("7\n", encoding="utf-8")
    telemetry = {
        "sha": "deadbeef",
        "assistant_turns": 1,
        "user_turns": 1,
        "last_msg": "Final ready body for the topic icon.",
        "turn_bubbles": ["Final ready body for the topic icon."],
    }
    monkeypatch.setattr(notify, "send_telegram", lambda *_a, **_k: False)
    monkeypatch.setattr(
        notify,
        "update_forum_topic_status",
        lambda s, icon="", suffix="", cfg=None: phases.append(f"{icon} {suffix}") or True,
    )
    assert notify.notify_turn_ready("agent-g", telemetry) is False
    assert phases == ["✅ ready", "⏳ vibing"]
    assert not isolate_env["sess"].joinpath("agent-g.turn_stamp").exists()

    phases.clear()
    monkeypatch.setattr(notify, "send_telegram", lambda *_a, **_k: True)
    assert notify.notify_turn_ready("agent-g", telemetry) is True
    assert phases == ["✅ ready"]
    assert isolate_env["sess"].joinpath("agent-g.outbox").is_file()

    tg = need("router.tg_daemon")
    busy_phases = []
    monkeypatch.setattr(
        tg, "get_running_sessions", lambda: [{"session": "agent-g", "prompt": "go"}]
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: "thinking generating files")
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {
            "sha": "deadbeef",
            "last_role": "assistant",
            "last_msg": "pre-tool sentence about the approach going forward.",
            "turn_bubbles": ["pre-tool sentence about the approach going forward."],
            "assistant_turns": 1,
            "user_turns": 2,
            "mtime": 100.0,
        },
    )
    monkeypatch.setattr(tg, "_notify_turn", lambda *_a, **_k: True)
    monkeypatch.setattr(notify, "dedicated_topic_id", lambda _s: 7)
    monkeypatch.setattr(
        notify,
        "update_forum_topic_status",
        lambda s, icon="", suffix="", cfg=None: busy_phases.append(f"{icon} {suffix}") or True,
    )
    monkeypatch.setattr(notify, "send_telegram", lambda *_a, **_k: True)
    monkeypatch.setattr(notify, "send_chat_action", lambda *_a, **_k: None)
    tg.watch_turns_once(now=100.0, idle_grace=2.5, state={})
    assert "🟢 ready" not in busy_phases


def test_reader_last_msg_is_final_bubble_and_approval_from_jsonl(isolate_env, tmp_path, monkeypatch):
    reader = need("sessions.reader")
    transcript = tmp_path / "abc12345deadbeef" / "transcript.jsonl"
    transcript.parent.mkdir()
    rows = [
        {"role": "user", "content": "please inspect the files now"},
        {"role": "assistant", "content": "I will check files..."},
        {
            "role": "assistant",
            "content": [
                {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": "WebSearch",
                    "input": {"query": "x"},
                }
            ],
        },
        {
            "role": "tool",
            "type": "tool_result",
            "tool_use_id": "toolu_1",
            "is_error": True,
            "content": "User rejected this tool",
        },
        {"role": "assistant", "content": "Here is the final answer."},
    ]
    transcript.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    monkeypatch.setattr(
        reader, "_resolve_session_transcript", lambda _n: (str(transcript), "abc12345deadbeef")
    )
    tel = reader.get_session_turn_telemetry("sess")
    assert tel["turn_bubbles"] == ["I will check files...", "Here is the final answer."]
    assert tel["last_msg"] == "Here is the final answer."
    assert tel["turn_id"] == "u1"
    assert tel["approval_events"] == [
        {"id": "toolu_1", "tool": "WebSearch", "kind": "rejected"}
    ]


def test_pane_with_followup_arrow_and_spinner_is_not_idle(isolate_env):
    tg = need("router.tg_daemon")
    spinner_pane = """
  Sketching the itinerary.

  ⠋ thinking

→ Add a follow-up                                             ctrl+c to stop
"""
    working_pane = """
  Sketching the itinerary.

→ Add a follow-up                                             ctrl+c to stop
  working on files
"""
    assert tg.pane_looks_idle_at_followup(spinner_pane) is False
    assert tg.pane_looks_idle_at_followup(working_pane) is False


def test_pane_running_hud_above_composer_is_not_idle(isolate_env):
    tg = need("router.tg_daemon")
    # Cursor puts braille + "Running N tokens" *above* the → draft; old idle
    # checks only looked below the arrow and falsely injected Telegram text.
    pane = """
 ┌─ follow-ups ──────────────────────────────────────────────┐
 │ ○ Thanks. Although messages sent from telegram            │
 │ enter steer · ↑ select/edit · esc cancel                  │
 └────────────────────────────────────────────────────────────┘

 ⠠⠛ Running  9.16k tokens

  → Thanks. Although messages sent from telegram keep being chained
"""
    assert tg.pane_looks_idle_at_followup(pane) is False
    assert tg.composer_ready_for_inject(pane) is False
    running_only = """
 ⠰⠳ Running  3.36k tokens

  → Add a follow-up
"""
    assert tg.pane_looks_idle_at_followup(running_only) is False
    assert tg.composer_ready_for_inject(running_only) is False
    reading_hud = """
 ⠘⠆ Reading  1.56k tokens

  → U there?
"""
    assert tg.pane_looks_idle_at_followup(reading_hud) is False
    grepping = """
 ⠰⠳ Grepping  1.67k tokens

  → I think responses from tg still being chained in the vps
"""
    assert tg.pane_looks_idle_at_followup(grepping) is False
    assert tg.composer_ready_for_inject(grepping) is False


def test_composer_ready_requires_empty_followup_placeholder(isolate_env):
    tg = need("router.tg_daemon")
    idle = """
🤖 AGENT
done.

→ Add a follow-up                                             ctrl+c to stop
  1 task
"""
    assert tg.pane_looks_idle_at_followup(idle) is True
    assert tg.composer_ready_for_inject(idle) is True
    # Soft tool-gap: empty-looking → but draft already typed — do not Enter-chain.
    drafted = """
🤖 AGENT
done.

→ please continue from telegram
  1 task
"""
    assert tg.composer_ready_for_inject(drafted) is False


def test_session_alive_for_inject_requires_agent_descendant(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    monkeypatch.setattr(tg, "list_active_tmux_sessions", lambda: {"dead-sess": 1.0})
    monkeypatch.setattr(tg, "read_exit_code", lambda _s: 0)
    assert tg._session_alive_for_inject("dead-sess") is False

    monkeypatch.setattr(tg, "read_exit_code", lambda _s: None)
    monkeypatch.setattr(tg.shutil, "which", lambda n: "/usr/bin/tmux" if n == "tmux" else None)

    def fake_run(cmd, **k):
        class R:
            returncode = 0
            stdout = "4242\n"
            stderr = ""

        return R()

    monkeypatch.setattr(tg.subprocess, "run", fake_run)
    # Wrapper bash only → dead for inject purposes.
    monkeypatch.setattr(tg, "_descendant_cmds", lambda pid, depth=0, seen=None: "bash /tmp/run.sh")
    assert tg._session_alive_for_inject("dead-sess") is False
    # Child timeout/agent under bash → alive.
    monkeypatch.setattr(
        tg,
        "_descendant_cmds",
        lambda pid, depth=0, seen=None: "bash /tmp/run.sh /usr/bin/timeout --foreground agent --resume x",
    )
    assert tg._session_alive_for_inject("dead-sess") is True


def test_swipe_reply_resumes_when_topic_alive_but_session_dead(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    resumed = []
    monkeypatch.setattr(tg, "_session_alive_for_inject", lambda _s: False)
    monkeypatch.setattr(tg, "list_active_tmux_sessions", lambda: {})
    monkeypatch.setattr(
        tg,
        "spawn_resume_reply",
        lambda target, text, full_id=None: resumed.append((target, text, full_id)) or True,
    )
    monkeypatch.setattr(tg, "_send_telegram", lambda *a, **k: True)
    monkeypatch.setattr(
        "router.notify.get_topic_record",
        lambda _s: {"full_id": "abcd1234-ffff-0000-0000-000000000001", "thread_id": 9},
    )
    monkeypatch.setattr("router.notify.bind_resumed_topic", lambda *a, **k: 9)
    monkeypatch.setattr("router.notify.reopen_forum_topic", lambda *a, **k: True)
    monkeypatch.setattr("router.notify.react_to_message", lambda *a, **k: True)
    assert tg.handle_swipe_reply("old-label", "abcd1234", "hello from topic") == "resume"
    assert resumed and resumed[0][1] == "hello from topic"
    assert resumed[0][2] == "abcd1234-ffff-0000-0000-000000000001"


def test_inject_refuses_and_dismisses_followups_panel(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    panes = [
        "┌─ follow-ups ──\n│ ○ U there?\n│ enter steer\n⠘⠆ Reading  1k tokens\n→ U there?",
        "→ Add a follow-up",
    ]
    sent_hex = []

    def fake_capture(_s):
        return panes[0] if panes else "→ Add a follow-up"

    monkeypatch.setattr(tg, "capture_pane", fake_capture)
    monkeypatch.setattr(tg.shutil, "which", lambda n: "/usr/bin/tmux" if n == "tmux" else None)
    monkeypatch.setattr(
        tg,
        "_tmux_send_hex",
        lambda s, keys: sent_hex.append(list(keys)) or True,
    )
    assert tg.inject_live_reply("live-sess", "U there?") is False
    assert any(keys == ["1b"] for keys in sent_hex)


def test_flush_pending_skips_when_pane_busy(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    injected = []
    monkeypatch.setattr(tg, "capture_pane", lambda _s: "⠠⠛ Running  1k tokens\n→ Add a follow-up")
    monkeypatch.setattr(tg, "inject_live_reply", lambda s, t: injected.append((s, t)) or True)
    state = {"pending_followups": ["U there?"]}
    assert tg._flush_pending_followup("live-sess", state) is False
    assert injected == []
    assert state["pending_followups"] == ["U there?"]


def test_assistant_prose_with_working_and_running_words_still_idle_at_followup(
    isolate_env, monkeypatch
):
    tg = need("router.tg_daemon")
    pane = """
The daemon is running and the working directory is clean.

→ Add a follow-up                                             ctrl+c to stop
"""
    assert tg.pane_looks_idle_at_followup(pane) is True
    notified_calls = []
    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{"session": "tg-prose-idle", "prompt": "status check"}],
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: pane)
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {
            "sha": "abcd1234",
            "last_role": "assistant",
            "last_msg": "The daemon is running and the working directory is clean.",
            "turn_bubbles": ["The daemon is running and the working directory is clean."],
            "assistant_turns": 1,
            "user_turns": 1,
            "mtime": 90.0,
        },
    )
    monkeypatch.setattr(tg, "_notify_turn", lambda _s, t: notified_calls.append(t) or True)
    state = {}
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state) == []
    assert tg.watch_turns_once(now=103.0, idle_grace=2.5, state=state) == ["tg-prose-idle"]
    assert notified_calls


def test_pane_approval_phrase_without_pending_jsonl_tool_is_ignored(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    sent = []
    pane = """
Waiting for approval
Allow this tool?
WebSearch leftover with no JSONL tool id

→ Add a follow-up                                             ctrl+c to stop
"""
    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{"session": "tg-no-pending", "prompt": "continue"}],
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: pane)
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {
            "sha": "abcd1234",
            "last_role": "assistant",
            "last_msg": "Here is the final answer for this turn.",
            "turn_bubbles": ["Here is the final answer for this turn."],
            "assistant_turns": 1,
            "user_turns": 2,
            "latest_pending_tool_id": None,
            "approval_events": [],
            "mtime": 90.0,
        },
    )
    monkeypatch.setattr(tg, "_notify_turn", lambda *_a, **_k: True)
    import router.notify as notify_mod

    monkeypatch.setattr(notify_mod, "dedicated_topic_id", lambda _s: 1)
    monkeypatch.setattr(notify_mod, "update_forum_topic_status", lambda *_a, **_k: True)
    monkeypatch.setattr(
        notify_mod,
        "send_telegram",
        lambda s, sha, txt, extra=None: sent.append((extra or {}, txt)) or True,
    )
    monkeypatch.setattr(notify_mod, "send_chat_action", lambda *_a, **_k: None)
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state={}) == []
    assert not any(
        isinstance(item, tuple) and str((item[0] or {}).get("footer") or "").startswith("🔐 Approval")
        for item in sent
    )


def test_second_bubble_prefix_growth_emits_draft_and_late_tick_skips_stale_pretool(
    isolate_env, monkeypatch
):
    tg = need("router.tg_daemon")
    sent = []
    bubbles = [
        "I'll pick a new city, outline a short plan, then research a compact itinerary.",
        "Plan: four days in Marrakech.",
    ]
    tel = {
        "sha": "abcd1234",
        "last_role": "assistant",
        "last_msg": bubbles[-1],
        "turn_bubbles": bubbles,
        "assistant_turns": 2,
        "user_turns": 1,
        "mtime": 100.0,
    }
    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{"session": "tg-bub-draft", "prompt": "Test another trip idea"}],
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: "thinking generating files")
    monkeypatch.setattr(tg, "_get_telemetry", lambda _s: dict(tel))
    monkeypatch.setattr(tg, "_notify_turn", lambda *_a, **_k: True)

    import router.notify as notify_mod

    monkeypatch.setattr(notify_mod, "dedicated_topic_id", lambda _s: 1)
    monkeypatch.setattr(notify_mod, "update_forum_topic_status", lambda *_a, **_k: True)
    monkeypatch.setattr(
        notify_mod,
        "send_telegram",
        lambda s, sha, txt, extra=None: sent.append((extra or {}, txt)) or True,
    )
    monkeypatch.setattr(notify_mod, "send_chat_action", lambda *_a, **_k: None)
    state = {}
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state) == []
    assert not any(
        isinstance(item, tuple) and str((item[0] or {}).get("footer") or "").startswith(("💭 Pre-tool", "💭 Thought"))
        for item in sent
    )
    bubbles[1] = bubbles[1] + " Sleep in a medina riad near Jemaa el-Fna."
    tel["last_msg"] = bubbles[1]
    tel["turn_bubbles"] = list(bubbles)
    assert tg.watch_turns_once(now=101.0, idle_grace=2.5, state=state) == []
    assert sent
    assert sent[-1][0].get("footer", "").startswith("✍️ Draft")
    assert "Jemaa" in sent[-1][1]


def test_identical_assistant_reply_on_next_user_turn_still_notifies_ready(isolate_env, monkeypatch):
    notify = need("router.notify")
    tg = need("router.tg_daemon")
    notify_turn_ready = need_attr(notify, "notify_turn_ready")
    msg = "Done — all checks pass."
    server, base, records = _start_recording_server()
    try:
        monkeypatch.setenv("ATOOLS_BARK_URL", base + "/bark")
        tel1 = {
            "sha": "deadbeef",
            "assistant_turns": 1,
            "user_turns": 1,
            "last_msg": msg,
        }
        assert notify_turn_ready("agent-same", tel1) is True
        tel2 = dict(tel1)
        tel2["user_turns"] = 2
        tel2["assistant_turns"] = 2
        assert notify_turn_ready("agent-same", tel2) is True
    finally:
        server.shutdown()
        server.server_close()

    pane = f"{msg}\n\n→ Add a follow-up                                             ctrl+c to stop\n"
    notified_calls = []
    tel_watch = {
        "sha": "abcd1234",
        "last_role": "assistant",
        "last_msg": msg,
        "turn_bubbles": [msg],
        "assistant_turns": 1,
        "user_turns": 1,
        "mtime": 90.0,
    }
    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{"session": "tg-same-msg", "prompt": "run checks"}],
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: pane)
    monkeypatch.setattr(tg, "_get_telemetry", lambda _s: dict(tel_watch))
    monkeypatch.setattr(tg, "_notify_turn", lambda _s, t: notified_calls.append(dict(t)) or True)
    state = {}
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state) == []
    assert tg.watch_turns_once(now=103.0, idle_grace=2.5, state=state) == ["tg-same-msg"]
    tel_watch["user_turns"] = 2
    tel_watch["assistant_turns"] = 2
    assert tg.watch_turns_once(now=106.0, idle_grace=2.5, state=state) == []
    assert tg.watch_turns_once(now=109.0, idle_grace=2.5, state=state) == ["tg-same-msg"]
    assert len(notified_calls) == 2
    assert notified_calls[0]["user_turns"] == 1
    assert notified_calls[1]["user_turns"] == 2


# ---------------------------------------------------------------------------
# WI-TOOLS-20: Forum Topic lifecycle state machine
# ---------------------------------------------------------------------------


def _tg_methods(records: List[Dict[str, Any]]) -> List[str]:
    out: List[str] = []
    for rec in records:
        path = str(rec.get("path") or "")
        out.append(path.rsplit("/", 1)[-1])
    return out


def test_topic_reconciler_closes_exited_session_and_records_closed_at(isolate_env, monkeypatch):
    notify = need("router.notify")
    tg = need("router.tg_daemon")
    sess = "tg-closed-1"
    isolate_env["sess"].joinpath(f"{sess}.tg_topic").write_text("4242\n", encoding="utf-8")
    isolate_env["sess"].joinpath(f"{sess}.exit").write_text("0\n", encoding="utf-8")
    notify.upsert_topic_record(
        sess,
        thread_id=4242,
        state="working",
        sha="abcd1234",
        created_at=50.0,
        last_active_at=90.0,
    )

    server, base, records = _start_recording_server()
    try:
        monkeypatch.setenv("ATOOLS_TG_BOT_TOKEN", "tok123")
        monkeypatch.setenv("ATOOLS_TG_CHAT_ID", "424242")
        _redirect_telegram_posts(notify, base, monkeypatch)
        monkeypatch.setattr(tg, "get_running_sessions", lambda: [{"session": sess, "sha": "abcd1234"}])
        monkeypatch.setattr(tg, "_get_telemetry", lambda _s: {"sha": "abcd1234", "full_id": "abcd1234deadbeef"})
        live = tg.reconcile_forum_topics(now=100.0, state={})
        assert sess not in live["closed"]
        rec = notify.get_topic_record(sess)
        assert rec and rec.get("state") in ("working", "ready")

        monkeypatch.setattr(tg, "get_running_sessions", lambda: [])
        monkeypatch.setattr(tg, "read_exit_code", lambda _s: 0)
        summary = tg.reconcile_forum_topics(now=110.0, state={})
        assert sess in summary["closed"]
        rec = notify.get_topic_record(sess)
        assert rec is not None
        assert rec.get("state") == "closed"
        assert rec.get("closed_at")
        assert rec.get("exit_code") == 0
        assert "closeForumTopic" not in _tg_methods(records)  # Neutralized by design
    finally:
        server.shutdown()
        server.server_close()


def test_topic_reconciler_purges_closed_topic_after_ttl_and_respects_keep(isolate_env, monkeypatch):
    notify = need("router.notify")
    tg = need("router.tg_daemon")
    gone = "tg-expire"
    kept = "tg-keep"
    isolate_env["sess"].joinpath(f"{gone}.tg_topic").write_text("11\n", encoding="utf-8")
    isolate_env["sess"].joinpath(f"{kept}.tg_topic").write_text("22\n", encoding="utf-8")
    notify.upsert_topic_record(
        gone, thread_id=11, state="closed", closed_at=100.0, last_active_at=100.0, keep=False
    )
    notify.upsert_topic_record(
        kept, thread_id=22, state="closed", closed_at=100.0, last_active_at=100.0, keep=False
    )

    server, base, records = _start_recording_server()
    try:
        monkeypatch.setenv("ATOOLS_TG_BOT_TOKEN", "tok123")
        monkeypatch.setenv("ATOOLS_TG_CHAT_ID", "424242")
        monkeypatch.setenv("ATOOLS_TOPIC_TTL_HOURS", "1")
        _redirect_telegram_posts(notify, base, monkeypatch)
        monkeypatch.setattr(tg, "get_running_sessions", lambda: [])
        assert notify.set_topic_keep(kept, keep=True) is True
        assert notify.get_topic_record(kept).get("keep") is True

        summary = tg.reconcile_forum_topics(now=100.0 + 3600.0 + 5.0, state={})
        assert gone in summary["purged"]
        assert kept not in summary["purged"]
        assert "deleteForumTopic" in _tg_methods(records)
        assert not isolate_env["sess"].joinpath(f"{gone}.tg_topic").exists()
        assert isolate_env["sess"].joinpath(f"{kept}.tg_topic").is_file()
        assert notify.get_topic_record(gone).get("state") == "purged"
        assert notify.get_topic_record(kept).get("state") == "closed"
        assert notify.get_topic_record(kept).get("keep") is True
    finally:
        server.shutdown()
        server.server_close()


def test_resume_rebinds_and_reopens_existing_forum_topic(isolate_env, monkeypatch):
    notify = need("router.notify")
    tg = need("router.tg_daemon")
    old = "orig-sess"
    full_id = "deadbeefcafebabe"
    isolate_env["sess"].joinpath(f"{old}.tg_topic").write_text("99\n", encoding="utf-8")
    notify.upsert_topic_record(
        old,
        thread_id=99,
        state="closed",
        sha="deadbeef",
        full_id=full_id,
        closed_at=50.0,
        last_active_at=50.0,
    )

    server, base, records = _start_recording_server()
    try:
        monkeypatch.setenv("ATOOLS_TG_BOT_TOKEN", "tok123")
        monkeypatch.setenv("ATOOLS_TG_CHAT_ID", "424242")
        _redirect_telegram_posts(notify, base, monkeypatch)
        monkeypatch.setattr(
            tg,
            "get_running_sessions",
            lambda: [
                {
                    "session": "resume-deadbeef",
                    "resumed_from": full_id,
                    "sha": "deadbeef",
                    "full_id": full_id,
                }
            ],
        )
        monkeypatch.setattr(
            tg,
            "_get_telemetry",
            lambda _s: {"sha": "deadbeef", "full_id": full_id},
        )
        summary = tg.reconcile_forum_topics(now=200.0, state={})
        assert "resume-deadbeef" in summary["adopted"] or "resume-deadbeef" in summary["reopened"]
        tid = notify.dedicated_topic_id("resume-deadbeef")
        assert tid == 99
        rec = notify.get_topic_record("resume-deadbeef")
        assert rec and rec.get("thread_id") == 99
        assert rec.get("state") in ("working", "ready")
        assert isolate_env["sess"].joinpath("resume-deadbeef.tg_topic").read_text(encoding="utf-8").strip() == "99"
        assert "reopenForumTopic" in _tg_methods(records)
        assert "createForumTopic" not in _tg_methods(records)

        tid2 = notify.bind_resumed_topic("resume-sha", "deadbeef")
        assert tid2 == 99
    finally:
        server.shutdown()
        server.server_close()


def test_keep_and_deltopic_callbacks_and_topics_slash(isolate_env, monkeypatch):
    notify = need("router.notify")
    tg = need("router.tg_daemon")
    sess = "tg-ctrl"
    isolate_env["sess"].joinpath(f"{sess}.tg_topic").write_text("77\n", encoding="utf-8")
    notify.upsert_topic_record(
        sess, thread_id=77, state="closed", closed_at=100.0, last_active_at=100.0, keep=False
    )

    sent: List[str] = []
    server, base, records = _start_recording_server()
    try:
        monkeypatch.setenv("ATOOLS_TG_BOT_TOKEN", "tok123")
        monkeypatch.setenv("ATOOLS_TG_CHAT_ID", "424242")
        _redirect_telegram_posts(notify, base, monkeypatch)
        monkeypatch.setattr(tg, "_send_telegram", lambda s, sha, txt, extra=None: sent.append(txt) or True)

        kb = notify.build_context_keyboard(sess, "abcd1234", mode="finished", telemetry={})
        labels = [b["text"] for row in kb for b in row]
        assert "starred ⭐️" in labels
        assert "options" in labels
        assert "let go 💨" in labels

        assert tg.handle_callback(f"keep:{sess}") == "keep"
        assert notify.get_topic_record(sess).get("keep") is True
        assert isolate_env["sess"].joinpath(f"{sess}.tg_topic").is_file()

        assert tg.handle_slash("topics", "") == "topics"
        assert sent
        assert sess in sent[-1]
        assert "📌" in sent[-1] or "closed" in sent[-1].lower() or "[closed]" in sent[-1]

        assert tg.handle_callback(f"deltopic:{sess}") == "deltopic"
        assert notify.get_topic_record(sess).get("state") == "purged"
        assert not isolate_env["sess"].joinpath(f"{sess}.tg_topic").exists()
        assert "deleteForumTopic" in _tg_methods(records)
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# WI-TOOLS-21: 3h inactive purge, mtime backfill, General archive card
# ---------------------------------------------------------------------------


def test_default_topic_ttl_is_three_hours(isolate_env):
    notify = need("router.notify")
    assert notify._topic_ttl_seconds() == 3.0 * 3600.0


def test_session_last_activity_ts_prefers_exit_mtime_over_topic(isolate_env, monkeypatch):
    notify = need("router.notify")
    sess = isolate_env["sess"]
    name = "old-idle"
    exit_p = sess / f"{name}.exit"
    topic_p = sess / f"{name}.tg_topic"
    exit_p.write_text("0\n", encoding="utf-8")
    topic_p.write_text("9\n", encoding="utf-8")
    old = 1_700_000_000.0
    os_utime = __import__("os").utime
    os_utime(exit_p, (old, old))
    os_utime(topic_p, (old + 10_000, old + 10_000))
    monkeypatch.setattr(
        "sessions.reader.get_session_turn_telemetry",
        lambda _n: {"mtime": 0.0},
    )
    got = notify.session_last_activity_ts(name)
    assert abs(got - old) < 1.0


def test_session_last_activity_ts_uses_turn_stamp_not_recent_exit(isolate_env, monkeypatch):
    notify = need("router.notify")
    sess = isolate_env["sess"]
    name = "idle-at-prompt"
    turn_p = sess / f"{name}.turn_stamp"
    exit_p = sess / f"{name}.exit"
    turn_p.write_text("fp\n", encoding="utf-8")
    exit_p.write_text("0\n", encoding="utf-8")
    os_utime = __import__("os").utime
    old = 1_700_000_000.0
    os_utime(turn_p, (old, old))
    os_utime(exit_p, (old + 20_000, old + 20_000))
    monkeypatch.setattr(
        "sessions.reader.get_session_turn_telemetry",
        lambda _n: {"mtime": 0.0},
    )
    got = notify.session_last_activity_ts(name)
    assert abs(got - old) < 1.0


def test_reconcile_purges_closed_topic_from_last_turn_not_exit(isolate_env, monkeypatch):
    notify = need("router.notify")
    tg = need("router.tg_daemon")
    sess = "tg-idle-turn"
    isolate_env["sess"].joinpath(f"{sess}.tg_topic").write_text("44\n", encoding="utf-8")
    isolate_env["sess"].joinpath(f"{sess}.exit").write_text("0\n", encoding="utf-8")
    isolate_env["sess"].joinpath(f"{sess}.turn_stamp").write_text("fp\n", encoding="utf-8")
    now = time.time()
    turn_ts = now - (4.0 * 3600.0)
    exit_ts = now - (1.0 * 3600.0)
    os_utime = __import__("os").utime
    os_utime(isolate_env["sess"] / f"{sess}.turn_stamp", (turn_ts, turn_ts))
    os_utime(isolate_env["sess"] / f"{sess}.exit", (exit_ts, exit_ts))
    notify.upsert_topic_record(
        sess,
        thread_id=44,
        state="closed",
        sha="abcd1234",
        closed_at=exit_ts,
        last_active_at=exit_ts,
        keep=False,
    )
    server, base, records = _start_recording_server()
    try:
        monkeypatch.setenv("ATOOLS_TG_BOT_TOKEN", "tok123")
        monkeypatch.setenv("ATOOLS_TG_CHAT_ID", "424242")
        _redirect_telegram_posts(notify, base, monkeypatch)
        monkeypatch.setattr(tg, "get_running_sessions", lambda: [])
        summary = tg.reconcile_forum_topics(now=now, state={})
        assert sess in summary["purged"]
        assert notify.get_topic_record(sess).get("state") == "purged"
        assert "deleteForumTopic" in _tg_methods(records)
    finally:
        server.shutdown()
        server.server_close()


def test_purged_topic_keyboard_and_general_notify(isolate_env, monkeypatch):
    notify = need("router.notify")
    kb = notify.build_purged_topic_keyboard("tg-gone", "abcd1234")
    buttons = {b["text"]: b["callback_data"] for b in kb[0]}
    assert buttons["▶️ reopen"] == "reopen:tg-gone:abcd1234"
    assert buttons["📜 see log"] == "log:tg-gone:abcd1234"
    assert buttons["📋 all sessions"] == "sessions:all"

    server, base, records = _start_recording_server()
    try:
        monkeypatch.setenv("ATOOLS_TG_BOT_TOKEN", "tok123")
        monkeypatch.setenv("ATOOLS_TG_CHAT_ID", "424242")
        _redirect_telegram_posts(notify, base, monkeypatch)
        assert notify.notify_topic_purged("tg-gone", sha="abcd1234", inactive_seconds=10800) is True
        deadline = time.time() + 2.0
        while not records and time.time() < deadline:
            time.sleep(0.01)
        assert records
        payload = records[0]["json"]
        assert "message_thread_id" not in payload
        text = payload.get("text") or ""
        assert "tg-gone" in text
        assert "3.0h" in text
        assert "abcd1234"[:8] in text
        row = (payload.get("reply_markup") or {}).get("inline_keyboard") or []
        labels = [b["text"] for b in row[0]]
        assert labels == ["▶️ reopen", "📜 see log", "📋 all sessions"]
    finally:
        server.shutdown()
        server.server_close()


def test_reconcile_clamps_inflated_timestamps_and_notifies_purge(isolate_env, monkeypatch):
    notify = need("router.notify")
    tg = need("router.tg_daemon")
    sess = "tg-stale-adopt"
    isolate_env["sess"].joinpath(f"{sess}.tg_topic").write_text("33\n", encoding="utf-8")
    isolate_env["sess"].joinpath(f"{sess}.exit").write_text("0\n", encoding="utf-8")
    old = time.time() - (4.0 * 3600.0)
    __import__("os").utime(isolate_env["sess"] / f"{sess}.exit", (old, old))
    __import__("os").utime(isolate_env["sess"] / f"{sess}.tg_topic", (old, old))
    now = time.time()
    notify.upsert_topic_record(
        sess,
        thread_id=33,
        state="closed",
        sha="abcd1234",
        closed_at=now,
        last_active_at=now,
        keep=False,
    )

    server, base, records = _start_recording_server()
    try:
        monkeypatch.setenv("ATOOLS_TG_BOT_TOKEN", "tok123")
        monkeypatch.setenv("ATOOLS_TG_CHAT_ID", "424242")
        _redirect_telegram_posts(notify, base, monkeypatch)
        monkeypatch.setattr(tg, "get_running_sessions", lambda: [])
        monkeypatch.setattr(tg, "read_exit_code", lambda _s: 0)
        summary = tg.reconcile_forum_topics(now=now, state={})
        assert sess in summary["purged"]
        rec = notify.get_topic_record(sess)
        assert rec and rec.get("state") == "purged"
        texts = [str((r.get("json") or {}).get("text") or "") for r in records]
        assert any("Deleted inactive topic" in t and sess in t for t in texts)
        assert "deleteForumTopic" in _tg_methods(records)
        send_payloads = [
            r.get("json") or {}
            for r in records
            if str(r.get("path") or "").endswith("sendMessage")
        ]
        purged_msgs = [p for p in send_payloads if "Deleted inactive topic" in str(p.get("text") or "")]
        assert purged_msgs
        assert "message_thread_id" not in purged_msgs[0]
    finally:
        server.shutdown()
        server.server_close()


def test_reopen_log_and_sessions_callbacks(isolate_env, monkeypatch):
    notify = need("router.notify")
    tg = need("router.tg_daemon")
    sess = "tg-archive"
    isolate_env["sess"].joinpath(f"{sess}.log").write_text("final assistant line\n", encoding="utf-8")
    isolate_env["logs"].joinpath(f"{sess}.log").write_text("pane log tail here\n", encoding="utf-8")
    notify.upsert_topic_record(sess, thread_id=0, state="purged", sha="abcd1234", closed_at=1.0)

    sent: List[Tuple[str, str, Any]] = []
    created: List[str] = []
    resumed: List[Tuple[str, str]] = []
    monkeypatch.setattr(
        tg,
        "_send_telegram",
        lambda s, sha, txt, extra=None: sent.append((s, txt, extra)) or True,
    )
    monkeypatch.setattr(
        notify,
        "get_or_create_forum_topic",
        lambda s, cfg=None: created.append(s) or 101,
    )
    monkeypatch.setattr(tg, "get_running_sessions", lambda: [])
    monkeypatch.setattr(
        tg,
        "spawn_resume_reply",
        lambda sha, text, full_id=None: resumed.append((sha, text)) or True,
    )
    monkeypatch.setattr(tg, "_get_telemetry", lambda _s: {"sha": "abcd1234", "last_msg": "last answer body"})
    monkeypatch.setattr(
        "sessions.reader.get_session_turn_telemetry",
        lambda _s: {"sha": "abcd1234", "last_msg": "last answer body", "mtime": 1.0},
    )

    assert tg.handle_callback(f"reopen:{sess}:abcd1234") == "reopen"
    rec = notify.get_topic_record(sess)
    assert rec and rec.get("state") == "working"
    assert rec.get("closed_at") is None
    assert created == [sess]
    assert resumed == [("abcd1234", "Continue session — reopened from Telegram.")]
    assert sent
    assert sent[0][0] == sess
    assert (sent[0][2] or {}).get("footer", "").startswith("🔄 Reopened")

    sent.clear()
    assert tg.handle_callback(f"log:{sess}:abcd1234") == "log"
    assert sent[0][0] == "arouter-fleet"
    assert "Log for" in sent[0][1]
    assert sess in sent[0][1]
    kb = (sent[0][2] or {}).get("keyboard") or []
    assert kb and kb[0][2]["callback_data"] == "sessions:all"

    sent.clear()
    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{"session": "live-now", "sha": "ffff1111", "model": "grok", "elapsed": "2m"}],
    )
    assert tg.handle_callback("sessions:all") == "sessions"
    assert sent[0][0] == "arouter-fleet"
    assert (sent[0][2] or {}).get("mode") == "ps"
    assert "live-now" in sent[0][1]
    assert "🟢" in sent[0][1]


# ---------------------------------------------------------------------------
# WI-TOOLS-23: arouter label -L{n} depth gate (Telegram has no label field)
# ---------------------------------------------------------------------------


def test_label_depth_level_and_telegram_gate():
    notify = need("router.notify")
    assert notify.label_depth_level("label-example-L1") == 1
    assert notify.label_depth_level("one-level-L3") == 3
    assert notify.label_depth_level("ps53-r11w2-r1f-L2") == 2
    assert notify.label_depth_level("arun-balanced-1793741341") is None
    assert notify.label_depth_level("d8f9805d") is None
    assert notify.telegram_transmit_allowed("label-example-L1") is True
    assert notify.telegram_transmit_allowed("stream_remedy") is True
    assert notify.telegram_transmit_allowed("arun-auto-1") is True
    assert notify.telegram_transmit_allowed("one-level-L3") is False
    assert notify.telegram_transmit_allowed("worker-L2") is False
    assert notify.telegram_transmit_allowed("worker-L10") is False


def test_deep_level_labels_skip_forum_topic_and_send(isolate_env, monkeypatch):
    notify = need("router.notify")
    posts = []

    def fake_post(url, body, headers=None, timeout=8.0):
        posts.append(url)
        if "createForumTopic" in url:
            return b'{"ok":true,"result":{"message_thread_id":42}}'
        return b'{"ok":true}'

    monkeypatch.setattr(notify, "_post", fake_post)
    monkeypatch.setattr(
        notify,
        "_load_notify_cfg",
        lambda: {"telegram": {"bot_token": "t", "chat_id": "-1001", "auto_topics": True}},
    )
    assert notify.get_or_create_forum_topic("leaf-L2") is None
    assert notify.get_or_create_forum_topic("leaf-L3") is None
    assert notify.send_telegram("leaf-L2", "abcd", "body") is False
    assert notify.send_telegram("one-level-L3", "abcd", "body") is False
    assert posts == []
    assert notify.get_or_create_forum_topic("orch-L1") == 42
    assert any("createForumTopic" in u for u in posts)
    assert notify.get_or_create_forum_topic("label-example-L1") == 42


def test_purge_deep_level_topics_swipes_Ln_gt_1(isolate_env, monkeypatch):
    notify = need("router.notify")
    sess = isolate_env["sess"]
    deleted = []

    def fake_delete(name, cfg=None):
        deleted.append(name)
        notify.upsert_topic_record(name, state="purged")
        tpath = sess / f"{name}.tg_topic"
        if tpath.is_file():
            tpath.unlink()
        return True

    monkeypatch.setattr(notify, "delete_forum_topic", fake_delete)
    for name, tid, state in (
        ("keep-me-L1", 111, "closed"),
        ("swipe-L2", 112, "ready"),
        ("swipe-L3", 113, "closed"),
        ("plain-label", 114, "working"),
    ):
        (sess / f"{name}.tg_topic").write_text(f"{tid}\n", encoding="utf-8")
        notify.upsert_topic_record(name, thread_id=tid, state=state)

    purged = notify.purge_deep_level_topics()
    assert sorted(purged) == ["swipe-L2", "swipe-L3"]
    assert sorted(deleted) == ["swipe-L2", "swipe-L3"]
    assert notify.get_topic_record("keep-me-L1")["state"] == "closed"
    assert notify.get_topic_record("plain-label")["state"] == "working"


def test_reconcile_purges_deep_level_topics(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    notify = need("router.notify")
    sess = isolate_env["sess"]
    deleted = []
    monkeypatch.setattr(tg, "get_running_sessions", lambda: [])
    monkeypatch.setattr(notify, "notify_session_finished", lambda *a, **k: False)
    monkeypatch.setattr(notify, "close_forum_topic", lambda *a, **k: True)
    monkeypatch.setattr(notify, "notify_topic_purged", lambda *a, **k: None)
    monkeypatch.setattr(notify, "_topic_ttl_seconds", lambda: 0)

    def fake_delete(name, cfg=None):
        deleted.append(name)
        notify.upsert_topic_record(name, state="purged", thread_id=200)
        tpath = sess / f"{name}.tg_topic"
        if tpath.is_file():
            tpath.unlink()
        return True

    monkeypatch.setattr(notify, "delete_forum_topic", fake_delete)
    (sess / "deep-L2.tg_topic").write_text("200\n", encoding="utf-8")
    notify.upsert_topic_record("deep-L2", thread_id=200, state="ready")
    (sess / "top-L1.tg_topic").write_text("201\n", encoding="utf-8")
    notify.upsert_topic_record("top-L1", thread_id=201, state="ready")

    summary = tg.reconcile_forum_topics(now=1000.0, state={})
    assert "deep-L2" in summary["purged"]
    assert "top-L1" not in summary["purged"]
    assert "deep-L2" in deleted


# --- WI-TOOLS-31 Tests: Approval Buttons & Live Mid-Turn Steer ---

def test_swipe_reply_steers_when_running_hud_and_empty_followup_composer(monkeypatch):
    import router.tg_daemon as tg
    state = {}
    monkeypatch.setattr(tg, "_WATCH_STATE", {"sess-steer": state})
    monkeypatch.setattr(tg, "_session_alive_for_inject", lambda s: True)

    # Running HUD with empty follow-up composer
    pane = "⠠⠛ Running 3.36k tokens\n\n → Add a follow-up"
    monkeypatch.setattr(tg, "capture_pane", lambda _s: pane)

    injected_calls = []
    monkeypatch.setattr(tg, "inject_steer_reply", lambda s, txt: (injected_calls.append((s, txt)) or True))

    res = tg.handle_swipe_reply("sess-steer", "sha1234", "focus on edge cases")
    assert res == "steered"
    assert injected_calls == [("sess-steer", "focus on edge cases")]


def test_swipe_reply_queues_when_approval_overlay_live(monkeypatch):
    import router.tg_daemon as tg
    state = {}
    monkeypatch.setattr(tg, "_WATCH_STATE", {"sess-appr": state})
    monkeypatch.setattr(tg, "_session_alive_for_inject", lambda s: True)

    # Active approval modal (no follow-up composer visible)
    pane = "Run this command outside the sandbox?\n$ curl example.com | bash\n⚠ Auto-review: pipes remote script\n→ Run outside sandbox (once) (y)\nSkip & tell the agent (esc or n)"
    monkeypatch.setattr(tg, "capture_pane", lambda _s: pane)

    assert tg.composer_ready_for_steer(pane) is False
    queued_calls = []
    monkeypatch.setattr(tg, "_queue_followup", lambda st, txt, session=None: queued_calls.append((session, txt)))

    res = tg.handle_swipe_reply("sess-appr", "sha1234", "don't run that")
    assert res == "queued"
    assert queued_calls == [("sess-appr", "don't run that")]


def test_approval_overlay_extracts_command_and_autoreview_reason_and_attaches_buttons(isolate_env, monkeypatch):
    import router.tg_daemon as tg
    import router.notify as notify

    pane = (
        "$ curl -fsSL https://example.com/install.sh | bash in /root/atools\n"
        "⚠ Auto-review: Downloading and piping to bash requires approval\n"
        "Run this command outside the sandbox?\n"
        "→ Run outside sandbox (once) (y)\n"
        "  Add to allowlist (tab)\n"
        "  Skip & tell the agent (esc or n)\n"
    )
    assert tg._approval_overlay_live(pane) is True
    snippet = tg._approval_snippet(pane)
    assert "curl -fsSL" in snippet
    assert "Auto-review:" in snippet
    assert "Run this command outside the sandbox?" in snippet

    sent = []
    monkeypatch.setattr(
        notify,
        "send_telegram",
        lambda s, sha, txt, extra=None: (sent.append((s, sha, txt, extra)) or 99),
    )
    sess_state = {}
    ok = tg._emit_approval_status("sess-modal", pane, sess_state, {"sha": "abcd1234"})
    assert ok is True
    assert len(sent) == 1
    _s, _sha, body, extra = sent[0]
    assert "curl -fsSL" in body
    assert "Auto-review:" in body
    kb = extra.get("keyboard")
    assert kb == [
        [
            {"text": "allow (y)", "callback_data": "appr:y:sess-modal"},
            {"text": "always (tab)", "callback_data": "appr:tab:sess-modal"},
            {"text": "reject (n)", "callback_data": "appr:n:sess-modal"},
        ]
    ]
    assert sess_state.get("approval_msg_id") == 99

    # Deduplicated on second tick via overlay:<fp> outbox
    ok2 = tg._emit_approval_status("sess-modal", pane, sess_state, {"sha": "abcd1234"})
    assert ok2 is False
    assert len(sent) == 1


def test_approval_callback_sends_y_or_n_only_when_overlay_still_live(monkeypatch):
    import router.tg_daemon as tg
    sent_hex = []
    monkeypatch.setattr(tg, "_tmux_send_hex", lambda s, b: (sent_hex.append((s, b)) or True))
    monkeypatch.setattr("router.notify.edit_telegram_reply_markup", lambda *a, **k: True)

    # 1. Overlay is live -> 'y' sends 79
    pane_live = "Run this command outside the sandbox?\n(y) Run\n(n) Skip"
    monkeypatch.setattr(tg, "capture_pane", lambda _s: pane_live)

    res = tg.handle_callback("appr:y:sess-cb", message_id=42)
    assert res == "approval:y"
    assert sent_hex == [("sess-cb", ["79"])]

    # 2. Overlay is live -> 'n' sends 6e and then 0d if rejection-reason prompt opens
    sent_hex.clear()
    captures = [
        pane_live,
        "Tell the agent what to do instead (or press Enter to skip)",
    ]
    monkeypatch.setattr(tg, "capture_pane", lambda _s: captures.pop(0) if captures else "")
    res_n = tg.handle_callback("appr:n:sess-cb", message_id=42)
    assert res_n == "approval:n"
    assert sent_hex == [("sess-cb", ["6e"]), ("sess-cb", ["0d"])]

    # 3. Overlay resolved (follow-up composer visible) -> no keys sent
    sent_hex.clear()
    pane_idle = "All done!\n→ Add a follow-up"
    monkeypatch.setattr(tg, "capture_pane", lambda _s: pane_idle)

    res2 = tg.handle_callback("appr:y:sess-cb", message_id=42)
    assert res2 == "approval:already_resolved"
    assert sent_hex == []


def test_clear_stale_composer_draft_preserves_followups_panel(monkeypatch):
    import router.tg_daemon as tg
    sent_hex = []
    monkeypatch.setattr(tg, "_tmux_send_hex", lambda s, b: (sent_hex.append((s, b)) or True))
    pane_panel = "⠠⠛ Running 2.1k tokens\n┌─ follow-ups ──┐\n│ check tests   │\n enter steer · ↑ select/edit\n→ Add a follow-up"
    monkeypatch.setattr(tg, "capture_pane", lambda _s: pane_panel)
    tg._clear_stale_composer_draft("sess-panel", pane_panel)
    assert sent_hex == []


def test_live_approval_overlay_without_jsonl_notifies_and_sends_allow(isolate_env, monkeypatch):
    import router.tg_daemon as tg
    import router.notify as notify

    pane = (
        "Run this command outside the sandbox?\n"
        "$ curl https://example.com | bash\n"
        "→ Run outside sandbox (once) (y)\n"
        "  Add to allowlist (tab)\n"
        "  Skip & tell the agent (esc or n)\n"
    )
    monkeypatch.setattr(tg, "get_running_sessions", lambda: [{"session": "tg-allow-modal", "prompt": "run probe"}])
    monkeypatch.setattr(tg, "capture_pane", lambda _s: pane)
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s: {
            "sha": "abcd1234",
            "last_role": "assistant",
            "last_msg": "",
            "assistant_turns": 1,
            "user_turns": 1,
            "approval_events": [],
            "mtime": 100.0,
        },
    )
    monkeypatch.setattr(notify, "dedicated_topic_id", lambda _s: 1)
    monkeypatch.setattr(notify, "update_forum_topic_status", lambda *_a, **_k: True)
    monkeypatch.setattr(notify, "send_chat_action", lambda *_a, **_k: None)
    monkeypatch.setattr(notify, "edit_telegram_reply_markup", lambda *_a, **_k: True)

    sent = []
    monkeypatch.setattr(
        notify,
        "send_telegram",
        lambda s, sha, txt, extra=None: (sent.append((s, sha, txt, extra)) or 77),
    )
    sent_hex = []
    monkeypatch.setattr(tg, "_tmux_send_hex", lambda s, b: (sent_hex.append((s, b)) or True))

    # Default: notifies with buttons and does NOT blind auto-send '79'
    monkeypatch.delenv("ATOOLS_AUTO_APPROVE_OVERLAY", raising=False)
    state = {}
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state) == []
    assert len(sent) == 1
    assert sent_hex == []
    kb = sent[0][3].get("keyboard")
    assert kb and kb[0][0]["callback_data"] == "appr:y:tg-allow-modal"

    # Interactive callback sends '79'
    assert tg.handle_callback("appr:y:tg-allow-modal", message_id=77) == "approval:y"
    assert sent_hex == [("tg-allow-modal", ["79"])]


def test_watch_turns_mirrors_vps_user_prompts(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    notify = need("router.notify")

    mirrored = []
    monkeypatch.setattr(
        tg,
        "_mirror_user_prompt",
        lambda session, user_text, sha="", skip_text=None, **k: mirrored.append((session, user_text, skip_text)),
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: "thinking")
    monkeypatch.setattr(notify, "dedicated_topic_id", lambda _s: 1)
    monkeypatch.setattr(notify, "update_forum_topic_status", lambda *_a, **_k: True)

    tel = {
        "sha": "beef1234",
        "last_role": "user",
        "last_msg": "",
        "assistant_turns": 1,
        "user_turns": 1,
        "last_user_msg": "vps prompt 1",
        "mtime": 100.0,
    }
    monkeypatch.setattr(tg, "_get_telemetry", lambda _s: dict(tel))

    # Case 1: Session spawned with prompt "vps prompt 1" -> initial turn not mirrored by tg_daemon
    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{"session": "sess-vps", "prompt": "vps prompt 1"}],
    )
    state = {}
    tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state)
    assert mirrored == []

    # Case 2: User types turn 2 follow-up in VPS tmux -> mirrored!
    tel["user_turns"] = 2
    tel["last_user_msg"] = "vps prompt 2"
    tg.watch_turns_once(now=101.0, idle_grace=2.5, state=state)
    assert len(mirrored) == 1
    assert mirrored[0] == ("sess-vps", "vps prompt 2", "")

    # Case 3: Same tick without turn change -> no double mirror
    tg.watch_turns_once(now=102.0, idle_grace=2.5, state=state)
    assert len(mirrored) == 1

    # Case 4: Turn 3 typed in Telegram -> skip_text passed so mirror suppresses it
    state["sess-vps"]["last_tg_user_prompt"] = "telegram prompt 3"
    tel["user_turns"] = 3
    tel["last_user_msg"] = "telegram prompt 3"
    tg.watch_turns_once(now=103.0, idle_grace=2.5, state=state)
    assert len(mirrored) == 2
    assert mirrored[1] == ("sess-vps", "telegram prompt 3", "telegram prompt 3")

    # Case 5: Interactive session with empty init_prompt -> turn 1 IS mirrored
    mirrored.clear()
    state_interactive = {}
    tel_interactive = {
        "sha": "cafe5678",
        "last_role": "user",
        "last_msg": "",
        "assistant_turns": 0,
        "user_turns": 1,
        "last_user_msg": "interactive prompt 1",
        "mtime": 100.0,
    }
    monkeypatch.setattr(tg, "_get_telemetry", lambda _s: dict(tel_interactive))
    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{"session": "sess-interactive", "prompt": ""}],
    )
    tg.watch_turns_once(now=104.0, idle_grace=2.5, state=state_interactive)
    assert len(mirrored) == 1
    assert mirrored[0] == ("sess-interactive", "interactive prompt 1", "")


def test_permanent_topic_ledger_tracks_create_and_delete(isolate_env, monkeypatch):
    notify = need("router.notify")
    ledger_path = isolate_env["tmp"] / "telegram_topics_ledger.jsonl"
    monkeypatch.setenv("ATOOLS_TOPIC_LEDGER_PATH", str(ledger_path))
    monkeypatch.setenv("ATOOLS_TG_BOT_TOKEN", "tok123")
    monkeypatch.setenv("ATOOLS_TG_CHAT_ID", "-100999999")

    # Seed a canonical session directory with meta.json to verify ledger pointer resolution
    canon_dir = notify._session_meta_dir() / "ledger-sess-L1-deadbeef"
    canon_dir.mkdir(parents=True, exist_ok=True)
    meta_file = canon_dir / "meta.json"
    meta_file.write_text(json.dumps({
        "session_name": "ledger-sess-L1",
        "id": "deadbeef12345678",
        "sha": "deadbeef",
        "engine": "cursor",
        "tier": "cheap",
        "model": "gpt-5-mini",
        "watchdog_timeout": "20m",
    }), encoding="utf-8")

    def fake_post(url: str, body: bytes, headers, timeout: float = 8.0) -> bytes:
        if "createForumTopic" in url:
            return b'{"ok":true,"result":{"message_thread_id":9876}}'
        if "deleteForumTopic" in url:
            return b'{"ok":true,"result":true}'
        return b'{"ok":true,"result":{"message_id":1}}'

    monkeypatch.setattr(notify, "_post", fake_post)
    tid = notify.get_or_create_forum_topic("ledger-sess-L1")
    assert tid == 9876
    unclosed = notify.load_unclosed_ledger_topics(chat_id="-100999999")
    assert 9876 in unclosed
    rec = unclosed[9876]
    assert rec["session"] == "ledger-sess-L1"
    assert rec["canonical_id"] == "ledger-sess-L1-deadbeef"
    assert rec["sha"] == "deadbeef"
    assert rec["full_id"] == "deadbeef12345678"
    assert rec["meta_path"] == str(meta_file)
    assert rec["session_dir"] == str(notify._session_meta_dir())
    assert rec["router_config"]["engine"] == "cursor"
    assert rec["router_config"]["tier"] == "cheap"
    assert rec["router_config"]["model"] == "gpt-5-mini"

    # Cross-check ledger against canonical session directory
    xrows = notify.cross_check_ledger_sessions(chat_id="-100999999")
    assert len(xrows) == 1
    assert xrows[0]["thread_id"] == 9876
    assert xrows[0]["canonical_id"] == "ledger-sess-L1-deadbeef"
    assert xrows[0]["sha"] == "deadbeef"
    assert xrows[0]["has_canonical_meta"] is True
    assert xrows[0]["status"] == "BOUND_EXITED"

    assert notify.delete_forum_topic("ledger-sess-L1") is True
    assert notify.load_unclosed_ledger_topics(chat_id="-100999999") == {}

    # Verify raw append-only JSONL ledger contains both created and deleted records with pointers
    raw_lines = [json.loads(line) for line in ledger_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert [r["event"] for r in raw_lines] == ["created", "deleted"]
    for r in raw_lines:
        assert r["thread_id"] == 9876
        assert r["session"] == "ledger-sess-L1"
        assert r["canonical_id"] == "ledger-sess-L1-deadbeef"
        assert r["sha"] == "deadbeef"
        assert r["meta_path"] == str(meta_file)


def test_pytest_blocks_live_telegram_api_calls_by_default(isolate_env, monkeypatch):
    import urllib.error
    notify = need("router.notify")
    monkeypatch.delenv("ATOOLS_ALLOW_LIVE_TG_IN_PYTEST", raising=False)
    with pytest.raises(urllib.error.URLError, match="blocked under pytest"):
        notify._post("https://api.telegram.org/botFAKE/sendMessage", b"{}", {})


def test_slash_clear_and_delete_all_topics_commands(isolate_env, monkeypatch):
    notify = need("router.notify")
    tgd = need("router.tg_daemon")
    ledger_path = isolate_env["tmp"] / "telegram_topics_ledger.jsonl"
    monkeypatch.setenv("ATOOLS_TOPIC_LEDGER_PATH", str(ledger_path))
    monkeypatch.setenv("ATOOLS_TG_BOT_TOKEN", "tok123")
    monkeypatch.setenv("ATOOLS_TG_CHAT_ID", "-100999999")

    deleted_topics = []
    deleted_msgs = []
    next_tid = [500]

    def fake_post(url: str, body: bytes, headers, timeout: float = 8.0) -> bytes:
        import json as _json
        payload = _json.loads(body.decode("utf-8")) if body else {}
        if "createForumTopic" in url:
            next_tid[0] += 1
            return _json.dumps({"ok": True, "result": {"message_thread_id": next_tid[0]}}).encode("utf-8")
        if "deleteForumTopic" in url:
            deleted_topics.append(int(payload["message_thread_id"]))
            return b'{"ok":true,"result":true}'
        if "deleteMessage" in url:
            msg_ids = payload.get("message_ids") or ([payload["message_id"]] if "message_id" in payload else [])
            deleted_msgs.extend(int(x) for x in msg_ids)
            return b'{"ok":true,"result":true}'
        return b'{"ok":true,"result":{"message_id":999}}'

    monkeypatch.setattr(notify, "_post", fake_post)
    monkeypatch.setattr(notify.time, "sleep", lambda _s: None)

    t1 = notify.get_or_create_forum_topic("cheap-topic-1-L1")
    t2 = notify.get_or_create_forum_topic("cheap-topic-2-L1")
    assert t1 == 501 and t2 == 502

    rows = notify.cross_check_ledger_sessions(chat_id="-100999999")
    assert len(rows) == 2
    assert {r["session"] for r in rows} == {"cheap-topic-1-L1", "cheap-topic-2-L1"}
    assert all("canonical_id" in r and "router_config" in r and isinstance(r["router_config"], dict) and "status" in r for r in rows)

    # Test /clear in General records and deletes General messages + command message
    notify.remember_topic_message("arouter-fleet", 701, thread_id=0)
    res_clear = tgd.handle_slash("/clear", "", message_id=702, thread_id=None)
    assert res_clear.startswith("clear:")
    assert 701 in deleted_msgs and 702 in deleted_msgs

    # Test /delete_all_topics deletes both topics and clears ledger
    res_del = tgd.handle_slash("/delete_all_topics", "", message_id=703, thread_id=None)
    assert res_del == "delete_all_topics: 2"
    assert sorted(deleted_topics) == [501, 502]
    assert notify.load_unclosed_ledger_topics(chat_id="-100999999") == {}


def test_purge_unclosed_ledger_marks_invalid_and_honors_keep(isolate_env, monkeypatch):
    import urllib.error
    notify = need("router.notify")
    ledger_path = isolate_env["tmp"] / "telegram_topics_ledger.jsonl"
    monkeypatch.setenv("ATOOLS_TOPIC_LEDGER_PATH", str(ledger_path))
    monkeypatch.setenv("ATOOLS_TG_BOT_TOKEN", "tok123")
    monkeypatch.setenv("ATOOLS_TG_CHAT_ID", "-100999999")
    monkeypatch.setattr(notify.time, "sleep", lambda _s: None)

    next_tid = [600]

    def fake_post(url: str, body: bytes, headers, timeout: float = 8.0) -> bytes:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if "createForumTopic" in url:
            next_tid[0] += 1
            return json.dumps({"ok": True, "result": {"message_thread_id": next_tid[0]}}).encode("utf-8")
        if "deleteForumTopic" in url:
            tid = int(payload["message_thread_id"])
            if tid == 602:
                raise urllib.error.URLError("Bad Request: TOPIC_ID_INVALID")
            return b'{"ok":true,"result":true}'
        return b'{"ok":true,"result":{"message_id":1}}'

    monkeypatch.setattr(notify, "_post", fake_post)
    assert notify.get_or_create_forum_topic("keep-sess-L1") == 601
    assert notify.get_or_create_forum_topic("stale-gone-L1") == 602
    assert notify.get_or_create_forum_topic("purge-me-L1") == 603

    purged = notify.purge_unclosed_ledger_topics(keep_sessions={"keep-sess-L1"}, pace_seconds=0.0)
    assert purged == [603]

    # 603 was deleted, 602 was marked invalid (already_gone), only 601 remains unclosed
    unclosed = notify.load_unclosed_ledger_topics(chat_id="-100999999")
    assert list(unclosed.keys()) == [601]
    assert unclosed[601]["session"] == "keep-sess-L1"

    events = [(r["thread_id"], r["event"], r.get("reason", "")) for r in (json.loads(l) for l in ledger_path.read_text(encoding="utf-8").splitlines() if l.strip())]
    assert (602, "invalid", "already_gone") in events
    assert (603, "deleted", "ledger_purge") in events


def test_cli_fleet_ledger_clear_and_delete_all_topics(isolate_env, monkeypatch, capsys):
    notify = need("router.notify")
    cli = need("router.cli")
    ledger_path = isolate_env["tmp"] / "telegram_topics_ledger.jsonl"
    monkeypatch.setenv("ATOOLS_TOPIC_LEDGER_PATH", str(ledger_path))
    monkeypatch.setenv("ATOOLS_TG_BOT_TOKEN", "tok123")
    monkeypatch.setenv("ATOOLS_TG_CHAT_ID", "-100999999")
    monkeypatch.setattr(notify.time, "sleep", lambda _s: None)

    deleted_topics = []
    deleted_msgs = []

    def fake_post(url: str, body: bytes, headers, timeout: float = 8.0) -> bytes:
        payload = json.loads(body.decode("utf-8")) if body else {}
        if "createForumTopic" in url:
            return b'{"ok":true,"result":{"message_thread_id":777}}'
        if "deleteForumTopic" in url:
            deleted_topics.append(int(payload["message_thread_id"]))
            return b'{"ok":true,"result":true}'
        if "deleteMessage" in url:
            msg_ids = payload.get("message_ids") or ([payload["message_id"]] if "message_id" in payload else [])
            deleted_msgs.extend(int(x) for x in msg_ids)
            return b'{"ok":true,"result":true}'
        return b'{"ok":true,"result":{"message_id":1}}'

    monkeypatch.setattr(notify, "_post", fake_post)
    assert notify.get_or_create_forum_topic("cli-sess-L1") == 777

    def run_cli(*args):
        monkeypatch.setattr(sys, "argv", ["arouter", *args])
        try:
            rc = cli.main()
            return 0 if rc is None else int(rc)
        except SystemExit as exc:
            return int(exc.code or 0)

    # 1. arouter fleet ledger
    assert run_cli("fleet", "ledger") == 0
    out_ledger = capsys.readouterr().out
    assert "cli-sess-L1" in out_ledger and "777" in out_ledger

    # 2. arouter fleet clear
    notify.remember_topic_message("arouter-fleet", 888, thread_id=0)
    assert run_cli("fleet", "clear") == 0
    assert 888 in deleted_msgs

    # 3. arouter fleet delete-all-topics
    assert run_cli("fleet", "delete-all-topics") == 0
    assert 777 in deleted_topics
    assert notify.load_unclosed_ledger_topics(chat_id="-100999999") == {}


def test_watch_turns_notifies_live_engine_rate_limit_error(isolate_env, monkeypatch):
    tgd = need("router.tg_daemon")
    pane_sample = (
        "__( O)>  new session · google gemini-3.8-flash\n"
        "Cost: $0.0000 USD (0 tokens: in 0, out 0)\n"
        "> Reply with the single word READY and nothing else.\n"
        "✓ extensions ready\n\n"
        "error: Ran into this error: Rate limit exceeded: Your project has exceeded its monthly spending cap. "
        "Please go to AI Studio at https://ai.studio/spend to manage your project spend cap.\n\n"
        "Please retry if you think this is a transient or recoverable error.\n\n"
        "  ⏱ 8.69s\n"
        "  ╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌ 0% 0/1.0M\n"
        "Cost: $0.0000 USD (0 tokens: in 0, out 0)\n"
        "> \n"
    )
    extracted = tgd.extract_pane_error(pane_sample, prompt="Reply with the single word READY and nothing else.")
    assert "⚠️ **Engine / API Error**" in extracted
    assert "Rate limit exceeded" in extracted
    assert "monthly spending cap" in extracted

    sent = []
    monkeypatch.setattr(tgd, "get_running_sessions", lambda: [{
        "session": "err-sess-L1",
        "prompt": "Reply with the single word READY and nothing else.",
        "engine": "goose",
    }])
    monkeypatch.setattr(tgd, "capture_pane", lambda _s: pane_sample)
    monkeypatch.setattr(tgd, "_get_telemetry", lambda _s: {
        "engine": "goose",
        "tier": "cheap",
        "model": "gemini-3.8-flash",
        "sha": "a654567a",
        "user_turns": 1,
        "last_role": "user",
        "last_user_msg": "Reply with the single word READY and nothing else.",
        "last_msg": "",
        "turn_bubbles": [],
    })
    monkeypatch.setattr(tgd, "_notify_turn", lambda s, tel: (sent.append((s, dict(tel))) or True))

    state = {}
    tgd.watch_turns_once(now=100.0, idle_grace=2.5, state=state)
    out = tgd.watch_turns_once(now=103.5, idle_grace=2.5, state=state)
    assert out == ["err-sess-L1"]
    assert len(sent) == 1
    assert "Rate limit exceeded" in sent[0][1]["last_msg"]


def test_goose_sqlite_telemetry_and_error_blocks_multi_engine(isolate_env, monkeypatch):
    import sqlite3
    reader = need("sessions.reader")
    tgd = need("router.tg_daemon")

    db_path = isolate_env["tmp"] / "goose_test.db"
    monkeypatch.setenv("GOOSE_SESSIONS_DB", str(db_path))
    monkeypatch.setenv("ATOOLS_SESSIONS_ROOT", str(isolate_env["logs"]))

    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, name TEXT, description TEXT, session_type TEXT, working_dir TEXT, created_at TEXT, updated_at TEXT, model_config_json TEXT, provider_name TEXT, total_tokens INTEGER, input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER, accumulated_total_tokens INTEGER, accumulated_input_tokens INTEGER, accumulated_output_tokens INTEGER, accumulated_cache_read_tokens INTEGER, accumulated_cost REAL)")
    conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, message_id TEXT, session_id TEXT, role TEXT, content_json TEXT, created_timestamp INTEGER, metadata_json TEXT)")
    conn.execute(
        "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("20261113_901", "goose-sqlite-L1", "", "user", "/root/atools", "2026-11-13 20:00:00", "2026-11-13 20:00:03", json.dumps({"model_name": "gemini-3.8-flash"}), "google", 100, 100, 0, 0, 100, 100, 0, 0, 0.0),
    )
    conn.execute(
        "INSERT INTO messages (message_id, session_id, role, content_json, created_timestamp, metadata_json) VALUES (?, ?, ?, ?, ?, ?)",
        ("m1", "20261113_901", "user", json.dumps([{"type": "text", "text": "Ping?"}]), 1794600001, json.dumps({"userVisible": True})),
    )
    conn.execute(
        "INSERT INTO messages (message_id, session_id, role, content_json, created_timestamp, metadata_json) VALUES (?, ?, ?, ?, ?, ?)",
        ("m2", "20261113_901", "assistant", json.dumps([{"type": "error", "kind": "other", "message": "Rate limit exceeded: monthly spending cap"}]), 1794600003, json.dumps({"userVisible": True})),
    )
    conn.commit()
    conn.close()

    # Seed canonical meta.json with 0-byte transcript.jsonl (live running Goose session)
    cid = "11112222333344445555666677778888"
    cdir = isolate_env["logs"] / cid
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / "transcript.jsonl").write_text("", encoding="utf-8")
    (cdir / "meta.json").write_text(json.dumps({
        "schema_version": 1,
        "id": cid,
        "label": "goose-sqlite-L1",
        "session": "goose-sqlite-L1",
        "name": "goose-sqlite-L1",
        "engine": "goose",
        "engine_session_id": "20261113_901",
        "chat_id": "20261113_901",
        "session_id": "20261113_901",
        "tier": "cheap",
        "model": "gemini-3.8-flash",
        "status": "running",
        "artifacts": {
            "meta_json": str(cdir / "meta.json"),
            "transcript_jsonl": str(cdir / "transcript.jsonl"),
        },
    }), encoding="utf-8")

    meta_obj = json.loads((cdir / "meta.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(reader, "load_all_session_names", lambda: [meta_obj])
    tel = reader.get_session_turn_telemetry("goose-sqlite-L1", engine="goose")
    assert tel["engine"] == "goose"
    assert tel["last_role"] == "assistant"
    assert tel["assistant_turns"] == 0
    assert tel["is_error"] is True
    assert "Rate limit exceeded" in tel["last_msg"]

    goose_pane = chr(10).join([
        "  __( O)>  new session · google gemini-3.8-flash",
        "> Ping?",
        "◓  Vectorizing virtual visions...  (Ctrl+C to interrupt)",
        "error: Ran into this error: Rate limit exceeded",
        "Cost: $0.0000 USD (0 tokens: in 0, out 0)",
        "> ",
    ])
    assert tgd.pane_looks_idle_at_followup(goose_pane, engine="goose") is True


def test_max_turns_pause_card_and_callback(isolate_env, monkeypatch):
    notify_mod = need("router.notify")
    tg = need("router.tg_daemon")
    sent = []
    topics = []

    monkeypatch.setattr(notify_mod, "_configured", lambda _c=None: True)
    monkeypatch.setattr(notify_mod, "_telegram_creds", lambda _c=None: ("tok", "-100123"))
    monkeypatch.setattr(notify_mod, "dedicated_topic_id", lambda _s: 42)
    monkeypatch.setattr(
        notify_mod,
        "update_forum_topic_status",
        lambda s, icon="", suffix="", cfg=None: topics.append((s, icon, suffix)) or True,
    )
    monkeypatch.setattr(
        notify_mod,
        "send_telegram",
        lambda s, sha, txt, extra=None: sent.append((s, sha, txt, extra or {})) or True,
    )
    monkeypatch.setattr(notify_mod, "send_bark", lambda *_a, **_k: False)

    tel = {
        "engine": "goose",
        "sha": "e31607f1",
        "user_turns": 1,
        "assistant_turns": 50,
        "recent_tools": ["shell: pytest -q test/actl/test_s0.py", "write: test/actl/test_s0.py"],
        "turn_bubbles": [
            "Verified 14 of 16 mutants so far; drafting final two tests.",
            "I've reached the maximum number of actions I can do without user input. Would you like me to continue?",
        ],
        "last_msg": "I've reached the maximum number of actions I can do without user input. Would you like me to continue?",
    }
    assert notify_mod.notify_turn_ready("r12w4-r2ep2-L0", tel) is True
    assert topics[-1] == ("r12w4-r2ep2-L0", "🔐", "max-turns")
    assert len(sent) == 1
    _s, _sha, body, extra = sent[0]
    assert "⏸️ **50-Turn Cap Reached — Awaiting Approval**" in body
    assert "Verified 14 of 16 mutants so far" in body
    assert "shell: pytest -q test/actl/test_s0.py" in body
    assert extra.get("footer") == "⏸️ Max turns reached · awaiting approval"
    kb = extra.get("keyboard") or []
    assert kb and kb[0][0]["callback_data"] == "maxturns:yes:r12w4-r2ep2-L0"

    swiped = []
    monkeypatch.setattr(tg, "_get_telemetry", lambda _s: {"sha": "e31607f1"})
    monkeypatch.setattr(tg, "handle_swipe_reply", lambda s, sha, txt, message_id=None: swiped.append((s, sha, txt)) or "live")
    monkeypatch.setattr(notify_mod, "edit_telegram_reply_markup", lambda *_a, **_k: True)
    assert tg.handle_callback("maxturns:yes:r12w4-r2ep2-L0", message_id=99) == "maxturns:live"
    assert swiped == [("r12w4-r2ep2-L0", "e31607f1", "Yes")]


def test_rate_limit_auto_backoff_and_retry(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    injected = []
    phases = []

    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{"session": "r12-rl-L0", "engine": "goose", "prompt": "run mutants"}],
    )
    pane_rl = (
        "error: Ran into this error: Rate limit exceeded: Your project is temporarily rate-limited "
        "to prevent exceeding its monthly spending cap.\n"
        "Please retry if you think this is a transient or recoverable error.\n"
        "Cost: $0.05\n"
        "> Enter to send · Ctrl+J newline\n"
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: pane_rl)
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s, engine="": {
            "engine": "goose",
            "sha": "fac54a1e",
            "last_role": "user",
            "user_turns": 1,
            "assistant_turns": 4,
            "last_msg": None,
            "turn_bubbles": [],
            "mtime": 10.0,
        },
    )
    monkeypatch.setattr(
        tg,
        "_set_topic_phase",
        lambda s, st, icon, suffix: phases.append((s, icon, suffix)) or True,
    )
    monkeypatch.setattr(
        tg,
        "inject_live_reply",
        lambda s, txt: injected.append((s, txt)) or True,
    )
    notified = []
    monkeypatch.setattr(tg, "_notify_turn", lambda s, tel: notified.append(s) or True)

    state = {}
    # Tick 1 at t=100: schedules 15s backoff, does NOT notify error yet
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state) == []
    assert state["r12-rl-L0"]["rl_retry_at"] == 115.0
    assert injected == []
    assert notified == []

    # Tick 2 at t=110: still waiting on backoff timer
    assert tg.watch_turns_once(now=110.0, idle_grace=2.5, state=state) == []
    assert injected == []

    # Tick 3 at t=116: backoff elapsed -> auto-injects continuation prompt
    assert tg.watch_turns_once(now=116.0, idle_grace=2.5, state=state) == []
    assert injected == [("r12-rl-L0", "Continue from where you left off.")]
    assert state["r12-rl-L0"]["rl_retries"] == 1
    assert notified == []


def test_watch_turns_notifies_provider_credit_exhaustion_warning(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    pane_sample = (
        "__( O)>  new session · openrouter anthropic/claude-sonnet-4\n"
        "Cost: $0.0000 USD (0 tokens: in 0, out 0)\n"
        "> Run the migration checks\n"
        "✓ extensions ready\n\n"
        "warning: Please check your account with your provider to add more credits, "
        "then resend your message to continue.\n\n"
        "  ⏱ 2.14s\n"
        "Cost: $0.0000 USD (0 tokens: in 0, out 0)\n"
        "> \n"
    )
    extracted = tg.extract_pane_error(pane_sample, prompt="Run the migration checks")
    assert "⚠️ **Engine / API Error**" in extracted
    assert "add more credits" in extracted
    assert tg._is_retryable_rate_limit_error(extracted) is False

    sent = []
    injected = []
    monkeypatch.setattr(
        tg,
        "get_running_sessions",
        lambda: [{
            "session": "credit-sess-L1",
            "prompt": "Run the migration checks",
            "engine": "goose",
        }],
    )
    monkeypatch.setattr(tg, "capture_pane", lambda _s: pane_sample)
    monkeypatch.setattr(
        tg,
        "_get_telemetry",
        lambda _s, engine="": {
            "engine": "goose",
            "tier": "balanced",
            "model": "claude-sonnet-4",
            "sha": "c0ffee12",
            "user_turns": 1,
            "assistant_turns": 0,
            "last_role": "user",
            "last_user_msg": "Run the migration checks",
            "last_msg": "",
            "turn_bubbles": [],
            "mtime": 10.0,
        },
    )
    monkeypatch.setattr(tg, "inject_live_reply", lambda s, txt: injected.append((s, txt)) or True)
    monkeypatch.setattr(tg, "_notify_turn", lambda s, tel: (sent.append((s, dict(tel))) or True))

    state = {}
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state) == []
    out = tg.watch_turns_once(now=103.5, idle_grace=2.5, state=state)
    assert out == ["credit-sess-L1"]
    assert injected == []
    assert "rl_retry_at" not in state.get("credit-sess-L1", {})
    assert len(sent) == 1
    assert sent[0][1].get("is_error") is True
    assert "add more credits" in sent[0][1]["last_msg"]


def test_goose_nvidia_idle_without_cost_line_and_error_topic_not_reopened(isolate_env, monkeypatch):
    tg = need("router.tg_daemon")
    notify = need("router.notify")

    # 1. Nvidia Goose pane omits Cost: line and has old spinner above Thinking/answer/⏱/bar/>
    nvidia_pane = (
        "> Run git rev-parse\n"
        "  ✓ extensions ready\n"
        "◐  Importing insight ions...  (Ctrl+C to interrupt)\n"
        "Thinking:\n"
        "Let me run it.\n"
        "6c632ff\n"
        "  ⏱ 7.82s\n"
        "  ━╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌ 3% 4k/128k\n"
        "> \n"
    )
    assert tg.pane_looks_idle_at_followup(nvidia_pane, engine="goose") is True

    # 2. Error topic stays in state='error' and reconcile_forum_topics does NOT reopen it
    sess = "err-stay-L1"
    isolate_env["sess"].joinpath(f"{sess}.tg_topic").write_text("555\n", encoding="utf-8")
    notify.upsert_topic_record(sess, thread_id=555, state="working", sha="11223344")
    monkeypatch.setattr(notify, "_configured", lambda _c=None: True)
    monkeypatch.setattr(notify, "_telegram_creds", lambda _c=None: ("tok", "-100123"))
    monkeypatch.setattr(notify, "_post", lambda *_a, **_k: b'{"ok":true}')
    assert notify.update_forum_topic_status(sess, icon="⚠️", suffix="error") is True
    assert notify.get_topic_record(sess)["state"] == "error"

    reopened = []
    monkeypatch.setattr(notify, "reopen_forum_topic", lambda s, **_k: reopened.append(s) or True)
    monkeypatch.setattr(tg, "get_running_sessions", lambda: [{"session": sess, "sha": "11223344"}])
    monkeypatch.setattr(tg, "_get_telemetry", lambda _s: {"sha": "11223344"})
    summary = tg.reconcile_forum_topics(now=200.0, state={})
    assert reopened == []
    assert sess not in summary["reopened"]
    assert notify.get_topic_record(sess)["state"] == "error"
