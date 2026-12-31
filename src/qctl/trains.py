"""Headless wip/* train bootstrap and EXIT-10 survivor auto-merge.

Never checks out `repo` and never overrides core.hooksPath. Protected refs
(main, master, release*) are never created and never auto-merged.
"""
from __future__ import annotations

import os
import pathlib
import re
import shutil
import stat
import subprocess
from typing import Any, Dict, List, Optional, Tuple

_TASK_BRANCH_RE = re.compile(r"^wip/(qctl|s3)-.+")
_TRAIN_BOOTSTRAP_RE = re.compile(r"wip/train-[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_ACTIVE_TRAINS = 16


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


def _train_ref_ok(base_ref: str) -> bool:
    return "\n" not in base_ref and "\r" not in base_ref and bool(_TRAIN_BOOTSTRAP_RE.fullmatch(base_ref))


def _emit_mirror_warn(ctx: Any, base_ref: str, reason: str) -> None:
    if ctx is None:
        return
    ctx.emit_event("TRAIN_MIRROR_WARN", {"base_ref": base_ref, "reason": reason[:200]})


def _owned_nonsymlink(path: str, require_uid: int) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return (not stat.S_ISLNK(st.st_mode)) and st.st_uid == require_uid


def _bare_repo_owned(bare_repo: str, require_uid: int) -> bool:
    if not _owned_nonsymlink(bare_repo, require_uid):
        return False
    hooks = os.path.join(bare_repo, "hooks")
    if not os.path.lexists(hooks):
        return True
    if not _owned_nonsymlink(hooks, require_uid):
        return False
    try:
        names = os.listdir(hooks)
    except OSError:
        return False
    return all(_owned_nonsymlink(os.path.join(hooks, name), require_uid) for name in names)


def mirror_train_ref(
    repo: str,
    base_ref: str,
    bare_repo: str = "/srv/git/atools.git",
    ctx: Any = None,
    _canonical_repo: str = "/root/atools",
    _require_uid: int = 0,
) -> Tuple[bool, str]:
    """Best-effort fast-forward push of one wip/train-* ref to the root bare mirror."""
    if os.path.realpath(repo) != os.path.realpath(_canonical_repo) or not os.path.isdir(bare_repo):
        return True, "mirror_skipped_non_canonical"
    if not _bare_repo_owned(bare_repo, _require_uid):
        _emit_mirror_warn(ctx, base_ref, "bare_repo_not_root_owned")
        return False, "bare_repo_not_root_owned"
    if not _train_ref_ok(base_ref):
        return False, "invalid train ref"
    pushed = _git(repo, ["push", bare_repo, f"refs/heads/{base_ref}:refs/heads/{base_ref}"])
    if pushed.returncode != 0:
        detail = (pushed.stderr or pushed.stdout or "git push failed").strip()[:200]
        _emit_mirror_warn(ctx, base_ref, detail)
        return False, detail
    return True, ""


def _resolve_bootstrap_sha(ctx: Any, repo: str, ref: str) -> Tuple[Optional[str], str]:
    main_sha = ctx.git_ro(repo, ["rev-parse", "--verify", "--quiet", "refs/heads/main^{commit}"])
    if main_sha.returncode == 0:
        sha = (main_sha.stdout or "").strip()
        if sha:
            return sha, ""
        return None, f"cannot bootstrap {ref}: main does not resolve"
    if _ref_exists(ctx, repo, "refs/heads/main"):
        return None, f"cannot bootstrap {ref}: main does not resolve"
    head_sha = ctx.git_ro(repo, ["rev-parse", "--verify", "--quiet", "HEAD^{commit}"])
    if head_sha.returncode != 0:
        return None, f"cannot bootstrap {ref}: main and HEAD do not resolve"
    sha = (head_sha.stdout or "").strip()
    if not sha:
        return None, f"cannot bootstrap {ref}: main and HEAD do not resolve"
    return sha, ""


def ensure_wip_base_ref(
    ctx: Any,
    repo: str,
    base_ref: str,
    source_ref: str = "main",
) -> Tuple[bool, str]:
    """Create a missing wip/train-* ref from main via CAS. Never checks out repo.

    Protected refs are left untouched. Existing owner-created wip/* refs keep
    working. When refs/heads/main is absent (hermetic repos), bootstrap uses HEAD.
    """
    from qctl.scheduler import ref_auto_merge_forbidden

    ref = str(base_ref or "")
    if ref != ref.strip() or "\n" in ref or "\r" in ref:
        return False, "invalid base_ref whitespace"
    if not ref or ref_auto_merge_forbidden(ref):
        return True, ""
    if _ref_exists(ctx, repo, f"refs/heads/{ref}"):
        if _train_ref_ok(ref):
            mirror_train_ref(repo, ref, ctx=ctx)
        return True, ""
    if not ref.startswith("wip/"):
        return True, ""
    if not _train_ref_ok(ref):
        return False, f"missing base_ref {ref}: auto-bootstrap restricted to wip/train-[a-z0-9-]+"
    if str(source_ref or "main") != "main":
        return False, "bootstrap_from must be main"
    listed = ctx.git_ro(
        repo,
        ["for-each-ref", "--format=%(refname:short)", "refs/heads/wip/train-", "refs/heads/wip/train-*"],
    )
    active = [line for line in (listed.stdout or "").splitlines() if line.strip()]
    if listed.returncode != 0:
        return False, f"cannot bootstrap {ref}: unable to count active wip/train-* refs"
    if len(active) >= MAX_ACTIVE_TRAINS:
        return False, f"cannot bootstrap {ref}: active wip/train-* cap ({MAX_ACTIVE_TRAINS}) reached"
    source_sha, sha_err = _resolve_bootstrap_sha(ctx, repo, ref)
    if not source_sha:
        return False, sha_err
    created = _git(repo, ["update-ref", f"refs/heads/{ref}", source_sha, "0" * 40])
    if created.returncode != 0:
        raced = ctx.git_ro(repo, ["rev-parse", "--verify", "--quiet", f"refs/heads/{ref}^{{commit}}"])
        if raced.returncode != 0:
            detail = (created.stderr or created.stdout or "git update-ref failed").strip()
            return False, f"cannot bootstrap {ref}: {detail[:200]}"
    mirror_train_ref(repo, ref, ctx=ctx)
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
) -> int:
    passed = set(passed_tasks)
    merged_count = 0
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
            ctx.emit_event("MERGE_CONFLICT", {"task_id": task["id"], "workload_id": task.get("workload_id"), "wave_id": wave_id, "branch": branch, "base_ref": base_ref}, callback_path=task.get("callback_path"))
            continue
        _emit_merged(ctx, task, repo, worktree, base_ref, branch, wave_id)
        merged_count += 1
    return merged_count


def _mirror_after_merge(ctx: Any, repo: str, base_ref: str, merged_count: int) -> None:
    if merged_count > 0 and _train_ref_ok(base_ref):
        mirror_train_ref(repo, base_ref, ctx=ctx)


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

    if exit_code not in (0, 10, 11, 12) or integ_fail or tamper_detected:
        return
    if not passed_tasks or not wtasks:
        return
    limits = ctx.load_limits()
    passed_set = set(passed_tasks)
    eligible_tasks = [t for t in wtasks if t.get("id") in passed_set and staging_auto_merge_applies(t, limits)]
    if not eligible_tasks:
        return
    eligible_ids = [t["id"] for t in eligible_tasks]
    repo = str(eligible_tasks[0].get("repo") or wtasks[0].get("repo") or "")
    base_ref = str(eligible_tasks[0].get("base_ref") or wtasks[0].get("base_ref") or "")
    if not repo or not base_ref or ref_auto_merge_forbidden(base_ref):
        return
    checked_out = _worktree_for_ref(repo, base_ref)
    if checked_out:
        if not _worktree_clean(checked_out):
            ctx.emit_event("MERGE_SKIPPED_DIRTY", {"wave_id": wave_id, "base_ref": base_ref, "worktree": checked_out})
            return
        merged_count = _merge_passed(ctx, checked_out, repo, base_ref, eligible_tasks, eligible_ids, res_rows, wave_id)
        _mirror_after_merge(ctx, repo, base_ref, merged_count)
        return
    tmp = pathlib.Path(f"/var/tmp/qctl-train-{wave_id}-{os.getpid()}")
    try:
        if tmp.exists() or tmp.is_symlink():
            shutil.rmtree(tmp, ignore_errors=True)
        added = _git(repo, ["worktree", "add", str(tmp), base_ref])
        if added.returncode != 0:
            return
        merged_count = _merge_passed(ctx, str(tmp), repo, base_ref, eligible_tasks, eligible_ids, res_rows, wave_id)
        _mirror_after_merge(ctx, repo, base_ref, merged_count)
    finally:
        _git(repo, ["worktree", "remove", "--force", str(tmp)])
        shutil.rmtree(tmp, ignore_errors=True)
