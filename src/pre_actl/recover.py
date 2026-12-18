#!/usr/bin/env python3
"""Read-only qctl recover, plus archive-before-delete for INTEG=FAIL requeue."""
from __future__ import annotations

import argparse
import datetime as dt
import os
import pathlib
import re
import shlex
import subprocess
import sys
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

_TAG_RE = re.compile(r"^WI-[A-Z0-9_]+(?:-[A-Z0-9_]+)+$")
_BRANCH_RE = re.compile(r"^(wip/qctl-(WI-[A-Z0-9_]+(?:-[A-Z0-9_]+)+)-([a-z0-9-]+))$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def _utc_stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _run(repo: str, args: Sequence[str]) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.pop("ATOOLS_ALLOW_PUSH", None)
    env.pop("ATOOLS_ALLOW_MAIN", None)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return subprocess.run(
        ["git", "-C", repo, "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
        capture_output=True,
        text=True,
        env=env,
    )


def _git_ro(repo: str, args: Sequence[str]) -> subprocess.CompletedProcess:
    ok = False
    if args[:1] == ["rev-parse"]:
        ok = True
    elif args[:1] == ["for-each-ref"]:
        ok = True
    elif args[:2] == ["merge-base", "--is-ancestor"] and len(args) == 4:
        ok = True
    elif list(args) == ["worktree", "list", "--porcelain"]:
        ok = True
    elif args[:1] == ["show-ref"]:
        ok = True
    elif args[:1] == ["symbolic-ref"]:
        ok = True
    if not ok:
        raise RuntimeError(f"read-only recover blocked git {' '.join(args)}")
    return _run(repo, args)


def _git_mutate(repo: str, args: Sequence[str]) -> subprocess.CompletedProcess:
    if not args:
        raise RuntimeError("empty git mutation")
    head = args[0]
    if head == "update-ref":
        if len(args) != 3 or not str(args[1]).startswith("refs/qctl-archive/"):
            raise RuntimeError(f"refusing update-ref {args}")
        if not _SHA_RE.fullmatch(str(args[2])):
            raise RuntimeError(f"refusing update-ref non-sha {args[2]}")
    elif head == "worktree":
        if args[1:2] == ["prune"] and len(args) == 2:
            pass
        elif args[1:3] == ["remove", "--force"] and len(args) == 4:
            path = pathlib.Path(str(args[3]))
            repo_path = pathlib.Path(repo).resolve()
            if "-wt-qctl-" not in path.name:
                raise RuntimeError(f"refusing worktree remove {path}")
            try:
                if path.resolve() == repo_path:
                    raise RuntimeError(f"refusing to remove repo worktree {path}")
            except OSError:
                pass
        else:
            raise RuntimeError(f"refusing worktree mutation {args}")
    elif head == "branch":
        if len(args) != 3 or args[1] != "-D" or not str(args[2]).startswith("wip/qctl-"):
            raise RuntimeError(f"refusing branch mutation {args}")
    else:
        raise RuntimeError(f"refusing git mutation {args}")
    return _run(repo, args)


def _blank() -> Dict[str, Any]:
    return {
        "waves": set(),
        "passed_waves": set(),
        "base_ref": "",
        "repo": "",
        "merge_plan": "",
        "wave_id": "",
        "finished": False,
        "branch": "",
        "sha": "",
        "fail_reason": "",
        "pass": False,
    }


def _task_id_from_branch(name: str) -> str:
    match = _BRANCH_RE.fullmatch(name)
    if not match:
        return ""
    tid = match.group(2)
    if not _TAG_RE.fullmatch(tid):
        return ""
    return tid


def _task_id_from_worktree(repo: str, path: str) -> str:
    name = pathlib.Path(path).name
    prefix = f"{pathlib.Path(repo).name}-wt-qctl-"
    if name.startswith(prefix):
        return name[len(prefix):]
    marker = "-wt-qctl-"
    if marker in name:
        return name.split(marker, 1)[1]
    return ""


def _allowed_repos(ctx: Any) -> List[str]:
    try:
        raw = ctx.load_limits().get("allowed_repos") or []
    except Exception:
        raw = []
    repos: List[str] = []
    seen: Set[str] = set()
    for item in raw:
        path = pathlib.Path(str(item))
        if path.is_symlink() or not path.is_dir():
            continue
        resolved = str(path.resolve())
        if resolved in seen:
            continue
        seen.add(resolved)
        repos.append(resolved)
    return repos


def _remember(tasks: Dict[str, Dict[str, Any]], tid: str) -> Dict[str, Any]:
    slot = tasks.get(tid)
    if slot is None:
        slot = _blank()
        tasks[tid] = slot
    return slot


def _apply_wave_record(tasks: Dict[str, Dict[str, Any]], rec: Dict[str, Any]) -> None:
    wid = str(rec.get("wave_id") or "")
    if not wid:
        return
    base_ref = str(rec.get("base_ref") or "")
    repo = str(rec.get("repo") or "")
    plan = str(rec.get("merge_plan") or "")
    members = []
    for key in ("tasks", "passed_tasks", "failed_tasks", "requeued_tasks"):
        for tid in rec.get(key) or []:
            if isinstance(tid, str) and tid not in members:
                members.append(tid)
    passed = {tid for tid in (rec.get("passed_tasks") or []) if isinstance(tid, str)}
    for tid in members:
        slot = _remember(tasks, tid)
        slot["waves"].add(wid)
        slot["wave_id"] = wid
        if base_ref:
            slot["base_ref"] = base_ref
        if repo:
            slot["repo"] = repo
        if plan:
            slot["merge_plan"] = plan
        if tid in passed:
            slot["passed_waves"].add(wid)
            slot["pass"] = True


def _index_state(ctx: Any) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]], Set[str], Set[str]]:
    tasks: Dict[str, Dict[str, Any]] = {}
    try:
        history = ctx.load_history()
    except Exception:
        history = []
    for rec in history:
        if not isinstance(rec, dict):
            continue
        if rec.get("event") == "WAVE_COMPLETED":
            _apply_wave_record(tasks, rec)
        tid = rec.get("task_id")
        if not isinstance(tid, str) or not tid:
            continue
        slot = _remember(tasks, tid)
        wid = str(rec.get("wave_id") or "")
        if wid:
            slot["waves"].add(wid)
            slot["wave_id"] = wid
        event = rec.get("event")
        if event == "FINISHED" and rec.get("state") == "done":
            slot["finished"] = True
            slot["pass"] = True
            branch = str(rec.get("branch") or "")
            sha = str(rec.get("commit_sha") or "")
            if branch.startswith("wip/qctl-"):
                slot["branch"] = branch
            if _SHA_RE.fullmatch(sha):
                slot["sha"] = sha
            plan = str(rec.get("merge_plan") or "")
            if plan:
                slot["merge_plan"] = plan
        elif event == "FAILED":
            slot["finished"] = False
            slot["fail_reason"] = str(rec.get("reason") or "")
        elif event in ("CANCELLED", "REJECTED"):
            slot["finished"] = False
    pass_branches: Set[str] = set()
    pass_tids: Set[str] = set()
    for tid, slot in tasks.items():
        if slot.get("finished") or slot.get("pass"):
            pass_tids.add(tid)
        branch = str(slot.get("branch") or "")
        if branch.startswith("wip/qctl-") and (slot.get("finished") or slot.get("pass")):
            pass_branches.add(branch)
    for tid, branch, _sha in _result_passes(ctx):
        pass_tids.add(tid)
        if branch.startswith("wip/qctl-"):
            pass_branches.add(branch)
            slot = _remember(tasks, tid)
            slot["branch"] = branch
            slot["pass"] = True
    try:
        pool = ctx.load_pool()
    except Exception:
        pool = []
    running: Set[str] = set()
    for task in pool:
        if not isinstance(task, dict):
            continue
        tid = str(task.get("id") or "")
        if not tid:
            continue
        slot = _remember(tasks, tid)
        if task.get("repo"):
            slot["repo"] = str(task["repo"])
        if task.get("base_ref"):
            slot["base_ref"] = str(task["base_ref"])
        wid = str(task.get("wave_id") or "")
        if wid:
            slot["waves"].add(wid)
            slot["wave_id"] = wid
        slot["pool_state"] = str(task.get("state") or "")
        slot["last_note"] = str(task.get("last_note") or "")
        if slot["pool_state"] == "running":
            running.add(tid)
            slot["running"] = True
    return tasks, pool, pass_branches, running


def _result_passes(ctx: Any) -> Iterable[Tuple[str, str, str]]:
    root = pathlib.Path(getattr(ctx, "outbox_dir", ""))
    if not root.is_dir():
        return
    files: List[pathlib.Path] = []
    try:
        for path in root.rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue
            if path.name == "RESULT.tsv" or path.name.endswith("RESULT.tsv"):
                files.append(path)
    except OSError:
        return
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines()[1:]:
            parts = line.split("\t")
            if len(parts) < 4:
                continue
            tid, _fanout, gate, branch = parts[0], parts[1], parts[2], parts[3]
            sha = parts[4] if len(parts) > 4 else ""
            if gate != "PASS" or not branch.startswith("wip/qctl-"):
                continue
            yield tid, branch, sha


def _heads(repo: str) -> List[Tuple[str, str]]:
    cp = _git_ro(repo, ["for-each-ref", "--format=%(refname:short)\t%(objectname)", "refs/heads/wip"])
    if cp.returncode != 0:
        return []
    found: List[Tuple[str, str]] = []
    for line in (cp.stdout or "").splitlines():
        name, _, sha = line.partition("\t")
        name = name.strip()
        sha = sha.strip()
        if name.startswith("wip/qctl-") and _SHA_RE.fullmatch(sha):
            found.append((name, sha))
    return found


def _worktrees(repo: str) -> List[Dict[str, str]]:
    cp = _git_ro(repo, ["worktree", "list", "--porcelain"])
    if cp.returncode != 0:
        return []
    records: List[Dict[str, str]] = []
    cur: Dict[str, str] = {}
    for line in (cp.stdout or "").splitlines():
        if not line.strip():
            if cur.get("path"):
                records.append(cur)
            cur = {}
            continue
        key, _, rest = line.partition(" ")
        if key == "worktree":
            if cur.get("path"):
                records.append(cur)
            cur = {"path": rest.strip()}
        elif key == "HEAD":
            cur["head"] = rest.strip()
        elif key == "branch":
            ref = rest.strip()
            if ref.startswith("refs/heads/"):
                ref = ref[len("refs/heads/"):]
            cur["branch"] = ref
        elif key == "detached":
            cur["detached"] = "1"
    if cur.get("path"):
        records.append(cur)
    repo_resolved = str(pathlib.Path(repo).resolve())
    scoped: List[Dict[str, str]] = []
    for rec in records:
        path = rec.get("path") or ""
        try:
            if str(pathlib.Path(path).resolve()) == repo_resolved:
                continue
        except OSError:
            continue
        if "-wt-qctl-" not in pathlib.Path(path).name:
            continue
        scoped.append(rec)
    return scoped


def _is_ancestor(repo: str, sha: str, base_ref: str) -> bool:
    if not sha or not base_ref:
        return False
    cp = _git_ro(repo, ["merge-base", "--is-ancestor", sha, base_ref])
    return cp.returncode == 0


def _plan_file(ctx: Any, slot: Dict[str, Any], branch: str) -> str:
    candidates: List[pathlib.Path] = []
    raw = str(slot.get("merge_plan") or "")
    if raw:
        candidates.append(pathlib.Path(raw))
    outbox = pathlib.Path(getattr(ctx, "outbox_dir", ""))
    for wid in sorted(slot.get("waves") or []):
        candidates.append(outbox / f"{wid}_MERGE_PLAN.sh")
    for path in candidates:
        try:
            if path.is_file() and not path.is_symlink():
                return str(path)
        except OSError:
            continue
    if branch and outbox.is_dir():
        try:
            plans = sorted(p for p in outbox.glob("*MERGE_PLAN.sh") if p.is_file() and not p.is_symlink())
        except OSError:
            plans = []
        for path in plans:
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if branch in text:
                return str(path)
    return ""


def _merge_cmd(repo: str, branch: str) -> str:
    return f"git -C {shlex.quote(repo)} merge --no-ff {shlex.quote(branch)}"


def collect_report(ctx: Any) -> Dict[str, Any]:
    tasks, pool, pass_branches, running = _index_state(ctx)
    unmerged: List[Dict[str, str]] = []
    orphans: List[Dict[str, str]] = []
    unmerged_names: Set[str] = set()
    for repo in _allowed_repos(ctx):
        for name, sha in _heads(repo):
            tid = _task_id_from_branch(name)
            slot = tasks.get(tid) or _blank()
            is_pass = name in pass_branches or tid in {
                item for item, info in tasks.items() if info.get("pass") or info.get("finished")
            }
            base_ref = str(slot.get("base_ref") or "")
            if is_pass and not _is_ancestor(repo, sha, base_ref):
                plan = _plan_file(ctx, slot, name)
                unmerged.append({
                    "task_id": tid,
                    "branch": name,
                    "repo": repo,
                    "base_ref": base_ref,
                    "sha": sha,
                    "merge_plan": plan,
                    "merge_cmd": _merge_cmd(repo, name),
                })
                unmerged_names.add(name)
                continue
            if tid in running:
                continue
            orphans.append({
                "kind": "branch",
                "task_id": tid,
                "branch": name,
                "repo": repo,
                "path": "",
                "wave_id": str(slot.get("wave_id") or ""),
            })
        for wt in _worktrees(repo):
            path = wt.get("path") or ""
            tid = _task_id_from_worktree(repo, path)
            branch = wt.get("branch") or ""
            slot = tasks.get(tid) or _blank()
            if tid in running or branch in unmerged_names:
                continue
            orphans.append({
                "kind": "worktree",
                "task_id": tid,
                "branch": branch,
                "repo": repo,
                "path": path,
                "wave_id": str(slot.get("wave_id") or ""),
            })
    blocked: List[Dict[str, str]] = []
    for task in pool:
        if not isinstance(task, dict):
            continue
        state = str(task.get("state") or "")
        if state not in ("failed", "awaiting_ok"):
            continue
        tid = str(task.get("id") or "")
        slot = tasks.get(tid) or {}
        reason = str(task.get("last_note") or "") or str(slot.get("fail_reason") or "") or state
        blocked.append({"task_id": tid, "state": state, "reason": reason.replace("\n", " ").strip()})
    unmerged.sort(key=lambda item: (item["task_id"], item["branch"]))
    orphans.sort(key=lambda item: (item["kind"], item["task_id"], item["branch"], item["path"]))
    blocked.sort(key=lambda item: item["task_id"])
    return {
        "tasks": tasks,
        "unmerged": unmerged,
        "orphans": orphans,
        "blocked": blocked,
        "running": running,
        "pass_branches": pass_branches,
        "unmerged_names": unmerged_names,
    }


def format_report(report: Dict[str, Any]) -> str:
    lines = ["## Unmerged Passing Branches"]
    unmerged = report["unmerged"]
    if not unmerged:
        lines.append("(none)")
    for item in unmerged:
        lines.append(
            f"UNMERGED_PASS {item['task_id']} {item['branch']} {item['repo']} {item['base_ref']} {item['sha']}"
        )
        lines.append(f"MERGE_CMD {item['merge_cmd']}")
        if item.get("merge_plan"):
            lines.append(f"MERGE_PLAN {item['merge_plan']}")
    lines.append("## Orphaned / Stale Worktrees & Failed Branches")
    orphans = report["orphans"]
    if not orphans:
        lines.append("(none)")
    for item in orphans:
        if item["kind"] == "worktree":
            lines.append(f"ORPHAN_WORKTREE {item['path']} {item['task_id']} {item['branch']}".rstrip())
        else:
            lines.append(f"ORPHAN_BRANCH {item['branch']} {item['task_id']}")
    lines.append("## Blocked / Failed Queue Tasks")
    blocked = report["blocked"]
    if not blocked:
        lines.append("(none)")
    for item in blocked:
        lines.append(f"QUEUE_TASK {item['task_id']} {item['state']} {item['reason']}".rstrip())
    return "\n".join(lines) + "\n"


def _ref_exists(repo: str, ref: str) -> bool:
    cp = _git_ro(repo, ["show-ref", "--verify", "--quiet", ref])
    return cp.returncode == 0


def _conventional_worktree(repo: str, tid: str) -> pathlib.Path:
    return pathlib.Path(f"{repo}-wt-qctl-{tid}")


def _task_worktrees(repo: str, tid: str) -> List[str]:
    found: List[str] = []
    seen: Set[str] = set()
    for wt in _worktrees(repo):
        path = wt.get("path") or ""
        if _task_id_from_worktree(repo, path) != tid:
            continue
        if path in seen:
            continue
        seen.add(path)
        found.append(path)
    conventional = _conventional_worktree(repo, tid)
    try:
        exists = conventional.exists() or conventional.is_symlink()
    except OSError:
        exists = False
    if exists:
        text = str(conventional)
        if text not in seen:
            found.append(text)
    return found


def _remove_worktree(repo: str, path: str) -> bool:
    wt = pathlib.Path(path)
    try:
        present = wt.exists() or wt.is_symlink()
    except OSError:
        present = False
    if not present:
        return True
    _git_mutate(repo, ["worktree", "remove", "--force", str(wt)])
    _git_mutate(repo, ["worktree", "prune"])
    try:
        return not (wt.exists() or wt.is_symlink())
    except OSError:
        return False


def _verify_archive(repo: str, archive_ref: str, sha: str) -> bool:
    cp = _git_ro(repo, ["rev-parse", "--verify", f"{archive_ref}^{{commit}}"])
    return cp.returncode == 0 and (cp.stdout or "").strip() == sha


def archive_stale_requeue_artifacts(
    ctx: Any,
    task: Dict[str, Any],
    protect_branches: Optional[Set[str]] = None,
) -> None:
    """Archive this task's leftover wip/qctl branch, then drop the worktree and branch name.

    Branches in ``protect_branches`` (other tasks already in passed_tasks) are left in place.
    The branch delete runs only after ``git update-ref`` verifies the archive ref.
    """
    protect = set(protect_branches or ())
    repo = str(task.get("repo") or "")
    tid = str(task.get("id") or "")
    if not repo or not tid or not pathlib.Path(repo).is_dir():
        return
    branches = [(name, sha) for name, sha in _heads(repo) if name.startswith(f"wip/qctl-{tid}-")]
    own = [pair for pair in branches if pair[0] not in protect]
    worktrees = _task_worktrees(repo, tid)
    free_paths = []
    for path in worktrees:
        branch = ""
        for wt in _worktrees(repo):
            if wt.get("path") == path:
                branch = wt.get("branch") or ""
                break
        if branch not in protect:
            free_paths.append(path)
    if not own and not free_paths:
        return
    stamp = _utc_stamp()
    archived: List[Tuple[str, str, str]] = []
    for name, sha in own:
        archive_ref = f"refs/qctl-archive/{stamp}/{name}"
        updated = _git_mutate(repo, ["update-ref", archive_ref, sha])
        if updated.returncode != 0 or not _verify_archive(repo, archive_ref, sha):
            continue
        archived.append((name, sha, archive_ref))
    if own and not archived:
        return
    if not own:
        sha = ""
        for path in free_paths:
            cp = _git_ro(path, ["rev-parse", "HEAD"])
            if cp.returncode == 0 and _SHA_RE.fullmatch((cp.stdout or "").strip()):
                sha = (cp.stdout or "").strip()
                break
        archive_ref = f"refs/qctl-archive/{stamp}/wt-qctl-{tid}"
        if sha:
            updated = _git_mutate(repo, ["update-ref", archive_ref, sha])
            if updated.returncode != 0 or not _verify_archive(repo, archive_ref, sha):
                return
        for path in free_paths:
            if not _remove_worktree(repo, path):
                return
        if sha:
            ctx.emit_event(
                "STALE_WORKTREE_ARCHIVED",
                {
                    "task_id": tid,
                    "workload_id": task.get("workload_id"),
                    "wave_id": task.get("wave_id"),
                    "repo": repo,
                    "branch": "",
                    "archive_ref": archive_ref,
                    "commit_sha": sha,
                    "worktree": free_paths[0],
                },
            )
        return
    for path in free_paths:
        if not _remove_worktree(repo, path):
            return
    for name, sha, archive_ref in archived:
        if _ref_exists(repo, f"refs/heads/{name}"):
            _git_mutate(repo, ["branch", "-D", name])
        if _ref_exists(repo, f"refs/heads/{name}"):
            continue
        ctx.emit_event(
            "STALE_WORKTREE_ARCHIVED",
            {
                "task_id": tid,
                "workload_id": task.get("workload_id"),
                "wave_id": task.get("wave_id"),
                "repo": repo,
                "branch": name,
                "archive_ref": archive_ref,
                "commit_sha": sha,
                "worktree": free_paths[0] if free_paths else "",
            },
        )


def archive_integ_fail_requeue(
    ctx: Any,
    task: Dict[str, Any],
    passed_tasks: Sequence[str],
    res_rows: Dict[str, Dict[str, str]],
) -> None:
    """Archive a requeued singleton's leftover ref without deleting other PASS branches.

    Tasks already listed in ``passed_tasks`` keep their solo branches. This task's own
    gate-PASS leftover is archived and then removed so the next preflight does not die
    on EXIT-2 leftover branch/worktree.
    """
    tid = str(task.get("id") or "")
    if tid and tid in set(passed_tasks):
        return
    protect: Set[str] = set()
    for pid in passed_tasks:
        branch = str((res_rows.get(pid) or {}).get("branch") or "")
        if branch.startswith("wip/"):
            protect.add(branch)
    own = str((res_rows.get(tid) or {}).get("branch") or "")
    protect.discard(own)
    archive_stale_requeue_artifacts(ctx, task, protect)


def _artifacts_for_task(repo: str, tid: str) -> Tuple[List[str], List[str]]:
    branches = [name for name, _sha in _heads(repo) if _task_id_from_branch(name) == tid]
    return branches, _task_worktrees(repo, tid)


def _prune_wave(ctx: Any, wave_id: str, report: Dict[str, Any]) -> int:
    tasks: Dict[str, Dict[str, Any]] = report["tasks"]
    running: Set[str] = set(report["running"])
    unmerged_names: Set[str] = set(report["unmerged_names"])
    refused = False
    linked = [tid for tid, slot in tasks.items() if wave_id in (slot.get("waves") or ())]
    for tid in sorted(linked):
        slot = tasks[tid]
        repo = str(slot.get("repo") or "")
        if not repo or not pathlib.Path(repo).is_dir():
            continue
        branches, worktrees = _artifacts_for_task(repo, tid)
        if not branches and not worktrees:
            continue
        passed_here = wave_id in (slot.get("passed_waves") or ()) or bool(slot.get("pass"))
        unmerged_here = [name for name in branches if name in unmerged_names]
        if tid in running or slot.get("running"):
            refused = True
            for name in branches:
                print(f"REFUSE running branch {name}")
            for path in worktrees:
                print(f"REFUSE running worktree {path}")
            continue
        if passed_here or unmerged_here or tid in {
            item["task_id"] for item in report["unmerged"]
        }:
            refused = True
            shown = unmerged_here or branches
            for name in shown:
                print(f"REFUSE unmerged PASS branch {name}")
            for path in worktrees:
                print(f"REFUSE unmerged PASS worktree {path}")
            continue
        removed_any = False
        for path in worktrees:
            if _remove_worktree(repo, path):
                print(f"PRUNED_WORKTREE {path}")
                removed_any = True
        for name in branches:
            if _ref_exists(repo, f"refs/heads/{name}"):
                _git_mutate(repo, ["branch", "-D", name])
            if not _ref_exists(repo, f"refs/heads/{name}"):
                print(f"PRUNED_BRANCH {name}")
                removed_any = True
        if not removed_any:
            refused = True
    return 2 if refused else 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="qctl recover", add_help=True)
    parser.add_argument("--prune", action="store_true")
    parser.add_argument("--wave", default=None)
    return parser


def _coerce(args: Any) -> argparse.Namespace:
    if isinstance(args, (list, tuple)):
        return _parser().parse_args(list(args))
    return argparse.Namespace(
        prune=bool(getattr(args, "prune", False)),
        wave=getattr(args, "wave", None),
    )


def cmd_recover(ctx: Any, args: Any) -> int:
    """Print a read-only recovery report, or prune one wave's orphaned leftovers.

    Default invocation is read-only. ``--prune`` without ``--wave`` refuses.
    ``--prune --wave`` removes leftovers for that wave that are not running and
    not an unmerged PASS / passed_tasks branch.
    """
    ns = _coerce(args)
    if ns.prune and not str(ns.wave or "").strip():
        print("REFUSE: --prune requires --wave", file=sys.stderr)
        return 2
    report = collect_report(ctx)
    if not ns.prune:
        sys.stdout.write(format_report(report))
        return 0
    return _prune_wave(ctx, str(ns.wave).strip(), report)
