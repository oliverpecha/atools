"""Multi-provider, credential handoff, and engine error-classification contract tests."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


# ---------------------------------------------------------------------------
# 1. credential_exec.sh dynamic provider key handoff (L2 sandbox)
# ---------------------------------------------------------------------------


def test_credential_exec_exports_dynamic_provider_key(tmp_path):
    cred_exec = REPO_ROOT / "engines" / "libexec" / "credential_exec.sh"
    cred_dir = tmp_path / "creds"
    cred_dir.mkdir()
    (cred_dir / "provider_api_key").write_text("nvapi-test-secret-123", encoding="utf-8")

    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "CREDENTIALS_DIRECTORY": str(cred_dir),
        "ATOOLS_CRED_ENV_KEY": "NVIDIA_API_KEY",
    }
    res = subprocess.run(
        [
            "bash",
            str(cred_exec),
            "--",
            "python3",
            "-c",
            "import os; print(os.environ.get('NVIDIA_API_KEY',''), os.environ.get('GOOGLE_API_KEY',''), os.environ.get('GOOSE_DISABLE_KEYRING',''), os.environ.get('ATOOLS_GOOSE_INNER',''))",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "nvapi-test-secret-123  1 1"


def test_credential_exec_falls_back_to_legacy_google_key(tmp_path):
    cred_exec = REPO_ROOT / "engines" / "libexec" / "credential_exec.sh"
    cred_dir = tmp_path / "creds"
    cred_dir.mkdir()
    (cred_dir / "google_api_key").write_text("AIza-legacy-456", encoding="utf-8")

    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "CREDENTIALS_DIRECTORY": str(cred_dir),
    }
    res = subprocess.run(
        [
            "bash",
            str(cred_exec),
            "--",
            "python3",
            "-c",
            "import os; print(os.environ.get('GOOGLE_API_KEY',''))",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "AIza-legacy-456"


def test_credential_exec_fails_closed_when_missing(tmp_path):
    cred_exec = REPO_ROOT / "engines" / "libexec" / "credential_exec.sh"
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "CREDENTIALS_DIRECTORY": str(tmp_path / "empty"),
    }
    res = subprocess.run(
        ["bash", str(cred_exec), "--", "true"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 78


# ---------------------------------------------------------------------------
# 2. engines/goose.sh static multi-provider invariants
# ---------------------------------------------------------------------------


def test_goose_adapter_has_no_hardcoded_google_provider():
    goose_sh = (REPO_ROOT / "engines" / "goose.sh").read_text(encoding="utf-8")
    assert '--provider google --model "$MODEL"' not in goose_sh
    assert '--setenv="GOOSE_PROVIDER=google"' not in goose_sh
    assert "active_provider: google" not in goose_sh
    assert '--provider "$PROVIDER" --model "$MODEL"' in goose_sh
    assert 'PROVIDER="${GOOSE_PROVIDER:-google}"' in goose_sh


# ---------------------------------------------------------------------------
# 3. process.py runner script provider:model splitting
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("engine", "model", "expect_provider", "expect_model"),
    [
        ("goose", "nvidia:mistralai/mistral-large-4-1t-a52b", "nvidia", "mistralai/mistral-large-4-1t-a52b"),
        ("goose", "openrouter:anthropic/claude-sonnet-4", "openrouter", "anthropic/claude-sonnet-4"),
        ("goose", "gemini-3.8-flash", None, None),
        ("cursor", "nvidia:mistralai/mistral-large-4-1t-a52b", None, None),
    ],
)
def test_create_runner_script_exports_goose_provider_only_when_prefixed(
    tmp_path, monkeypatch, engine, model, expect_provider, expect_model
):
    from router import process

    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path))
    monkeypatch.setenv("ATOOLS_LOG_DIR", str(tmp_path))
    boot_path = process.create_runner_script(
        session_name="prov-test-L0",
        engine_script="/bin/true",
        dispatch_args=["/bin/true"],
        watchdog_timeout="5m",
        kill_grace="3s",
        tier="cheap",
        model=model,
        engine=engine,
        log_file=tmp_path / "prov-test-L0.log",
    )
    # Runner script sits next to boot_path (same directory, *.run.sh or *.runner.sh)
    runners = [p for p in boot_path.parent.glob("*.sh") if p != boot_path]
    assert runners, f"No runner script found alongside {boot_path}"
    runner_text = runners[0].read_text(encoding="utf-8")

    if expect_provider:
        assert f"export GOOSE_PROVIDER={expect_provider}" in runner_text
        assert f"export GOOSE_MODEL={expect_model}" in runner_text
    else:
        assert "export GOOSE_PROVIDER=" not in runner_text


# ---------------------------------------------------------------------------
# 4. tg_daemon error & retryable backoff matrix across providers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("banner", "expect_detected", "expect_retryable"),
    [
        (
            "warning: Please check your account with your provider to add more credits, then resend your message to continue.",
            True,
            False,
        ),
        (
            "error: Ran into this error: Rate limit exceeded: Your project has exceeded its monthly spending cap. Please go to AI Studio.",
            True,
            False,
        ),
        (
            "error: Ran into this error: Request failed: Resource not found (404) at https://generativelanguage.googleapis.com/v1beta/models/foo",
            True,
            False,
        ),
        (
            "error: Ran into this error: Rate limit exceeded: Your project is temporarily rate-limited (429).",
            True,
            True,
        ),
        (
            "error: Ran into this error: Service temporarily overloaded (503). Please wait before retrying.",
            True,
            True,
        ),
        (
            "READY",
            False,
            False,
        ),
    ],
)
def test_pane_error_and_retry_classification_matrix(banner, expect_detected, expect_retryable):
    from router import fleet as tg

    pane = f"> ping\n{banner}\n> \n"
    extracted = tg.extract_pane_error(pane, prompt="ping")
    assert bool(extracted) is expect_detected
    if expect_detected:
        assert tg._is_retryable_rate_limit_error(extracted) is expect_retryable


def test_resume_tier_and_model_preserves_goose_provider_for_mapped_tier():
    from router.process import resume_tier_and_model

    old = {
        "engine": "goose",
        "tier": "cheap",
        "provider": "nvidia",
        "model": "mistralai/mistral-large-4-1t-a52b",
    }
    tier, model, from_tier = resume_tier_and_model(old)
    assert tier == "cheap"
    assert model == "nvidia:mistralai/mistral-large-4-1t-a52b"
    assert from_tier is True
