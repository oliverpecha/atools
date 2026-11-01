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
        assert "[my-sess | abcd1234]" in text
        assert "turn body here" in text

        markup = payload.get("reply_markup") or {}
        rows = markup.get("inline_keyboard") or []
        assert rows and isinstance(rows[0], list)
        buttons = {b["text"]: b["callback_data"] for b in rows[0]}
        assert set(buttons) >= {"diff", "tools", "kill"}
        assert buttons["diff"].startswith("diff:")
        assert buttons["tools"].startswith("tools:")
        assert buttons["kill"].startswith("kill:")
        assert "my-sess" in buttons["diff"]
        assert "abcd1234" in buttons["diff"]
        assert buttons["kill"] == "kill:my-sess"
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

        # Changing assistant_turns allows another notify.
        tel_turns = dict(telemetry)
        tel_turns["assistant_turns"] = 3
        assert notify_turn_ready("agent-a", tel_turns) is True
        deadline = time.time() + 2.0
        while len(records) <= first_count and time.time() < deadline:
            time.sleep(0.01)
        assert len(records) > first_count
        mid_count = len(records)

        # Changing last_msg allows yet another.
        tel_msg = dict(tel_turns)
        tel_msg["last_msg"] = "second reply"
        assert notify_turn_ready("agent-a", tel_msg) is True
        deadline = time.time() + 2.0
        while len(records) <= mid_count and time.time() < deadline:
            time.sleep(0.01)
        assert len(records) > mid_count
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

    # Live session present → inject.
    monkeypatch.setattr(tg, "list_active_tmux_sessions", lambda: ["live-sess"])
    assert handle_swipe_reply("live-sess", "abcd1234", "go live") == "live"
    assert injected == [("live-sess", "go live")]
    assert resumed == []

    injected.clear()
    resumed.clear()

    # Session exited → resume spawn.
    monkeypatch.setattr(tg, "list_active_tmux_sessions", lambda: [])
    assert handle_swipe_reply("gone-sess", "abcd1234", "go resume") == "resume"
    assert resumed == [("abcd1234", "go resume")]
    assert injected == []

    # route_telegram_update with reply_to header + new text.
    injected.clear()
    resumed.clear()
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

    # Verify watch_turns_once triggers notify even if reader telemetry has empty last_msg
    notified_calls = []
    monkeypatch.setattr(tg, "get_running_sessions", lambda: [{"session": "tg-cheap-123", "prompt": "list the contents of /root/atools"}])
    monkeypatch.setattr(tg, "capture_pane", lambda s: sample_pane)
    monkeypatch.setattr(tg, "_get_telemetry", lambda s: {"sha": None, "last_role": "", "last_msg": None, "assistant_turns": 0})
    monkeypatch.setattr(tg, "_notify_turn", lambda s, tel: notified_calls.append((s, tel)) or True)

    state = {}
    assert tg.watch_turns_once(now=100.0, idle_grace=2.5, state=state) == []
    assert tg.watch_turns_once(now=103.0, idle_grace=2.5, state=state) == ["tg-cheap-123"]
    assert len(notified_calls) == 1
    assert "Contents of /root/atools:" in notified_calls[0][1]["last_msg"]


def test_context_aware_buttons_and_clean_headers(isolate_env):
    notify = need("router.notify")
    # System/ps messages have no header and no diff/tools/kill buttons
    assert notify.format_telegram_header("arouter-fleet", "-", mode="ps") == ""
    kb_ps = notify.build_context_keyboard("arouter-fleet", "-", mode="ps")
    assert kb_ps == [[{"text": "🔄 Refresh /ps", "callback_data": "ps:refresh"}]]

    # Read-only turn (0 dirty files, 0 tools) only shows Screen + Kill
    kb_clean = notify.build_context_keyboard(
        "tg-cheap-1", "abcd1234", mode="turn",
        telemetry={"dirty_files": 0, "recent_tools": []},
    )
    labels = [b["text"] for b in kb_clean[0]]
    assert "📊 Diff" not in " ".join(labels)
    assert "🛠 Tools" not in " ".join(labels)
    assert any("Screen" in l for l in labels)
    assert any("Kill" in l for l in labels)

    # Dirty repo with tools shows Diff (3) and Tools (2)
    kb_dirty = notify.build_context_keyboard(
        "tg-cheap-1", "abcd1234", mode="turn",
        telemetry={"dirty_files": 3, "recent_tools": ["Read", "Write"]},
    )
    labels_dirty = [b["text"] for b in kb_dirty[0]]
    assert "📊 Diff (3)" in labels_dirty
    assert "🛠 Tools (2)" in labels_dirty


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
