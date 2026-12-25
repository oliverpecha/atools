"""Tier-1: persist the final TUI snapshot after alt-screen restore."""
from __future__ import annotations

import sys

import pytest

from qctl import scheduler, tui

_FRAME = "QCTL FINAL SNAPSHOT FRAME"
_ALT_ENTER = "\033[?1049h"
_ALT_LEAVE = "\033[?1049l"


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.setenv("QCTL_ROOT", str(tmp_path))
    queue = scheduler.QueueContext()
    queue.ensure_dirs()
    return queue


def _stub_dashboard(monkeypatch, frame: str = _FRAME) -> None:
    monkeypatch.setattr(tui, "render_dashboard", lambda _ctx, color=True: frame)


def _interrupt_after_first_frame(monkeypatch) -> None:
    def _boom(_interval):
        raise KeyboardInterrupt

    monkeypatch.setattr(tui.time, "sleep", _boom)


def test_interactive_tty_persists_final_snapshot_after_alt_screen_restore(
    ctx, monkeypatch, capsys
):
    _stub_dashboard(monkeypatch)
    _interrupt_after_first_frame(monkeypatch)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)

    rc = tui.cmd_status(ctx, [])
    out = capsys.readouterr().out

    assert rc == 0
    assert _ALT_ENTER in out
    assert _FRAME in out
    leave_at = out.rfind(_ALT_LEAVE)
    assert leave_at != -1
    after_restore = out[leave_at + len(_ALT_LEAVE) :]
    assert after_restore.startswith(_FRAME + "\n")
    assert after_restore == _FRAME + "\n"


def test_once_on_tty_skips_alt_screen_and_prints_frame_once(ctx, monkeypatch, capsys):
    _stub_dashboard(monkeypatch)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)

    rc = tui.cmd_status(ctx, ["--once"])
    out = capsys.readouterr().out

    assert rc == 0
    assert _ALT_ENTER not in out
    assert _ALT_LEAVE not in out
    assert out.count(_FRAME) == 1
    assert out.endswith(_FRAME + "\n")


def test_md_returns_none_for_markdown_renderer(ctx, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)

    assert tui.cmd_status(ctx, ["--md"]) is None
    assert capsys.readouterr().out == ""


def test_non_tty_without_tui_returns_none(ctx, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)

    assert tui.cmd_status(ctx, []) is None
    assert capsys.readouterr().out == ""


def test_non_tty_with_tui_prints_once_without_alt_screen(ctx, monkeypatch, capsys):
    _stub_dashboard(monkeypatch)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)

    rc = tui.cmd_status(ctx, ["--tui"])
    out = capsys.readouterr().out

    assert rc == 0
    assert _ALT_ENTER not in out
    assert _ALT_LEAVE not in out
    assert out.count(_FRAME) == 1
    assert out.endswith(_FRAME + "\n")
