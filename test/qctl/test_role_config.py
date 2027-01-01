"""Tests for qctl config role -> arouter engine:tier routing and sanitized config sync."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from qctl import cli, role_config
from qctl.scheduler import sandbox_exec
from qctl.scheduler.core import QueueContext


def test_parse_role_spec_and_defaults():
    assert role_config.parse_role_spec("grok:balanced") == ("grok", "balanced")
    assert role_config.parse_role_spec("GOOSE:SMART") == ("goose", "smart")
    for bad in ("grok", "grok:grok-4.7", "grok:ultra", ":smart", "bad/eng:smart"):
        with pytest.raises(ValueError):
            role_config.parse_role_spec(bad)
    assert role_config.role_env_defaults({}) == {}
    assert role_config.role_env_defaults({"roles": {"runner": "grok:smart", "verifier": "goose:balanced"}}) == {
        "RUNNER_ENGINE": "grok",
        "RUNNER_MODEL": "smart",
        "VERIFIER_ENGINE": "goose",
        "VERIFIER_MODEL": "balanced",
    }


def test_sync_arouter_tier_config_uses_blackbox_cli_and_strips_notify(tmp_path: Path):
    abin = Path(__file__).resolve().parents[2] / "bin" / "arouter"
    src = tmp_path / "src_tiers.json"
    dst = tmp_path / "worker_tiers.json"
    src.write_text(json.dumps({
        "default_engine": "grok",
        "engines": {
            "grok": {"balanced": "grok-4.7-medium", "smart": "grok-4.7"},
            "goose": {"balanced": "google:gemini-4-hydrogen", "smart": "google:gemini-4-neon"},
        },
        "notify": {"telegram": {"bot_token": "secret-tg-token"}},
    }), encoding="utf-8")
    assert role_config.sync_arouter_tier_config(abin, dst, src_env={"ATOOLS_CONFIG": str(src)}) is True
    synced = json.loads(dst.read_text(encoding="utf-8"))
    assert "notify" not in synced
    assert synced["engines"]["grok"]["smart"] == "grok-4.7"
    assert synced["engines"]["goose"]["smart"] == "google:gemini-4-neon"


def test_qctl_config_cli_updates_roles_and_worker_env(tmp_path: Path, monkeypatch, capsys):
    qroot = tmp_path / "qroot"
    monkeypatch.setenv("QCTL_ROOT", str(qroot))
    ctx = QueueContext(root=qroot)
    ctx.ensure_dirs()

    assert cli.main(["config", "runner", "grok:balanced"]) == 0
    assert cli.main(["config", "verifier", "goose:smart"]) == 0
    capsys.readouterr()
    assert cli.main(["config"]) == 0
    out = capsys.readouterr().out
    assert "grok:balanced" in out
    assert "goose:smart" in out

    limits = ctx.load_limits()
    meta = {
        "wave_id": "wave-1",
        "repo": "/root/atools",
        "base_ref": "wip/train-a",
        "base_sha": "0" * 40,
        "profile": "python-actl",
        "lane": "standard",
        "maxpar": 1,
        "roles": limits.get("roles"),
        "env_overrides": {},
    }
    env = sandbox_exec.worker_env("wave-1", tmp_path / "wave", meta, ctx.kit_dir)
    assert env["RUNNER_ENGINE"] == "grok"
    assert env["RUNNER_MODEL"] == "balanced"
    assert env["VERIFIER_ENGINE"] == "goose"
    assert env["VERIFIER_MODEL"] == "smart"

    # Workload-level explicit RUNNER_MODEL override still wins over default role tier
    meta["env_overrides"] = {"RUNNER_MODEL": "cheap"}
    env2 = sandbox_exec.worker_env("wave-1", tmp_path / "wave", meta, ctx.kit_dir)
    assert env2["RUNNER_MODEL"] == "cheap"
