"""Unit tests for Grok CLI binary resolution, auth preflight, wrapper, and model discovery."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from router import config as rcfg
from router import grok_cli as gcli


REPO_ROOT = Path(__file__).resolve().parents[2]
GROK_SH = REPO_ROOT / "engines" / "grok.sh"
CURSOR_SH = REPO_ROOT / "engines" / "cursor-agent.sh"


def _mk_exec(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


def test_resolve_grok_binary_explicit_hard_fails_without_fallthrough(tmp_path):
    fake_home = tmp_path / "home"
    _mk_exec(fake_home / ".grok" / "bin" / "agent-host", "#!/usr/bin/env bash\nexit 0\n")

    bin_path, err = gcli.resolve_grok_binary(
        env={"ATOOLS_GROK_BIN": str(tmp_path / "missing-grok"), "HOME": str(fake_home)},
        which_fn=lambda b: "/usr/bin/grok" if b == "grok" else None,
        home_dir=fake_home,
    )
    assert bin_path is None
    assert err and "missing-grok" in err


def test_resolve_grok_binary_ignores_legacy_agent_and_cursor_agent(tmp_path):
    fake_home = tmp_path / "empty_home"
    fake_home.mkdir()
    bin_path, err = gcli.resolve_grok_binary(
        env={"HOME": str(fake_home)},
        which_fn=lambda b: f"/usr/bin/{b}" if b in ("agent", "cursor-agent") else None,
        home_dir=fake_home,
    )
    assert bin_path is None
    assert err and "Grok CLI not found" in err


def test_check_grok_auth_rejects_rc0_not_logged_in_and_accepts_xai_key(tmp_path):
    fake_bin = _mk_exec(tmp_path / "agent-host", "#!/usr/bin/env bash\necho 'Not logged in'\nexit 0\n")
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")

    ok, msg = gcli.check_grok_auth(str(fake_bin), env={}, env_file=env_file)
    assert not ok
    assert "not authenticated" in msg.lower()
    assert "grok login --device-code" in msg

    env_file.write_text('export XAI_API_KEY="xai-test-123"\n', encoding="utf-8")
    ok_key, msg_key = gcli.check_grok_auth(str(fake_bin), env={}, env_file=env_file)
    assert ok_key
    assert "XAI_API_KEY" in msg_key


def test_parse_grok_models_output_blocks_unauthenticated_default():
    unauth = "You are not authenticated.\n\nDefault model: default\n\nAvailable models:\n  * default (default)\n"
    assert gcli.parse_grok_models_output(unauth) == []

    authed = "Default model: grok-4.7-medium\n\nAvailable models:\n  * grok-4.7-medium (default)\n  * grok-4.7-xhigh-fast\n"
    assert gcli.parse_grok_models_output(authed) == ["grok-4.7-medium", "grok-4.7-xhigh-fast"]


def test_grok_sh_wrapper_and_cursor_shim(tmp_path):
    fake_grok = _mk_exec(
        tmp_path / "fake-grok",
        """#!/usr/bin/env bash
if [[ "${1:-}" == "whoami" ]]; then
    echo "user@example.com"
    exit 0
fi
echo "GROK_ARGS:$*"
""",
    )
    env = dict(os.environ)
    env["ATOOLS_GROK_BIN"] = str(fake_grok)
    env["ATOOLS_THINKING"] = "high"
    env.pop("ATOOLS_GROK_ALWAYS_APPROVE", None)
    env.pop("ATOOLS_GROK_PERMISSION_MODE", None)
    env.pop("ATOOLS_WORKTREE_MODE", None)
    env.pop("ATOOLS_HEADLESS", None)
    env.pop("ATOOLS_DETACHED", None)
    env.pop("ATOOLS_GROK_OUTPUT_FORMAT", None)
    env.pop("XAI_API_KEY", None)

    res = subprocess.run([str(GROK_SH), "auto", "fix bug"], env=env, capture_output=True, text=True, check=False)
    assert res.returncode == 0
    assert "--no-auto-update" in res.stdout
    assert "--permission-mode auto" in res.stdout
    assert "--always-approve" not in res.stdout
    assert "--model default" in res.stdout
    assert "--reasoning-effort high" in res.stdout
    assert "fix bug" in res.stdout
    assert "--rules" in res.stdout
    assert ".tg_attach" in res.stdout
    assert res.stdout.rstrip().endswith("fix bug")

    res_empty = subprocess.run([str(GROK_SH), "cursor-grok-4.6-medium"], env=env, capture_output=True, text=True, check=False)
    assert res_empty.returncode == 0
    assert "--model grok-4.7" in res_empty.stdout

    res_shim = subprocess.run([str(CURSOR_SH), "grok-4.7-medium", "hello"], env=env, capture_output=True, text=True, check=False)
    assert res_shim.returncode == 0
    assert "DEPRECATED" in res_shim.stderr
    assert "GROK_ARGS:" in res_shim.stdout


def test_scoped_config_migration_derives_grok_from_cursor(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(
        json.dumps({
            "default_engine": "cursor",
            "engines": {
                "cursor": {"cheap": "auto", "balanced": "cursor-grok-4.6-medium", "smart": "grok-4.7-xhigh-fast"},
                "goose": {"cheap": "gemini-3.8-flash", "balanced": "gemini-3.8-flash", "smart": "gemini-3.8-flash"},
            },
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(rcfg, "CONFIG_PATH", cfg_file)
    loaded = rcfg.load_config()
    assert loaded["default_engine"] == "grok"
    assert loaded["engines"]["grok"] == {
        "cheap": "default",
        "balanced": "grok-4.7",
        "smart": "grok-4.7-xhigh-fast",
    }


def test_save_tier_config_normalizes_cursor_to_grok(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(
        json.dumps({
            "default_engine": "grok",
            "engines": {
                "grok": {"cheap": "default", "balanced": "grok-4.7-medium", "smart": "grok-4.7-xhigh-fast"},
            },
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(rcfg, "CONFIG_PATH", cfg_file)
    rcfg.save_tier_config({"cheap": "default", "balanced": "grok-4.7-high", "smart": "grok-4.7-xhigh-fast"}, engine="cursor")
    assert rcfg.load_tier_config("cursor")["balanced"] == "grok-4.7-high"
    assert rcfg.load_tier_config("grok")["balanced"] == "grok-4.7-high"

def test_parse_grok_models_output_live_2_0_15_format() -> None:
    from router.grok_cli import parse_grok_models_output

    raw = (
        "You are logged in with cursor.com.\n\n"
        "Default model: grok-4.7\n\n"
        "Available models:\n"
        "  - default\n"
        "  * grok-4.7 (default)\n"
        "  - grok-4.6\n"
    )
    models = parse_grok_models_output(raw)
    assert "default" in models
    assert "grok-4.7" in models
    assert "grok-4.6" in models
    assert "You" not in models


def test_load_route_priority_normalizes_retired_cursor_native(tmp_path) -> None:
    import json
    from router.model_resolver import discovery

    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"route_priority": ["goose/google", "cursor/native", "grok/native"]}), encoding="utf-8")
    rp = discovery.load_route_priority(config_path=cfg)
    assert rp == ["goose/google", "grok/native"]

def test_catalog_cache_refreshes_stale_cursor_native(tmp_path, monkeypatch) -> None:
    import json, time
    from router.model_resolver import discovery

    cpath = tmp_path / "model_catalog.json"
    cpath.write_text(
        json.dumps({"fetched_at": time.time(), "ttl_seconds": 3600, "routes": {"cursor/native": ["Default", "You"]}}),
        encoding="utf-8",
    )
    monkeypatch.setattr("router.model_resolver.discover_route_models", lambda r, env: ["default", "grok-4.7"] if r == "grok/native" else None)
    monkeypatch.setattr("router.model_resolver.load_env_keys", lambda env_file=None: {})
    cat = discovery.load_or_refresh_catalog(routes=["grok/native"], catalog_path=cpath)
    assert "grok/native" in cat["routes"]
    assert "default" in cat["routes"]["grok/native"]
