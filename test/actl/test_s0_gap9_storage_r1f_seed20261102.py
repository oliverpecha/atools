# Authored-by: Grok (Cursor Auto), T1 R11, Reviewed-by: pending
"""Killing tests for sessions/storage.py mechanical CENSUS mutants (agent r1f)."""
from __future__ import annotations

import glob as globmod
import json
import os
import shutil as shutilmod
import types
from pathlib import Path

import pytest

from sessions import storage


def _full_mod_proxy(mod: object, **overrides: object) -> types.SimpleNamespace:
    payload = dict(vars(mod))
    payload.update(overrides)
    return types.SimpleNamespace(**payload)


def _write_jsonl_user(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"role": "user", "message": text}) + "\n",
        encoding="utf-8",
    )


def _session_file(tmp_path: Path, uid: str, query: str = "hello") -> str:
    p = tmp_path / "projects" / "p" / "agent-transcripts" / uid / "transcript.jsonl"
    _write_jsonl_user(p, query)
    return str(p)


def test_resolve_session_path_substring_returns_first_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uid_a = "aaa11111aaaaaaaaaaaaaaaaaaaaaaaa"
    uid_b = "aaa22222bbbbbbbbbbbbbbbbbbbbbbbb"
    fa = _session_file(tmp_path, uid_a)
    fb = _session_file(tmp_path, uid_b)
    files = [fa, fb]
    monkeypatch.setattr(storage, "get_unique_session_files", lambda: files)
    with pytest.raises(storage.AmbiguousSessionError):
        storage.resolve_session_path("aaa")
    fpath, sid = storage.resolve_session_path("11111")
    assert fpath == fa
    assert sid == uid_a


def test_delete_sessions_substring_uses_first_uuid_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uid_a = "bbb11111aaaaaaaaaaaaaaaaaaaaaaaa"
    uid_b = "bbb22222bbbbbbbbbbbbbbbbbbbbbbbb"
    fa = _session_file(tmp_path, uid_a)
    fb = _session_file(tmp_path, uid_b)
    monkeypatch.setattr(storage, "get_unique_session_files", lambda: [fa, fb])
    seen: list[str] = []

    def fake_glob(pat, *args, **kwargs):
        seen.append(str(pat))
        return []

    monkeypatch.setattr(storage, "glob", _full_mod_proxy(globmod, glob=fake_glob))
    rc = storage.delete_sessions(["bbb"], dry_run=True, force=False)
    assert rc == 0
    joined = " ".join(seen)
    assert uid_a[:8] in joined
    assert uid_b[:8] not in joined


def test_delete_sessions_nine_char_unmatched_still_globs_eight_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uid = "abcd1234eeeeeeeeeeeeeeeeeeeeeeee"
    fpath = _session_file(tmp_path, uid)
    victim = tmp_path / "victim-8"
    victim.mkdir()
    (victim / "blob").write_text("x", encoding="utf-8")
    outside = tmp_path / "outside-must-live"
    outside.mkdir()
    (outside / "keep.txt").write_text("safe", encoding="utf-8")
    monkeypatch.setattr(storage, "get_unique_session_files", lambda: [fpath])

    def fake_glob(pat, *args, **kwargs):
        p = str(pat)
        if "abcd1234Z" in p:
            return []
        if "abcd1234" in p:
            return [str(victim)]
        return []

    deleted: list[Path] = []

    def fake_rmtree(d, ignore_errors=True, *a, **k):
        target = Path(d).resolve()
        deleted.append(target)
        shutilmod.rmtree(d, ignore_errors=ignore_errors, *a, **k)

    monkeypatch.setattr(storage, "glob", _full_mod_proxy(globmod, glob=fake_glob))
    monkeypatch.setattr(storage, "shutil", _full_mod_proxy(shutilmod, rmtree=fake_rmtree))
    monkeypatch.setattr(storage, "_arouter_names_for_uuids", lambda ids: set())
    monkeypatch.setattr(storage, "_delete_arouter_metadata_names", lambda names: 0)
    rc = storage.delete_sessions(["abcd1234Z"], dry_run=False, force=True)
    assert rc >= 1
    assert victim.resolve() in deleted
    assert not victim.exists()
    assert outside.exists()
    assert (outside / "keep.txt").is_file()
    for d in deleted:
        assert tmp_path.resolve() in d.parents or d == tmp_path.resolve()


def test_delete_sessions_no_matching_dirs_returns_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uid = "cccc1111cccccccccccccccccccccccc"
    fpath = _session_file(tmp_path, uid)
    monkeypatch.setattr(storage, "get_unique_session_files", lambda: [fpath])
    monkeypatch.setattr(
        storage,
        "glob",
        _full_mod_proxy(globmod, glob=lambda pat, *a, **k: []),
    )
    rc = storage.delete_sessions(["1"], dry_run=False, force=True)
    assert rc == 0


def test_delete_sessions_dry_run_returns_zero_and_keeps_victim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uid = "dddd1111dddddddddddddddddddddddd"
    fpath = _session_file(tmp_path, uid)
    victim = tmp_path / "dry-victim"
    victim.mkdir()
    (victim / "x").write_text("keep", encoding="utf-8")
    monkeypatch.setattr(storage, "get_unique_session_files", lambda: [fpath])
    monkeypatch.setattr(
        storage,
        "glob",
        _full_mod_proxy(
            globmod,
            glob=lambda pat, *a, **k: [str(victim)] if str(pat).startswith("/root/.cursor/") else [],
        ),
    )
    rc = storage.delete_sessions(["1"], dry_run=True, force=False)
    assert rc == 0
    assert victim.exists()
    assert (victim / "x").is_file()


def test_delete_sessions_eof_confirm_returns_zero_victim_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uid = "eeee1111eeeeeeeeeeeeeeeeeeeeeeee"
    fpath = _session_file(tmp_path, uid)
    victim = tmp_path / "eof-victim"
    victim.mkdir()
    (victim / "x").write_text("keep", encoding="utf-8")
    monkeypatch.setattr(storage, "get_unique_session_files", lambda: [fpath])
    monkeypatch.setattr(
        storage,
        "glob",
        _full_mod_proxy(
            globmod,
            glob=lambda pat, *a, **k: [str(victim)] if str(pat).startswith("/root/.cursor/") else [],
        ),
    )

    def boom(*a, **k):
        raise EOFError

    monkeypatch.setattr(storage, "input", boom, raising=False)
    rc = storage.delete_sessions(["1"], dry_run=False, force=False)
    assert rc == 0
    assert victim.exists()
    assert (victim / "x").is_file()


def test_delete_sessions_ignore_errors_continues_to_second_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uid = "ffff1111ffffffffffffffffffffffff"
    fpath = _session_file(tmp_path, uid)
    boom = tmp_path / "aaa-busy"
    ok = tmp_path / "zzz-ok"
    boom.mkdir()
    ok.mkdir()
    (boom / "f").write_text("b", encoding="utf-8")
    (ok / "f").write_text("o", encoding="utf-8")
    monkeypatch.setattr(storage, "get_unique_session_files", lambda: [fpath])
    monkeypatch.setattr(
        storage,
        "glob",
        _full_mod_proxy(
            globmod,
            glob=lambda pat, *a, **k: [str(boom), str(ok)]
            if str(pat).startswith("/root/.cursor/")
            else [],
        ),
    )
    seen: list[tuple[str, bool]] = []

    def fake_rmtree(d, ignore_errors=False, *a, **k):
        seen.append((str(Path(d).resolve()), bool(ignore_errors)))
        target = Path(d)
        assert tmp_path.resolve() in target.resolve().parents
        if target.name == "aaa-busy" and not ignore_errors:
            raise OSError("directory busy")
        shutilmod.rmtree(d, ignore_errors=True)

    monkeypatch.setattr(storage, "shutil", _full_mod_proxy(shutilmod, rmtree=fake_rmtree))
    monkeypatch.setattr(storage, "_arouter_names_for_uuids", lambda ids: set())
    monkeypatch.setattr(storage, "_delete_arouter_metadata_names", lambda names: 0)
    rc = storage.delete_sessions(["1"], dry_run=False, force=True)
    assert rc == 2
    assert not ok.exists()
    assert not boom.exists()


def test_delete_sessions_arouter_names_match_eight_char_short(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uid = "abcd1234ffffffffffffffffffffffff"
    fpath = _session_file(tmp_path, uid, "prompt text")
    victim = tmp_path / "t-dir"
    victim.mkdir()
    (victim / "x").write_text("t", encoding="utf-8")
    meta_dir = tmp_path / "session-meta"
    meta_dir.mkdir()
    meta_json = meta_dir / "drop-me.json"
    meta_json.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(meta_dir))
    monkeypatch.setattr(storage, "get_unique_session_files", lambda: [fpath])
    monkeypatch.setattr(
        storage,
        "glob",
        _full_mod_proxy(
            globmod,
            glob=lambda pat, *a, **k: [str(victim)] if str(pat).startswith("/root/.cursor/") else [],
        ),
    )
    monkeypatch.setattr(
        storage,
        "shutil",
        _full_mod_proxy(shutilmod, rmtree=lambda d, ignore_errors=True, *a, **k: shutilmod.rmtree(d, ignore_errors=True)),
    )
    import sessions.reader as reader

    monkeypatch.setattr(reader, "load_all_session_names", lambda: [])
    monkeypatch.setattr(reader, "get_session_meta", lambda uid_s: {})
    monkeypatch.setattr(reader, "enrich_meta_from_transcript", lambda meta, p: meta)
    monkeypatch.setattr(reader, "find_session_name", lambda *a, **k: "drop-me")
    rc = storage.delete_sessions(["abcd1234Z"], dry_run=False, force=True)
    assert rc >= 1
    assert not meta_json.exists()
    assert not victim.exists()
