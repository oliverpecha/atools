"""Tests for pre-wave qrunner Grok auth.json syncing in sandbox_exec."""
from __future__ import annotations

import stat
from pathlib import Path

import pytest

from qctl.scheduler import auth_sync, sandbox_exec

REPO_ROOT = Path(__file__).resolve().parents[2]
SYNC_BIN = REPO_ROOT / "bin" / "atools-sync-agent-auth"


def test_sync_worker_grok_auth_syncs_qrunner_only_and_is_idempotent(tmp_path: Path):
    src = tmp_path / "root_auth.json"
    src.write_text('{"token":"acct-new-v1"}\n', encoding="utf-8")

    qrunner_home = tmp_path / "qrunner_home"
    qrunner_home.mkdir()
    bot_home = tmp_path / "bot_home"
    (bot_home / ".grok").mkdir(parents=True)
    bot_auth = bot_home / ".grok" / "auth.json"
    bot_auth.write_text('{"token":"stale-bot-untouched"}\n', encoding="utf-8")

    env = {"ATOOLS_SYNC_AUTH_ALLOW_NONROOT_TEST": "1"}

    assert auth_sync.sync_worker_grok_auth(
        worker_user="qrunner",
        src=src,
        dst_home=qrunner_home,
        sync_bin=SYNC_BIN,
        extra_env=env,
    ) is True

    dst = qrunner_home / ".grok" / "auth.json"
    assert dst.read_text(encoding="utf-8") == '{"token":"acct-new-v1"}\n'
    assert stat.S_IMODE(dst.stat().st_mode) == 0o600
    assert bot_auth.read_text(encoding="utf-8") == '{"token":"stale-bot-untouched"}\n'

    assert auth_sync.sync_worker_grok_auth(
        worker_user="qrunner",
        src=src,
        dst_home=qrunner_home,
        sync_bin=Path("/nonexistent/should-not-be-called"),
        extra_env=env,
    ) is False

    src.write_text('{"token":"acct-new-v2"}\n', encoding="utf-8")
    assert auth_sync.sync_worker_grok_auth(
        worker_user="qrunner",
        src=src,
        dst_home=qrunner_home,
        sync_bin=SYNC_BIN,
        extra_env=env,
    ) is True
    assert dst.read_text(encoding="utf-8") == '{"token":"acct-new-v2"}\n'
    assert bot_auth.read_text(encoding="utf-8") == '{"token":"stale-bot-untouched"}\n'


def test_sync_worker_grok_auth_refuses_bot_and_skips_missing_source(tmp_path: Path):
    with pytest.raises(ValueError, match="bot"):
        auth_sync.sync_worker_grok_auth(worker_user="bot", src=tmp_path / "x", dst_home=tmp_path)

    assert auth_sync.sync_worker_grok_auth(
        worker_user="qrunner",
        src=tmp_path / "does_not_exist.json",
        dst_home=tmp_path,
        sync_bin=SYNC_BIN,
    ) is False


def test_prepare_wave_envelope_invokes_grok_auth_sync_when_root(tmp_path: Path, monkeypatch):
    import qctl.role_config as rc

    worker_home = tmp_path / "worker"
    waves_root = worker_home / "waves"
    camp = tmp_path / "camp"
    camp.mkdir()
    called = {}

    monkeypatch.setattr(sandbox_exec, "WORKER_HOME", worker_home)
    monkeypatch.setattr(sandbox_exec, "WAVES_ROOT", waves_root)
    monkeypatch.setattr(sandbox_exec.os, "geteuid", lambda: 0)
    monkeypatch.setattr(sandbox_exec.os, "chown", lambda *a, **kw: None)
    monkeypatch.setattr(sandbox_exec, "_validate_qrunner_env_file", lambda: None)
    monkeypatch.setattr(sandbox_exec, "_clone_disposable", lambda *a, **kw: None)
    monkeypatch.setattr(sandbox_exec, "_write_wrapper", lambda *a, **kw: None)
    monkeypatch.setattr(rc, "sync_arouter_tier_config", lambda gid=None: True)
    monkeypatch.setattr(
        auth_sync,
        "sync_worker_grok_auth",
        lambda worker_user="qrunner", dst_home=None: (
            called.update({"worker_user": worker_user, "dst_home": dst_home}),
            True,
        )[1],
    )

    meta = {
        "wave_camp_dir": str(camp),
        "repo": str(tmp_path / "repo"),
        "base_ref": "wip/test",
        "base_sha": "0" * 40,
    }
    sandbox_exec.prepare_wave_envelope("wave-auth-sync", "qrunner", meta)
    assert called == {"worker_user": "qrunner", "dst_home": worker_home}
