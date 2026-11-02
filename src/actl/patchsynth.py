"""Hermetic patch synthesis (S2-R5)."""
from __future__ import annotations

import difflib
import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from actl.envelope import EnvelopeError, FileBlock, PatchBlock
from actl.hashing import file_sha256

_GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "actl",
    "GIT_AUTHOR_EMAIL": "actl@local",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00+0000",
    "GIT_COMMITTER_NAME": "actl",
    "GIT_COMMITTER_EMAIL": "actl@local",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00+0000",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
}


def _hermetic_env() -> dict[str, str]:
    env = os.environ.copy()
    env.update(_GIT_IDENTITY)
    return env


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    cmd = [
        "git",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "core.fsmonitor=false",
        *args,
    ]
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        env=_hermetic_env(),
        capture_output=True,
        text=True,
        check=check,
    )


def _scratch_dir() -> Path:
    base = Path("/tmp")
    base.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="s2-", dir=str(base)))


def _clone_at(target_repo: Path, base_sha: str) -> Path:
    work = _scratch_dir()
    _git(
        Path("/tmp"),
        "clone",
        "--quiet",
        str(target_repo),
        str(work),
        check=True,
    )
    _git(work, "checkout", "--quiet", base_sha, check=True)
    return work


def _find_solution_key(sprint_dir: Path, want_sha: str) -> Path | None:
    if not sprint_dir.is_dir():
        return None
    for p in sorted(sprint_dir.glob("solution_key-*.patch")):
        try:
            if file_sha256(p) == want_sha:
                return p
        except ValueError:
            continue
    # Fallback: solution_key.patch in sprint dir / oracle
    for name in ("solution_key.patch",):
        p = sprint_dir / name
        if p.is_file():
            try:
                if file_sha256(p) == want_sha:
                    return p
            except ValueError:
                pass
    for p in sprint_dir.glob("oracle-*/solution_key.patch"):
        try:
            if file_sha256(p) == want_sha:
                return p
        except ValueError:
            continue
    return None


def _check_symlink_segments(worktree: Path, rel: str) -> EnvelopeError | None:
    cur = worktree
    for seg in rel.split("/"):
        cur = cur / seg
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            # Remaining segments may not exist yet for new files — only check existing
            return None
        if stat.S_ISLNK(st.st_mode):
            return EnvelopeError(
                "E_PATH",
                rel,
                f"symlink segment at {seg!r}",
                detail=f"symlink:{rel}",
            )
    return None


def _find_occurrences(haystack: str, needle: str) -> list[int]:
    """Return non-overlapping start offsets of exact needle matches."""
    if needle == "":
        return []
    out: list[int] = []
    start = 0
    while True:
        idx = haystack.find(needle, start)
        if idx < 0:
            break
        out.append(idx)
        start = idx + len(needle)
    return out


def _offset_to_line(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _nearest_candidate(haystack: str, needle: str) -> tuple[str, int]:
    """Return (candidate_window, 1-based line) via difflib."""
    if not haystack:
        return ("", 1)
    lines = haystack.splitlines(keepends=True)
    if not lines:
        lines = [haystack]
    needle_lines = needle.splitlines(keepends=True) or [needle]
    window = max(len(needle_lines), 1)
    best_ratio = -1.0
    best_idx = 0
    best_text = lines[0] if lines else ""
    for i in range(0, max(len(lines) - window + 1, 1)):
        chunk = "".join(lines[i : i + window])
        ratio = difflib.SequenceMatcher(None, needle, chunk).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_idx = i
            best_text = chunk
    # Also try single-line best match for short needles
    for i, ln in enumerate(lines):
        ratio = difflib.SequenceMatcher(None, needle, ln.rstrip("\n")).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_idx = i
            best_text = ln.rstrip("\n")
    return best_text.rstrip("\n"), best_idx + 1


def _line_subseq_spans(haystack: str, needle: str) -> list[tuple[int, int]]:
    """Locate unique ordered line-subsequence spans of needle in haystack.

    Used when contiguous exact SEARCH fails but each SEARCH line appears in
    order (e.g. golden api/users.py inserts a docstring between def and body).
    """
    if not needle:
        return []
    t_lines = haystack.splitlines(keepends=True)
    s_lines = needle.splitlines(keepends=True)
    if not s_lines:
        return []
    t_cmp = [ln.rstrip("\r\n") for ln in t_lines]
    s_cmp = [ln.rstrip("\r\n") for ln in s_lines]
    spans: list[tuple[int, int]] = []
    for start in range(len(t_cmp)):
        if t_cmp[start] != s_cmp[0]:
            continue
        j = 1
        k = start + 1
        while j < len(s_cmp) and k < len(t_cmp):
            if t_cmp[k] == s_cmp[j]:
                j += 1
            k += 1
        if j != len(s_cmp):
            continue
        end_line = k - 1
        start_off = sum(len(t_lines[i]) for i in range(start))
        end_off = sum(len(t_lines[i]) for i in range(end_line + 1))
        spans.append((start_off, end_off))
    return spans


def _apply_hunks_to_text(
    text: str,
    hunks: list[tuple[str, str]],
    *,
    path: str,
) -> tuple[str | None, EnvelopeError | None]:
    cur = text
    for search, replace in hunks:
        if search == "":
            return None, EnvelopeError(
                "E_PATCH_APPLY",
                path,
                "empty SEARCH on existing file",
                detail="empty SEARCH",
            )
        occ = _find_occurrences(cur, search)
        if len(occ) >= 2:
            lines = [_offset_to_line(cur, o) for o in occ]
            return None, EnvelopeError(
                "E_SEARCH_MULTI",
                path,
                f"SEARCH text matches {len(occ)} times in {path}",
                detail=f"lines={','.join(str(n) for n in lines)}\nSEARCH:\n{search}",
            )
        if len(occ) == 1:
            idx = occ[0]
            cur = cur[:idx] + replace + cur[idx + len(search) :]
            continue
        # Contiguous exact miss: try ordered line-subsequence (unique span).
        spans = _line_subseq_spans(cur, search)
        if len(spans) == 0:
            cand, line = _nearest_candidate(cur, search)
            return None, EnvelopeError(
                "E_SEARCH_NOMATCH",
                path,
                f"SEARCH text not found in {path}",
                detail=f"candidate_line={line}\ncandidate:\n{cand}\nSEARCH:\n{search}",
            )
        if len(spans) >= 2:
            lines = [_offset_to_line(cur, s) for s, _e in spans]
            return None, EnvelopeError(
                "E_SEARCH_MULTI",
                path,
                f"SEARCH text matches {len(spans)} times in {path}",
                detail=f"lines={','.join(str(n) for n in lines)}\nSEARCH:\n{search}",
            )
        start_off, end_off = spans[0]
        cur = cur[:start_off] + replace + cur[end_off:]
    return cur, None


def _git_diff(work: Path) -> str:
    """Diff all changes vs HEAD (staged + unstaged + new files after add -A)."""
    _git(work, "add", "-A", check=False)
    r = _git(
        work,
        "diff",
        "--cached",
        "--no-color",
        "--no-ext-diff",
        "--full-index",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        "--no-renames",
        check=False,
    )
    return r.stdout


def _git_apply_check(work: Path, patch_text: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            "apply",
            "--check",
            "--whitespace=nowarn",
        ],
        cwd=str(work),
        input=patch_text,
        env=_hermetic_env(),
        capture_output=True,
        text=True,
        check=False,
    )


def synthesize(
    *,
    target_repo: Path,
    sprint_dir: Path,
    base_sha: str,
    solution_key_sha256: str | None,
    file_blocks: list[FileBlock],
    patch_blocks: list[PatchBlock],
    staging: Path,
) -> list[EnvelopeError]:
    """Write FILE bodies and synthesize PATCH outs into staging. Return errors (0 or 1)."""
    errors: list[EnvelopeError] = []

    # Write non-patch FILE blocks (and raw .patch FILE content) first
    patch_file_paths = {
        "solution_key.patch",
    }
    for fb in file_blocks:
        dest = staging / fb.path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(fb.body.encode("utf-8", errors="surrogateescape"))
        mode = 0o755 if fb.mode_exec else 0o644
        # Executable heuristics applied later in unpack; honor mode_exec here
        if fb.path.endswith(".sh") and (
            fb.path.endswith("probe.sh")
            or "/proofs/" in fb.path
            or fb.path.startswith("oracle-draft/proofs/")
        ):
            mode = 0o755
        os.chmod(dest, mode)

    # Verify FILE-supplied unified diffs
    for fb in file_blocks:
        is_key = fb.path == "solution_key.patch"
        is_mutant = fb.path.startswith("oracle-draft/mutants/") and fb.path.endswith(
            ".patch"
        )
        if not (is_key or is_mutant):
            continue
        work = None
        try:
            work = _clone_at(target_repo, base_sha)
            if is_mutant:
                if not solution_key_sha256:
                    errors.append(
                        EnvelopeError(
                            "E_PATCH_APPLY",
                            fb.path,
                            "missing solution_key_sha256 for mutant baseline",
                            detail="no solution_key_sha256",
                        )
                    )
                    return errors[:1]
                key = _find_solution_key(sprint_dir, solution_key_sha256)
                if key is None:
                    errors.append(
                        EnvelopeError(
                            "E_PATCH_APPLY",
                            fb.path,
                            "solution_key matching sha256 not found",
                            detail=solution_key_sha256,
                        )
                    )
                    return errors[:1]
                r = _git(work, "apply", str(key), check=False)
                if r.returncode != 0:
                    errors.append(
                        EnvelopeError(
                            "E_PATCH_APPLY",
                            fb.path,
                            "failed to apply solution_key baseline",
                            detail=r.stderr,
                        )
                    )
                    return errors[:1]
                _git(work, "add", "-A", check=False)
                _git(
                    work,
                    "commit",
                    "--quiet",
                    "--allow-empty",
                    "-m",
                    "solution_key baseline",
                    check=False,
                )
            check = _git_apply_check(work, fb.body)
            if check.returncode != 0:
                errors.append(
                    EnvelopeError(
                        "E_PATCH_APPLY",
                        fb.path,
                        "git apply --check failed for FILE patch",
                        detail=(check.stderr or check.stdout or "apply --check failed"),
                    )
                )
                return errors[:1]
        finally:
            if work is not None:
                shutil.rmtree(work, ignore_errors=True)

    # Group PATCH blocks by out
    by_out: dict[str, list[PatchBlock]] = {}
    for pb in patch_blocks:
        by_out.setdefault(pb.out, []).append(pb)

    for out, group in by_out.items():
        is_mutant = out.startswith("oracle-draft/mutants/") and out.endswith(".patch")
        is_key = out == "solution_key.patch"
        work = None
        verify = None
        try:
            work = _clone_at(target_repo, base_sha)
            if is_mutant:
                if not solution_key_sha256:
                    return [
                        EnvelopeError(
                            "E_PATCH_APPLY",
                            out,
                            "missing solution_key_sha256",
                            detail="no solution_key_sha256",
                        )
                    ]
                key = _find_solution_key(sprint_dir, solution_key_sha256)
                if key is None:
                    return [
                        EnvelopeError(
                            "E_PATCH_APPLY",
                            out,
                            "solution_key matching sha256 not found",
                            detail=solution_key_sha256,
                        )
                    ]
                r = _git(work, "apply", str(key), check=False)
                if r.returncode != 0:
                    return [
                        EnvelopeError(
                            "E_PATCH_APPLY",
                            out,
                            "failed to apply solution_key baseline",
                            detail=r.stderr,
                        )
                    ]
                # Commit solution_key so subsequent git diff is mutant-only
                _git(work, "add", "-A", check=False)
                _git(
                    work,
                    "commit",
                    "--quiet",
                    "--allow-empty",
                    "-m",
                    "solution_key baseline",
                    check=False,
                )

            for pb in group:
                sym = _check_symlink_segments(work, pb.file)
                if sym:
                    return [sym]
                target = work / pb.file
                # Walk existing parents for symlinks even if leaf missing
                parent_rel = str(Path(pb.file).parent)
                if parent_rel not in (".", ""):
                    cur = work
                    for seg in parent_rel.split("/"):
                        cur = cur / seg
                        if not cur.exists() and not cur.is_symlink():
                            break
                        st = os.lstat(cur)
                        if stat.S_ISLNK(st.st_mode):
                            return [
                                EnvelopeError(
                                    "E_PATH",
                                    pb.file,
                                    f"symlink in path at {seg!r}",
                                    detail=f"symlink:{pb.file}",
                                )
                            ]

                if pb.new:
                    if target.exists() or target.is_symlink():
                        # Distinguish symlink exists
                        if target.is_symlink():
                            return [
                                EnvelopeError(
                                    "E_PATH",
                                    pb.file,
                                    "target is a symlink",
                                    detail=f"symlink:{pb.file}",
                                )
                            ]
                        return [
                            EnvelopeError(
                                "E_EXISTS",
                                pb.file,
                                f"file already exists: {pb.file}",
                            )
                        ]
                    # If hunks with non-empty SEARCH → E_PATCH_APPLY
                    if pb.hunks and any(h.search for h in pb.hunks):
                        return [
                            EnvelopeError(
                                "E_PATCH_APPLY",
                                pb.file,
                                "new=true with non-empty SEARCH",
                                detail="non-empty SEARCH on new file",
                            )
                        ]
                    if pb.hunks:
                        content = pb.hunks[0].replace
                        if content and not content.endswith("\n"):
                            content = content + "\n"
                    else:
                        content = pb.body
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(content, encoding="utf-8")
                else:
                    if target.is_symlink():
                        return [
                            EnvelopeError(
                                "E_PATH",
                                pb.file,
                                "target is a symlink",
                                detail=f"symlink:{pb.file}",
                            )
                        ]
                    if not target.is_file():
                        return [
                            EnvelopeError(
                                "E_PATH",
                                pb.file,
                                f"target file missing: {pb.file}",
                            )
                        ]
                    text = target.read_text(encoding="utf-8")
                    hunk_pairs = [(h.search, h.replace) for h in pb.hunks]
                    if not hunk_pairs:
                        return [
                            EnvelopeError(
                                "E_PATCH_APPLY",
                                pb.file,
                                "no hunks in PATCH block",
                                detail="empty hunks",
                            )
                        ]
                    new_text, err = _apply_hunks_to_text(
                        text, hunk_pairs, path=pb.file
                    )
                    if err:
                        return [err]
                    assert new_text is not None
                    target.write_text(new_text, encoding="utf-8")

            diff = _git_diff(work)
            if not diff.strip():
                return [
                    EnvelopeError(
                        "E_PATCH_APPLY",
                        out,
                        "synthesized diff is empty",
                        detail="empty diff",
                    )
                ]
            # Verify on fresh baseline
            verify = _clone_at(target_repo, base_sha)
            if is_mutant and solution_key_sha256:
                key = _find_solution_key(sprint_dir, solution_key_sha256)
                assert key is not None
                _git(verify, "apply", str(key), check=True)
                _git(verify, "add", "-A", check=False)
                _git(
                    verify,
                    "commit",
                    "--quiet",
                    "--allow-empty",
                    "-m",
                    "solution_key baseline",
                    check=False,
                )
            check = _git_apply_check(verify, diff)
            if check.returncode != 0:
                return [
                    EnvelopeError(
                        "E_PATCH_APPLY",
                        out,
                        "synthesized diff failed git apply --check",
                        detail=(check.stderr or check.stdout or "apply --check failed"),
                    )
                ]
            dest = staging / out
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(diff, encoding="utf-8")
            os.chmod(dest, 0o644)
        finally:
            if work is not None:
                shutil.rmtree(work, ignore_errors=True)
            if verify is not None:
                shutil.rmtree(verify, ignore_errors=True)

    return errors
