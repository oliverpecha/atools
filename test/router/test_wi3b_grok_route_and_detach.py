"""WI-3b dual-mode regressions: grok-4.6 route resolve and grok.sh detach TTY."""
from __future__ import annotations

import json
import os
import pty
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
GROK_SH = REPO_ROOT / "engines" / "grok.sh"
SRC = REPO_ROOT / "src"

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def _write_json(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


def _in_tree_rust_arouter() -> Path:
    candidates: list[Path] = []
    env_bin = (os.environ.get("ATOOLS_AROUTER_BIN") or "").strip()
    if env_bin:
        candidates.append(Path(env_bin))
    cargo_dir = (os.environ.get("CARGO_TARGET_DIR") or "").strip()
    if cargo_dir:
        candidates.append(Path(cargo_dir) / "debug" / "arouter")
        candidates.append(Path(cargo_dir) / "release" / "arouter")
    candidates.append(Path("/var/tmp/wi3b-cargo/target/debug/arouter"))
    candidates.append(REPO_ROOT / "rust" / "target" / "debug" / "arouter")
    candidates.append(REPO_ROOT / "rust" / "target" / "release" / "arouter")
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return cand
    pytest.fail("in-tree Rust arouter binary not found; build rust/crates/arouter before dual-mode tests")


def _resolver_env(tmp_path: Path, catalog_routes: dict) -> dict[str, str]:
    cfg = _write_json(
        tmp_path / "config.json",
        {
            "route_priority": [
                "goose/nvidia",
                "goose/google",
                "cursor/native",
                "goose/openrouter",
            ],
            "default_engine": "grok",
        },
    )
    cat = _write_json(
        tmp_path / "model_catalog.json",
        {
            "fetched_at": time.time(),
            "ttl_seconds": 3600,
            "routes": catalog_routes,
            "metadata": {},
        },
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(SRC)
    env["ATOOLS_CONFIG"] = str(cfg)
    env["ATOOLS_MODEL_CATALOG"] = str(cat)
    env.pop("ATOOLS_USE_PY", None)
    env.pop("ATOOLS_ROUTER_CONFIG", None)
    return env


def _assert_grok_46(stdout: str) -> None:
    engine, model, route = stdout.strip().split("|")
    assert engine == "grok"
    assert model == "grok-4.6"
    assert route == "grok/native"


@pytest.mark.parametrize(
    "catalog_routes",
    [
        {"grok/native": ["default", "grok-4.6", "grok-4.7"], "goose/openrouter": ["x-ai/grok-4.6"]},
        {
            "grok/native": ["default", "grok-4.6", "grok-4.7"],
            "cursor/native": ["default", "grok-4.6"],
            "goose/openrouter": ["x-ai/grok-4.6"],
        },
    ],
)
def test_dual_mode_engine_grok_model_grok_46(tmp_path, catalog_routes):
    env = _resolver_env(tmp_path, catalog_routes)

    py = subprocess.run(
        [sys.executable, "-m", "router.model_resolver", "resolve", "grok-4.6", "grok"],
        env={**env, "ATOOLS_USE_PY": "1"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert py.returncode == 0, py.stderr
    _assert_grok_46(py.stdout)

    rust_bin = _in_tree_rust_arouter()
    rust = subprocess.run(
        [str(rust_bin), "model-resolver", "resolve", "grok-4.6", "grok"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert rust.returncode == 0, rust.stderr
    _assert_grok_46(rust.stdout)


def test_rust_resolver_maps_stale_cursor_native_catalog(tmp_path):
    env = _resolver_env(
        tmp_path,
        {"cursor/native": ["default", "grok-4.6", "grok-4.7"], "goose/openrouter": ["x-ai/grok-4.6"]},
    )
    rust_bin = _in_tree_rust_arouter()
    rust = subprocess.run(
        [str(rust_bin), "model-resolver", "resolve", "grok-4.6", "grok"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert rust.returncode == 0, rust.stderr
    _assert_grok_46(rust.stdout)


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


def _base_grok_env(fake_grok: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["ATOOLS_GROK_BIN"] = str(fake_grok)
    for key in (
        "ATOOLS_DETACHED",
        "ATOOLS_SINGLE_SHOT",
        "ATOOLS_MAX_TURNS",
        "ATOOLS_MAX_ACTIONS",
        "ATOOLS_THINKING",
        "ATOOLS_GROK_OUTPUT_FORMAT",
        "ATOOLS_GROK_ALWAYS_APPROVE",
        "ATOOLS_GROK_PERMISSION_MODE",
        "TMUX",
    ):
        env.pop(key, None)
    if extra:
        env.update(extra)
    return env


def _run_nontty(fake_grok: Path, args: list[str], extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(GROK_SH), *args],
        env=_base_grok_env(fake_grok, extra),
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        check=False,
    )


def _run_tty(fake_grok: Path, args: list[str], extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    master, slave = pty.openpty()
    try:
        proc = subprocess.Popen(
            [str(GROK_SH), *args],
            env=_base_grok_env(fake_grok, extra),
            stdin=slave,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        os.close(slave)
        slave = -1
        stdout, stderr = proc.communicate(timeout=10)
        return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)
    finally:
        if slave >= 0:
            os.close(slave)
        os.close(master)


def test_grok_sh_detach_nontty_stays_headless(tmp_path):
    fake = _make_fake_grok(tmp_path)
    res = _run_nontty(fake, ["grok-4.6", "hello"], {"ATOOLS_DETACHED": "1"})
    assert res.returncode == 0, res.stderr
    argv = json.loads(res.stdout.strip())
    assert "-p" in argv and argv[argv.index("-p") + 1] == "hello"
    assert argv[-1] == "hello"


def test_grok_sh_detach_tmux_tty_stays_interactive(tmp_path):
    fake = _make_fake_grok(tmp_path)
    res = _run_tty(
        fake,
        ["grok-4.6", "hello"],
        {"ATOOLS_DETACHED": "1", "TMUX": "/tmp/tmux-wi3b,1,0"},
    )
    assert res.returncode == 0, res.stderr
    argv = json.loads(res.stdout.strip())
    assert "-p" not in argv
    assert argv[-1] == "hello"
    assert "--permission-mode" in argv


def test_grok_sh_output_format_forces_headless_even_on_tmux_tty(tmp_path):
    fake = _make_fake_grok(tmp_path)
    res = _run_tty(
        fake,
        ["grok-4.6", "hello"],
        {
            "ATOOLS_DETACHED": "1",
            "TMUX": "/tmp/tmux-wi3b,1,0",
            "ATOOLS_GROK_OUTPUT_FORMAT": "json",
        },
    )
    assert res.returncode == 0, res.stderr
    argv = json.loads(res.stdout.strip())
    assert "-p" in argv and argv[argv.index("-p") + 1] == "hello"
    assert "--output-format" in argv and argv[argv.index("--output-format") + 1] == "json"


def test_spawn_still_exports_detached_for_runner_scripts(tmp_path, monkeypatch):
    from router.process import spawn as spawn_mod

    monkeypatch.delenv("ATOOLS_TEST_MODE", raising=False)
    monkeypatch.setenv("ATOOLS_DETACHED", "1")
    boot = spawn_mod.create_runner_script(
        session_name="wi3b-detach-sess",
        tier="direct",
        model="grok-4.6",
        engine="grok",
        engine_script=str(GROK_SH),
        dispatch_args=["grok-4.6", "do work"],
        watchdog_timeout="10m",
        kill_grace="15s",
        log_file=tmp_path / "run.log",
        canonical_dir=tmp_path,
        canonical_id="wi3b-detach-sess",
    )
    runner_script = (tmp_path / "wi3b-detach-sess.run.sh").read_text(encoding="utf-8")
    assert boot.exists()
    assert "export ATOOLS_DETACHED=1" in runner_script
