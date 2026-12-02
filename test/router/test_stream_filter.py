from core.terminal import SimpleStreamFilter, is_simple_tty


def test_simple_filter_drops_repeated_tui_frames():
    filt = SimpleStreamFilter()
    frame = (
        "I'll inspect the stream path.\n"
        "Read process.py\n"
        "Working 12s\n"
    )
    # Cursor redraws the same pane (CUP/ED) several times per second.
    chunk = "\x1b[H\x1b[2J" + frame
    out = filt.feed(chunk + chunk + chunk)
    assert out.count("I'll inspect the stream path.") == 1
    assert out.count("Read process.py") == 1
    assert "Working 12s" not in out


def test_simple_filter_keeps_new_lines_after_redraw():
    filt = SimpleStreamFilter()
    first = "\x1b[HI'll inspect the stream path.\nRead process.py\n"
    second = "\x1b[HI'll inspect the stream path.\nRead process.py\nGrep stream_session\n"
    assert "Grep stream_session" not in filt.feed(first)
    out = filt.feed(second)
    assert out.count("I'll inspect the stream path.") == 0
    assert "Grep stream_session" in out


def test_xterm_ssh_is_not_simple_tty(monkeypatch):
    monkeypatch.delenv("ATOOLS_SIMPLE_TTY", raising=False)
    monkeypatch.delenv("ISH", raising=False)
    monkeypatch.delenv("COLORTERM", raising=False)
    monkeypatch.delenv("TERM_PROGRAM", raising=False)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr("core.terminal.shutil.get_terminal_size", lambda fallback=(80, 24): type("T", (), {"columns": 120, "lines": 40})())
    assert is_simple_tty() is False
