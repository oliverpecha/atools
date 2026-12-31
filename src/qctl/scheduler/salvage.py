"""Best-effort quarantine of gate-failed worker commits onto archive refs."""
from __future__ import annotations

import os
import tempfile
from typing import Any, Dict, Optional, Tuple


def salvage_failed_candidate(
    ctx: Any,
    repo: str,
    wave_id: str,
    tid: str,
    row: Dict[str, str],
    task: Dict[str, Any],
    limits: Dict[str, Any],
    export_fd: Optional[int],
    base_sha: str,
) -> Tuple[Dict[str, str], bool]:
    from qctl.scheduler.import_gate import MAX_BUNDLE, _git, _read_reg, _verify_import

    if export_fd is None:
        return row, False
    try:
        blob = _read_reg(export_fd, f"{tid}.bundle", MAX_BUNDLE, min_size=1)
    except (OSError, ValueError):
        return row, False
    fd, tmp = tempfile.mkstemp(prefix="qctl-salvage-", suffix=".bundle")
    os.write(fd, blob)
    os.close(fd)
    os.chmod(tmp, 0o600)
    import_ref = f"refs/qctl-import/{wave_id}/{tid}"
    cand_ref = f"refs/qctl-candidates/{wave_id}/{tid}"
    tamper = False
    try:
        branch = str(row.get("branch") or f"wip/qctl-{tid}-{task['slug']}")
        if _git(repo, ["check-ref-format", import_ref]).returncode != 0 or _git(repo, ["check-ref-format", cand_ref]).returncode != 0:
            return row, True
        fetched = _git(repo, ["-c", "core.hooksPath=/dev/null", "-c", "fetch.fsckObjects=true", "-c", "safe.bareRepository=explicit", "fetch", "--no-tags", tmp, f"refs/heads/{branch}:{import_ref}"])
        if fetched.returncode != 0:
            return row, False
        ok, _why, import_sha, is_tamper = _verify_import(ctx, repo, import_ref, base_sha, task, limits)
        if is_tamper:
            tamper = True
        elif ok:
            _git(repo, ["update-ref", cand_ref, import_sha])
            reason = (row.get("reason") or "").rstrip()
            row = {**row, "sha": import_sha, "reason": f"{reason} [salvaged: {cand_ref}]".strip()}
        _git(repo, ["update-ref", "-d", import_ref])
        return row, tamper
    finally:
        os.unlink(tmp)
