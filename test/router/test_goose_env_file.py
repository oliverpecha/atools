"""engines/goose.sh resolves ${ATOOLS_ENV_FILE:-/root/.env} at every credential site."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
GOOSE_SH = REPO_ROOT / "engines" / "goose.sh"
RESOLVE_LINE = 'ATOOLS_RESOLVED_ENV_FILE="${ATOOLS_ENV_FILE:-${ROOT_HOME:-/root}/.env}"'
DIAGNOSTIC = "${ATOOLS_ENV_FILE:-/root/.env}"
CUSTOM_KEY = "goose-env-file-custom-key-t5"


def _goose_text() -> str:
    return GOOSE_SH.read_text(encoding="utf-8")


def _clean_env(**extra: str) -> dict[str, str]:
    env = os.environ.copy()
    for key in (
        "GOOGLE_API_KEY",
        "GEMINI_API_KEY",
        "NVIDIA_API_KEY",
        "OPENROUTER_API_KEY",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "ATOOLS_ENV_FILE",
        "ATOOLS_SESSION_LABEL",
        "ATOOLS_SESSION_NAME",
        "ATOOLS_WORKTREE_MODE",
        "ATOOLS_INSTRUCTIONS_FILE",
        "ATOOLS_SINGLE_SHOT",
        "ATOOLS_SUBWORKER_ACTIVE",
        "GOOSE_PROVIDER",
        "GOOSE_MODEL",
    ):
        env.pop(key, None)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    env["ATOOLS_NOTIFY_DISABLE"] = "1"
    env["ATOOLS_TEST_MODE"] = "1"
    env["ATOOLS_WORKTREE_MODE"] = "1"
    env["ATOOLS_WORKTREE_NO_SYSTEMD"] = "1"
    env["ATOOLS_IN_SANDBOX_UNIT"] = "1"
    env["ATOOLS_SESSION_NAME"] = "envfile-L1"
    env["ATOOLS_SESSION_LABEL"] = "envfile-L1"
    env.update(extra)
    return env


def _fake_goose(tmp_path: Path) -> tuple[Path, Path]:
    env_log = tmp_path / "goose_env.txt"
    fake = tmp_path / "fake-goose.sh"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        "{\n"
        '  printf \'GOOGLE_API_KEY=%s\\n\' "${GOOGLE_API_KEY-}"\n'
        '  printf \'GEMINI_API_KEY=%s\\n\' "${GEMINI_API_KEY-}"\n'
        '} > "' + str(env_log) + '"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return fake, env_log


def _run_goose(tmp_path: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    sessions = tmp_path / "sessions"
    sessions.mkdir(exist_ok=True)
    env = dict(env)
    env["ATOOLS_SESSIONS_ROOT"] = str(sessions)
    env["ATOOLS_SESSION_DIR"] = str(sessions)
    env["ATOOLS_LOG_DIR"] = str(sessions)
    return subprocess.run(
        ["bash", str(GOOSE_SH), "cheap", "load credentials"],
        capture_output=True,
        text=True,
        env=env,
        cwd=repo,
        check=False,
    )


def test_goose_sh_resolves_env_file_at_all_sites():
    text = _goose_text()
    assert RESOLVE_LINE in text
    assert 'source "$ATOOLS_RESOLVED_ENV_FILE"' in text
    assert '-f "$ATOOLS_RESOLVED_ENV_FILE" && -r "$ATOOLS_RESOLVED_ENV_FILE"' in text
    assert 'python3 - "$ATOOLS_RESOLVED_ENV_FILE" "$CRED_ENV_FALLBACKS"' in text
    assert text.count('python3 - "$ATOOLS_RESOLVED_ENV_FILE" "$CRED_ENV_FALLBACKS"') == 2
    assert "/root/.env" not in text.split("CRED_ENV_KEY=", 1)[-1].split("NEXT_FOR_L1:", 1)[0]
    assert f"supervisor environment or {DIAGNOSTIC}." in text
    assert "supervisor environment or /root/.env." not in text


def test_loads_credentials_from_custom_env_file_when_root_env_unreadable(tmp_path: Path):
    root_env = Path("/root/.env")
    root_readable = False
    try:
        root_readable = os.access(root_env, os.R_OK)
    except OSError:
        root_readable = False

    env_file = tmp_path / "custom.env"
    env_file.write_text(f"GOOGLE_API_KEY={CUSTOM_KEY}\n", encoding="utf-8")
    env_file.chmod(0o600)
    fake, env_log = _fake_goose(tmp_path)
    env = _clean_env(
        ATOOLS_ENV_FILE=str(env_file),
        ATOOLS_TEST_GOOSE_BIN=str(fake),
    )
    res = _run_goose(tmp_path, env)
    assert res.returncode == 0, res.stderr + res.stdout
    dumped = env_log.read_text(encoding="utf-8")
    assert f"GOOGLE_API_KEY={CUSTOM_KEY}" in dumped
    if not root_readable:
        assert CUSTOM_KEY in dumped


def test_missing_env_file_emits_resolved_diagnostic(tmp_path: Path):
    missing = tmp_path / "does-not-exist.env"
    fake, env_log = _fake_goose(tmp_path)
    env = _clean_env(
        ATOOLS_ENV_FILE=str(missing),
        ATOOLS_TEST_GOOSE_BIN=str(fake),
    )
    res = _run_goose(tmp_path, env)
    assert res.returncode == 0, res.stderr + res.stdout
    dumped = env_log.read_text(encoding="utf-8")
    assert "GOOGLE_API_KEY=\n" in dumped or dumped.strip() == "GOOGLE_API_KEY="

    text = _goose_text()
    assert f"supervisor environment or {DIAGNOSTIC}." in text
    rendered = subprocess.run(
        [
            "bash",
            "-c",
            'CRED_ENV_FALLBACKS="GOOGLE_API_KEY,GEMINI_API_KEY"; '
            'printf "%s\\n" "NEXT_FOR_L1: Configure ${CRED_ENV_FALLBACKS} in the supervisor environment or ${ATOOLS_ENV_FILE:-/root/.env}."',
        ],
        capture_output=True,
        text=True,
        env={**os.environ, "ATOOLS_ENV_FILE": str(missing)},
        check=False,
    )
    assert rendered.returncode == 0, rendered.stderr
    assert str(missing) in rendered.stdout
    fallback = subprocess.run(
        [
            "bash",
            "-c",
            'unset ATOOLS_ENV_FILE; CRED_ENV_FALLBACKS="GOOGLE_API_KEY,GEMINI_API_KEY"; '
            'printf "%s\\n" "NEXT_FOR_L1: Configure ${CRED_ENV_FALLBACKS} in the supervisor environment or ${ATOOLS_ENV_FILE:-/root/.env}."',
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert fallback.returncode == 0, fallback.stderr
    assert DIAGNOSTIC not in fallback.stdout
    assert "/root/.env" in fallback.stdout
