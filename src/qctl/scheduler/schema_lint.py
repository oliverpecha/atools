"""Pure-dict schema precheck for qctl validate / qctl submit dry-runs.

Collects missing required keys and common typo aliases in one pass without
rejecting benign extra metadata fields or duplicating admit.py's deep checks.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

TOP_TYPOS: Dict[str, str] = {
    "work_items": "tasks",
    "items": "tasks",
    "base": "base_ref",
    "branch": "base_ref",
    "target_branch": "base_ref",
    "repository": "repo",
    "repo_path": "repo",
    "env": "env_overrides",
}

TASK_TYPOS: Dict[str, str] = {
    "prompt_file": "prompt",
    "prompt_path": "prompt",
    "prompt_md": "prompt",
    "check_script": "check",
    "check_file": "check",
    "check_path": "check",
    "check_sh": "check",
    "verify_cmd": "verify",
    "verify_command": "verify",
    "test_cmd": "verify",
    "paths": "allowed_paths",
    "scope": "allowed_paths",
    "allowed_scope": "allowed_paths",
    "deps": "depends_on",
    "dependencies": "depends_on",
    "task_id": "id",
    "wi_id": "id",
    "tag": "id",
}


def lint_workload_schema(
    data: Any,
    limits: Optional[Dict[str, Any]] = None,
    dry_run: bool = True,
) -> List[str]:
    """Return all top-level and task-level schema/typo errors in one pass."""
    if not isinstance(data, dict):
        return ["JSON root must be object"]
    errs: List[str] = []

    if data.get("schema_version") != 3:
        errs.append(f"invalid schema_version {data.get('schema_version')!r} (expected 3)")
    if data.get("action") != "submit":
        errs.append(f"invalid action {data.get('action')!r} (expected 'submit')")

    explained_top: set[str] = set()
    for bad_key, canon in TOP_TYPOS.items():
        if bad_key in data and canon not in data:
            errs.append(f"unknown key {bad_key!r} (did you mean {canon!r}?)")
            explained_top.add(canon)

    if not data.get("workload_id") and "workload_id" not in explained_top:
        if "id" in data and isinstance(data.get("id"), str):
            errs.append("unknown key 'id' at top level (did you mean 'workload_id'?)")
        else:
            errs.append("missing required key 'workload_id'")

    raw_allowed = (limits or {}).get("allowed_repos") or (["/root/atools"] if dry_run else [])
    single_repo = len(raw_allowed) == 1
    repo_val = data.get("repo")
    if (repo_val is None or (isinstance(repo_val, str) and not repo_val.strip())) and not single_repo and "repo" not in explained_top:
        errs.append("missing required key 'repo'")

    for req in ("profile", "base_ref"):
        if req not in explained_top and not (isinstance(data.get(req), str) and str(data.get(req)).strip()):
            errs.append(f"missing required key {req!r}")

    sub_by = data.get("submitted_by")
    if not isinstance(sub_by, dict) or not sub_by.get("session"):
        errs.append("submitted_by.session required")

    tasks = data.get("tasks")
    if "tasks" not in explained_top:
        if not isinstance(tasks, list) or not tasks:
            errs.append("tasks must be non-empty list")
        else:
            for idx, raw_t in enumerate(tasks):
                if not isinstance(raw_t, dict):
                    errs.append(f"tasks[{idx}]: task entry must be object")
                    continue
                label = str(raw_t.get("id") or f"tasks[{idx}]")
                explained_task: set[str] = set()
                for bad_key, canon in TASK_TYPOS.items():
                    if bad_key in raw_t and canon not in raw_t:
                        errs.append(f"{label}: unknown key {bad_key!r} (did you mean {canon!r}?)")
                        explained_task.add(canon)
                for req in ("id", "slug", "allowed_paths", "verify", "prompt"):
                    if req in explained_task:
                        continue
                    val = raw_t.get(req)
                    empty = val is None or (isinstance(val, str) and not val.strip()) or (isinstance(val, list) and len(val) == 0)
                    if empty:
                        errs.append(f"{label}: missing required key {req!r}")
    return errs


def format_schema_errors(errs: List[str]) -> str:
    if len(errs) == 1:
        return f"INVALID: {errs[0]}"
    body = "\n".join(f"  - {e}" for e in errs)
    return f"INVALID: {len(errs)} schema error(s):\n{body}"
