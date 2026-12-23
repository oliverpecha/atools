"""Hermetic checks for the repo pre-push gate (WI-6)."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
HOOK_SRC = REPO_ROOT / "hooks" / "pre-push"


def _scrubbed_env(home: Path) -> dict[str, str]:
    """Fake HOME and no inherited git config or push override."""
    env = os.environ.copy()
    for key in list(env):
        if key == "GIT_EXEC_PATH":
            continue
        if key.startswith("GIT_") or key == "ATOOLS_ALLOW_PUSH":
            env.pop(key, None)
    env["HOME"] = str(home)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = str(home / ".gitconfig")
    env["GIT_AUTHOR_NAME"] = "wi6"
    env["GIT_AUTHOR_EMAIL"] = "wi6@example.test"
    env["GIT_COMMITTER_NAME"] = "wi6"
    env["GIT_COMMITTER_EMAIL"] = "wi6@example.test"
    return env


def _git(args: list[str], *, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"git {args} -> {result.returncode}\n{result.stderr}"
    return result


def _remote_refs(bare: Path, env: dict[str, str]) -> str:
    result = subprocess.run(
        ["git", "--git-dir", str(bare), "show-ref"],
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return ""
    return result.stdout


@pytest.fixture
def push_repo(tmp_path: Path):
    """Temp clone, local bare remote, fake HOME, hooksPath copy of hooks/pre-push."""
    home = tmp_path / "home"
    home.mkdir()
    hooks = tmp_path / "githooks"
    hooks.mkdir()
    dest = hooks / "pre-push"
    shutil.copy2(HOOK_SRC, dest)
    dest.chmod(0o755)

    env = _scrubbed_env(home)
    bare = tmp_path / "remote.git"
    repo = tmp_path / "src"
    _git(["init", "-q", "--bare", "-b", "main", str(bare)], cwd=tmp_path, env=env)
    _git(["init", "-q", "-b", "main", str(repo)], cwd=tmp_path, env=env)
    (repo / "README").write_text("wi6\n", encoding="utf-8")
    _git(["add", "README"], cwd=repo, env=env)
    _git(["commit", "-q", "-m", "init"], cwd=repo, env=env)
    _git(["remote", "add", "origin", str(bare)], cwd=repo, env=env)
    _git(["config", "--local", "core.hooksPath", str(hooks)], cwd=repo, env=env)
    return repo, bare, env


def _push(
    repo: Path,
    env: dict[str, str],
    *,
    allow: str | None = None,
    dry_run: bool = False,
) -> subprocess.CompletedProcess[str]:
    child = env.copy()
    child.pop("ATOOLS_ALLOW_PUSH", None)
    if allow is not None:
        child["ATOOLS_ALLOW_PUSH"] = allow
    cmd = ["git", "push"]
    if dry_run:
        cmd.append("--dry-run")
    cmd.extend(["origin", "main"])
    return subprocess.run(cmd, cwd=repo, env=child, capture_output=True, text=True)


def _assert_blocked(result: subprocess.CompletedProcess[str], bare: Path, env: dict[str, str]) -> None:
    assert result.returncode != 0
    assert "BLOCKED" in result.stderr
    assert "ATOOLS_ALLOW_PUSH" in result.stderr
    assert _remote_refs(bare, env) == ""


def test_push_without_override_is_blocked(push_repo) -> None:
    repo, bare, env = push_repo
    result = _push(repo, env)
    _assert_blocked(result, bare, env)


def test_push_allow_zero_or_empty_is_blocked(push_repo) -> None:
    repo, bare, env = push_repo
    _assert_blocked(_push(repo, env, allow="0"), bare, env)
    _assert_blocked(_push(repo, env, allow=""), bare, env)


def test_push_dry_run_is_blocked(push_repo) -> None:
    repo, bare, env = push_repo
    result = _push(repo, env, dry_run=True)
    _assert_blocked(result, bare, env)


def test_push_with_allow_one_succeeds(push_repo) -> None:
    repo, bare, env = push_repo
    blocked = _push(repo, env)
    _assert_blocked(blocked, bare, env)
    allowed = _push(repo, env, allow="1")
    assert allowed.returncode == 0, allowed.stderr
    refs = _remote_refs(bare, env)
    assert "refs/heads/main" in refs


def test_pre_push_is_executable_in_git() -> None:
    listed = subprocess.run(
        ["git", "ls-files", "-s", "--", "hooks/pre-push"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    mode = listed.stdout.split()[0]
    assert mode == "100755"
    assert os.access(HOOK_SRC, os.X_OK)


def test_install_sh_copies_pre_push_like_other_hooks() -> None:
    text = (REPO_ROOT / "install.sh").read_text(encoding="utf-8")
    for name in ("pre-commit", "commit-msg", "pre-push"):
        copy_line = f'cp "$ROOT_DIR/hooks/{name}" "$HOME/.config/git/hooks/{name}"'
        chmod_line = f'chmod +x "$HOME/.config/git/hooks/{name}"'
        assert copy_line in text
        assert chmod_line in text
        assert text.index(copy_line) < text.index(chmod_line)
    assert text.index('hooks/pre-commit"') < text.index('hooks/commit-msg"')
    assert text.index('hooks/commit-msg"') < text.index('hooks/pre-push"')
