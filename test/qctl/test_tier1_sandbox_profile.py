"""Tier-1 sandbox profile: worker env, systemd limits, idle prune, python-actl isolation."""
from __future__ import annotations

import os
import stat
import subprocess
import textwrap
from pathlib import Path

import pytest

from qctl.scheduler import sandbox_exec

REPO = Path(__file__).resolve().parents[2]
PROFILE = REPO / "src" / "qctl" / "launchkit" / "profiles" / "python-actl.sh"
KIT = REPO / "src" / "qctl" / "launchkit"
SESSIONS = "/var/lib/qctl-worker/sessions"
SCRUB_KEYS = ("ATOOLS_SESSION_DIR", "ATOOLS_CONFIG", "ATOOLS_ENV_FILE")
POISON = {
    "ATOOLS_SESSION_DIR": "/poison/session",
    "ATOOLS_CONFIG": "/poison/config.json",
    "ATOOLS_ENV_FILE": "/poison/qrunner.env",
    "ATOOLS_LOG_DIR": "/poison/log",
    "ATOOLS_SESSIONS_ROOT": "/poison/sessions",
    "PYTHONPATH": "/poison/pythonpath",
}


def _meta(**extra):
    base = {"base_ref": "main", "base_sha": "abc123", "lane": "standard", "maxpar": 1, "profile": "python-actl"}
    base.update(extra)
    return base


def test_worker_env_omits_flat_session_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", "/inherited/sessions")
    assert "ATOOLS_SESSION_DIR" not in sandbox_exec._WORKER_ENV_STATIC
    assert sandbox_exec._WORKER_ENV_STATIC["ATOOLS_CONFIG"] == "/var/lib/qctl-worker/.atools/arouter/config.json"
    assert sandbox_exec._WORKER_ENV_STATIC["ATOOLS_SESSIONS_ROOT"] == SESSIONS
    assert sandbox_exec._WORKER_ENV_STATIC["ATOOLS_LOG_DIR"] == SESSIONS
    env = sandbox_exec.worker_env(
        "wave-t1",
        tmp_path,
        _meta(env_overrides={"ATOOLS_SESSION_DIR": "/override/sessions", "RUNNER_WAIT": "90"}),
        tmp_path / "kit",
    )
    assert "ATOOLS_SESSION_DIR" not in env
    assert env["ATOOLS_CONFIG"] == "/var/lib/qctl-worker/.atools/arouter/config.json"
    assert env["ATOOLS_SESSIONS_ROOT"] == SESSIONS
    assert env["ATOOLS_LOG_DIR"] == SESSIONS
    assert env["RUNNER_WAIT"] == "90"
    assert "QCTL_PRUNE_IDLE" not in env


@pytest.mark.parametrize("flag", [True, 1, "1", "true", "TRUE"])
def test_worker_env_sets_prune_idle(tmp_path, flag):
    env = sandbox_exec.worker_env("wave-t1", tmp_path, _meta(prune_idle=flag), tmp_path / "kit")
    assert env["QCTL_PRUNE_IDLE"] == "1"
    assert "ATOOLS_SESSION_DIR" not in env


def test_build_systemd_run_argv_tasks_and_envfile(tmp_path):
    env = sandbox_exec.worker_env("wave-t1", tmp_path, _meta(), tmp_path / "kit")
    argv = sandbox_exec.build_systemd_run_argv("wave-t1", "qrunner", tmp_path, env, 120)
    joined = " ".join(argv)
    assert "TasksMax=1024" in argv
    assert "TasksMax=256" not in joined
    assert "EnvironmentFile=-/etc/qctl/qrunner.env" in argv
    assert "--setenv=ATOOLS_SESSION_DIR=" not in joined
    assert any(a.startswith("--setenv=ATOOLS_CONFIG=") for a in argv)
    assert any(a.startswith("--setenv=ATOOLS_SESSIONS_ROOT=") for a in argv)
    assert any(a.startswith("--setenv=ATOOLS_LOG_DIR=") for a in argv)


def _extract_prune_snippet(sessions_dir: Path) -> str:
    script = sandbox_exec.wrapper_script()
    start = script.index('if [ "${QCTL_PRUNE_IDLE:-0}" = "1" ]')
    end = script.index('bash "$KIT/campaign.sh"', start)
    snippet = script[start:end]
    assert SESSIONS in snippet
    return snippet.replace(SESSIONS, str(sessions_dir))


def _age(path: Path) -> None:
    subprocess.run(["touch", "-d", "2 days ago", str(path)], check=True)


def test_wrapper_prune_only_stale_terminal_dirs(tmp_path):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    stale_code = sessions / "stale-code"
    stale_code.mkdir()
    (stale_code / "exit.code").write_text("0\n", encoding="utf-8")
    stale_exit = sessions / "stale-exit"
    stale_exit.mkdir()
    (sessions / "stale-exit.exit").write_text("0\n", encoding="utf-8")
    stale_live = sessions / "stale-live"
    stale_live.mkdir()
    (stale_live / "notes.txt").write_text("keep\n", encoding="utf-8")
    fresh = sessions / "fresh-code"
    fresh.mkdir()
    (fresh / "exit.code").write_text("0\n", encoding="utf-8")
    target = tmp_path / "real-target"
    target.mkdir()
    (target / "exit.code").write_text("0\n", encoding="utf-8")
    link = sessions / "stale-link"
    link.symlink_to(target)
    for path in (stale_code, stale_exit, stale_live, target, sessions / "stale-exit.exit"):
        _age(path)
    snippet = _extract_prune_snippet(sessions)
    off = subprocess.run(["bash", "-c", snippet], env={**os.environ, "QCTL_PRUNE_IDLE": "0"}, capture_output=True, text=True)
    assert off.returncode == 0, off.stderr
    assert stale_code.is_dir() and stale_exit.is_dir()
    on = subprocess.run(["bash", "-c", snippet], env={**os.environ, "QCTL_PRUNE_IDLE": "1"}, capture_output=True, text=True)
    assert on.returncode == 0, on.stderr
    assert not stale_code.exists()
    assert not stale_exit.exists()
    assert stale_live.is_dir()
    assert fresh.is_dir()
    assert link.is_symlink()
    assert target.is_dir()


def test_wrapper_prune_skips_symlink_sessions_root(tmp_path):
    real = tmp_path / "real-sessions"
    real.mkdir()
    stale = real / "old"
    stale.mkdir()
    (stale / "exit.code").write_text("1\n", encoding="utf-8")
    _age(stale)
    link_root = tmp_path / "sessions"
    link_root.symlink_to(real)
    snippet = _extract_prune_snippet(link_root)
    proc = subprocess.run(["bash", "-c", snippet], env={**os.environ, "QCTL_PRUNE_IDLE": "1"}, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert stale.is_dir()


def _probe_script(path: Path, marker: Path) -> None:
    path.write_text(
        textwrap.dedent(
            f"""\
            #!/usr/bin/env bash
            set -eu
            out={marker}
            {{
              printf 'HOME=%s\\n' "${{HOME-}}"
              printf 'XDG_CONFIG_HOME=%s\\n' "${{XDG_CONFIG_HOME-}}"
              printf 'HOME_IS_DIR=%s\\n' "$([ -d "${{HOME-}}" ] && echo 1 || echo 0)"
              printf 'XDG_IS_DIR=%s\\n' "$([ -d "${{XDG_CONFIG_HOME-}}" ] && echo 1 || echo 0)"
              for k in ATOOLS_SESSION_DIR ATOOLS_CONFIG ATOOLS_ENV_FILE ATOOLS_LOG_DIR ATOOLS_SESSIONS_ROOT; do
                if [ -n "${{!k+x}}" ]; then printf '%s=SET\\n' "$k"; else printf '%s=UNSET\\n' "$k"; fi
              done
            }} > "$out"
            echo "OK: probe_proof"
            """
        ),
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _assert_isolated(marker: Path, tmp_home_root: Path) -> None:
    data = dict(line.split("=", 1) for line in marker.read_text(encoding="utf-8").splitlines() if "=" in line)
    home = data["HOME"]
    xdg = data["XDG_CONFIG_HOME"]
    assert home.startswith(str(tmp_home_root))
    assert "qctl-pyhome." in Path(home).name
    assert xdg == str(Path(home) / ".config")
    assert data["HOME_IS_DIR"] == "1"
    assert data["XDG_IS_DIR"] == "1"
    for key in SCRUB_KEYS:
        assert data[key] == "UNSET", key
    assert not Path(home).exists()
    leftovers = list(tmp_home_root.glob("qctl-pyhome.*"))
    assert leftovers == []


def _profile_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = os.environ.copy()
    env.update(POISON)
    env["TMPDIR"] = str(tmp_path)
    env["HEAVY_LOCK"] = str(tmp_path / "heavy.lock")
    env["TEST_WAIT"] = "30"
    env.update(extra)
    return env


def _run_profile(tmp_path: Path, body: str, **extra: str) -> subprocess.CompletedProcess:
    script = f'source "{PROFILE}"\n{body}\n'
    return subprocess.run(["bash", "-c", script], env=_profile_env(tmp_path, **extra), capture_output=True, text=True)


def test_python_actl_profile_run_in_env_isolates(tmp_path):
    marker = tmp_path / "probe_run.txt"
    probe = tmp_path / "probe_run.sh"
    _probe_script(probe, marker)
    proc = _run_profile(tmp_path, f'profile_run_in_env bash "{probe}"')
    assert proc.returncode == 0, proc.stdout + proc.stderr
    _assert_isolated(marker, tmp_path)
    src = PROFILE.read_text(encoding="utf-8")
    assert "GATE_PROOFS=${GATE_PROOFS:-none}" in src
    assert src.count("_python_actl_clean_exec") >= 5
    assert "profile_run_in_env(){\n  _python_actl_clean_exec \"$@\"" in src
    assert src.count("timeout 1800 python3 -m pytest -q --color=no -p no:cacheprovider -m \"not slow_e2e\" $args") == 1
    assert "timeout 900 bash" in src


def _init_git(repo: Path) -> str:
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "config", "core.hooksPath", "/dev/null"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t1@example.test"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t1"], cwd=repo, check=True)
    (repo / "src").mkdir()
    (repo / "src" / "demo.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "test").mkdir()
    (repo / "test" / "test_demo.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()


def test_python_actl_red_on_base_isolates(tmp_path):
    repo = tmp_path / "clone"
    base = _init_git(repo)
    (repo / "src" / "demo.py").write_text("VALUE = 2\n", encoding="utf-8")
    (repo / "test" / "test_demo.py").write_text("def test_ok():\n    assert False\n", encoding="utf-8")
    marker = tmp_path / "probe_red.txt"
    probe = tmp_path / "probe_red.sh"
    _probe_script(probe, marker)
    out_file = tmp_path / "red.out"
    fb_file = tmp_path / "red.fb"
    body = (
        f'profile_red_on_base "{repo}" "{base}" $\'src/demo.py\\ntest/test_demo.py\' '
        f'"bash {probe}; exit 1" default "{out_file}" "{fb_file}"'
    )
    proc = _run_profile(tmp_path, body)
    assert proc.returncode == 0, proc.stdout + proc.stderr + out_file.read_text(encoding="utf-8")
    _assert_isolated(marker, tmp_path)
    src = PROFILE.read_text(encoding="utf-8")
    red = src[src.index("profile_red_on_base()"): src.index("profile_checks_in_clone()")]
    assert "_python_actl_clean_exec" in red
    assert "GIT_CONFIG_COUNT=1" in red
    assert "GIT_CONFIG_KEY_0=remote.origin.pushurl" in red
    assert "GIT_CONFIG_VALUE_0=blocked://s3-no-push" in red


def _write_dummy_suite(clone: Path) -> None:
    tdir = clone / "test" / "tiny"
    tdir.mkdir(parents=True)
    (tdir / "test_ok.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (tdir / "test_slow.py").write_text(
        "import pytest\n\npytestmark = pytest.mark.slow_e2e\n\ndef test_slow():\n    assert False\n",
        encoding="utf-8",
    )


def test_python_actl_checks_pytest_and_proofs_isolate(tmp_path):
    clone = tmp_path / "gateclone"
    base = _init_git(clone)
    _write_dummy_suite(clone)
    proof = clone / "proofs" / "probe_proof.sh"
    proof.parent.mkdir()
    marker = tmp_path / "probe_proof.txt"
    _probe_script(proof, marker)
    subprocess.run(["git", "add", "."], cwd=clone, check=True)
    subprocess.run(["git", "commit", "-qm", "proof"], cwd=clone, check=True)
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=clone, text=True).strip()
    out = tmp_path / "out"
    out.mkdir()
    body = textwrap.dedent(
        f"""\
        write_wave_phase(){{ :; }}
        GOK=1
        profile_checks_in_clone "{clone}" "t1" "{out}" "{KIT}" "{base}" full
        printf 'GOK=%s\\n' "$GOK"
        """
    )
    proc = _run_profile(
        tmp_path,
        body,
        GATE_PROOFS="proofs/probe_proof.sh",
        GATE_TEST_DIRS="test/tiny",
        GATE_SUITE="full",
        WAVE_LANE="strict",
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "GOK=1" in proc.stdout
    assert (out / "suite_t1_default.txt").is_file()
    assert (out / "suite_t1_reversed.txt").is_file()
    _assert_isolated(marker, tmp_path)
    src = PROFILE.read_text(encoding="utf-8")
    checks = src[src.index("profile_checks_in_clone()"):]
    assert checks.count("_python_actl_clean_exec") >= 2
    assert '-m "not slow_e2e"' in checks


def test_python_actl_gate_proofs_none_skips_loops(tmp_path):
    clone = tmp_path / "gateclone"
    base = _init_git(clone)
    _write_dummy_suite(clone)
    proof_dir = clone / "proof" / "stage0"
    proof_dir.mkdir(parents=True)
    sentinel = tmp_path / "proof_ran"
    (proof_dir / "P-S0-02.sh").write_text(f"#!/bin/bash\necho ran > '{sentinel}'\necho OK\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=clone, check=True)
    subprocess.run(["git", "commit", "-qm", "proof"], cwd=clone, check=True)
    (proof_dir / "P-S0-02.sh").write_text("#!/bin/bash\necho mutated\n", encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    kit = tmp_path / "kit"
    kit.mkdir()
    (kit / "deflake_proof.py").write_text("from pathlib import Path\nPath(r'%s').write_text('deflake')\n" % sentinel, encoding="utf-8")
    body = textwrap.dedent(
        f"""\
        write_wave_phase(){{ :; }}
        GOK=1
        profile_checks_in_clone "{clone}" "none" "{out}" "{kit}" "{base}" full
        printf 'GOK=%s\\n' "$GOK"
        """
    )
    proc = _run_profile(tmp_path, body, GATE_PROOFS="none", GATE_TEST_DIRS="test/tiny", GATE_SUITE="full")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "proof GATE_PROOFS=none: SKIPPED by explicit profile sentinel" in proc.stdout
    assert "FAIL proof modified" not in proc.stdout
    assert "GOK=1" in proc.stdout
    assert not sentinel.exists()
    assert not (out / "deflake_none.txt").exists()
    assert not list(out.glob("proof_none_*.txt"))


def test_launchkit_sha256sums():
    proc = subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=KIT, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_worker_env_locks_cargo_target_dir(tmp_path):
    assert sandbox_exec._WORKER_ENV_STATIC["CARGO_TARGET_DIR_LOCKED"] == "1"
    env = sandbox_exec.worker_env("wave-t1", tmp_path, _meta(), tmp_path / "kit")
    assert env["CARGO_TARGET_DIR_LOCKED"] == "1"
    assert env["CARGO_TARGET_DIR"] == "/var/lib/qctl-worker/cargo-target"


def test_ensure_worker_home_layout(tmp_path, monkeypatch):
    home = tmp_path / "qctl-worker"
    monkeypatch.setattr(sandbox_exec, "WORKER_HOME", home)
    if os.geteuid() != 0:
        monkeypatch.setattr(os, "chown", lambda *a, **k: None)
    sandbox_exec._ensure_worker_home_layout(os.getuid(), os.getgid())
    assert home.is_dir()
    for name in ("cargo-target", "cargo-home", "sccache", "scratch", "sessions", "tmux", ".grok", ".cache"):
        path = home / name
        assert path.is_dir()
        assert stat.S_IMODE(path.stat().st_mode) == 0o700
    assert (home / ".config").is_dir()
    sandbox_exec._ensure_worker_home_layout(os.getuid(), os.getgid())
    assert (home / "scratch").is_dir()


def test_validate_qrunner_env_file_rejects_runner_model(tmp_path):
    env_path = tmp_path / "qrunner.env"
    env_path.write_text("GOOGLE_API_KEY=abc\nRUNNER_MODEL=grok-4.7\n", encoding="utf-8")
    try:
        sandbox_exec._validate_qrunner_env_file(env_path)
        raise AssertionError("expected RuntimeError")
    except RuntimeError as exc:
        assert "RUNNER_MODEL" in str(exc)
    env_path.write_text("GOOGLE_API_KEY=abc\nXAI_TOKEN=xyz\n# comment\n", encoding="utf-8")
    sandbox_exec._validate_qrunner_env_file(env_path)


def test_runtime_max_sec_scales_and_caps():
    meta = {"task_ids": ["a", "b", "c"], "env_overrides": {"RUNNER_WAIT": "5400"}}
    assert sandbox_exec.runtime_max_sec(meta, {"worker_runtime_max_sec": 10800}) == 18000
    huge = {"task_ids": [str(i) for i in range(20)], "env_overrides": {"RUNNER_WAIT": "14400"}}
    assert sandbox_exec.runtime_max_sec(huge, {"worker_runtime_max_sec": 10800}) == 43200
    assert sandbox_exec.runtime_max_sec({"task_ids": ["a"]}, {}) == 10800


def test_dispatch_fail_closed_without_worker_user():
    src = (REPO / "src" / "qctl" / "scheduler" / "dispatch.py").read_text(encoding="utf-8")
    assert "missing limits.worker_user outside QCTL_ROOT sandbox" in src
    assert 'os.environ.get("QCTL_ALLOW_UNSANDBOXED") == "1"' in src
    assert '["bash", str(ctx.kit_dir / "campaign.sh"), meta["wave_camp_dir"]]' in src


def test_python_actl_clean_exec_git_commit_on_bare_hostname(tmp_path):
    repo = tmp_path / "clean-commit"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "config", "core.hooksPath", "/dev/null"], cwd=repo, check=True)
    (repo / "f.txt").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "f.txt"], cwd=repo, check=True)
    body = f'cd "{repo}" && unset GIT_AUTHOR_NAME GIT_AUTHOR_EMAIL GIT_COMMITTER_NAME GIT_COMMITTER_EMAIL && _python_actl_clean_exec git commit -qm "clean identity"'
    proc = _run_profile(tmp_path, body)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    log = subprocess.check_output(["git", "log", "-1", "--format=%an <%ae>"], cwd=repo, text=True)
    assert "qctl-clean-test" in log
