import json

import pytest

from sessions.cli import (
    DEFAULT_RESUME_LAST_TURNS,
    _run_resume_command,
    format_session_markdown,
    opening_turns_banner,
    parse_last_turns,
    slice_last_user_turns,
    show_session,
)


def test_parse_last_turns_all_and_int():
    assert parse_last_turns("3") == 3
    assert parse_last_turns("0") == 0
    assert parse_last_turns("all") is None
    assert parse_last_turns("FULL") is None
    with pytest.raises(ValueError):
        parse_last_turns("nope")


def test_slice_last_user_turns_keeps_agent_after_cut():
    dialogue = [
        ["USER", "one"],
        ["AGENT", "a1"],
        ["USER", "two"],
        ["TOOL", "t"],
        ["AGENT", "a2"],
        ["USER", "three"],
        ["AGENT", "a3"],
        ["USER", "four"],
        ["AGENT", "a4"],
    ]
    shown, n, total = slice_last_user_turns(dialogue, 3)
    assert total == 4
    assert n == 3
    assert shown[0] == ["USER", "two"]
    assert shown[-1] == ["AGENT", "a4"]
    all_shown, n_all, total_all = slice_last_user_turns(dialogue, None)
    assert n_all == total_all == 4
    assert all_shown == dialogue
    empty, z, tot = slice_last_user_turns(dialogue, 0)
    assert empty == [] and z == 0 and tot == 4


def test_opening_turns_banner():
    assert "last 3 of 47" in opening_turns_banner(3, 47, resuming=True)
    assert opening_turns_banner(47, 47, resuming=True).startswith("Opening all 47")
    assert opening_turns_banner(3, 47, resuming=False).startswith("Showing")


def test_default_resume_window_is_three():
    assert DEFAULT_RESUME_LAST_TURNS == 3


def test_run_resume_parses_sha_plus_number(monkeypatch):
    captured = {}

    def fake_resume(target, detach=False, watchdog="8h", name_only=False, last_turns=3):
        captured.update(
            target=target,
            detach=detach,
            watchdog=watchdog,
            name_only=name_only,
            last_turns=last_turns,
        )
        return 0

    monkeypatch.setattr("sessions.cli.resume_cursor_session", fake_resume)
    assert _run_resume_command(["deadbeef", "--resume", "8"]) == 0
    assert captured["target"] == "deadbeef"
    assert captured["last_turns"] == 8
    captured.clear()
    assert _run_resume_command(["--resume", "deadbeef", "--last", "all"]) == 0
    assert captured["last_turns"] is None
    captured.clear()
    assert _run_resume_command(["--resume", "deadbeef"]) == 0
    assert captured["last_turns"] == 3


def test_show_session_depth_and_last(tmp_path, monkeypatch, capsys):
    uid = "11111111-2222-3333-4444-555555555555"
    transcript = tmp_path / "transcript.jsonl"
    lines = []
    for i in range(1, 6):
        lines.append(json.dumps({"role": "user", "message": {"content": [{"type": "text", "text": f"user {i}"}]}}))
        lines.append(json.dumps({"role": "assistant", "message": {"content": [{"type": "text", "text": f"agent {i}"}]}}))
    transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")
    monkeypatch.setattr(
        "sessions.cli.resolve_session_path",
        lambda target, name_only=False: (str(transcript), uid),
    )
    monkeypatch.setattr(
        "sessions.cli.get_session_meta",
        lambda _uid: {
            "title": "Demo",
            "model": "grok-4",
            "created_utc": "N/A",
            "updated_utc": "N/A",
            "duration": "1m",
            "cwd": str(tmp_path),
        },
    )
    monkeypatch.setattr("sessions.cli.enrich_meta_from_transcript", lambda meta, _p: meta)

    show_session("11111111", depth_only=True)
    depth = capsys.readouterr().out
    assert "SESSION DEPTH" in depth
    assert "5 user turns" in depth
    assert "user 1" not in depth

    show_session("11111111", last_turns=3, resuming=True)
    preview = capsys.readouterr().out
    assert "SESSION AUDIT" in preview
    assert "Opening last 3 of 5 user turns" in preview
    assert "user 1" not in preview
    assert "user 2" not in preview
    assert "user 3" in preview
    assert "user 5" in preview
    assert "history replay is skipped" in preview.lower()

    show_session("11111111", markdown=True)
    md = capsys.readouterr().out
    assert md.startswith("# 11111111")
    assert "Telegram" not in md
    assert "## 👤 User" in md
    assert "> user 1" in md
    assert "## ✅ Ready" in md
    assert "agent 5" in md
    assert "SESSION AUDIT" not in md
    assert "═" not in md


def test_format_session_markdown_quotes_user_and_fences_shell():
    md = format_session_markdown(
        {
            "full_id": "abcd1234-ffff",
            "label": "hotfix",
            "meta": {
                "title": "Telegram Topic Stuck",
                "model": "grok",
                "created_utc": "now",
                "updated_utc": "later",
                "duration": "1m",
                "cwd": "/tmp",
            },
            "user_turns": 1,
            "agent_turns": 1,
            "tool_calls": 1,
            "realized_cost": 0.12,
            "dialogue": [
                ["USER", "please attach this"],
                ["THOUGHT", "**plan**\nthinking"],
                ["DRAFT", "partial"],
                ["TOOL", "ignored tty", "Shell", {"command": "ls -l\necho hi", "description": "list"}],
                ["AGENT", "Done.\n\n- item one"],
            ],
        }
    )
    assert md.startswith("# hotfix")
    assert "Telegram Topic" not in md
    assert "## 👤 User" in md
    assert "📱" not in md
    assert "## 🧠 Mulling:" in md
    assert "## ✍️ Draft" in md
    assert "> please attach this" in md
    assert "```bash" in md
    assert "ls -l" in md
    assert "## ✅ Ready" in md
    assert "- item one" in md


def test_resume_tracked_skips_history_replay(tmp_path, monkeypatch):
    from router import process as proc

    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path / "sess"))
    monkeypatch.setenv("ATOOLS_LOG_DIR", str(tmp_path / "logs"))
    (tmp_path / "sess").mkdir()
    captured = {}

    def fake_spawn(**kwargs):
        captured.update(kwargs)
        return 0

    monkeypatch.setattr(proc, "list_active_tmux_sessions", lambda: {})
    monkeypatch.setattr(proc, "spawn_detached_session", fake_spawn)
    attached = []
    monkeypatch.setattr(proc, "wait_for_followup_prompt", lambda *a, **k: True)
    monkeypatch.setattr(
        proc,
        "attach_session",
        lambda n, **k: attached.append(k.get("force_tmux")) or 0,
    )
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
    assert proc.resume_tracked_session("deadbeef") == 0
    assert captured["auto_stream"] is False
    assert attached == [None]


def test_show_session_missing_ok_does_not_exit(monkeypatch):
    monkeypatch.setattr(
        "sessions.cli.resolve_session_path",
        lambda target, name_only=False: (None, None),
    )
    assert show_session("missing", missing_ok=True) is False


def test_preview_session_turns_falls_back_to_label(monkeypatch):
    from sessions.cli import _preview_session_turns

    seen = []

    def fake_show(target, last_turns=3, resuming=False, missing_ok=False, **_k):
        seen.append(target)
        return target == "hotfix"

    monkeypatch.setattr("sessions.cli.show_session", fake_show)
    _preview_session_turns({
        "id": "hotfix",
        "data": {"session": "hotfix", "chat_id": "nope-id"},
    })
    assert seen[0] == "nope-id"
    assert "hotfix" in seen


def test_echo_forwarded_keys_visible_and_backspace():
    from router.process import echo_forwarded_keys

    assert echo_forwarded_keys(b"hello") == "hello"
    assert echo_forwarded_keys(b"hi\r") == "hi\n"
    assert "\n" not in echo_forwarded_keys(b"abc")
    assert echo_forwarded_keys(b"ab\x7f") == "ab\b \b"
    assert "\x1b" not in echo_forwarded_keys(b"x\x1b[2J\x1b[30m\x1b[40my")
    assert echo_forwarded_keys(b"x\x1b[30m\x1b[40my") == "xy"
    buf = list("hello world")
    shown = echo_forwarded_keys(b"\x1b\x7f", buf)
    assert "".join(buf) == "hello "
    assert shown == "\b \b" * 5


def test_wait_followup_forwards_keys_on_tick(monkeypatch):
    from router import process as proc

    ticks = []
    monkeypatch.setattr(proc, "list_active_tmux_sessions", lambda: {"sess": 1})
    monkeypatch.setattr(
        "router.engines.tmux_io.capture_pane",
        lambda n: "→ Add a follow-up",
    )
    monkeypatch.setattr(
        "router.engines.pane.pane_looks_idle_at_followup",
        lambda p: ticks.append("idle") or True,
    )
    assert proc.wait_for_followup_prompt("sess", timeout=1, on_tick=lambda: ticks.append("tick")) is True
    assert ticks[0] == "tick"
    assert "idle" in ticks


def test_pane_snapshot_strips_csi_and_prints(monkeypatch, capsys):
    from router import process as proc

    monkeypatch.setattr(
        "router.engines.tmux_io.capture_pane",
        lambda n: "\x1b[H\x1b[2J🤖 AGENT\nhello\n→ Add a follow-up\n",
    )
    text = proc.pane_snapshot_text("sess")
    assert "hello" in text
    assert "follow-up" in text
    assert "\x1b" not in text
    proc.print_pane_snapshot("sess")
    out = capsys.readouterr().out
    assert "hello" in out
    assert "follow-up" in out
