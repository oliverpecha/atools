# Authored-by: Grok (Cursor Auto), T1 R12, Reviewed-by: pending
"""Killing tests for sessions.storage census mutants (seed 20261102, agent r2g)."""
from __future__ import annotations

import glob
import shutil
import types
from pathlib import Path

import pytest


def _full_mod_proxy(mod: object, **overrides: object) -> types.SimpleNamespace:
    blob = dict(mod.__dict__)
    blob.update(overrides)
    return types.SimpleNamespace(**blob)


def _transcript(root: Path, uid: str, name: str = "transcript.jsonl") -> Path:
    return root / "projects" / "p1" / "agent-transcripts" / uid / name


def _write_jsonl_user(p: Path, prompt: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f'{{"type":"user","message":{{"content":"{prompt}"}}}}\n', encoding="utf-8")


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


def test_delete_sessions_default_force_prompts_confirm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # sessions/storage.py:166 site 2 force=False -> True
    from sessions import storage

    uid = "55555555555555555555555555555555"
    fpath = _transcript(tmp_path, uid)
    _write_jsonl_user(fpath, "delete me force check")
    victim = tmp_path / "victim-dir-force"
    victim.mkdir()
    (victim / "blob.txt").write_text("x", encoding="utf-8")
    calls: list[Path] = []
    _install_delete_proxies(
        monkeypatch, storage, files=[str(fpath)], victim=victim, tmp_path=tmp_path, rmtree_calls=calls
    )

    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    deleted = storage.delete_sessions(["1"])
    assert deleted == 0
    assert calls == []
