"""Regression tests for [P0][arouter] Grok headless detach, turns, and thinking handles."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
GROK_SH = REPO_ROOT / "engines" / "grok.sh"

if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from router.grok_cli import (
    expand_grok_discovered_models,
    normalize_grok_model,
    rewrite_grok_model_for_thinking,
)
from router.model_resolver.discovery import _discover_grok_cli_models
from router.model_resolver.thinking import check_engine_thinking_wire, resolve_thinking
from router.process import spawn as spawn_mod


def _make_fake_grok(tmp_path: Path) -> Path:
    bin_path = tmp_path / "fake_grok"
    bin_path.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "if len(sys.argv) > 1 and sys.argv[1] == 'whoami':\n"
        "    print('Logged in as test@cursor.com')\n"
        "    sys.exit(0)\n"
        "print(json.dumps(sys.argv[1:]))\n",
        encoding="utf-8",
    )
    bin_path.chmod(bin_path.stat().st_mode | stat.S_IXUSR)
    return bin_path


def _run_grok_sh(fake_grok: Path, args: list[str], extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["ATOOLS_GROK_BIN"] = str(fake_grok)
    for k in (
        "ATOOLS_DETACHED",
        "ATOOLS_SINGLE_SHOT",
        "ATOOLS_MAX_TURNS",
        "ATOOLS_MAX_ACTIONS",
        "ATOOLS_THINKING",
        "ATOOLS_GROK_OUTPUT_FORMAT",
        "ATOOLS_GROK_ALWAYS_APPROVE",
        "ATOOLS_GROK_PERMISSION_MODE",
        "ATOOLS_WORKTREE_MODE",
        "ATOOLS_HEADLESS",
    ):
        env.pop(k, None)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [str(GROK_SH), *args],
        env=env,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        check=False,
    )


def test_grok_model_normalization_and_expansion():
    assert normalize_grok_model("grok-4.7-medium") == "grok-4.7-medium"
    assert normalize_grok_model("cursor-grok-4.6-medium") == "grok-4.7"
    assert normalize_grok_model("auto") == "default"

    expanded = expand_grok_discovered_models(["default", "grok-4.7"])
    for lvl in ("low", "medium", "high", "xhigh"):
        assert f"grok-4.7-{lvl}" in expanded
        assert f"grok-4.7-{lvl}-fast" in expanded

    unchanged = expand_grok_discovered_models(["default", "grok-4.6"])
    assert unchanged == ["default", "grok-4.6"]


def test_rewrite_grok_model_for_thinking():
    assert rewrite_grok_model_for_thinking("grok-4.7", "medium") == "grok-4.7-medium"
    assert rewrite_grok_model_for_thinking("grok-4.7-xhigh-fast", "high") == "grok-4.7-high-fast"
    assert rewrite_grok_model_for_thinking("grok-4.7-fast", "low") == "grok-4.7-low-fast"
    assert rewrite_grok_model_for_thinking("grok-4.7-low", "xhigh") == "grok-4.7-xhigh"
    assert rewrite_grok_model_for_thinking("default", "high") == "default"
    assert rewrite_grok_model_for_thinking("grok-4.7", "none") == "grok-4.7"


def test_discover_grok_cli_models_expands_grok_47(monkeypatch):
    class FakeRes:
        returncode = 0
        stdout = "default\ngrok-4.7\ngrok-4.6\n"
        stderr = ""

    import router.model_resolver as mr
    monkeypatch.setattr(mr.subprocess, "run", lambda *a, **kw: FakeRes())
    models = _discover_grok_cli_models("/fake/grok")
    assert "grok-4.7-medium" in models
    assert "grok-4.7-xhigh-fast" in models


def test_grok_thinking_wire_and_dispatch_rewrite():
    spec = {"supported": True, "mode": "configurable", "levels": ("low", "medium", "high", "xhigh")}
    ok, msg = check_engine_thinking_wire("grok", "grok", "x-ai", "grok-4.7", spec)
    assert ok is True
    assert msg == ""

    ok_codex, _ = check_engine_thinking_wire("codex", "openai", "openai", "gpt-5", spec)
    assert ok_codex is False

    res = resolve_thinking("grok", "grok-4.7", tier="balanced", requested="xhigh", engine="grok")
    assert res["wire_supported"] is True
    assert res["fail_fast"] is False
    assert res["thinking"] == "xhigh"
    assert res["env"] == {"ATOOLS_THINKING": "xhigh"}
    assert "GOOSE_THINKING_EFFORT" not in res["env"]
    assert res["dispatch_model"] == "grok-4.7-xhigh"
    assert res["override_tier"] == "direct"

    res_fast = resolve_thinking("grok", "grok-4.7-xhigh-fast", tier="smart", requested="high", engine="grok")
    assert res_fast["dispatch_model"] == "grok-4.7-high-fast"
    assert res_fast["override_tier"] == "direct"

    res_implicit = resolve_thinking("grok", "grok-4.7", tier="balanced", requested="", engine="grok")
    assert "dispatch_model" not in res_implicit
    assert "override_tier" not in res_implicit


def test_grok_sh_passthrough_turns_single_shot_and_detached(tmp_path):
    fake_grok = _make_fake_grok(tmp_path)

    r1 = _run_grok_sh(fake_grok, ["grok-4.7-medium", "hello"], {"ATOOLS_DETACHED": "1", "ATOOLS_MAX_TURNS": "50"})
    assert r1.returncode == 0, r1.stderr
    argv1 = json.loads(r1.stdout.strip())
    assert "--model" in argv1 and argv1[argv1.index("--model") + 1] == "grok-4.7-medium"
    assert "--max-turns" in argv1 and argv1[argv1.index("--max-turns") + 1] == "50"
    assert "-p" in argv1 and argv1[argv1.index("-p") + 1] == "hello"
    assert "--rules" in argv1
    assert ".tg_attach" in argv1[argv1.index("--rules") + 1]
    assert "Fleet Telegram delivery" not in argv1[argv1.index("-p") + 1]

    r2 = _run_grok_sh(fake_grok, ["grok-4.7", "hi"], {"ATOOLS_DETACHED": "1", "ATOOLS_MAX_TURNS": "0"})
    assert r2.returncode == 0, r2.stderr
    argv2 = json.loads(r2.stdout.strip())
    assert "--max-turns" not in argv2

    r2b = _run_grok_sh(fake_grok, ["grok-4.7", "hi"], {"ATOOLS_DETACHED": "1", "ATOOLS_MAX_ACTIONS": "unlimited"})
    assert r2b.returncode == 0, r2b.stderr
    assert "--max-turns" not in json.loads(r2b.stdout.strip())

    r3 = _run_grok_sh(fake_grok, ["grok-4.7", "hi"], {"ATOOLS_MAX_TURNS": "notanumber"})
    assert r3.returncode == 65

    r4 = _run_grok_sh(fake_grok, ["grok-4.7", "summarize"], {"ATOOLS_SINGLE_SHOT": "1", "ATOOLS_MAX_TURNS": "50"})
    assert r4.returncode == 0, r4.stderr
    argv4 = json.loads(r4.stdout.strip())
    assert "--no-memory" in argv4
    assert "--tools" in argv4 and argv4[argv4.index("--tools") + 1] == ""
    assert "--max-turns" in argv4 and argv4[argv4.index("--max-turns") + 1] == "1"
    assert "-p" in argv4 and argv4[argv4.index("-p") + 1] == "summarize"

    r5 = _run_grok_sh(fake_grok, ["grok-4.7"], {"ATOOLS_DETACHED": "1"})
    assert r5.returncode == 64

    r6 = _run_grok_sh(fake_grok, ["grok-4.7", "interactive prompt"])
    assert r6.returncode == 0, r6.stderr
    argv6 = json.loads(r6.stdout.strip())
    assert "-p" not in argv6
    assert argv6[-1] == "interactive prompt"


def test_spawn_create_runner_exports_detached(tmp_path, monkeypatch):
    monkeypatch.delenv("ATOOLS_TEST_MODE", raising=False)
    monkeypatch.setenv("ATOOLS_DETACHED", "1")
    boot = spawn_mod.create_runner_script(
        session_name="p0-test-sess",
        tier="direct",
        model="grok-4.7-high",
        engine="grok",
        engine_script=str(GROK_SH),
        dispatch_args=["grok-4.7-high", "do work"],
        watchdog_timeout="10m",
        kill_grace="15s",
        log_file=tmp_path / "run.log",
        canonical_dir=tmp_path,
        canonical_id="p0-test-sess",
    )
    runner_script = (tmp_path / "p0-test-sess.run.sh").read_text(encoding="utf-8")
    assert boot.exists()
    assert "export ATOOLS_DETACHED=1" in runner_script
