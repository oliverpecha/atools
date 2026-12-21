"""Headless wip/* train bootstrap and EXIT-10 survivor auto-merge.

Never checks out `repo` and never overrides core.hooksPath. Protected refs
(main, master, release*) are never created and never auto-merged.
"""
from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess
from typing import Any, Dict, List, Optional, Tuple

_WIP_REF_RE = re.compile(r"^wip/[A-Za-z0-9._/-]+$")
_TASK_BRANCH_RE = re.compile(r"^wip/(qctl|s3)-.+")


def _git(repo: str, args: List[str]) -> subprocess.CompletedProcess:
    """Git without ATOOLS_ALLOW_* and without overriding core.hooksPath."""
    env = dict(os.environ)
    env.pop("ATOOLS_ALLOW_PUSH", None)
    env.pop("ATOOLS_ALLOW_MAIN", None)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_TERMINAL_PROMPT"] = "0"
    cmd = [
        "git", "-C", repo,
        "-c", "commit.gpgsign=false",
        "-c", "user.name=qctl-train",
        "-c", "user.email=qctl-train@atools.local",
        *args,
    ]
    return subprocess.run(cmd, capture_output=True, text=True, env=env)


def _ref_exists(ctx: Any, repo: str, ref: str) -> bool:
    seen = ctx.git_ro(repo, ["rev-parse", "--verify", "--quiet", ref])
    return seen.returncode == 0


def ensure_wip_base_ref(
    ctx: Any,
    repo: str,
    base_ref: str,
    source_ref: str = "main",
) -> Tuple[bool, str]:
    """Create a missing wip/* train ref from source_ref. Never checks out repo.

    Protected refs are left untouched. When the default source `main` is absent
    (hermetic repos), the ref is created from HEAD instead.
    """
    from qctl.scheduler import ref_auto_merge_forbidden

    ref = str(base_ref or "").strip()
    if not ref or ref_auto_merge_forbidden(ref):
        return True, ""
    if not _WIP_REF_RE.fullmatch(ref) or any(part == ".." for part in ref.split("/")):
        return True, ""
    if _ref_exists(ctx, repo, f"refs/heads/{ref}"):
        return True, ""
    source = str(source_ref or "main")
    if not _ref_exists(ctx, repo, f"{source}^{{commit}}"):
        if source != "main":
            return False, f"cannot bootstrap {ref}: source {source} does not resolve"
        source = "HEAD"
        if not _ref_exists(ctx, repo, "HEAD^{commit}"):
            return False, f"cannot bootstrap {ref}: main and HEAD do not resolve"
    created = _git(repo, ["branch", ref, source])
    if created.returncode != 0 and not _ref_exists(ctx, repo, f"refs/heads/{ref}"):
        detail = (created.stderr or created.stdout or "git branch failed").strip()
        return False, f"cannot bootstrap {ref}: {detail[:200]}"
    return True, ""


def _worktree_for_ref(repo: str, base_ref: str) -> Optional[str]:
    """Return the worktree path that currently has refs/heads/<base_ref> checked out."""
    proc = _git(repo, ["worktree", "list", "--porcelain"])
    if proc.returncode != 0:
        return None
    want = f"refs/heads/{base_ref}"
    path: Optional[str] = None
    branch: Optional[str] = None
    found: Optional[str] = None

    def flush() -> None:
        nonlocal path, branch, found
        if found is None and path and branch == want:
            found = path
        path = None
        branch = None

    for line in (proc.stdout or "").splitlines():
        if not line.strip():
            flush()
            continue
        if line.startswith("worktree "):
            flush()
            path = line.split(" ", 1)[1].strip()
        elif line.startswith("branch "):
            branch = line.split(" ", 1)[1].strip()
    flush()
    return found


def _worktree_clean(wt_path: str) -> bool:
    proc = _git(wt_path, ["status", "--porcelain=v1", "--untracked-files=normal"])
    return proc.returncode == 0 and not (proc.stdout or "").strip()


def _emit_merged(
    ctx: Any,
    task: Dict[str, Any],
    repo: str,
    worktree: str,
    base_ref: str,
    branch: str,
    wave_id: str,
) -> None:
    from qctl.scheduler import cleanup_scratch_task_artifacts

    sha = _git(worktree, ["rev-parse", "HEAD"])
    commit_sha = sha.stdout.strip() if sha.returncode == 0 else ""
    ctx.emit_event(
        "AUTO_MERGED_STAGING",
        {
            "task_id": task["id"],
            "workload_id": task.get("workload_id"),
            "wave_id": wave_id,
            "branch": branch,
            "base_ref": base_ref,
            "commit_sha": commit_sha,
            "state": "done",
        },
        callback_path=task.get("callback_path"),
    )
    ancestor = _git(repo, ["merge-base", "--is-ancestor", branch, base_ref])
    if ancestor.returncode != 0:
        return
    try:
        cleanup_scratch_task_artifacts(repo, task["id"])
    except Exception:
        pass


def _merge_passed(
    ctx: Any,
    worktree: str,
    repo: str,
    base_ref: str,
    wtasks: List[Dict[str, Any]],
    passed_tasks: List[str],
    res_rows: Dict[str, Dict[str, str]],
    wave_id: str,
) -> None:
    passed = set(passed_tasks)
    for task in wtasks:
        if task.get("id") not in passed:
            continue
        branch = str((res_rows.get(task["id"]) or {}).get("branch") or "")
        if not re.fullmatch(rf"wip/(qctl|s3)-{re.escape(str(task['id']))}-.+", branch):
            continue
        if not _TASK_BRANCH_RE.fullmatch(branch):
            continue
        message = f"Merge branch '{branch}' into {base_ref} ({task['id']})"
        merged = _git(worktree, ["merge", "--no-ff", branch, "-m", message])
        if merged.returncode != 0:
            _git(worktree, ["merge", "--abort"])
            continue
        _emit_merged(ctx, task, repo, worktree, base_ref, branch, wave_id)


def auto_merge_staging_wave(
    ctx: Any,
    wtasks: List[Dict[str, Any]],
    passed_tasks: List[str],
    res_rows: Dict[str, Dict[str, str]],
    exit_code: int,
    wave_id: str,
    integ_fail: bool = False,
    tamper_detected: bool = False,
) -> None:
    """Merge passing task branches into base_ref. Headless refs use a temp worktree."""
    from qctl.scheduler import ref_auto_merge_forbidden, staging_auto_merge_applies

    if exit_code not in (0, 10) or integ_fail or tamper_detected:
        return
    if not passed_tasks or not wtasks:
        return
    limits = ctx.load_limits()
    if not all(staging_auto_merge_applies(task, limits) for task in wtasks):
        return
    repo = str(wtasks[0].get("repo") or "")
    base_ref = str(wtasks[0].get("base_ref") or "")
    if not repo or not base_ref or ref_auto_merge_forbidden(base_ref):
        return
    checked_out = _worktree_for_ref(repo, base_ref)
    if checked_out:
        if not _worktree_clean(checked_out):
            return
        _merge_passed(ctx, checked_out, repo, base_ref, wtasks, passed_tasks, res_rows, wave_id)
        return
    tmp = pathlib.Path(f"/var/tmp/qctl-train-{wave_id}-{os.getpid()}")
    try:
        if tmp.exists() or tmp.is_symlink():
            shutil.rmtree(tmp, ignore_errors=True)
        added = _git(repo, ["worktree", "add", str(tmp), base_ref])
        if added.returncode != 0:
            return
        _merge_passed(ctx, str(tmp), repo, base_ref, wtasks, passed_tasks, res_rows, wave_id)
    finally:
        _git(repo, ["worktree", "remove", "--force", str(tmp)])
        shutil.rmtree(tmp, ignore_errors=True)
