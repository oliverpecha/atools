import json
from pathlib import Path

from core.duration import parse_duration
from router import process as proc


def test_explorer_headers_align_with_rows():
    import re
    from core.terminal import C, visible_width
    from sessions.cli import (
        _active_header, _active_row, _history_header, _history_row, _query_follow_lines,
    )

    def col(s, token):
        plain = re.sub(r"\x1b\[[0-9;]*m", "", s)
        return visible_width(plain[: plain.find(token)])

    ah = _active_header()
    hh = _history_header()
    ar = _active_row({
        "session": "abc", "name": "Cursor Title", "label": "hotfix",
        "tier": "balanced", "model": "composer-1", "elapsed": "1h 00m",
        "until": "7h 50m", "prompt": "hello",
    }, False)
    hr = _history_row({
        "uuid": "deadbeef", "name": "Cursor Brief", "label": "hotfix",
        "elapsed": "3h 22m", "duration": "3h 22m", "tier": "none",
        "finished": "12:00 Nov 02 '26", "model": "grok-4", "query": "go",
    }, False)
    for token in ("NAME", "LABEL", "ELAPSED", "TIER", "MODEL"):
        assert col(ah, token) == col(hh, token)
    assert "QUERY" not in re.sub(r"\x1b\[[0-9;]*m", "", ah)
    assert col(ah, "LEFT") == col(hh, "FINISHED")
    assert col(ah, "NAME") == col(ar, "Cursor Title")
    assert col(ah, "LABEL") == col(ar, "hotfix")
    assert col(ar, "1h") == col(hr, "3h")
    assert col(ar, "00m") == col(hr, "22m")
    assert col(ah, "TIER") == col(ar, "balanced")
    assert col(ah, "MODEL") == col(ar, "composer-1")
    assert col(hh, "NAME") == col(hr, "Cursor Brief")
    assert col(hh, "FINISHED") == col(hr, "12:00 Nov 02")
    assert col(hh, "TIER") == col(hr, "none")
    if C.BOLD_RED:
        assert C.BOLD_RED in ar
        assert C.BOLD_RED not in ah
        assert C.RED not in ah
    if C.YELLOW:
        assert C.YELLOW in ar and C.YELLOW in hr
        assert C.BLUE in ar and C.BLUE in hr
    sel = _active_row({
        "session": "abc", "name": "Cursor Title", "label": "hotfix",
        "tier": "balanced", "model": "composer-1", "elapsed": "1h 00m",
        "until": "7h 50m", "prompt": "hello",
    }, True)
    assert col(ah, "NAME") == col(sel, "Cursor Title")
    assert col(ah, "TIER") == col(sel, "balanced")
    if C.BOLD_GREEN:
        assert C.BOLD_GREEN in sel
    hist = _history_row({
        "uuid": "deadbeef", "name": "Cursor Brief", "label": "hotfix",
        "elapsed": "3h 22m", "tier": "none",
        "finished": "12:00 Nov 02 '26", "model": "grok-4", "query": "go",
    }, True)
    if C.BOLD_CYAN:
        assert C.BOLD_CYAN not in hist
    if C.BOLD:
        assert C.BOLD in hist
    qline, qsep = _query_follow_lines("hello there", 80)
    plain_q = re.sub(r"\x1b\[[0-9;]*m", "", qline)
    assert 'QUERY: "hello there"' in plain_q
    assert plain_q.strip().endswith('"')
    assert "─" in re.sub(r"\x1b\[[0-9;]*m", "", qsep)
    assert "QUERY:" not in re.sub(r"\x1b\[[0-9;]*m", "", ar)
    overflow, _ = _query_follow_lines("x" * 200, 40)
    plain_o = re.sub(r"\x1b\[[0-9;]*m", "", overflow)
    assert plain_o.rstrip().endswith('..."')
    assert visible_width(overflow) <= 40


def test_delete_active_confirms_then_kills():
    from sessions.cli import (
        _delete_confirm_message,
        _delete_targets_for_item,
        kill_active_session_record,
    )

    active_msg = _delete_confirm_message("Cursor-S12", query="fix it", active=True)
    assert "still running" in active_msg
    assert "Kill it and delete it" in active_msg
    idle_msg = _delete_confirm_message("deadbeef", query="hello there", active=False)
    assert "Are you sure you want to delete" in idle_msg
    assert "still running" not in idle_msg

    item = {
        "type": "active",
        "id": "Cursor-S12",
        "data": {
            "session": "Cursor-S12",
            "chat_id": "2686d4e1-ebe4-471f-93ff-7f0dffcbf3e1",
            "prompt": "go",
        },
    }
    assert _delete_targets_for_item(item)[0].startswith("2686d4e1")

    killed = []
    kill_active_session_record({"session": "S1", "source": "tmux"}, kill_tmux=killed.append)
    assert killed == ["S1"]


def test_kill_live_agent_uses_pid(monkeypatch):
    import os
    from sessions.cli import kill_active_session_record

    seen = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: seen.append((pid, sig)))
    kill_active_session_record(
        {"source": "agent", "pid": 4242, "session": "live"},
        kill_tmux=lambda n: seen.append(n),
    )
    assert seen == [(4242, 15)]


def test_explorer_clip_visible_and_physical_rows():
    from core.terminal import C, clip_visible, physical_rows, visible_width
    wide = C.BOLD + ("=" * 92) + C.RESET
    clipped = clip_visible(wide, 79)
    assert visible_width(clipped) <= 79
    rows = physical_rows([clipped, clipped], 80)
    assert rows == 2
    assert physical_rows(["=" * 92], 80) >= 2


def test_pick_display_name_uses_cursor_title():
    from sessions.reader import pick_display_name
    uid = "2686d4e1-ebe4-471f-93ff-7f0dffcbf3e1"
    assert pick_display_name("", {"title": "Session Disappeared"}, uid) == "Session Disappeared"
    assert pick_display_name("Cursor-S12", {"title": "N/A"}, uid) == "Cursor-S12"
    assert pick_display_name("resume-2686d4e1", {"title": "N/A"}, uid) == "2686d4e1"
    assert pick_display_name("agent-resumed-2686d4e1", {"title": "N/A"}, uid) == "2686d4e1"
    assert pick_display_name("none-2686d4e1", {"title": "N/A"}, uid) == "2686d4e1"
    assert pick_display_name(uid[:8], {"title": ""}, uid) == "2686d4e1"


def test_chat_id_from_agent_paths_and_argv():
    uid = "2686d4e1-ebe4-471f-93ff-7f0dffcbf3e1"
    assert proc.chat_id_from_agent_argv(["agent", "--resume", uid]) == uid
    assert proc.chat_id_from_fd_path(
        f"/root/.cursor/chats/abc/{uid}/store.db"
    ) == uid
    assert proc.chat_id_from_fd_path("/tmp/unrelated") is None
    assert proc.is_cursor_agent_argv(
        ["/root/.local/bin/agent", "--use-system-ca", "/root/.local/share/cursor-agent/versions/x/index.js"]
    )
    assert not proc.is_cursor_agent_argv(["python3", "-m", "router.tg_daemon"])


def test_tick_session_clocks_same_now():
    start = 1_000_000.0
    rows = [
        {"started": start, "watchdog": "30m", "source": "tmux"},
        {"started": str(start), "watchdog": "30m", "source": "tmux"},
        {"started": start, "watchdog": "", "source": "agent", "until": "stale"},
    ]
    proc.tick_session_clocks(rows, now=start + 12)
    assert rows[0]["elapsed"] == rows[1]["elapsed"]
    assert rows[0]["until"] == rows[1]["until"]
    assert "12s" in rows[0]["elapsed"]
    assert "29m" in rows[0]["until"]
    assert rows[2]["until"] == ""
    subhour = [{"started": start, "watchdog": "30m", "source": "tmux"}]
    proc.tick_session_clocks(subhour, now=start + 90)
    a = subhour[0]["elapsed"]
    u = subhour[0]["until"]
    proc.tick_session_clocks(subhour, now=start + 91)
    assert subhour[0]["elapsed"] != a
    assert subhour[0]["until"] != u
    hour = [{"started": start, "watchdog": "8h", "source": "tmux"}]
    proc.tick_session_clocks(hour, now=start + 3600 + 5)
    frozen = hour[0]["elapsed"], hour[0]["until"]
    proc.tick_session_clocks(hour, now=start + 3600 + 6)
    assert (hour[0]["elapsed"], hour[0]["until"]) == frozen


def test_explorer_tick_wait_and_key_timeout():
    import os
    import time
    from core.duration import duration_shows_seconds
    from sessions.cli import active_seconds_visible, next_explorer_tick_wait, read_explorer_key

    assert duration_shows_seconds(90) is True
    assert duration_shows_seconds(3600) is False
    assert 0.05 <= next_explorer_tick_wait(10.0, seconds_visible=True) <= 1.05
    assert next_explorer_tick_wait(10.99, seconds_visible=True) >= 1.0
    assert 0.05 <= next_explorer_tick_wait(90.0, seconds_visible=False) <= 60.05
    assert active_seconds_visible(
        [{"started": 0.0, "watchdog": "30m"}], now=90.0
    )
    assert not active_seconds_visible(
        [{"started": 0.0, "watchdog": "8h"}], now=3600.0
    )
    r, w = os.pipe()
    try:
        t0 = time.monotonic()
        assert read_explorer_key(r, timeout=0.12) == ""
        assert 0.08 <= time.monotonic() - t0 <= 0.6
        os.write(w, b"q")
        assert read_explorer_key(r, timeout=0.2) == "q"
    finally:
        os.close(r)
        os.close(w)


def test_format_until_clock_from_watchdog():
    from datetime import datetime, timezone
    from core.duration import duration_to_seconds, format_until_clock
    assert duration_to_seconds("8h") == 8 * 3600
    assert duration_to_seconds("off") is None
    start = datetime(2026, 11, 2, 12, 0, tzinfo=timezone.utc).timestamp()
    assert format_until_clock(start, "1h", now=start + 10) == "59m 50s"
    assert format_until_clock(start, "1h", now=start + 11) == "59m 49s"
    assert format_until_clock(start, "8h", now=start + 10 * 60) == "7h 50m"
    assert format_until_clock(start, "8h", now=start + 9 * 3600) == "now"
    assert format_until_clock(start, "off", now=start) == ""


def test_format_two_col_duration_fixed_columns():
    from core.duration import format_duration_cell, format_two_col_duration
    hour = format_two_col_duration(3600 + 5)
    mins = format_two_col_duration(90)
    secs = format_two_col_duration(45)
    assert hour == " 1h 00m"
    assert mins == " 1m 30s"
    assert secs == "45s    "
    assert len(hour) == len(mins) == len(secs) == 7
    assert hour.index("h") == mins.index("m")
    assert format_two_col_duration(91) != mins
    assert format_two_col_duration(3600 + 6) == hour
    assert format_duration_cell("7h 50m") == " 7h 50m"
    assert format_duration_cell("now").strip() == "now"


def test_format_compact_duration_two_units():
    from core.duration import format_compact_duration
    assert format_compact_duration(45) == "45s"
    assert format_compact_duration(90) == "1m 30s"
    assert format_compact_duration(3599) == "59m 59s"
    assert format_compact_duration(3600) == "1h 00m"
    assert format_compact_duration(3601) == "1h 00m"
    assert format_compact_duration(90 * 60) == "1h 30m"
    assert format_compact_duration(86400) == "1d 0h"
    assert format_compact_duration(90000) == "1d 1h"
    assert "s" not in format_compact_duration(3601)
    assert "m" not in format_compact_duration(86400)


def test_guide_and_readme_docs_exist():
    from core.docs import guide_path
    for tool in ("arouter", "asessions"):
        for kind in ("guide", "readme"):
            path = guide_path(tool, kind)
            assert path.is_file(), path
            text = path.read_text()
            assert "label" in text.lower()


def test_parse_duration_matches_arouter():
    assert parse_duration("30") == "30m"
    assert parse_duration("8h") == "8h"
    assert parse_duration("45m") == "45m"
    assert parse_duration("90s") == "90s"
    assert parse_duration("1d") == "1d"
    assert parse_duration("1h30m") == "5400s"
    assert parse_duration("off") == "off"
    assert parse_duration("0") == "off"
    assert parse_duration("12m") == "12m"


def test_runner_default_resume_watchdog_is_8h(tmp_path, monkeypatch):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path / "sess"))
    monkeypatch.setenv("ATOOLS_LOG_DIR", str(tmp_path / "logs"))
    boot = proc.create_runner_script(
        session_name="resume8h",
        engine_script="/bin/true",
        dispatch_args=["--auto-review", "--trust", "--resume", "abcd"],
        watchdog_timeout=proc.RESUME_WATCHDOG_DEFAULT,
        kill_grace="3s",
        tier="resume",
        model="auto",
        engine="cursor",
        log_file=tmp_path / "logs" / "resume8h.log",
    )
    runner = Path(tmp_path / "sess" / "resume8h.run.sh")
    text = runner.read_text()
    assert proc.RESUME_WATCHDOG_DEFAULT == "8h"
    assert '"8h"' in text
    assert boot.exists()


def test_spawn_keep_log_reuses_name(tmp_path, monkeypatch):
    sess = tmp_path / "sess"
    logs = tmp_path / "logs"
    sess.mkdir()
    logs.mkdir()
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(sess))
    monkeypatch.setenv("ATOOLS_LOG_DIR", str(logs))

    log = logs / "Cursor-S12.log"
    log.write_text("prior\n")
    (sess / "Cursor-S12.exit").write_text("124\n")
    (sess / "Cursor-S12.notified").write_text("1\n")

    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        class R:
            returncode = 0
            stdout = ""
            stderr = ""
        return R()

    monkeypatch.setattr(proc.subprocess, "run", fake_run)
    monkeypatch.setattr(proc.shutil, "which", lambda n: "/usr/bin/tmux" if n == "tmux" else None)
    monkeypatch.setattr("router.notify.announce_session_started", lambda *a, **k: True)

    rc = proc.spawn_detached_session(
        session_name="Cursor-S12",
        tier="balanced",
        model="cursor-grok-4.6-medium",
        engine="cursor",
        engine_script="/bin/true",
        dispatch_args=["--auto-review", "--trust", "--resume", "9c1dd10e-ffff"],
        watchdog_timeout="8h",
        kill_grace="3s",
        auto_stream=False,
        keep_log=True,
        extra={"chat_id": "9c1dd10e-ffff", "prompt": "orig"},
    )
    assert rc == 0
    assert log.read_text().startswith("prior")
    assert not (sess / "Cursor-S12.exit").exists()
    meta = json.loads((sess / "Cursor-S12.json").read_text())
    assert meta["chat_id"] == "9c1dd10e-ffff"
    assert meta["prompt"] == "orig"
    assert meta["watchdog"] == "8h"
    assert meta["label"] == "Cursor-S12"
    assert any(c and c[0] == "tmux" and "new-session" in c for c in calls)


def test_resolve_resume_name_prefers_chat_id(tmp_path, monkeypatch):
    sess = tmp_path / "sess"
    sess.mkdir()
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(sess))
    (sess / "Cursor-S12.json").write_text(json.dumps({
        "session": "Cursor-S12",
        "chat_id": "9c1dd10e-f5b1-4303-a6f9-eadefdc83a58",
        "prompt": "You are Cursor-S12",
    }))
    name = proc.resolve_resume_session_name("9c1dd10e-f5b1-4303-a6f9-eadefdc83a58")
    assert name == "Cursor-S12"


def test_resolve_resume_name_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path / "sess"))
    (tmp_path / "sess").mkdir()
    name = proc.resolve_resume_session_name("deadbeef-0000-0000-0000-000000000000")
    assert name == "none-deadbeef"


def test_resume_tier_keeps_cheap_agent_gets_none():
    assert proc.resume_tier_and_model({"tier": "acheap", "model": "composer-1"}) == (
        "cheap", "composer-1", True,
    )
    assert proc.resume_tier_and_model({"tier": "cheap", "model": "auto"}) == (
        "cheap", "auto", True,
    )
    assert proc.resume_tier_and_model({})[0:3:2] == ("none", False)
    assert proc.format_active_tier("none", source="tmux") == "none"
    assert proc.format_active_tier("cheap", source="tmux") == "cheap"
    assert proc.format_active_tier("none", source="agent") == "agent"


def test_resume_agent_origin_skips_model_flag(tmp_path, monkeypatch):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path / "sess"))
    monkeypatch.setenv("ATOOLS_LOG_DIR", str(tmp_path / "logs"))
    (tmp_path / "sess").mkdir()
    captured = {}

    def fake_spawn(**kwargs):
        captured.update(kwargs)
        return 0

    monkeypatch.setattr(proc, "list_active_tmux_sessions", lambda: {})
    monkeypatch.setattr(proc, "spawn_detached_session", fake_spawn)
    monkeypatch.setattr(proc, "wait_for_followup_prompt", lambda *a, **k: True)
    monkeypatch.setattr(proc, "attach_session", lambda n, **k: 0)
    monkeypatch.setenv("ATOOLS_SKIP_GROK_AUTH_PREFLIGHT", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("GROK_HOME", raising=False)
    monkeypatch.delenv("ATOOLS_GROK_BIN", raising=False)
    monkeypatch.setattr(proc.shutil, "which", lambda n: "/bin/grok" if n == "grok" else None)
    monkeypatch.setattr(
        "sessions.storage.resolve_session_path",
        lambda target, name_only=False: ("/tmp/.grok/sessions/cwd/deadbeef-0000-0000-0000-000000000000/updates.jsonl", "deadbeef-0000-0000-0000-000000000000"),
    )
    monkeypatch.setattr("sessions.storage._first_user_query", lambda p: "hello")
    monkeypatch.setattr(proc, "load_session_metadata", lambda n: None)
    monkeypatch.setattr(
        "sessions.reader.get_session_meta",
        lambda uid: {"model": "grok-4", "title": "N/A"},
    )
    rc = proc.resume_tracked_session("deadbeef")
    assert rc == 0
    assert captured["tier"] == "none"
    assert captured["session_name"] == "none-deadbeef"
    assert "--model" not in captured["dispatch_args"]
    assert "--resume" in captured["dispatch_args"]


def test_resume_cheap_passes_model(tmp_path, monkeypatch):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path / "sess"))
    monkeypatch.setenv("ATOOLS_LOG_DIR", str(tmp_path / "logs"))
    (tmp_path / "sess").mkdir()
    captured = {}

    def fake_spawn(**kwargs):
        captured.update(kwargs)
        return 0

    monkeypatch.setattr(proc, "list_active_tmux_sessions", lambda: {})
    monkeypatch.setattr(proc, "spawn_detached_session", fake_spawn)
    monkeypatch.setattr(proc, "wait_for_followup_prompt", lambda *a, **k: True)
    monkeypatch.setattr(proc, "attach_session", lambda n, **k: 0)
    monkeypatch.setenv("ATOOLS_SKIP_GROK_AUTH_PREFLIGHT", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("GROK_HOME", raising=False)
    monkeypatch.delenv("ATOOLS_GROK_BIN", raising=False)
    monkeypatch.setattr(proc.shutil, "which", lambda n: "/bin/grok" if n == "grok" else None)
    monkeypatch.setattr(
        "sessions.storage.resolve_session_path",
        lambda target, name_only=False: ("/tmp/.grok/sessions/cwd/9c1dd10e-f5b1-4303-a6f9-eadefdc83a58/updates.jsonl", "9c1dd10e-f5b1-4303-a6f9-eadefdc83a58"),
    )
    monkeypatch.setattr("sessions.storage._first_user_query", lambda p: "orig")
    monkeypatch.setattr(proc, "resolve_resume_session_name", lambda uid, query="": "Cursor-S12")
    monkeypatch.setattr(
        proc,
        "load_session_metadata",
        lambda n: {"session": n, "engine": "grok", "tier": "cheap", "model": "composer-1", "prompt": "orig"},
    )
    rc = proc.resume_tracked_session("9c1dd10e")
    assert rc == 0
    assert captured["tier"] == "cheap"
    assert captured["session_name"] == "Cursor-S12"
    args = captured["dispatch_args"]
    assert args[args.index("--model") + 1] == "composer-1"


def test_resume_live_session_attaches(tmp_path, monkeypatch):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path / "sess"))
    monkeypatch.setenv("ATOOLS_LOG_DIR", str(tmp_path / "logs"))
    attached = []
    monkeypatch.setattr(proc, "list_active_tmux_sessions", lambda: {"Cursor-S12": 1.0})
    monkeypatch.setattr(
        proc,
        "attach_session",
        lambda n, **k: attached.append((n, dict(k))) or 0,
    )
    monkeypatch.setattr(proc, "load_session_metadata", lambda n: {"session": n, "prompt": "x"})
    monkeypatch.setattr(
        "sessions.storage.resolve_session_path",
        lambda target, name_only=False: ("/tmp/.grok/sessions/cwd/9c1dd10e-f5b1-4303-a6f9-eadefdc83a58/updates.jsonl", "9c1dd10e-f5b1-4303-a6f9-eadefdc83a58"),
    )
    monkeypatch.setattr("sessions.storage._first_user_query", lambda p: "You are Cursor-S12")
    monkeypatch.setattr(proc, "resolve_resume_session_name", lambda uid, query="": "Cursor-S12")
    rc = proc.resume_tracked_session("9c1dd10e")
    assert rc == 0
    assert attached[0][0] == "Cursor-S12"
    assert attached[0][1].get("force_tmux") is None
    assert attached[0][1].get("wait_followup") is not True


def test_prepare_live_tmux_enables_mouse_scroll(monkeypatch):
    calls = []
    monkeypatch.setattr(proc.shutil, "which", lambda n: "/usr/bin/tmux")
    monkeypatch.setattr(
        proc.subprocess,
        "run",
        lambda cmd, **k: calls.append(list(cmd)) or type("R", (), {"returncode": 0})(),
    )
    proc.prepare_live_tmux("stream_remedy")
    joined = [" ".join(c) for c in calls]
    assert any("mouse on" in j for j in joined)
    assert any("history-limit 50000" in j for j in joined)
    assert any("alternate-screen off" in j for j in joined)


def test_attach_session_defaults_to_tmux_and_stream_is_opt_in(monkeypatch):
    calls = []
    streamed = []
    monkeypatch.setenv("TMUX", "")
    monkeypatch.setattr(proc, "list_active_tmux_sessions", lambda: {"live-sess": 1.0})
    monkeypatch.setattr(proc, "prepare_live_tmux", lambda n: None)
    monkeypatch.setattr(proc, "stream_session", lambda n, **k: streamed.append(n) or 0)
    monkeypatch.setattr(
        "core.terminal.is_simple_tty",
        lambda: False,
    )
    monkeypatch.setattr(
        proc.subprocess,
        "run",
        lambda cmd, **k: calls.append(list(cmd)) or type("R", (), {"returncode": 0})(),
    )
    assert proc.attach_session("live-sess") == 0
    assert streamed == []
    assert calls and calls[0][:2] == ["tmux", "attach-session"]

    calls.clear()
    assert proc.attach_session("live-sess", force_tmux=False) == 0
    assert streamed == ["live-sess"]

    streamed.clear()
    monkeypatch.setenv("TMUX", "/tmp/tmux-0/default,1,0")
    assert proc.attach_session("live-sess", force_tmux=True) == 0
    assert streamed == []
    assert calls and calls[0][:2] == ["tmux", "switch-client"]
    assert calls[0][-1] == "live-sess"


def test_explorer_depth_filters_main_and_sub():
    from sessions.cli import (
        explorer_is_main_depth,
        explorer_is_sub_depth,
        filter_explorer_records,
        take_recent_main_history,
    )

    untagged = {"label": "hotfix", "session": "hotfix"}
    l0 = {"label": "fleet-upgrades-L0", "session": "fleet-upgrades-L0"}
    l1 = {"label": "fleet-upgrades-L1", "session": "fleet-upgrades-L1"}
    l2 = {"label": "worker-L2", "session": "worker-L2"}
    l10 = {"label": "leaf-L10", "session": "leaf-L10"}
    untitled = {"label": "—", "session": ""}
    # Cursor NAME must not classify depth.
    named_only = {"name": "spawn-L2", "label": "hotfix", "session": "hotfix"}

    assert explorer_is_main_depth(untagged)
    assert explorer_is_main_depth(l0)
    assert explorer_is_main_depth(l1)
    assert explorer_is_main_depth(untitled)
    assert explorer_is_main_depth(named_only)
    assert not explorer_is_sub_depth(named_only)
    assert explorer_is_sub_depth(l2)
    assert explorer_is_sub_depth(l10)
    assert not explorer_is_main_depth(l2)

    records = [l2, l1, untagged, l10, l0]
    assert [r["label"] for r in filter_explorer_records(records, "main")] == [
        "fleet-upgrades-L1", "hotfix", "fleet-upgrades-L0",
    ]
    assert [r["label"] for r in filter_explorer_records(records, "sub")] == [
        "worker-L2", "leaf-L10",
    ]
    assert filter_explorer_records(records, "all") == records

    hist = [
        {"uuid": "11111111", "label": "a-L2"},
        {"uuid": "22222222", "label": "b-L1"},
        {"uuid": "33333333", "label": "c"},
        {"uuid": "44444444", "label": "d-L3"},
        {"uuid": "55555555", "label": "e-L0"},
        {"uuid": "66666666", "label": "f-L1"},
        {"uuid": "77777777", "label": "g-L1"},
    ]
    recent = take_recent_main_history(hist, active_keys={"22222222"}, limit=5)
    assert [r["uuid"] for r in recent] == [
        "33333333", "55555555", "66666666", "77777777",
    ]


def test_resume_goose_session(tmp_path, monkeypatch):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path / "sess"))
    monkeypatch.setenv("ATOOLS_LOG_DIR", str(tmp_path / "logs"))
    (tmp_path / "sess").mkdir()
    captured = {}

    def fake_spawn(**kwargs):
        captured.update(kwargs)
        return 0

    monkeypatch.setattr(proc, "list_active_tmux_sessions", lambda: {})
    monkeypatch.setattr(proc, "spawn_detached_session", fake_spawn)
    monkeypatch.setattr(proc, "wait_for_followup_prompt", lambda *a, **k: True)
    monkeypatch.setattr(proc, "attach_session", lambda n, **k: 0)
    monkeypatch.setattr(proc.shutil, "which", lambda n: "/bin/goose" if n == "goose" else None)
    monkeypatch.setattr(
        "sessions.storage.resolve_session_path",
        lambda target, name_only=False: ("goose:20261106_26", "20261106_26"),
    )
    monkeypatch.setattr("sessions.storage._first_user_query", lambda p: "goose prompt")
    monkeypatch.setattr(proc, "load_session_metadata", lambda n: None)

    rc = proc.resume_tracked_session("20261106_26")
    assert rc == 0
    assert captured["engine"] == "goose"
    assert captured["session_name"] == "none-20261106_26"
    assert "--resume" in captured["dispatch_args"]
    assert "20261106_26" in captured["dispatch_args"]


def test_resume_cursor_session_show_preview_false(monkeypatch):
    from sessions.cli import resume_cursor_session

    shown = []
    resumed = []
    monkeypatch.setattr("sessions.cli.show_session", lambda *a, **k: shown.append(a))
    monkeypatch.setattr("router.process.resume_tracked_session", lambda *a, **k: resumed.append(a) or 0)

    resume_cursor_session("dummy_id", show_preview=False)
    assert shown == []
    assert len(resumed) == 1
