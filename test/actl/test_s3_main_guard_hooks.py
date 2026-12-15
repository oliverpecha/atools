"""Hermetic checks for unified protected-branch hooks (WI-TOOLS-178)."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PRE_COMMIT_SRC = REPO_ROOT / "hooks" / "pre-commit"
REF_TX_SRC = REPO_ROOT / "hooks" / "reference-transaction"

FORBIDDEN_HINTS = ("--no-verify", "ATOOLS_ALLOW_MAIN", "ATOOLS_ALLOW_PUSH")


def _scrubbed_env(home: Path) -> dict[str, str]:
    """Fake HOME, GIT_CONFIG_GLOBAL=/dev/null, and zero inherited git/atools overrides."""
    env = os.environ.copy()
    for key in list(env):
        if key == "GIT_EXEC_PATH":
            continue
        if key.startswith("GIT_") or key.startswith("ATOOLS_"):
            env.pop(key, None)
    env["HOME"] = str(home)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env["GIT_AUTHOR_NAME"] = "wi178"
    env["GIT_AUTHOR_EMAIL"] = "wi178@example.test"
    env["GIT_COMMITTER_NAME"] = "wi178"
    env["GIT_COMMITTER_EMAIL"] = "wi178@example.test"
    return env


def _run_git(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    allow_main: str | None = None,
) -> subprocess.CompletedProcess[str]:
    child = env.copy()
    child.pop("ATOOLS_ALLOW_MAIN", None)
    if allow_main is not None:
        child["ATOOLS_ALLOW_MAIN"] = allow_main
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=child,
        capture_output=True,
        text=True,
    )


def _git_ok(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    allow_main: str | None = None,
) -> subprocess.CompletedProcess[str]:
    res = _run_git(args, cwd=cwd, env=env, allow_main=allow_main)
    assert res.returncode == 0, f"git {args} failed ({res.returncode}):\nSTDOUT: {res.stdout}\nSTDERR: {res.stderr}"
    return res


def _rev_parse(repo: Path, rev: str, env: dict[str, str]) -> str:
    return _git_ok(["rev-parse", rev], cwd=repo, env=env).stdout.strip()


def _assert_no_hints(res: subprocess.CompletedProcess[str]) -> None:
    combined = f"{res.stdout}\n{res.stderr}"
    assert "BLOCKED:" in combined, f"Expected BLOCKED: in output, got:\n{combined}"
    for hint in FORBIDDEN_HINTS:
        assert hint not in combined, f"Forbidden hint {hint!r} leaked in output:\n{combined}"


@pytest.fixture
def guarded_repo(tmp_path: Path):
    """Temp repo on main with pre-commit + reference-transaction installed and atools.guardMain=true."""
    home = tmp_path / "home"
    home.mkdir()
    hooks = tmp_path / "githooks"
    hooks.mkdir()
    for src, name in ((PRE_COMMIT_SRC, "pre-commit"), (REF_TX_SRC, "reference-transaction")):
        dst = hooks / name
        shutil.copy2(src, dst)
        dst.chmod(0o755)

    env = _scrubbed_env(home)
    repo = tmp_path / "repo"
    _git_ok(["init", "-q", "-b", "main", str(repo)], cwd=tmp_path, env=env)
    (repo / "app.txt").write_text("base\n", encoding="utf-8")
    _git_ok(["add", "app.txt"], cwd=repo, env=env)
    _git_ok(["commit", "-q", "-m", "initial base"], cwd=repo, env=env)

    # Enable hooks and guardMain after initial seed commit
    _git_ok(["config", "--local", "core.hooksPath", str(hooks)], cwd=repo, env=env)
    _git_ok(["config", "--local", "atools.guardMain", "true"], cwd=repo, env=env)
    return repo, hooks, env


def test_clean_merge_blocked_without_key_and_succeeds_with_key(guarded_repo) -> None:
    repo, _, env = guarded_repo
    _git_ok(["checkout", "-q", "-b", "wip/clean-feature"], cwd=repo, env=env)
    (repo / "feature.txt").write_text("clean\n", encoding="utf-8")
    _git_ok(["add", "feature.txt"], cwd=repo, env=env)
    _git_ok(["commit", "-q", "-m", "add feature"], cwd=repo, env=env)

    _git_ok(["checkout", "-q", "main"], cwd=repo, env=env)
    main_before = _rev_parse(repo, "main", env)

    # Blocked without key; main must not move
    blocked = _run_git(["merge", "--no-ff", "-m", "Merge wip/clean-feature", "wip/clean-feature"], cwd=repo, env=env)
    assert blocked.returncode != 0
    _assert_no_hints(blocked)
    assert "refs/heads/main" in blocked.stderr
    assert _rev_parse(repo, "main", env) == main_before
    # Clean up working tree / merge state if git left any
    _run_git(["merge", "--abort"], cwd=repo, env=env)
    _run_git(["reset", "--hard", "HEAD"], cwd=repo, env=env)

    # Succeeds with exact key "1"
    allowed = _run_git(
        ["merge", "--no-ff", "-m", "Merge wip/clean-feature", "wip/clean-feature"],
        cwd=repo,
        env=env,
        allow_main="1",
    )
    assert allowed.returncode == 0, allowed.stderr
    assert _rev_parse(repo, "main", env) != main_before
    assert (repo / "feature.txt").read_text(encoding="utf-8") == "clean\n"


def test_conflicted_merge_finished_with_single_key_and_no_verify_not_needed(guarded_repo) -> None:
    repo, _, env = guarded_repo
    # Install a repo-local pre-commit.local marker to prove other pre-commit checks remain active
    git_dir = Path(_git_ok(["rev-parse", "--git-dir"], cwd=repo, env=env).stdout.strip())
    if not git_dir.is_absolute():
        git_dir = repo / git_dir
    local_hook_dir = git_dir / "hooks"
    local_hook_dir.mkdir(parents=True, exist_ok=True)
    marker = repo / ".local_hook_ran"
    local_hook = local_hook_dir / "pre-commit.local"
    local_hook.write_text(f"#!/usr/bin/env bash\nprintf 'ran' > {str(marker)!r}\n", encoding="utf-8")
    local_hook.chmod(0o755)

    # Create divergent commit on wip/conflict
    _git_ok(["checkout", "-q", "-b", "wip/conflict"], cwd=repo, env=env)
    (repo / "app.txt").write_text("from-wip\n", encoding="utf-8")
    _git_ok(["add", "app.txt"], cwd=repo, env=env)
    _git_ok(["commit", "-q", "-m", "wip edit"], cwd=repo, env=env)

    # Create conflicting commit on main using Owner key
    _git_ok(["checkout", "-q", "main"], cwd=repo, env=env)
    (repo / "app.txt").write_text("from-main\n", encoding="utf-8")
    _git_ok(["add", "app.txt"], cwd=repo, env=env)
    _git_ok(["commit", "-q", "-m", "main edit"], cwd=repo, env=env, allow_main="1")
    main_before_merge = _rev_parse(repo, "main", env)
    marker.unlink(missing_ok=True)

    # Start conflicted merge
    merge_res = _run_git(["merge", "--no-ff", "wip/conflict"], cwd=repo, env=env, allow_main="1")
    assert merge_res.returncode != 0
    assert (git_dir / "MERGE_HEAD").exists()

    # Resolve conflict
    (repo / "app.txt").write_text("resolved-both\n", encoding="utf-8")
    _git_ok(["add", "app.txt"], cwd=repo, env=env)

    # 1) Finishing without key is blocked by pre-commit (no hint), MERGE_HEAD & resolution preserved
    no_key = _run_git(["commit", "--no-edit"], cwd=repo, env=env)
    assert no_key.returncode != 0
    _assert_no_hints(no_key)
    assert _rev_parse(repo, "main", env) == main_before_merge
    assert (git_dir / "MERGE_HEAD").exists()
    assert (repo / "app.txt").read_text(encoding="utf-8") == "resolved-both\n"

    # 2) Bypassing pre-commit with --no-verify (without key) is still blocked by reference-transaction
    no_verify_only = _run_git(["commit", "--no-verify", "--no-edit"], cwd=repo, env=env)
    assert no_verify_only.returncode != 0
    _assert_no_hints(no_verify_only)
    assert _rev_parse(repo, "main", env) == main_before_merge
    assert (git_dir / "MERGE_HEAD").exists()

    # 3) Finishing with ATOOLS_ALLOW_MAIN=1 and NO --no-verify succeeds AND runs pre-commit.local
    finished = _run_git(["commit", "--no-edit"], cwd=repo, env=env, allow_main="1")
    assert finished.returncode == 0, finished.stderr
    assert _rev_parse(repo, "main", env) != main_before_merge
    assert not (git_dir / "MERGE_HEAD").exists()
    assert marker.exists() and marker.read_text(encoding="utf-8") == "ran"


@pytest.mark.parametrize("bad_val", ["", "0", "true", "TRUE", "yes", "2", "1 ", " 1"])
def test_key_honored_only_when_exact_one(guarded_repo, bad_val: str) -> None:
    repo, _, env = guarded_repo
    main_before = _rev_parse(repo, "main", env)
    (repo / "app.txt").write_text(f"attempt-{bad_val}\n", encoding="utf-8")
    _git_ok(["add", "app.txt"], cwd=repo, env=env)

    # Blocked in pre-commit
    res_commit = _run_git(["commit", "-m", "bad key commit"], cwd=repo, env=env, allow_main=bad_val)
    assert res_commit.returncode != 0
    _assert_no_hints(res_commit)
    assert _rev_parse(repo, "main", env) == main_before

    # Blocked in reference-transaction even if pre-commit skipped
    res_ref = _run_git(["commit", "--no-verify", "-m", "bad key ref"], cwd=repo, env=env, allow_main=bad_val)
    assert res_ref.returncode != 0
    _assert_no_hints(res_ref)
    assert _rev_parse(repo, "main", env) == main_before


@pytest.mark.parametrize("prot_branch", ["master", "release", "release/v2.0", "release-202612"])
def test_all_protected_branch_patterns_guarded_and_unlockable(guarded_repo, prot_branch: str) -> None:
    repo, _, env = guarded_repo
    # Creating a protected branch ref without key is refused by reference-transaction
    blocked_create = _run_git(["branch", prot_branch, "main"], cwd=repo, env=env)
    assert blocked_create.returncode != 0
    _assert_no_hints(blocked_create)

    # Creating and committing with key=1 succeeds
    _git_ok(["checkout", "-q", "-b", prot_branch], cwd=repo, env=env, allow_main="1")
    (repo / "rel.txt").write_text(f"{prot_branch}\n", encoding="utf-8")
    _git_ok(["add", "rel.txt"], cwd=repo, env=env)
    blocked_commit = _run_git(["commit", "-m", "no key on release"], cwd=repo, env=env)
    assert blocked_commit.returncode != 0
    _assert_no_hints(blocked_commit)
    _git_ok(["commit", "-q", "-m", "owner release commit"], cwd=repo, env=env, allow_main="1")


def test_wip_branches_unaffected_and_arbitrary_non_wip_still_blocked_even_with_key(guarded_repo) -> None:
    repo, _, env = guarded_repo
    # wip/* works freely without key
    _git_ok(["checkout", "-q", "-b", "wip/normal-agent-work"], cwd=repo, env=env)
    (repo / "wip.txt").write_text("ok\n", encoding="utf-8")
    _git_ok(["add", "wip.txt"], cwd=repo, env=env)
    _git_ok(["commit", "-q", "-m", "agent wip commit"], cwd=repo, env=env)

    # Arbitrary non-wip branch (e.g. feature/rogue) can be created (reference-transaction doesn't guard it),
    # MUST still be blocked by pre-commit even if ATOOLS_ALLOW_MAIN=1 is set!
    _git_ok(["checkout", "-q", "-b", "feature/rogue"], cwd=repo, env=env)
    (repo / "rogue.txt").write_text("nope\n", encoding="utf-8")
    _git_ok(["add", "rogue.txt"], cwd=repo, env=env)
    res_no_key = _run_git(["commit", "-m", "rogue commit"], cwd=repo, env=env)
    assert res_no_key.returncode != 0
    _assert_no_hints(res_no_key)
    res_with_key = _run_git(["commit", "-m", "rogue commit with main key"], cwd=repo, env=env, allow_main="1")
    assert res_with_key.returncode != 0
    _assert_no_hints(res_with_key)


def test_reference_transaction_opt_in_and_state_filtering(guarded_repo) -> None:
    repo, hooks, env = guarded_repo
    ref_tx = hooks / "reference-transaction"
    # Non-prepared states (committed, aborted) always exit 0 even with protected ref on stdin
    stdin_line = f"{'0'*40} {'1'*40} refs/heads/main\n"
    for state in ("committed", "aborted", ""):
        args = [str(ref_tx)] + ([state] if state else [])
        proc = subprocess.run(args, cwd=repo, env=env, input=stdin_line, capture_output=True, text=True)
        assert proc.returncode == 0

    # When atools.guardMain is false or unset, reference-transaction allows ref updates (opt-in only)
    _git_ok(["config", "--local", "atools.guardMain", "false"], cwd=repo, env=env)
    proc_disabled = subprocess.run(
        [str(ref_tx), "prepared"],
        cwd=repo,
        env=env,
        input=stdin_line,
        capture_output=True,
        text=True,
    )
    assert proc_disabled.returncode == 0


def test_hooks_executable_and_wired_in_install_sh() -> None:
    for path in (PRE_COMMIT_SRC, REF_TX_SRC):
        assert path.exists(), f"Missing {path}"
        assert os.access(path, os.X_OK), f"Not executable: {path}"
    text = (REPO_ROOT / "install.sh").read_text(encoding="utf-8")
    copy_ref = 'cp "$ROOT_DIR/hooks/reference-transaction" "$HOME/.config/git/hooks/reference-transaction"'
    chmod_ref = 'chmod +x "$HOME/.config/git/hooks/reference-transaction"'
    cfg_guard = 'git -C "$ROOT_DIR" config atools.guardMain true'
    assert copy_ref in text
    assert chmod_ref in text
    assert cfg_guard in text
    assert text.index('hooks/pre-push"') < text.index(copy_ref) < text.index(chmod_ref) < text.index(cfg_guard)
