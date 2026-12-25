"""Non-root session storage, env-file fallback, audit-log defaults, and auth sync."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from sessions.storage import primitives as prim
import sessions.storage as storage

GROK_SH = REPO_ROOT / "engines" / "grok.sh"
GOOSE_ENV = REPO_ROOT / "engines" / "libexec" / "goose_env.sh"
AROUTER = REPO_ROOT / "bin" / "arouter"
SYNC_AUTH = REPO_ROOT / "bin" / "atools-sync-agent-auth"


def _isolate_root_env(monkeypatch: pytest.MonkeyPatch, home: Path, config: Path | None = None) -> None:
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("ATOOLS_SESSIONS_ROOT", raising=False)
    monkeypatch.delenv("ATOOLS_TELEGRAM_AUDIT_LOG", raising=False)
    monkeypatch.delenv("ATOOLS_ROUTER_CONFIG", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    cfg = config if config is not None else (home / "missing-arouter-config.json")
    monkeypatch.setenv("ATOOLS_CONFIG", str(cfg))
    monkeypatch.setattr(storage, "DEFAULT_SESSIONS_ROOT", prim.DEFAULT_SESSIONS_ROOT, raising=False)


def test_get_sessions_root_explicit_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    _isolate_root_env(monkeypatch, home)
    explicit = tmp_path / "explicit-sessions"
    monkeypatch.setenv("ATOOLS_SESSIONS_ROOT", f"  {explicit}  ")
    assert prim.get_sessions_root() == Path(str(explicit))


def test_get_sessions_root_monkeypatched_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    _isolate_root_env(monkeypatch, home)
    override = tmp_path / "monkey-root"
    monkeypatch.setattr(storage, "DEFAULT_SESSIONS_ROOT", str(override))
    assert prim.get_sessions_root() == Path(str(override))


def test_get_sessions_root_from_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    cfg_root = tmp_path / "cfg-sessions"
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"sessions_root": str(cfg_root)}), encoding="utf-8")
    _isolate_root_env(monkeypatch, home, config=cfg)
    assert prim.get_sessions_root() == Path(str(cfg_root))


def test_get_sessions_root_nonroot_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "agent-home"
    home.mkdir()
    _isolate_root_env(monkeypatch, home)
    assert prim.get_sessions_root() == home / ".atools" / "sessions"


def test_get_sessions_root_euid_fallback_when_home_is_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _isolate_root_env(monkeypatch, Path("/root"))
    monkeypatch.setenv("HOME", "/root")
    monkeypatch.setattr(prim.os, "geteuid", lambda: 1001)
    assert prim.get_sessions_root() == Path("/tmp/atools-sessions-1001")
    xdg = tmp_path / "xdg-state"
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg))
    assert prim.get_sessions_root() == xdg / "atools" / "sessions"


def test_get_telegram_audit_log_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    _isolate_root_env(monkeypatch, home)
    explicit = tmp_path / "custom-wire.jsonl"
    monkeypatch.setenv("ATOOLS_TELEGRAM_AUDIT_LOG", f"  {explicit}  ")
    assert prim.get_telegram_audit_log_path() == Path(str(explicit))

    monkeypatch.delenv("ATOOLS_TELEGRAM_AUDIT_LOG", raising=False)
    monkeypatch.setattr(prim, "get_sessions_root", lambda: Path(prim.DEFAULT_SESSIONS_ROOT))
    monkeypatch.setattr(storage, "get_sessions_root", lambda: Path(prim.DEFAULT_SESSIONS_ROOT))
    assert prim.get_telegram_audit_log_path() == Path("/var/log/atools/telegram_wiretap.jsonl")

    other = tmp_path / "other-sessions"
    monkeypatch.setattr(prim, "get_sessions_root", lambda: other)
    monkeypatch.setattr(storage, "get_sessions_root", lambda: other)
    assert prim.get_telegram_audit_log_path() == other / "telegram_wiretap.jsonl"


def _grok_funcs_script() -> str:
    lines = GROK_SH.read_text(encoding="utf-8").splitlines()
    kept: list[str] = []
    for line in lines:
        if line.startswith("GROK_BIN="):
            break
        kept.append(line)
    return "\n".join(kept) + "\n"


def _run_grok_resolve(env: dict[str, str]) -> str:
    script = _grok_funcs_script() + 'printf "%s\\n" "$(resolve_env_file)"\n'
    proc = subprocess.run(
        ["bash", "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def test_grok_resolve_env_file_precedence(tmp_path: Path) -> None:
    home = tmp_path / "home"
    etc = tmp_path / "etc"
    home.mkdir()
    etc.mkdir()
    uid_env = etc / f"uid-{os.geteuid()}.env"
    home_env = home / ".env"
    explicit = tmp_path / "explicit.env"
    uid_env.write_text("XAI_API_KEY=uid-key\n", encoding="utf-8")
    home_env.write_text("XAI_API_KEY=home-key\n", encoding="utf-8")
    explicit.write_text("XAI_API_KEY=explicit-key\n", encoding="utf-8")

    base = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "ATOOLS_ETC_ENV_DIR": str(etc),
    }
    env = dict(base)
    env["ATOOLS_ENV_FILE"] = str(explicit)
    assert _run_grok_resolve(env) == str(explicit)

    env = dict(base)
    assert _run_grok_resolve(env) == str(uid_env)

    uid_env.unlink()
    assert _run_grok_resolve(env) == str(home_env)

    home_env.unlink()
    assert _run_grok_resolve(env) == "/root/.env"


def test_grok_load_xai_key_from_resolved_env_file(tmp_path: Path) -> None:
    home = tmp_path / "home"
    etc = tmp_path / "etc"
    home.mkdir()
    etc.mkdir()
    uid_env = etc / f"uid-{os.geteuid()}.env"
    uid_env.write_text("XAI_API_KEY=uid-loaded-key\n", encoding="utf-8")
    fake = tmp_path / "fake-grok"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "${1:-}" == "whoami" ]]; then echo ok; exit 0; fi\n'
        'printf "KEY=%s\\n" "${XAI_API_KEY:-}"\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "ATOOLS_ETC_ENV_DIR": str(etc),
        "ATOOLS_GROK_BIN": str(fake),
        "ATOOLS_GROK_OUTPUT_FORMAT": "json",
    }
    proc = subprocess.run(
        [str(GROK_SH), "auto", "ping"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 0, proc.stderr
    assert "KEY=uid-loaded-key" in proc.stdout


def test_goose_env_sh_is_at_most_90_lines() -> None:
    assert len(GOOSE_ENV.read_text(encoding="utf-8").splitlines()) <= 90


def test_goose_env_fallback_and_parse_only(tmp_path: Path) -> None:
    home = tmp_path / "home"
    etc = tmp_path / "etc"
    home.mkdir()
    etc.mkdir()
    pwn = tmp_path / "pwned"
    home_env = home / ".env"
    home_env.write_text(
        "\n".join(
            [
                "OTHER_SECRET=do-not-export",
                "QCTLISO_API_KEY='home-goose-key'",
                f"PWNED=$(touch {pwn})",
                "",
            ]
        ),
        encoding="utf-8",
    )
    uid_env = etc / f"uid-{os.geteuid()}.env"
    uid_env.write_text("QCTLISO_API_KEY=uid-goose-key\n", encoding="utf-8")
    script = tmp_path / "goose_env.sh"
    script.write_bytes(GOOSE_ENV.read_bytes())
    driver = r"""
set -euo pipefail
source "$SCRIPT"
printf 'FILE=%s\n' "$(goose_env_file)"
goose_load_supervisor_env
[[ -z "${OTHER_SECRET:-}" ]] || { echo BLIND_SOURCE; exit 87; }
[[ ! -e "$PWN" ]] || { echo SOURCED_INJECTION; exit 88; }
printf 'KEY=%s\n' "$(goose_resolve_api_key)"
"""
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "ATOOLS_ETC_ENV_DIR": str(etc),
        "SCRIPT": str(script),
        "PWN": str(pwn),
        "CRED_ENV_KEY": "QCTLISO_API_KEY",
        "CRED_ENV_FALLBACKS": "QCTLISO_API_KEY",
    }
    proc = subprocess.run(["bash", "-c", driver], env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    lines = dict(part.split("=", 1) for part in proc.stdout.splitlines() if "=" in part)
    assert lines["FILE"] == str(uid_env)
    assert lines["KEY"] == "uid-goose-key"
    assert not pwn.exists()

    uid_env.unlink()
    proc = subprocess.run(["bash", "-c", driver], env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    lines = dict(part.split("=", 1) for part in proc.stdout.splitlines() if "=" in part)
    assert lines["FILE"] == str(home_env)
    assert lines["KEY"] == "home-goose-key"
    assert not pwn.exists()


def _arouter_audit_default(env: dict[str, str]) -> str:
    text = AROUTER.read_text(encoding="utf-8")
    start = text.index('if [[ -z "${ATOOLS_TELEGRAM_AUDIT_LOG+x}" ]]; then')
    end = text.index("export ATOOLS_DOCS_ROOT=", start)
    block = text[start:end]
    script = block + '\nprintf "%s\\n" "${ATOOLS_TELEGRAM_AUDIT_LOG-}"\n'
    proc = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def test_bin_arouter_nonroot_telegram_audit_default(tmp_path: Path) -> None:
    home = tmp_path / "nhome"
    home.mkdir()
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "EUID": str(os.geteuid()),
    }
    expected = f"{home}/.atools/sessions/telegram_wiretap.jsonl"
    assert _arouter_audit_default(env) == expected

    env_explicit = dict(env)
    env_explicit["ATOOLS_TELEGRAM_AUDIT_LOG"] = ""
    assert _arouter_audit_default(env_explicit) == ""

    env_set = dict(env)
    env_set["ATOOLS_TELEGRAM_AUDIT_LOG"] = "/custom/audit.jsonl"
    assert _arouter_audit_default(env_set) == "/custom/audit.jsonl"

    env_root_sessions = dict(env)
    env_root_sessions["ATOOLS_SESSIONS_ROOT"] = str(tmp_path / "sess")
    assert _arouter_audit_default(env_root_sessions) == str(tmp_path / "sess" / "telegram_wiretap.jsonl")


def test_sync_agent_auth_refuses_nonroot(tmp_path: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("non-root refusal is covered when euid != 0")
    proc = subprocess.run(
        [str(SYNC_AUTH), "--user", "qrunner"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0


def test_sync_agent_auth_hermetic_atomic_and_safety(tmp_path: Path) -> None:
    source = tmp_path / "auth.json"
    source.write_text('{"token":"abc"}\n', encoding="utf-8")
    home = tmp_path / "agent-home"
    home.mkdir()
    env = os.environ.copy()
    env["ATOOLS_SYNC_AUTH_ALLOW_NONROOT_TEST"] = "1"
    user = "agentuser"
    args = [
        str(SYNC_AUTH),
        "--user",
        user,
        "--source",
        str(source),
        "--target-home",
        f"{user}={home}",
    ]

    dry = subprocess.run(args + ["--dry-run"], env=env, capture_output=True, text=True, check=False)
    assert dry.returncode == 0, dry.stderr
    assert not (home / ".grok" / "auth.json").exists()

    first = subprocess.run(args, env=env, capture_output=True, text=True, check=False)
    assert first.returncode == 0, first.stderr
    dest = home / ".grok" / "auth.json"
    assert dest.is_file()
    assert dest.read_text(encoding="utf-8") == '{"token":"abc"}\n'
    assert stat.S_IMODE(dest.stat().st_mode) == 0o600
    assert stat.S_IMODE((home / ".grok").stat().st_mode) == 0o700

    second = subprocess.run(args, env=env, capture_output=True, text=True, check=False)
    assert second.returncode == 0, second.stderr
    assert dest.read_text(encoding="utf-8") == '{"token":"abc"}\n'

    dest.unlink()
    dest.symlink_to(tmp_path / "elsewhere.json")
    linked = subprocess.run(args, env=env, capture_output=True, text=True, check=False)
    assert linked.returncode != 0

    dest.unlink()
    grok_dir = home / ".grok"
    grok_dir.rmdir()
    grok_dir.symlink_to(tmp_path / "other-grok")
    (tmp_path / "other-grok").mkdir()
    linked_dir = subprocess.run(args, env=env, capture_output=True, text=True, check=False)
    assert linked_dir.returncode != 0

    grok_dir.unlink()
    source_link = tmp_path / "auth.link.json"
    source_link.symlink_to(source)
    bad_src = subprocess.run(
        [
            str(SYNC_AUTH),
            "--user",
            user,
            "--source",
            str(source_link),
            "--target-home",
            f"{user}={home}",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_src.returncode != 0
