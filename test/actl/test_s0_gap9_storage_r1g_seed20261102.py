# Authored-by: Grok (Cursor Auto), T1 R11, Reviewed-by: pending
"""Killing tests for sessions/storage.py logic mutants (R11 r1g, seed 20261102)."""
from __future__ import annotations

import glob
import json
import os
import shutil
import types
from pathlib import Path

import pytest


def _full_mod_proxy(mod: object, **overrides: object) -> types.SimpleNamespace:
    blob = dict(mod.__dict__)
    blob.update(overrides)
    return types.SimpleNamespace(**blob)


def _write_jsonl_user(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"role": "user", "message": text}) + "\n", encoding="utf-8")


def _write_jsonl_assistant_only(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"role": "assistant", "message": "no user query here"}) + "\n", encoding="utf-8")


def _transcript(root: Path, uid: str, name: str = "transcript.jsonl") -> Path:
    return root / "projects" / "p1" / "agent-transcripts" / uid / name


def _install_delete_proxies(
    monkeypatch: pytest.MonkeyPatch,
    storage: object,
    *,
    files: list[str],
    victim: Path,
    tmp_path: Path,
    rmtree_calls: list[Path] | None = None,
) -> list[Path]:
    calls = rmtree_calls if rmtree_calls is not None else []
    tmp_res = tmp_path.resolve()
    short = Path(files[0]).parent.name[:8]

    def fake_glob(pat, *args, **kwargs):
        if short in str(pat):
            return [str(victim)]
        return []

    def fake_rmtree(d, ignore_errors=True):
        p = Path(d).resolve()
        assert p == victim.resolve()
        assert p.is_relative_to(tmp_res)
        calls.append(p)

    monkeypatch.setattr(storage, "get_unique_session_files", lambda: files)
    monkeypatch.setattr(storage, "glob", _full_mod_proxy(glob, glob=fake_glob))
    monkeypatch.setattr(storage, "shutil", _full_mod_proxy(shutil, rmtree=fake_rmtree))
    monkeypatch.setattr(storage, "_arouter_names_for_uuids", lambda ids: set())
    monkeypatch.setattr(storage, "_delete_arouter_metadata_names", lambda names: 0)
    return calls


def test_home_glob_newest_session_is_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sessions import storage

    home = tmp_path / "cursor_home"
    old_uid = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    new_uid = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    old_p = _transcript(home, old_uid)
    new_p = _transcript(home, new_uid)
    _write_jsonl_user(old_p, "older session")
    _write_jsonl_user(new_p, "newer session")
    os.utime(old_p, (1_700_000_000, 1_700_000_000))
    os.utime(new_p, (1_700_000_100, 1_700_000_100))
    monkeypatch.setenv("ATOOLS_CURSOR_HOME", str(home))
    files = storage.get_unique_session_files()
    assert files
    assert Path(files[0]).parent.name == new_uid


def test_fallback_glob_newest_session_is_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sessions import storage

    empty_home = tmp_path / "empty_home"
    empty_home.mkdir()
    fallback = tmp_path / "fallback"
    old_uid = "cccccccccccccccccccccccccccccccc"
    new_uid = "dddddddddddddddddddddddddddddddd"
    old_p = _transcript(fallback, old_uid)
    new_p = _transcript(fallback, new_uid)
    _write_jsonl_user(old_p, "older fallback")
    _write_jsonl_user(new_p, "newer fallback")
    os.utime(old_p, (1_700_000_000, 1_700_000_000))
    os.utime(new_p, (1_700_000_100, 1_700_000_100))
    monkeypatch.setenv("ATOOLS_CURSOR_HOME", str(empty_home))
    monkeypatch.setattr(
        storage,
        "TRANSCRIPTS_GLOB",
        str(fallback / "projects" / "*" / "agent-transcripts" / "*" / "*.jsonl"),
    )
    files = storage.get_unique_session_files()
    assert files
    assert Path(files[0]).parent.name == new_uid


def test_transcript_jsonl_basename_wins_over_other_jsonl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    home = tmp_path / "cursor_home"
    uid = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
    other = _transcript(home, uid, "other.jsonl")
    trans = _transcript(home, uid, "transcript.jsonl")
    _write_jsonl_user(other, "other basename")
    _write_jsonl_user(trans, "canonical transcript")
    os.utime(other, (1_700_000_200, 1_700_000_200))
    os.utime(trans, (1_700_000_100, 1_700_000_100))
    monkeypatch.setenv("ATOOLS_CURSOR_HOME", str(home))
    files = storage.get_unique_session_files()
    assert len(files) == 1
    assert Path(files[0]).name == "transcript.jsonl"


def test_empty_transcript_query_does_not_match_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    uid = "ffffffffffffffffffffffffffffffff"
    tpath = tmp_path / "projects" / "p" / "agent-transcripts" / uid / "transcript.jsonl"
    _write_jsonl_assistant_only(tpath)
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path / "sessmeta"))
    (tmp_path / "sessmeta").mkdir()
    monkeypatch.setattr(
        "sessions.reader.load_all_session_names",
        lambda: [{"session": "empty-q", "prompt": "hello world prompt text", "start_time": None}],
    )
    path, sid = storage.resolve_session_by_name("empty-q", files=[str(tpath)])
    assert path is None
    assert sid is None


def test_prompt_prefix_match_when_only_one_side_startswith(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    uid = "11111111111111111111111111111111"
    tpath = tmp_path / "projects" / "p" / "agent-transcripts" / uid / "transcript.jsonl"
    query = "short prompt"
    _write_jsonl_user(tpath, query)
    rec_prompt = "short prompt plus extra words to exceed"
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path / "sessmeta"))
    (tmp_path / "sessmeta").mkdir()
    monkeypatch.setattr(
        "sessions.reader.load_all_session_names",
        lambda: [{"session": "oneside", "prompt": rec_prompt, "start_time": None}],
    )
    path, sid = storage.resolve_session_by_name("oneside", files=[str(tpath)])
    assert path == str(tpath)
    assert sid == uid


def test_start_time_delta_of_30s_is_outside_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    uid = "22222222222222222222222222222222"
    tpath = tmp_path / "projects" / "p" / "agent-transcripts" / uid / "transcript.jsonl"
    _write_jsonl_user(tpath, "no overlapping prompt zzzzzz")
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path / "sessmeta"))
    (tmp_path / "sessmeta").mkdir()
    monkeypatch.setattr(
        "sessions.reader.get_session_meta",
        lambda uuid_str: {"created_ms": 1_700_000_030_000},
    )
    monkeypatch.setattr("sessions.reader.enrich_meta_from_transcript", lambda meta, p: meta)
    monkeypatch.setattr(
        "sessions.reader.load_all_session_names",
        lambda: [{"session": "timed30", "prompt": "", "start_time": 1_700_000_000.0}],
    )
    path, sid = storage.resolve_session_by_name("timed30", files=[str(tpath)])
    assert path is None
    assert sid is None


def test_exact_session_name_not_lost_to_longer_prefix_sibling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    uid = "33333333333333333333333333333333"
    tpath = tmp_path / "projects" / "p" / "agent-transcripts" / uid / "transcript.jsonl"
    _write_jsonl_user(tpath, "exact alpha prompt")
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path / "sessmeta"))
    (tmp_path / "sessmeta").mkdir()
    monkeypatch.setattr(
        "sessions.reader.load_all_session_names",
        lambda: [
            {"session": "alpha", "prompt": "exact alpha prompt", "start_time": None},
            {"session": "alpha-extra", "prompt": "other prompt xxxxx", "start_time": None},
        ],
    )
    path, sid = storage.resolve_session_by_name("alpha", files=[str(tpath)])
    assert path == str(tpath)
    assert sid == uid


def test_delete_sessions_default_dry_run_is_live_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    uid = "44444444444444444444444444444444"
    fpath = _transcript(tmp_path, uid)
    _write_jsonl_user(fpath, "delete me")
    victim = tmp_path / "victim-dir"
    victim.mkdir()
    (victim / "blob.txt").write_text("x", encoding="utf-8")
    calls: list[Path] = []
    _install_delete_proxies(
        monkeypatch, storage, files=[str(fpath)], victim=victim, tmp_path=tmp_path, rmtree_calls=calls
    )
    deleted = storage.delete_sessions(["1"], force=True)
    assert deleted == 1
    assert calls == [victim.resolve()]


def test_delete_sessions_reclaimable_mb_starts_from_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from sessions import storage

    uid = "55555555555555555555555555555555"
    fpath = _transcript(tmp_path, uid)
    _write_jsonl_user(fpath, "size probe")
    victim = tmp_path / "victim-dir"
    victim.mkdir()
    (victim / "blob.bin").write_bytes(b"x" * 5242)
    _install_delete_proxies(
        monkeypatch, storage, files=[str(fpath)], victim=victim, tmp_path=tmp_path
    )
    rc = storage.delete_sessions(["1"], dry_run=True, force=False)
    assert rc == 0
    out = capsys.readouterr().out
    assert "0.00 MB" in out


def test_delete_sessions_per_dir_kb_uses_1024(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from sessions import storage

    uid = "66666666666666666666666666666666"
    fpath = _transcript(tmp_path, uid)
    _write_jsonl_user(fpath, "kb probe")
    victim = tmp_path / "victim-dir"
    victim.mkdir()
    (victim / "blob.bin").write_bytes(b"x" * 1_054_000)
    _install_delete_proxies(
        monkeypatch, storage, files=[str(fpath)], victim=victim, tmp_path=tmp_path
    )
    storage.delete_sessions(["1"], dry_run=True, force=False)
    out = capsys.readouterr().out
    assert "1029.3 KB" in out


def test_delete_sessions_non_dir_target_returns_zero_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    uid = "77777777777777777777777777777777"
    fpath = _transcript(tmp_path, uid)
    _write_jsonl_user(fpath, "file not dir")
    victim = tmp_path / "victim-file"
    victim.write_text("not a directory", encoding="utf-8")
    calls: list[Path] = []
    _install_delete_proxies(
        monkeypatch, storage, files=[str(fpath)], victim=victim, tmp_path=tmp_path, rmtree_calls=calls
    )
    deleted = storage.delete_sessions(["1"], dry_run=False, force=True)
    assert deleted == 0
    assert calls == []
    assert victim.is_file()


def test_delete_sessions_one_dir_increments_deleted_by_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    uid = "88888888888888888888888888888888"
    fpath = _transcript(tmp_path, uid)
    _write_jsonl_user(fpath, "one dir")
    victim = tmp_path / "victim-dir"
    victim.mkdir()
    (victim / "x.txt").write_text("x", encoding="utf-8")
    calls: list[Path] = []
    _install_delete_proxies(
        monkeypatch, storage, files=[str(fpath)], victim=victim, tmp_path=tmp_path, rmtree_calls=calls
    )
    deleted = storage.delete_sessions(["1"], dry_run=False, force=True)
    assert deleted == 1
    assert calls == [victim.resolve()]


def test_delete_sessions_cleaned_mb_uses_1024(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from sessions import storage

    uid = "99999999999999999999999999999999"
    fpath = _transcript(tmp_path, uid)
    _write_jsonl_user(fpath, "cleaned mb")
    victim = tmp_path / "victim-dir"
    victim.mkdir()
    (victim / "blob.bin").write_bytes(b"x" * 1_054_000)
    _install_delete_proxies(
        monkeypatch, storage, files=[str(fpath)], victim=victim, tmp_path=tmp_path
    )
    deleted = storage.delete_sessions(["1"], dry_run=False, force=True)
    assert deleted == 1
    out = capsys.readouterr().out
    assert "1.01 MB freed" in out


def test_arouter_names_include_same_short_prefix_sibling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    prefix = "abcd1234"
    uid1 = prefix + ("a" * 24)
    uid2 = prefix + ("b" * 24)
    p1 = _transcript(tmp_path, uid1)
    p2 = _transcript(tmp_path, uid2)
    _write_jsonl_user(p1, "name-one")
    _write_jsonl_user(p2, "name-two")
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path / "sessmeta"))
    (tmp_path / "sessmeta").mkdir()
    monkeypatch.setattr(storage, "get_unique_session_files", lambda: [str(p1), str(p2)])
    monkeypatch.setattr("sessions.reader.load_all_session_names", lambda: [])
    monkeypatch.setattr("sessions.reader.get_session_meta", lambda uuid_str: {})
    monkeypatch.setattr("sessions.reader.enrich_meta_from_transcript", lambda meta, p: meta)
    monkeypatch.setattr("sessions.reader.find_session_name", lambda meta, query, recs: query)
    names = storage._arouter_names_for_uuids({uid1})
    assert "name-one" in names
    assert "name-two" in names


def test_arouter_names_skip_unrelated_short_and_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    uid1 = "abcd1234" + ("a" * 24)
    uid3 = "zzzzzzzz" + ("c" * 24)
    p1 = _transcript(tmp_path, uid1)
    p3 = _transcript(tmp_path, uid3)
    _write_jsonl_user(p1, "name-one")
    _write_jsonl_user(p3, "name-other")
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path / "sessmeta"))
    (tmp_path / "sessmeta").mkdir()
    monkeypatch.setattr(storage, "get_unique_session_files", lambda: [str(p1), str(p3)])
    monkeypatch.setattr("sessions.reader.load_all_session_names", lambda: [])
    monkeypatch.setattr("sessions.reader.get_session_meta", lambda uuid_str: {})
    monkeypatch.setattr("sessions.reader.enrich_meta_from_transcript", lambda meta, p: meta)
    monkeypatch.setattr("sessions.reader.find_session_name", lambda meta, query, recs: query)
    names = storage._arouter_names_for_uuids({uid1})
    assert "name-one" in names
    assert "name-other" not in names


def test_delete_arouter_metadata_empty_names_returns_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path / "sessmeta"))
    (tmp_path / "sessmeta").mkdir()
    assert storage._delete_arouter_metadata_names(set()) == 0


def test_delete_arouter_metadata_one_file_increments_by_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    meta = tmp_path / "sessmeta"
    meta.mkdir()
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(meta))
    target = meta / "sess-one.json"
    target.write_text("{}", encoding="utf-8")
    removed = storage._delete_arouter_metadata_names({"sess-one"})
    assert removed == 1
    assert not target.exists()
