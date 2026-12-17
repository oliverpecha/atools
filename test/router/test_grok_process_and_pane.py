"""Unit tests for Grok 3-way resume guard, live process discovery, and GrokPaneAdapter."""
from __future__ import annotations

import subprocess
from pathlib import Path

from router import process as proc
from router.engines.pane import CursorPaneAdapter, GrokPaneAdapter, get_pane_adapter


def test_is_grok_agent_argv_strict_executable_matching():
    assert proc.is_grok_agent_argv(["/root/.grok/bin/agent-host", "--model", "grok-4.7-medium"])
    assert proc.is_grok_agent_argv(["grok", "-p", "hello"])
    assert proc.is_grok_agent_argv(["/root/.grok/downloads/agent-host-2.0.15-linux-x86_64"])
    assert proc.is_grok_agent_argv(["/opt/grok/downloads/agent-host-2.0.15"])
    assert not proc.is_grok_agent_argv(["python3", "-c", "print('grok')"])
    assert not proc.is_grok_agent_argv(["vim", "grok_cli.py"])


def test_chat_id_from_fd_path_recognizes_grok_sessions_layout():
    p = "/root/.grok/sessions/%2Froot%2Fatools/0195b111-2222-7000-8000-111122223333/updates.jsonl"
    assert proc.chat_id_from_fd_path(p) == "0195b111-2222-7000-8000-111122223333"


def test_grok_pane_adapter_is_distinct_from_cursor_adapter():
    grok_ad = get_pane_adapter("grok")
    grok_cli_ad = get_pane_adapter("grok-cli")
    cursor_ad = get_pane_adapter("cursor")
    assert isinstance(grok_ad, GrokPaneAdapter)
    assert isinstance(grok_cli_ad, GrokPaneAdapter)
    assert isinstance(cursor_ad, CursorPaneAdapter)
    assert not isinstance(grok_ad, CursorPaneAdapter)
    assert grok_ad._is_bottom_footer_line("atools │ Grok 4.7 Medium │ 12% ctx")


def test_resume_historical_cursor_session_fails_fast(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path / "sess"))
    monkeypatch.setenv("ATOOLS_LOG_DIR", str(tmp_path / "logs"))
    (tmp_path / "sess").mkdir()
    monkeypatch.setattr(proc, "list_active_tmux_sessions", lambda: {})
    monkeypatch.setattr(
        "sessions.storage.resolve_session_path",
        lambda target, name_only=False: (str(tmp_path / "cur.jsonl"), "aaaa1111-2222-3333-4444-555566667777"),
    )
    monkeypatch.setattr("sessions.storage._first_user_query", lambda p: "legacy prompt")
    monkeypatch.setattr(proc, "load_session_metadata", lambda n: {"engine": "cursor", "model": "cursor-grok-4.6-medium"})

    # Must fail fast even if caller explicitly passes engine="grok"
    rc = proc.resume_tracked_session("aaaa1111", engine="grok")
    assert rc == 1
    err = capsys.readouterr().err
    assert "Historical Cursor Agent session cannot be resumed under Grok CLI" in err


def test_resume_grok_session_uses_grok_binary_auth_and_flags(tmp_path, monkeypatch):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path / "sess"))
    monkeypatch.setenv("ATOOLS_LOG_DIR", str(tmp_path / "logs"))
    (tmp_path / "sess").mkdir()

    fake_grok = tmp_path / "agent-host"
    fake_grok.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    fake_grok.chmod(0o755)
    monkeypatch.setenv("ATOOLS_GROK_BIN", str(fake_grok))
    monkeypatch.delenv("ATOOLS_GROK_ALWAYS_APPROVE", raising=False)
    monkeypatch.delenv("XAI_API_KEY", raising=False)

    monkeypatch.setattr(proc, "list_active_tmux_sessions", lambda: {})
    monkeypatch.setattr(proc, "wait_for_followup_prompt", lambda *a, **k: True)
    monkeypatch.setattr(proc, "attach_session", lambda n, **k: 0)
    monkeypatch.setattr(
        proc.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="user@example.com\n", stderr=""),
    )
    monkeypatch.setattr(
        "sessions.storage.resolve_session_path",
        lambda target, name_only=False: (
            str(tmp_path / ".grok" / "sessions" / "cwd" / "0195b111-2222-7000-8000-111122223333" / "updates.jsonl"),
            "0195b111-2222-7000-8000-111122223333",
        ),
    )
    monkeypatch.setattr("sessions.storage._first_user_query", lambda p: "orig prompt")
    monkeypatch.setattr(proc, "resolve_resume_session_name", lambda uid, query="": "grok-sess")
    monkeypatch.setattr(
        proc,
        "load_session_metadata",
        lambda n: {"session": n, "engine": "grok", "tier": "balanced", "model": "grok-4.7-medium", "prompt": "orig prompt"},
    )
    captured = {}
    def _fake_spawn(**kwargs):
        captured.update(kwargs)
        return 0
    monkeypatch.setattr(proc, "spawn_detached_session", _fake_spawn)

    rc = proc.resume_tracked_session("0195b111", followup="continue")
    assert rc == 0
    assert captured["engine"] == "grok"
    assert captured["engine_script"] == str(fake_grok)
    assert "--no-auto-update" in captured["dispatch_args"]
    assert "--permission-mode" in captured["dispatch_args"]
    assert "auto" in captured["dispatch_args"]
    assert "--always-approve" not in captured["dispatch_args"]
    assert "--rules" in captured["dispatch_args"]
    rules = captured["dispatch_args"][captured["dispatch_args"].index("--rules") + 1]
    assert ".tg_attach" in rules
    assert "continue" not in rules
    assert "--resume" in captured["dispatch_args"]
    assert "0195b111-2222-7000-8000-111122223333" in captured["dispatch_args"]
    assert "continue" in captured["dispatch_args"]

def test_grok_pane_adapter_2_0_15_tui_extract() -> None:
    from router.engines.pane import extract_pane_answer, pane_looks_idle_at_followup

    pane = (
        "~                                                                       17k / 256k │ [Dashboard]\n"
        "❯ Reply with one short sentence confirming Grok CLI is live.\n"
        "◆ Thought for 0.5s\n"
        "Grok CLI is live.\n"
        "Worked for 4.3s\n"
        "Run /doctor for details and fixes\n"
        "╭──────────────────────────────────────────────────────────────────────────────╮\n"
        "│ ❯                                                                            │\n"
        "╰──────────────────────────────────────────────── Grok 4.7 (low) · auto-review ─╯\n"
        "Shift+Tab:mode  │  Ctrl+x:shortcuts                                    [unified]\n"
    )
    assert pane_looks_idle_at_followup(pane, engine="grok") is True
    assert extract_pane_answer(pane, prompt="Reply with one short sentence confirming Grok CLI is live.", engine="grok") == "Grok CLI is live."


def test_inject_live_reply_grok_tui_sends_keys(monkeypatch) -> None:
    from router.engines import tmux_io

    pane = (
        "~                                                                       17k / 256k │ [Dashboard]\n"
        "╭──────────────────────────────────────────────────────────────────────────────╮\n"
        "│ ❯                                                                            │\n"
        "╰──────────────────────────────────────────────── Grok 4.7 (low) · auto-review ─╯\n"
        "Shift+Tab:mode  │  Ctrl+x:shortcuts                                    [unified]\n"
    )
    sent_cmds = []
    monkeypatch.setattr(tmux_io.shutil, "which", lambda name: "/usr/bin/tmux")
    monkeypatch.setattr(
        tmux_io,
        "_tg_hook",
        lambda name, default: (
            (lambda s: pane)
            if name == "capture_pane"
            else ((lambda s, p="": False) if name == "_is_goose_session" else ((lambda s: "grok") if name == "_session_engine" else default))
        ),
    )
    monkeypatch.setattr(
        tmux_io.subprocess,
        "run",
        lambda cmd, **kw: sent_cmds.append(cmd) or subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""),
    )
    monkeypatch.setattr(tmux_io.time, "sleep", lambda _s: None)

    assert tmux_io.inject_live_reply("uat-08_grok", "Run rm -f /tmp/test") is True
    assert sent_cmds == [
        ["tmux", "send-keys", "-t", "uat-08_grok", "-l", "Run rm -f /tmp/test"],
        ["tmux", "send-keys", "-t", "uat-08_grok", "C-m"],
    ]


def test_inject_live_reply_grok_busy_composer_still_sends_keys(monkeypatch) -> None:
    import subprocess

    from router.engines import tmux_io
    from router.engines.pane import grok_composer_accepts_followup, pane_looks_idle_at_followup

    pane = (
        "⠙ Reading the router  1.2s\n"
        "╭──────────────────────────────────────╮\n"
        "│ ❯                                      │\n"
        "╰──────────────── Grok 4.7 · auto-review ─╯\n"
        "Shift+Tab:mode\n"
    )
    assert pane_looks_idle_at_followup(pane, engine="grok") is False
    assert grok_composer_accepts_followup(pane) is True
    sent_cmds = []
    monkeypatch.setattr(tmux_io.shutil, "which", lambda name: "/usr/bin/tmux")
    monkeypatch.setattr(
        tmux_io,
        "_tg_hook",
        lambda name, default: (
            (lambda s: pane)
            if name == "capture_pane"
            else ((lambda s, p="": False) if name == "_is_goose_session" else ((lambda s: "grok") if name == "_session_engine" else default))
        ),
    )
    monkeypatch.setattr(
        tmux_io.subprocess,
        "run",
        lambda cmd, **kw: sent_cmds.append(cmd) or subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""),
    )
    monkeypatch.setattr(tmux_io.time, "sleep", lambda _s: None)

    assert tmux_io.inject_live_reply("uat-08_grok", "continue from telegram") is True
    assert sent_cmds[0][-1] == "continue from telegram"
    assert sent_cmds[1][-1] == "C-m"


def test_grok_composer_with_draft_does_not_accept_followup() -> None:
    from router.engines.pane import grok_composer_accepts_followup

    pane = "⠙ Reading  1s\n│ ❯ already typing │\n"
    assert grok_composer_accepts_followup(pane) is False


def test_grok_visible_thoughts_keep_answer_out_of_collapsed_header() -> None:
    from router.engines.pane import grok_visible_thoughts

    open_pane = (
        "❯ do the thing\n"
        "Thinking...\n"
        "The cutover branch is on f8219f2 and follow-ups stay queued.\n"
        "│ ❯ │\n"
    )
    open_blocks = grok_visible_thoughts(open_pane)
    assert len(open_blocks) == 1
    assert open_blocks[0]["closed"] is False
    assert "f8219f2" in str(open_blocks[0]["text"])

    closed_pane = (
        "❯ do the thing\n"
        "Thinking...\n"
        "The cutover branch is on f8219f2 and follow-ups stay queued.\n"
        "⠙ shell ls  1.2s\n"
        "│ ❯ │\n"
    )
    closed_blocks = grok_visible_thoughts(closed_pane)
    assert closed_blocks[0]["closed"] is True
    assert "f8219f2" in str(closed_blocks[0]["text"])

    collapsed = (
        "❯ do the thing\n"
        "◆ Thought for 1.2s\n"
        "The final answer is ready.\n"
        "Worked for 4s\n"
        "│ ❯ │\n"
    )
    collapsed_blocks = grok_visible_thoughts(collapsed)
    assert collapsed_blocks[0]["collapsed"] is True
    assert collapsed_blocks[0]["text"] == ""
    assert all("final answer" not in str(b["text"]) for b in collapsed_blocks)


def test_grok_pane_adapter_promptless_welcome_is_idle() -> None:
    from router.engines.pane import pane_looks_idle_at_followup

    pane = (
        "               Welcome to the new Grok Build!\n"
        "  ╭──────────────────────────────────────────────────────────────────────────╮\n"
        "  │ ❯                                                                        │\n"
        "  ╰───────────────────────────────────────────────────── Auto · auto-review ─╯\n"
        "                                                  Grok Build  2.0.15 [unified]\n"
    )
    assert pane_looks_idle_at_followup(pane, engine="grok") is True


def test_grok_pane_adapter_extracts_clean_2_0_15_answer() -> None:
    from router.engines.pane import extract_pane_answer

    pane = (
        "    ~                                                   15k / 256k │ [Dashboard]\n"
        "       ❯ Reply with ONLY the word PINEAPPLE.                           3:49 PM\n"
        "       ◆ Thought for 0.3s\n"
        "       PINEAPPLE                                                       3:49 PM\n"
        "       Worked for 3.0s\n"
        "                                              Run /doctor for details and fixes\n"
        "    ╭──────────────────────────────────────────────────────────────────────────╮\n"
        "    │ ❯                                                                        │\n"
        "    ╰───────────────────────────────────────────────────── Auto · auto-review ─╯\n"
        "    Shift+Tab:mode  │  Ctrl+x:shortcuts                                [unified]\n"
    )
    ans = extract_pane_answer(pane, prompt="Reply with ONLY the word PINEAPPLE.", engine="grok")
    assert ans == "PINEAPPLE"
