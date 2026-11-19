import sqlite3
from pathlib import Path
from unittest.mock import patch

from router import empty_turn_guard as g


def _make_goose_db(path: Path, rows: list[tuple[str, str, str]]) -> Path:
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE messages ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "session_id TEXT, "
        "role TEXT, "
        "content_json TEXT)"
    )
    con.executemany(
        "INSERT INTO messages (session_id, role, content_json) VALUES (?, ?, ?)",
        rows,
    )
    con.commit()
    con.close()
    return path


def test_out_zero_idle_detected():
    pane = (
        "  ⏱ 1m 10s\n"
        "Cost: $0.0012 USD (1000 tokens: in 1000, out 0)\n"
        "> Enter to send · Ctrl+J newline\n"
        ">\n"
    )
    sig = g._looks_empty_turn_idle(pane)
    assert "out 0)" in sig


def test_out_nonzero_with_db_empty_assistant_detected(tmp_path, monkeypatch):
    db = _make_goose_db(
        tmp_path / "sessions.db",
        [
            ("20261119_6", "user", '[{"type":"text","text":"<turn-context>"}]'),
            ("20261119_6", "assistant", "[]"),
        ],
    )
    monkeypatch.setattr(g, "_GOOSE_DB_PATH", str(db))
    pane = (
        "  ⏱ 1m 41s\n"
        "Cost: $0.0033 USD (19889 tokens: in 19869 (17345 cache read), out 20)\n"
        "> Enter to send · Ctrl+J newline\n"
        ">\n"
    )
    sig = g._looks_empty_turn_idle(pane, goose_sid="20261119_6")
    assert sig == "db_empty:20261119_6:2"


def test_out_nonzero_with_nonempty_assistant_not_flagged(tmp_path, monkeypatch):
    db = _make_goose_db(
        tmp_path / "sessions.db",
        [
            ("20261119_6", "assistant", '[{"type":"text","text":"All done."}]'),
        ],
    )
    monkeypatch.setattr(g, "_GOOSE_DB_PATH", str(db))
    pane = (
        "All done.\n"
        "Cost: $0.0033 USD (19889 tokens: in 19869, out 20)\n"
        "> Enter to send · Ctrl+J newline\n"
        ">\n"
    )
    assert g._looks_empty_turn_idle(pane, goose_sid="20261119_6") == ""


def test_out_nonzero_with_trailing_user_row_not_flagged(tmp_path, monkeypatch):
    db = _make_goose_db(
        tmp_path / "sessions.db",
        [
            ("20261119_6", "assistant", "[]"),
            ("20261119_6", "user", '[{"type":"text","text":"continue"}]'),
        ],
    )
    monkeypatch.setattr(g, "_GOOSE_DB_PATH", str(db))
    pane = (
        "Cost: $0.0033 USD (19889 tokens: in 19869, out 20)\n"
        "> Enter to send · Ctrl+J newline\n"
        ">\n"
    )
    assert g._looks_empty_turn_idle(pane, goose_sid="20261119_6") == ""


def test_not_idle_streaming_not_flagged(tmp_path, monkeypatch):
    db = _make_goose_db(
        tmp_path / "sessions.db",
        [("20261119_6", "assistant", "[]")],
    )
    monkeypatch.setattr(g, "_GOOSE_DB_PATH", str(db))
    pane = (
        "Cost: $0.0012 USD (1000 tokens: in 1000, out 0)\n"
        "◓  Migrating to better solutions...  (Ctrl+C to interrupt)\n"
    )
    assert g._looks_empty_turn_idle(pane, goose_sid="20261119_6") == ""


def test_find_goose_session_id_parses_banner():
    sample = (
        "    __( O)>  ● new session · google gemini-3.8-flash\n"
        "   \\____)    20261119_6 · /root\n"
        "     L L     goose is ready\n"
    )
    with patch("router.empty_turn_guard.subprocess.run") as mock_run:
        mock_run.return_value.returncode = 0
        mock_run.return_value.stdout = sample
        assert g._find_goose_session_id("xc4-6-r12-census-L0") == "20261119_6"
        args = mock_run.call_args[0][0]
        assert args[-2:] == ["-S", "-"]
