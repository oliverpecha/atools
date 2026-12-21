"""Non-root campaign lock probes and train commits without a home gitconfig."""
import os
import pathlib
import subprocess
import sys
import time

from qctl import scheduler, trains

_HOLD_LOCK = """
import fcntl, os, sys, time
fd = os.open(sys.argv[1], os.O_RDONLY)
fcntl.flock(fd, fcntl.LOCK_EX)
open(sys.argv[2], "w").close()
time.sleep(30)
"""


def test_missing_lock_is_free_and_creates_nothing(tmp_path: pathlib.Path) -> None:
    parent = tmp_path / "absent-lock-dir"
    path = parent / "camp.lock"
    assert scheduler._lock_file_free(path) is True
    assert not path.exists()
    assert not parent.exists()


def test_readonly_lock_free_until_exclusively_held(tmp_path: pathlib.Path) -> None:
    path = tmp_path / "camp.lock"
    path.write_bytes(b"")
    path.chmod(0o444)
    assert scheduler._lock_file_free(path) is True

    ready = tmp_path / "held"
    holder = subprocess.Popen(
        [sys.executable, "-c", _HOLD_LOCK, str(path), str(ready)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.time() + 5
        while not ready.exists():
            if holder.poll() is not None:
                err = (holder.stderr.read() if holder.stderr else b"").decode()
                raise AssertionError(f"holder exited {holder.returncode}: {err}")
            if time.time() > deadline:
                raise AssertionError("lock holder did not acquire")
            time.sleep(0.02)
        assert scheduler._lock_file_free(path) is False
    finally:
        holder.terminate()
        holder.wait(timeout=5)
    assert scheduler._lock_file_free(path) is True


def test_permission_error_on_lock_open_does_not_raise(tmp_path: pathlib.Path, monkeypatch) -> None:
    path = tmp_path / "camp.lock"
    path.write_bytes(b"")

    def _deny(*_args, **_kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(os, "open", _deny)
    assert scheduler._lock_file_free(path) is False
    assert path.is_file()


def _setup_git(repo: pathlib.Path, *args: str) -> str:
    env = dict(os.environ)
    env.update({
        "GIT_AUTHOR_NAME": "setup",
        "GIT_AUTHOR_EMAIL": "setup@local",
        "GIT_COMMITTER_NAME": "setup",
        "GIT_COMMITTER_EMAIL": "setup@local",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
    })
    proc = subprocess.run(
        [
            "git", "-C", str(repo),
            "-c", "core.hooksPath=/dev/null",
            "-c", "commit.gpgsign=false",
            "-c", "user.name=setup",
            "-c", "user.email=setup@local",
            *args,
        ],
        check=True, capture_output=True, text=True, env=env,
    )
    return proc.stdout.strip()


def test_auto_merge_staging_wave_without_home_gitconfig(tmp_path: pathlib.Path, monkeypatch) -> None:
    home = tmp_path / "empty-home"
    home.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    _setup_git(repo, "init", "-b", "main")
    (repo / "a.py").write_text("a = 1\n", encoding="utf-8")
    _setup_git(repo, "add", "a.py")
    _setup_git(repo, "commit", "-m", "init")
    _setup_git(repo, "branch", "wip/stage")
    _setup_git(repo, "checkout", "-b", "wip/qctl-WI-ISO-ONE-one")
    (repo / "a.py").write_text("a = 2\n", encoding="utf-8")
    _setup_git(repo, "add", "a.py")
    _setup_git(repo, "commit", "-m", "feat(actl): scratch (WI-ISO-ONE)")
    _setup_git(repo, "checkout", "main")
    local = subprocess.run(
        ["git", "-C", str(repo), "config", "--local", "--list"],
        capture_output=True, text=True, check=True,
    )
    assert "user.name" not in local.stdout
    assert "user.email" not in local.stdout

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "xdg"))
    for key in (
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_SYSTEM",
        "GIT_CONFIG_NOSYSTEM",
        "EMAIL",
    ):
        monkeypatch.delenv(key, raising=False)

    ctx = scheduler.QueueContext(root=tmp_path / "qctl-root")
    trains.auto_merge_staging_wave(
        ctx,
        [{
            "id": "WI-ISO-ONE",
            "repo": str(repo.resolve()),
            "base_ref": "wip/stage",
            "auto_merge_staging": True,
        }],
        ["WI-ISO-ONE"],
        {"WI-ISO-ONE": {"branch": "wip/qctl-WI-ISO-ONE-one"}},
        0,
        "wave-iso",
    )
    merged = [r for r in ctx.load_history() if r.get("event") == "AUTO_MERGED_STAGING"]
    assert len(merged) == 1
    assert merged[0]["task_id"] == "WI-ISO-ONE"
    assert merged[0]["commit_sha"]
    assert not (home / ".gitconfig").exists()
    ident = subprocess.run(
        ["git", "-C", str(repo), "log", "-1", "--format=%an %ae", "wip/stage"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    assert ident == "qctl-train qctl-train@atools.local"
