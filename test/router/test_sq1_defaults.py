"""SQ-1: unified help, runtime defaults, --set-default, and resume timeout forwarding."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BIN_AROUTER = REPO_ROOT / "bin" / "arouter"
SRC = REPO_ROOT / "src"

_ENGINES = {
    "goose": {
        "cheap": "gemini-3.8-flash",
        "balanced": "gemini-3.8-flash",
        "smart": "gemini-3.8-flash",
    },
    "grok": {
        "cheap": "default",
        "balanced": "grok-4.7",
        "smart": "grok-4.7-xhigh-fast",
    },
}


def _env(cfg: Path | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(SRC)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["ATOOLS_NOTIFY_DISABLE"] = "1"
    env.pop("ATOOLS_ROUTER_CONFIG", None)
    env.pop("ATOOLS_ENGINE", None)
    env.pop("ATOOLS_TIMEOUT", None)
    if cfg is None:
        env.pop("ATOOLS_CONFIG", None)
    else:
        env["ATOOLS_CONFIG"] = str(cfg)
    return env


def _write_cfg(path: Path, **extra: object) -> None:
    payload = {"engines": _ENGINES}
    payload.update(extra)
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_help_matches_cli_and_renders_config_defaults(tmp_path: Path) -> None:
    cfg = tmp_path / "config.json"
    _write_cfg(
        cfg,
        default_engine="grok",
        default_tier="balanced",
        default_turns=12,
        default_timeout="1h",
    )
    env = _env(cfg)
    bin_res = subprocess.run(
        ["bash", str(BIN_AROUTER), "--help"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    py_res = subprocess.run(
        [sys.executable, "-m", "router.cli", "--help"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bin_res.returncode == 0, bin_res.stderr
    assert py_res.returncode == 0, py_res.stderr
    assert bin_res.stdout == py_res.stdout
    for token in (
        "default_engine=grok",
        "default_tier=balanced",
        "default_turns=12",
        "default_timeout=1h",
        "AGENT ROUTER (arouter) - Help & Reference",
        "--set-default",
        "--engine",
        "--detach",
        "--config",
        "--show",
        "--get",
        "--set",
        "--guide",
        "--readme",
        "--help",
    ):
        assert token in bin_res.stdout
    assert "-d," not in bin_res.stdout
    assert "-d/-l/-m/-t/-e/-h/-s are unsupported" in bin_res.stdout


def test_set_default_updates_four_keys_and_rejects_invalid(tmp_path: Path) -> None:
    cfg = tmp_path / "config.json"
    _write_cfg(cfg, default_engine="goose")
    env = _env(cfg)

    updates = (
        ("default_engine", "cursor", "grok"),
        ("tier", "cheap", "cheap"),
        ("turns", "0", 0),
        ("timeout", "1h", "1h"),
    )
    for key, value, _expected in updates:
        res = subprocess.run(
            ["bash", str(BIN_AROUTER), "--set-default", key, value],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, res.stderr
        assert "✅" in res.stdout

    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data["default_engine"] == "grok"
    assert data["default_tier"] == "cheap"
    assert data["default_turns"] == 0
    assert data["default_timeout"] == "1h"
    assert data["engines"]["goose"]["cheap"] == "gemini-3.8-flash"
    assert data["engines"]["grok"]["balanced"] == "grok-4.7"

    eq = subprocess.run(
        ["bash", str(BIN_AROUTER), "--set-default=default_timeout=30"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert eq.returncode == 0, eq.stderr
    assert json.loads(cfg.read_text(encoding="utf-8"))["default_timeout"] == "30m"

    bad_key = subprocess.run(
        ["bash", str(BIN_AROUTER), "--set-default", "not-a-key", "x"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_key.returncode == 2
    assert bad_key.stderr.strip()

    bad_tier = subprocess.run(
        [sys.executable, "-m", "router.cli", "--set-default", "default_tier", "ultra"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_tier.returncode == 2
    assert "Invalid tier" in bad_tier.stderr

    goose = subprocess.run(
        ["bash", str(BIN_AROUTER), "--set-default", "default_engine", "goose"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert goose.returncode == 0, goose.stderr
    auto = subprocess.run(
        ["bash", str(BIN_AROUTER), "--set-default", "default_tier", "auto"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert auto.returncode == 2
    assert "does not support tier 'auto'" in auto.stderr


def test_set_engine_does_not_invent_tier_or_rewrite_maps(tmp_path: Path) -> None:
    cfg = tmp_path / "config.json"
    _write_cfg(cfg)
    env = _env(cfg)
    res = subprocess.run(
        ["bash", str(BIN_AROUTER), "--set-default", "engine", "goose"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data["default_engine"] == "goose"
    assert "default_tier" not in data
    assert data["engines"]["goose"]["smart"] == "gemini-3.8-flash"
    assert data["engines"]["grok"]["cheap"] == "default"


def test_config_path_honors_monkeypatch_and_later_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import router.config as rc

    patched = tmp_path / "patched.json"
    _write_cfg(patched, default_engine="grok", default_tier="smart")
    other = tmp_path / "from-env.json"
    _write_cfg(other, default_engine="goose", default_timeout="45m")

    monkeypatch.setenv("ATOOLS_CONFIG", str(other))
    monkeypatch.setattr(rc, "CONFIG_PATH", patched)
    assert rc.load_config()["default_engine"] == "grok"
    assert rc.get_config_path() == patched

    monkeypatch.undo()
    monkeypatch.setenv("ATOOLS_CONFIG", str(other))
    monkeypatch.delenv("ATOOLS_ROUTER_CONFIG", raising=False)
    loaded = rc.load_config()
    assert loaded["default_engine"] == "goose"
    assert loaded["default_timeout"] == "45m"
    assert rc.resolve_runtime_defaults()["default_turns"] == 50


def test_bin_fallback_engine_without_config_is_goose(tmp_path: Path) -> None:
    text = BIN_AROUTER.read_text(encoding="utf-8")
    assert 'ENGINE="${ATOOLS_ENGINE:-goose}"' in text

    missing = tmp_path / "missing-config.json"
    env = _env(missing)
    env["HOME"] = str(tmp_path)
    env["ATOOLS_DRY_RUN_FLAGS"] = "1"
    probe = subprocess.run(
        [sys.executable, "-m", "router.config", "defaults"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe.returncode == 0, probe.stderr
    assert probe.stdout.strip().split("|")[0] == "goose"

    bare = subprocess.run(
        ["bash", str(BIN_AROUTER), "cheap", "ping"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert "Engine: goose" in bare.stderr
    assert "Engine: grok" not in bare.stderr


def _python_stub(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    captured = tmp_path / "captured_args.txt"
    real_py = sys.executable
    script = stub_bin / "python3"
    script.write_text(
        f"""#!/usr/bin/env bash
if [[ "$*" == *"router.cli resume"* ]]; then
    printf '%s\\n' "$@" > "{captured}"
    exit 0
fi
exec "{real_py}" "$@"
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    env = _env(tmp_path / "no-such-config.json")
    env["PATH"] = f"{stub_bin}:{env.get('PATH', '')}"
    env["HOME"] = str(tmp_path)
    return captured, env


def test_resume_forwards_explicit_timeout_30m_and_keeps_8h_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    text = BIN_AROUTER.read_text(encoding="utf-8")
    assert '[[ -n "${EXPLICIT_TIMEOUT:-}" && -n "${WATCHDOG_TIMEOUT:-}" ]] && RESUME_CMD_ARGS+=(--timeout "$WATCHDOG_TIMEOUT")' in text

    captured, env = _python_stub(tmp_path)
    early = subprocess.run(
        ["bash", str(BIN_AROUTER), "resume", "--timeout", "30m", "target-sq1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert early.returncode == 0, early.stderr
    early_args = captured.read_text(encoding="utf-8").splitlines()
    assert "--timeout" in early_args
    assert "30m" in early_args

    flagged = subprocess.run(
        ["bash", str(BIN_AROUTER), "--timeout", "30m", "resume", "target-sq1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert flagged.returncode == 0, flagged.stderr
    flagged_args = captured.read_text(encoding="utf-8").splitlines()
    assert flagged_args[flagged_args.index("--timeout") + 1] == "30m"

    omitted = subprocess.run(
        ["bash", str(BIN_AROUTER), "resume", "target-sq1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert omitted.returncode == 0, omitted.stderr
    omitted_args = captured.read_text(encoding="utf-8").splitlines()
    assert "--timeout" not in omitted_args

    env["ATOOLS_TIMEOUT"] = "2h"
    clobber = subprocess.run(
        ["bash", str(BIN_AROUTER), "--detach", "resume", "target-sq1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert clobber.returncode == 0, clobber.stderr
    clobber_args = captured.read_text(encoding="utf-8").splitlines()
    assert "--detach" in clobber_args
    assert "--timeout" not in clobber_args

    from router import cli
    from router.process import RESUME_WATCHDOG_DEFAULT

    seen: dict[str, str] = {}

    def _fake_resume(target, followup="", watchdog="8h", detach=False, name_only=False, engine=None):
        seen["watchdog"] = watchdog
        seen["target"] = target
        return 0

    assert RESUME_WATCHDOG_DEFAULT == "8h"
    monkeypatch.setattr(cli, "resume_tracked_session", _fake_resume)
    assert cli._cmd_resume(["target-sq1"]) == 0
    assert seen["watchdog"] == "8h"
    assert cli._cmd_resume(["--timeout", "30m", "target-sq1"]) == 0
    assert seen["watchdog"] == "30m"
