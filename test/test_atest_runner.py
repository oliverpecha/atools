"""CLI contract tests for bin/atest and the root Makefile."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
ATEST = REPO / "bin" / "atest"
DOMAINS = ("actl", "router", "fleet", "sessions", "bench", "bash", "rust")


def _run(args: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged = os.environ.copy()
    if env:
        merged.update(env)
    return subprocess.run(
        args,
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
        env=merged,
    )


def test_atest_is_executable() -> None:
    mode = ATEST.stat().st_mode
    assert mode & stat.S_IXUSR, "bin/atest must be executable"


def test_help() -> None:
    proc = _run([str(ATEST), "--help"])
    assert proc.returncode == 0, proc.stderr
    text = proc.stdout
    for token in ("--dry-run", "fast", "domain", "gates", "e2e"):
        assert token in text


def test_dry_run_fast() -> None:
    proc = _run([str(ATEST), "--dry-run", "fast"], env={"ATEST_NO_LOCK": "1"})
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "pytest" in out
    assert "no:cacheprovider" in out
    assert "not slow_e2e" in out
    assert "test/" in out


@pytest.mark.parametrize("domain", DOMAINS)
def test_dry_run_every_domain(domain: str) -> None:
    proc = _run([str(ATEST), "--dry-run", "domain", domain])
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    if domain == "bash":
        assert "run_suite_abash.sh" in out
    elif domain == "rust":
        assert "pod-cargo" in out
        assert "--offline" in out and "--locked" in out
    else:
        assert f"test/{domain}" in out
        assert "not slow_e2e" in out


def test_dry_run_gates() -> None:
    proc = _run([str(ATEST), "--dry-run", "gates"])
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    for token in (
        "test/test_doc_coupling.py",
        "test/test_deploy_coupling.py",
        "test/actl/test_arouter_blackbox_contract.py",
        "P-S0-02.sh",
        "run_suite_engines.sh",
        "run_suite_session_persistence.sh",
        "run_suite_exit_code.sh",
        "proof/out",
    ):
        assert token in out


def test_dry_run_e2e() -> None:
    proc = _run([str(ATEST), "--dry-run", "e2e"])
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "pytest" in out
    assert "slow_e2e" in out
    assert "not slow_e2e" not in out


def test_invalid_subcommand_exits_2() -> None:
    proc = _run([str(ATEST), "not-a-command"])
    assert proc.returncode == 2


def test_make_n_delegates_to_atest() -> None:
    proc = _run(["make", "-n", "fast", "gates", "e2e", "domain-actl"])
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "./bin/atest fast" in out
    assert "./bin/atest gates" in out
    assert "./bin/atest e2e" in out
    assert "./bin/atest domain actl" in out
