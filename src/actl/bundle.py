"""actl bundle assembly (S2-R2, S2-R1.5)."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from actl.errors import UsageError
from actl.hashing import file_sha256
from actl.layout import Layout
from actl.seq import read_state
from actl.sprint import load_sprint_toml
from actl.turns import allocate_turn

PURPOSE_ROLE = {
    "architect-intake": "architect",
    "challenger": "challenger",
    "architect-review": "architect",
}

REPO_ROOT = Path(__file__).resolve().parents[2]
PROMPTS_DIR = REPO_ROOT / "prompts"
DEFAULT_MAX_CHARS = 200000

_GIT_ENV = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
}


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.update(_GIT_ENV)
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
    )


def _role_for_purpose(purpose: str) -> str:
    if purpose == "curator":
        raise UsageError("actl bundle curator is Stage 5; not available yet")
    if purpose not in PURPOSE_ROLE:
        raise UsageError(f"Unknown bundle purpose: {purpose!r}")
    return PURPOSE_ROLE[purpose]


def _load_prompt(purpose: str) -> str:
    path = PROMPTS_DIR / f"{purpose}.md"
    if not path.is_file():
        raise UsageError(f"Missing prompt file: {path}")
    return path.read_text(encoding="utf-8")


def _load_contract() -> str:
    path = PROMPTS_DIR / "_output_contract.md"
    if not path.is_file():
        raise UsageError(f"Missing output contract: {path}")
    return path.read_text(encoding="utf-8")


def _repo_map(target: Path, base_sha: str) -> tuple[str, list[tuple[str, int]]]:
    r = _git(target, "ls-tree", "-r", "-l", base_sha)
    if r.returncode != 0:
        raise UsageError(f"git ls-tree failed at {base_sha}: {r.stderr.strip()}")
    lines_out: list[str] = ["# Target repo map (git ls-tree -r -l at base_sha)", f"# base_sha={base_sha}"]
    sizes: list[tuple[str, int]] = []
    for line in r.stdout.splitlines():
        # mode type object size\tpath
        if "\t" not in line:
            continue
        meta, path = line.split("\t", 1)
        parts = meta.split()
        if len(parts) < 4:
            continue
        try:
            size = int(parts[3])
        except ValueError:
            continue
        lines_out.append(f"{path}\t{size}")
        sizes.append((path, size))
    return "\n".join(lines_out) + "\n", sizes


def _resolve_include(layout: Layout, base_sha: str, rel: str) -> tuple[str, bytes]:
    """Return (normalized_relpath, bytes) or raise UsageError."""
    if not isinstance(rel, str) or not rel or "\x00" in rel:
        raise UsageError(f"Invalid --include path: {rel!r}")
    norm = rel.replace("\\", "/").lstrip("./")
    if norm.startswith("/") or ".." in Path(norm).parts:
        raise UsageError(f"--include path escapes target_repo: {rel}")
    if norm == "records" or norm.startswith("records/"):
        raise UsageError(f"--include refuses records/ path: {rel}")

    target = layout.target_repo
    candidate = (target / norm)
    # Symlink / containment: resolve and require under target_repo
    try:
        resolved = candidate.resolve()
    except OSError as e:
        raise UsageError(f"--include path unreadable: {rel}: {e}") from e
    if not resolved.is_relative_to(target.resolve()):
        raise UsageError(f"--include path escapes target_repo: {rel}")
    # Also refuse if any path component is records after resolve into layout.records
    try:
        if resolved.is_relative_to(layout.records.resolve()):
            raise UsageError(f"--include refuses records/ path: {rel}")
    except (OSError, ValueError):
        pass

    r = _git(target, "cat-file", "-e", f"{base_sha}:{norm}")
    if r.returncode != 0:
        raise UsageError(f"--include path missing at base_sha: {rel}")
    show = _git(target, "show", f"{base_sha}:{norm}")
    if show.returncode != 0:
        raise UsageError(f"--include path missing at base_sha: {rel}")
    return norm, show.stdout.encode("utf-8", errors="surrogateescape")


def _file_section(path: str, data: bytes) -> str:
    digest = hashlib.sha256(data).hexdigest().lower()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("utf-8", errors="replace")
    return (
        f"## FILE {path}\n"
        f"sha256: {digest}\n"
        f"bytes: {len(data)}\n"
        f"```\n{text}```\n"
    )


def _header(files: list[dict[str, Any]], repo_map: str) -> str:
    lines = ["# Bundle header — included files", "path\tsha256\tbytes"]
    for f in files:
        lines.append(f"{f['path']}\t{f['sha256']}\t{f['bytes']}")
    lines.append("")
    lines.append(repo_map.rstrip("\n"))
    lines.append("")
    return "\n".join(lines) + "\n"


def _read_sprint_file(layout: Layout, tag: str, name: str | None) -> bytes | None:
    if not name:
        return None
    p = layout.sprint_dir(tag) / name
    if p.is_file():
        return p.read_bytes()
    return None


def _purpose_context(
    layout: Layout,
    tag: str,
    purpose: str,
    state: dict[str, Any],
    sprint: dict[str, Any],
    include_bodies: list[tuple[str, bytes]],
) -> tuple[str, list[dict[str, Any]]]:
    """Return (text, files_meta) for purpose-specific dynamic sections."""
    chunks: list[str] = []
    files_meta: list[dict[str, Any]] = []

    def _add(label: str, path: str, data: bytes) -> None:
        digest = hashlib.sha256(data).hexdigest().lower()
        files_meta.append({"path": path, "sha256": digest, "bytes": len(data)})
        chunks.append(f"# Context: {label}\n")
        chunks.append(_file_section(path, data))

    sdir = layout.sprint_dir(tag)

    if purpose == "architect-intake":
        active_spec = state.get("active_spec")
        if active_spec:
            data = _read_sprint_file(layout, tag, active_spec)
            if data is not None:
                _add("imported active_spec", active_spec, data)
        for rel, data in include_bodies:
            _add(f"--include {rel}", rel, data)

    elif purpose == "challenger":
        # static-ish purpose context after prompt+contract+header: spec + key
        active_spec = state.get("active_spec")
        if active_spec:
            data = _read_sprint_file(layout, tag, active_spec)
            if data is not None:
                _add("active_spec", active_spec, data)
        exposure = sprint.get("solution_key_exposure", "full")
        active_key = state.get("active_solution_key")
        if exposure == "full" and active_key:
            data = _read_sprint_file(layout, tag, active_key)
            if data is not None:
                _add("active_solution_key", active_key, data)
        # dynamic: qualification, oracle-decision feedback, prior draft
        quals = sorted(sdir.glob("qualification-*.json"))
        if quals:
            q = quals[-1]
            _add("qualification", q.name, q.read_bytes())
        decision = layout.outbox(tag, "architect") / "oracle-decision.json"
        if decision.is_file():
            _add("oracle-decision feedback", "oracle-decision.json", decision.read_bytes())
        draft_name = state.get("active_oracle_draft")
        if draft_name:
            draft = sdir / draft_name
            if draft.is_dir():
                summary = [f"# Prior oracle-draft summary: {draft_name}"]
                for dirpath, _dns, fns in os.walk(draft):
                    for fn in sorted(fns):
                        full = Path(dirpath) / fn
                        rel = full.relative_to(draft).as_posix()
                        summary.append(f"{rel}\t{full.stat().st_size}")
                text = "\n".join(summary) + "\n"
                _add("prior oracle-draft", f"{draft_name}/SUMMARY.txt", text.encode("utf-8"))

    elif purpose == "architect-review":
        critique = (
            layout.outbox(tag, "challenger") / "oracle-draft" / "oracle-critique.md"
        )
        if not critique.is_file():
            draft_name = state.get("active_oracle_draft")
            if draft_name:
                critique = sdir / draft_name / "oracle-critique.md"
        if critique.is_file():
            _add("oracle-critique", "oracle-critique.md", critique.read_bytes())
        quals = sorted(sdir.glob("qualification-*.json"))
        if quals:
            q = quals[-1]
            _add("qualification", q.name, q.read_bytes())
        draft_name = state.get("active_oracle_draft")
        if draft_name:
            draft = sdir / draft_name
            if draft.is_dir():
                summary_lines = [f"# Oracle-draft summary: {draft_name}"]
                for dirpath, _dns, fns in os.walk(draft):
                    for fn in sorted(fns):
                        full = Path(dirpath) / fn
                        rel = full.relative_to(draft).as_posix()
                        summary_lines.append(f"{rel}\t{full.stat().st_size}")
                text = "\n".join(summary_lines) + "\n"
                _add(
                    "oracle-draft summary",
                    f"{draft_name}/SUMMARY.txt",
                    text.encode("utf-8"),
                )

    return "".join(chunks), files_meta


def _largest_table(sizes: list[tuple[str, int]], limit: int = 20) -> str:
    rows = sorted(sizes, key=lambda x: (-x[1], x[0]))[:limit]
    lines = ["path\tbytes", "----\t-----"]
    for path, n in rows:
        lines.append(f"{path}\t{n}")
    return "\n".join(lines) + "\n"


def _write_osc52(text: str) -> None:
    payload = base64.b64encode(text.encode("utf-8")).decode("ascii")
    seq = f"\x1b]52;c;{payload}\x07"
    if sys.stderr is sys.__stderr__:
        try:
            with open("/dev/tty", "w", encoding="utf-8") as tty:
                tty.write(seq)
                tty.flush()
                return
        except OSError:
            pass
    sys.stderr.write(seq)
    sys.stderr.flush()


def _clip_copy(text: str) -> None:
    for cmd in ("wl-copy", "xclip", "pbcopy"):
        bin_path = shutil.which(cmd)
        if not bin_path:
            continue
        args = [bin_path]
        if cmd == "xclip":
            args = [bin_path, "-selection", "clipboard"]
        try:
            subprocess.run(
                args,
                input=text.encode("utf-8"),
                check=True,
                capture_output=True,
            )
            return
        except (OSError, subprocess.CalledProcessError):
            continue


def _courier_drawer(
    layout: Layout,
    tag: str,
    role: str,
    n: int,
    purpose: str,
    bundle_text: str,
) -> Path | None:
    courier = os.environ.get("ACTL_COURIER_DIR", "").strip()
    if not courier:
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%MZ")
    name = f"{stamp}__{layout.repo}__{tag}__{role}-{n}__{purpose}"
    drawer = Path(courier) / name
    drawer.mkdir(parents=True, exist_ok=False)
    (drawer / "bundle.txt").write_text(bundle_text, encoding="utf-8")
    return drawer


def bundle_turn(
    layout: Layout,
    tag: str,
    purpose: str,
    *,
    includes: list[str] | None = None,
    max_chars: int = DEFAULT_MAX_CHARS,
    model: str | None = None,
) -> dict[str, Any]:
    """Assemble and persist a persona bundle. Returns CLI --json document."""
    role = _role_for_purpose(purpose)
    sprint = load_sprint_toml(layout, tag)
    state = read_state(layout, tag)
    base_sha = str(sprint["base_sha"])
    model_hint = model if model else "unknown"

    include_bodies: list[tuple[str, bytes]] = []
    for rel in includes or []:
        include_bodies.append(_resolve_include(layout, base_sha, rel))

    prompt = _load_prompt(purpose)
    contract = _load_contract()
    static = prompt.rstrip() + "\n\n" + contract.rstrip() + "\n\n"

    repo_map_text, repo_sizes = _repo_map(layout.target_repo, base_sha)
    # Placeholder header rebuilt after we know include file digests
    ctx_text, ctx_files = _purpose_context(
        layout, tag, purpose, state, sprint, include_bodies
    )

    # files listed in header = context files (includes + purpose artifacts)
    files_meta = list(ctx_files)
    header = _header(files_meta, repo_map_text)

    body = static + header + ctx_text
    # Character ceiling on body (content before sentinel)
    if len(body) > max_chars:
        sizes = list(repo_sizes)
        for f in files_meta:
            sizes.append((f["path"], int(f["bytes"])))
        table = _largest_table(sizes)
        raise UsageError(
            f"bundle exceeds --max-chars={max_chars} (got {len(body)} chars)\n"
            f"Largest files:\n{table}"
        )

    bundle_sha256 = hashlib.sha256(body.encode("utf-8")).hexdigest().lower()
    sentinel = f'<<<END_RESPONSE bundle="{bundle_sha256[:8]}">>>'
    bundle_text = body + sentinel + "\n"

    n, turn_dir = allocate_turn(layout, tag, role)
    turn_id = f"{role}-{n}"
    bundle_path = turn_dir / "bundle.txt"
    bundle_path.write_text(bundle_text, encoding="utf-8")

    active_key = state.get("active_solution_key")
    sol_sha: str | None = None
    if active_key:
        key_path = layout.sprint_dir(tag) / active_key
        if key_path.is_file():
            sol_sha = file_sha256(key_path)

    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    meta = {
        "turn_id": turn_id,
        "role": role,
        "purpose": purpose,
        "base_sha": base_sha,
        "solution_key_sha256": sol_sha,
        "files": files_meta,
        "bundle_sha256": bundle_sha256,
        "created": created,
        "model_hint": model_hint,
    }
    (turn_dir / "bundle.json").write_text(
        json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    _courier_drawer(layout, tag, role, n, purpose, bundle_text)

    return {
        "turn_id": turn_id,
        "role": role,
        "purpose": purpose,
        "turn_dir": str(turn_dir),
        "bundle_path": str(bundle_path),
        "bundle_sha256": bundle_sha256,
        "sentinel": sentinel,
        "chars": len(bundle_text),
        "files": files_meta,
        "model_hint": model_hint,
        "bundle_text": bundle_text,
    }


def emit_helpers(
    bundle_text: str,
    *,
    osc52: bool = False,
    clip: bool = False,
) -> None:
    if osc52:
        _write_osc52(bundle_text)
    if clip:
        _clip_copy(bundle_text)
