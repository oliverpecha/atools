"""ACTL_v2-S4-L2: canonical Rust sandbox-argv, kill-switch parity, B5 git identity."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BIN_AROUTER = REPO_ROOT / "bin" / "arouter"
GOOSE_SH = REPO_ROOT / "engines" / "goose.sh"
GOOSE_SYSTEMD = REPO_ROOT / "engines" / "libexec" / "goose_systemd.sh"


def _rust_bin() -> Path:
    candidates: list[Path] = []
    env_bin = (os.environ.get("ATOOLS_AROUTER_BIN") or "").strip()
    if env_bin:
        candidates.append(Path(env_bin))
    cargo_dir = (os.environ.get("CARGO_TARGET_DIR") or "").strip()
    if cargo_dir:
        candidates.append(Path(cargo_dir) / "release" / "arouter")
        candidates.append(Path(cargo_dir) / "debug" / "arouter")
    candidates.extend(
        [
            Path("/tmp/cargo-target-s4-l2/release/arouter"),
            Path("/tmp/cargo-target-s4-l2/debug/arouter"),
            REPO_ROOT / "rust" / "target" / "release" / "arouter",
            REPO_ROOT / "rust" / "target" / "debug" / "arouter",
            Path("/usr/local/libexec/atools/arouter"),
        ]
    )
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            proc = subprocess.run([str(cand), "--help"], capture_output=True, text=True, check=False)
            if "--sandbox-deny" in (proc.stdout or ""):
                return cand
    pytest.fail("Rust arouter with sandbox-argv/--sandbox-deny not found; build with CARGO_TARGET_DIR=/tmp/cargo-target-s4-l2")


def _layout(tmp_path: Path) -> dict[str, Path]:
    root = tmp_path / "atools-root"
    actl = tmp_path / "actl"
    inbox = actl / "inbox"
    outbox = actl / "outbox"
    work = tmp_path / "work"
    profile = tmp_path / "profile"
    sess = tmp_path / "sessions"
    for p in (root, inbox, outbox, work, profile, sess):
        p.mkdir(parents=True)
    (root / "README").write_text("repo\n", encoding="utf-8")
    return {
        "root": root,
        "actl": actl,
        "inbox": inbox,
        "outbox": outbox,
        "work": work,
        "profile": profile,
        "sess": sess,
    }


def _env(tmp_path: Path, layout: dict[str, Path], **extra: str) -> dict[str, str]:
    env = os.environ.copy()
    env["ATOOLS_AROUTER_BIN"] = str(_rust_bin())
    env["ATOOLS_ROOT"] = str(layout["root"])
    env["ATOOLS_SESSION_DIR"] = str(layout["sess"])
    env["ATOOLS_LOG_DIR"] = str(layout["sess"])
    env["ATOOLS_NOTIFY_DISABLE"] = "1"
    env["ATOOLS_TEST_MODE"] = "1"
    env["ATOOLS_TEST_GOOSE_BIN"] = "/bin/true"
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["CARGO_TARGET_DIR"] = os.environ.get("CARGO_TARGET_DIR", "/tmp/cargo-target-s4-l2")
    env.update(extra)
    return env


def _sandbox_argv(env: dict[str, str], layout: dict[str, Path], session: str = "sbx-job") -> subprocess.CompletedProcess[str]:
    cmd = [
        str(_rust_bin()),
        "sandbox-argv",
        "--session",
        session,
        "--timeout",
        "15s",
        "--cwd",
        str(layout["work"]),
        "--sandbox-deny",
        str(layout["actl"]),
        "--sandbox-ro",
        str(layout["inbox"]),
        "--sandbox-rw",
        str(layout["outbox"]),
        "--sandbox-rw",
        str(layout["work"]),
        "--profile-home",
        str(layout["profile"]),
    ]
    return subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)


def test_sandbox_argv_emits_unit_hardening(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    env = _env(tmp_path, layout)
    proc = _sandbox_argv(env, layout)
    assert proc.returncode == 0, proc.stderr
    text = "\n".join(proc.stdout.splitlines())
    for token in (
        "systemd-run",
        "--unit=arouter-sbx-sbx-job",
        "--wait",
        "--pipe",
        "--collect",
        "User=atools_worker",
        "Group=atools_worker",
        "SupplementaryGroups=",
        "ProtectHome=tmpfs",
        f"TemporaryFileSystem={layout['actl']}:ro",
        f"BindReadOnlyPaths={layout['inbox']}:{layout['inbox']}",
        f"BindPaths={layout['outbox']}:{layout['outbox']}",
        f"BindPaths={layout['work']}:{layout['work']}",
        f"BindPaths={layout['profile']}:{layout['profile']}",
        f"BindReadOnlyPaths={layout['root']}:{layout['root']}",
        "NoNewPrivileges=yes",
        "RestrictNamespaces=yes",
        "SystemCallFilter=~@mount",
        "CapabilityBoundingSet=",
        "RuntimeMaxSec=15",
        "--setenv=ATOOLS_IN_SANDBOX_UNIT=1",
    ):
        assert token in text, token


def test_lstat_rejects_leaf_and_intermediate_symlinks(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    env = _env(tmp_path, layout)
    real = tmp_path / "real-dir"
    real.mkdir()
    leaf = tmp_path / "leaf-link"
    leaf.symlink_to(layout["inbox"])
    mid = tmp_path / "mid-link"
    mid.symlink_to(real)
    nested = mid / "child"
    (real / "child").mkdir()
    for bad in (leaf, nested):
        proc = subprocess.run(
            [
                str(_rust_bin()),
                "sandbox-argv",
                "--session",
                "sym",
                "--timeout",
                "5s",
                "--cwd",
                str(layout["work"]),
                "--sandbox-ro",
                str(bad),
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 2, proc.stderr + proc.stdout


def test_relative_and_conflict_and_nested_ok(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    env = _env(tmp_path, layout)
    rel = subprocess.run(
        [
            str(_rust_bin()),
            "sandbox-argv",
            "--session",
            "rel",
            "--cwd",
            str(layout["work"]),
            "--sandbox-rw",
            "relative/path",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert rel.returncode == 2
    conflict = subprocess.run(
        [
            str(_rust_bin()),
            "sandbox-argv",
            "--session",
            "conflict",
            "--cwd",
            str(layout["work"]),
            "--sandbox-ro",
            str(layout["inbox"]),
            "--sandbox-rw",
            str(layout["inbox"]),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert conflict.returncode == 2
    nested = _sandbox_argv(env, layout, session="nested")
    assert nested.returncode == 0, nested.stderr


def _install_systemd_shim(tmp_path: Path) -> Path:
    shim_dir = tmp_path / "shim-bin"
    shim_dir.mkdir()
    log = tmp_path / "systemd-run.log"
    shim = shim_dir / "systemd-run"
    shim.write_text(
        textwrap.dedent(
            f"""\
            #!/usr/bin/env bash
            set -euo pipefail
            printf '%s\\n' "$@" > "{log}"
            runtime=""
            args=("$@")
            i=0
            while (( i < ${{#args[@]}} )); do
              case "${{args[$i]}}" in
                -p)
                  i=$((i+1))
                  prop="${{args[$i]:-}}"
                  if [[ "$prop" == RuntimeMaxSec=* ]]; then
                    runtime="${{prop#RuntimeMaxSec=}}"
                  fi
                  ;;
                --)
                  i=$((i+1))
                  break
                  ;;
              esac
              i=$((i+1))
            done
            cmd=("${{args[@]:$i}}")
            if [[ -n "$runtime" && "$runtime" != "infinity" && -x /usr/bin/timeout ]]; then
              exec /usr/bin/timeout --foreground "$runtime" "${{cmd[@]}}"
            fi
            exec "${{cmd[@]}}"
            """
        ),
        encoding="utf-8",
    )
    shim.chmod(shim.stat().st_mode | stat.S_IEXEC)
    return shim_dir


def _write_engine(tmp_path: Path, body: str) -> Path:
    engine = tmp_path / "fake-engine.sh"
    engine.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + body, encoding="utf-8")
    engine.chmod(engine.stat().st_mode | stat.S_IEXEC)
    return engine


def test_foreground_sandbox_even_with_atoools_use_py(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    shim_dir = _install_systemd_shim(tmp_path)
    marker = tmp_path / "ran.txt"
    env = _env(tmp_path, layout, ATOOLS_USE_PY="1", ATOOLS_ENGINE="goose")
    env["PATH"] = f"{shim_dir}:{env.get('PATH', '')}"
    env["ATOOLS_TEST_GOOSE_BIN"] = str(_write_engine(tmp_path, f"echo ran > '{marker}'\n"))
    proc = subprocess.run(
        [
            "bash",
            str(BIN_AROUTER),
            "--engine",
            "goose",
            "--tier",
            "cheap",
            "--label",
            "fg-sbx",
            "--timeout",
            "15s",
            "--worktree-mode",
            "--sandbox-deny",
            str(layout["actl"]),
            "--sandbox-ro",
            str(layout["inbox"]),
            "--sandbox-rw",
            str(layout["work"]),
            "--profile-home",
            str(layout["profile"]),
            "noop",
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=layout["work"],
        check=False,
    )
    log = (tmp_path / "systemd-run.log").read_text(encoding="utf-8")
    assert "arouter-sbx-fg-sbx" in log, proc.stderr + proc.stdout + log
    assert "ProtectHome=tmpfs" in log
    assert "RuntimeMaxSec=15" in log
    assert "ATOOLS_IN_SANDBOX_UNIT=1" in log
    assert proc.returncode == 0, proc.stderr + proc.stdout


def test_detach_python_uses_rust_sandbox_argv(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    env = _env(
        tmp_path,
        layout,
        ATOOLS_USE_PY="1",
        ATOOLS_SANDBOX_DENY=str(layout["actl"]),
        ATOOLS_SANDBOX_RO=str(layout["inbox"]),
        ATOOLS_SANDBOX_RW=str(layout["work"]),
        ATOOLS_PROFILE_HOME=str(layout["profile"]),
        ATOOLS_SESSION_DIR=str(layout["sess"]),
        GIT_AUTHOR_NAME="Author Name",
        GIT_AUTHOR_EMAIL="author@example.test",
        GIT_COMMITTER_NAME="Committer Name",
        GIT_COMMITTER_EMAIL="committer@example.test",
    )
    sys.path.insert(0, str(REPO_ROOT / "src"))
    saved = {k: os.environ.get(k) for k in env if k.startswith(("ATOOLS_", "GIT_", "PYTHONPATH"))}
    os.environ.update({k: env[k] for k in env if k.startswith(("ATOOLS_", "GIT_", "PYTHONPATH"))})
    from router.process.spawn import create_runner_script

    boot = create_runner_script(
        session_name="py-sbx",
        engine_script="/bin/true",
        dispatch_args=["noop"],
        watchdog_timeout="12s",
        kill_grace="3s",
        tier="cheap",
        model="auto",
        engine="goose",
        log_file=layout["sess"] / "py-sbx.log",
    )
    runner = boot.with_name("py-sbx.run.sh")
    if not runner.is_file():
        runner = layout["sess"] / "py-sbx.run.sh"
    text = runner.read_text(encoding="utf-8")
    assert "systemd-run" in text
    assert "arouter-sbx-py-sbx" in text
    assert "ProtectHome=tmpfs" in text
    assert "GIT_AUTHOR_NAME" in text
    assert "Author Name" in text
    assert "GIT_COMMITTER_EMAIL" in text
    for key, val in saved.items():
        if val is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = val


def test_detach_python_fails_closed_without_rust(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    env = _env(tmp_path, layout, ATOOLS_USE_PY="1", ATOOLS_AROUTER_BIN=str(tmp_path / "missing-arouter"))
    env["ATOOLS_SANDBOX_RW"] = str(layout["work"])
    proc = subprocess.run(
        [
            "bash",
            str(BIN_AROUTER),
            "--engine",
            "goose",
            "--tier",
            "cheap",
            "--label",
            "missing-rust",
            "--timeout",
            "8s",
            "--detach",
            "--sandbox-rw",
            str(layout["work"]),
            "noop",
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=layout["work"],
        check=False,
    )
    assert proc.returncode == 2, proc.stderr + proc.stdout


def test_rust_script_preserves_git_identity(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    env = _env(
        tmp_path,
        layout,
        GIT_AUTHOR_NAME="Rust Author",
        GIT_AUTHOR_EMAIL="rust-author@example.test",
        GIT_COMMITTER_NAME="Rust Committer",
        GIT_COMMITTER_EMAIL="rust-committer@example.test",
        ATOOLS_SESSION_DIR=str(layout["sess"]),
        ATOOLS_NEVER_RELEASE_GATE="1",
    )
    proc = subprocess.run(
        [
            str(_rust_bin()),
            "spawn-detached",
            "--session-name",
            "git-id",
            "--tier",
            "cheap",
            "--model",
            "auto",
            "--engine",
            "goose",
            "--engine-script",
            "/bin/true",
            "--watchdog",
            "8s",
            "--kill-grace",
            "2s",
            "--",
            "noop",
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=layout["work"],
        check=False,
    )
    runners = list(layout["sess"].rglob("git-id.run.sh")) + list(Path(env.get("HOME", "/tmp")).rglob("git-id.run.sh"))
    # Canonical storage may land under ATOOLS_SESSIONS_ROOT; search tmp session dir first.
    if not runners:
        runners = list(tmp_path.rglob("*.run.sh"))
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert runners, "detached runner script missing"
    text = runners[0].read_text(encoding="utf-8")
    assert "GIT_AUTHOR_NAME" in text
    assert "Rust Author" in text
    assert "GIT_COMMITTER_NAME" in text
    subprocess.run(["bash", str(BIN_AROUTER), "kill", "git-id"], env=env, capture_output=True, check=False)


def test_goose_single_nesting_bypass() -> None:
    goose = GOOSE_SH.read_text(encoding="utf-8")
    systemd = GOOSE_SYSTEMD.read_text(encoding="utf-8")
    assert "ATOOLS_IN_SANDBOX_UNIT" in goose
    assert "ATOOLS_IN_SANDBOX_UNIT" in systemd
    assert "do not nest systemd-run" in systemd or "Already inside arouter-sbx" in systemd
    assert "RuntimeMaxSec" in systemd


def test_m07_shim_honors_runtime_max(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    shim_dir = _install_systemd_shim(tmp_path)
    env = _env(tmp_path, layout)
    env["PATH"] = f"{shim_dir}:{env.get('PATH', '')}"
    argv = _sandbox_argv(env, layout, session="kill-m07")
    assert argv.returncode == 0, argv.stderr
    lines = [ln for ln in argv.stdout.splitlines() if ln]
    # Force a 1s RuntimeMaxSec for the kill matrix fake.
    lines = [("RuntimeMaxSec=1" if ln == "RuntimeMaxSec=15" else ln) for ln in lines]
    proc = subprocess.run(lines + ["sleep", "5"], capture_output=True, text=True, env=env, check=False)
    assert proc.returncode in (124, 137, 143), proc.returncode
