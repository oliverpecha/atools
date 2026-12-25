"""Tripwire scan is sprint-scoped and deduplicates hits (WI-S3CBG8-ACTL_TRIPWIRE_SCOPE)."""
from __future__ import annotations

from pathlib import Path

import pytest

from actl.layout import Layout
from actl.session import scan_tripwires

TAG = "2026-12-25_s3cbg-tripwire"


def _layout(tmp_path: Path) -> Layout:
    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    return layout


def _write_jsonl(path: Path, line: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(line + "\n", encoding="utf-8")


def test_unset_cursor_home_ignores_global_home_jsonl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = _layout(tmp_path)
    fake_home = tmp_path / "home"
    _write_jsonl(
        fake_home / ".cursor" / "projects" / "other-worktree" / "dirty.jsonl",
        "records/s3cbg-global-home-leak",
    )
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.delenv("ATOOLS_CURSOR_HOME", raising=False)

    hits = scan_tripwires(layout, TAG, 1, log_path=tmp_path / "missing.log")
    excerpts = [h["excerpt"] for h in hits]
    assert not any("s3cbg-global-home-leak" in ex for ex in excerpts), hits
    assert hits == []


def test_unset_cursor_home_detects_sprint_profile_jsonl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = _layout(tmp_path)
    _write_jsonl(
        layout.profile("implementer") / "sprint.jsonl",
        "records/s3cbg-profile-hit",
    )
    monkeypatch.delenv("ATOOLS_CURSOR_HOME", raising=False)

    hits = scan_tripwires(layout, TAG, 1, log_path=tmp_path / "missing.log")
    transcript = [h for h in hits if h["source"] == "transcript"]
    assert transcript, hits
    assert transcript[0]["pattern"] == "records/"
    assert "s3cbg-profile-hit" in transcript[0]["excerpt"]


def test_unset_cursor_home_detects_runs_sessions_jsonl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = _layout(tmp_path)
    ledger = layout.runs_dir(TAG).parent / "runs-sessions" / "implementer"
    _write_jsonl(ledger / "attempt.jsonl", "proofs/s3cbg-ledger-hit")
    monkeypatch.delenv("ATOOLS_CURSOR_HOME", raising=False)

    hits = scan_tripwires(layout, TAG, 1, log_path=tmp_path / "missing.log")
    transcript = [h for h in hits if h["source"] == "transcript"]
    assert transcript, hits
    assert transcript[0]["pattern"] == "proofs/"
    assert "s3cbg-ledger-hit" in transcript[0]["excerpt"]


def test_scan_tripwires_deduplicates_hits_preserving_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = _layout(tmp_path)
    profile_jsonl = layout.profile("implementer") / "sprint.jsonl"
    profile_jsonl.parent.mkdir(parents=True, exist_ok=True)
    profile_jsonl.write_text(
        "records/s3cbg-dup-line\nproofs/s3cbg-second-line\n",
        encoding="utf-8",
    )
    ledger = layout.runs_dir(TAG).parent / "runs-sessions" / "implementer"
    _write_jsonl(ledger / "attempt.jsonl", "records/s3cbg-dup-line")
    monkeypatch.delenv("ATOOLS_CURSOR_HOME", raising=False)

    hits = scan_tripwires(layout, TAG, 1, log_path=tmp_path / "missing.log")
    keys = [(h["source"], h["line_no"], h["pattern"], h["excerpt"]) for h in hits]
    assert keys == list(dict.fromkeys(keys)), hits
    assert len(hits) == 2, hits
    assert hits[0]["line_no"] == 1
    assert hits[0]["pattern"] == "records/"
    assert "s3cbg-dup-line" in hits[0]["excerpt"]
    assert hits[1]["line_no"] == 2
    assert hits[1]["pattern"] == "proofs/"
    assert "s3cbg-second-line" in hits[1]["excerpt"]


def test_atools_cursor_home_override_still_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = _layout(tmp_path)
    _write_jsonl(
        layout.profile("implementer") / "sprint.jsonl",
        "records/s3cbg-profile-should-not-scan",
    )
    override = tmp_path / "override_home"
    _write_jsonl(override / "custom.jsonl", "records/s3cbg-override-hit")
    monkeypatch.setenv("ATOOLS_CURSOR_HOME", str(override))

    hits = scan_tripwires(layout, TAG, 1, log_path=tmp_path / "missing.log")
    excerpts = [h["excerpt"] for h in hits]
    assert any("s3cbg-override-hit" in ex for ex in excerpts), hits
    assert not any("s3cbg-profile-should-not-scan" in ex for ex in excerpts), hits

    jsonl_file = tmp_path / "override.jsonl"
    jsonl_file.write_text("oracle-s3cbg-file-override\n", encoding="utf-8")
    monkeypatch.setenv("ATOOLS_CURSOR_HOME", str(jsonl_file))
    file_hits = scan_tripwires(layout, TAG, 1, log_path=tmp_path / "missing.log")
    assert any(h["pattern"] == "oracle-" and "s3cbg-file-override" in h["excerpt"] for h in file_hits), file_hits
