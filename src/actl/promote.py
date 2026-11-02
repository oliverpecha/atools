"""Role promotion into records/ (S2-R9, D-43)."""
from __future__ import annotations

import json
import os
import shutil
import stat
import tomllib
from pathlib import Path
from typing import Any

from actl.hashing import file_sha256, manifest_sha256
from actl.ids import format_artifact_filename
from actl.layout import Layout
from actl.seq import read_state, reserve, state_lock, update_state
from actl.sprint import load_sprint_toml
from actl.turns import is_valid_proposal_filename

FROZEN_FIELDS = frozenset(
    {"sprint_tag", "base_sha", "repo", "spec_source", "repo_test_cmd"}
)


def _toml_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def _dump_toml_value(v: Any, indent: int = 0) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int) and not isinstance(v, bool):
        return str(v)
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, str):
        return f'"{_toml_escape(v)}"'
    if isinstance(v, list):
        items = ", ".join(_dump_toml_value(x) for x in v)
        return f"[{items}]"
    if isinstance(v, dict):
        raise TypeError("nested dict must be table")
    raise TypeError(f"unsupported TOML value: {type(v)!r}")


def _write_sprint_toml(path: Path, data: dict[str, Any]) -> None:
    """Serialize sprint.toml preserving common top-level + table layout."""
    order = [
        "sprint_tag",
        "base_sha",
        "repo",
        "status",
        "spec_source",
        "after",
        "live_run",
        "approval_live_run",
        "solution_key_exposure",
        "owner_review_triggers",
        "min_attempts_before_block",
        "max_epochs",
        "repo_test_cmd",
    ]
    lines: list[str] = []
    seen: set[str] = set()
    for key in order:
        if key not in data:
            continue
        seen.add(key)
        val = data[key]
        if isinstance(val, dict):
            continue
        lines.append(f"{key} = {_dump_toml_value(val)}")
    for key, val in data.items():
        if key in seen or isinstance(val, dict):
            continue
        lines.append(f"{key} = {_dump_toml_value(val)}")
    lines.append("")
    if "max_attempts" in data and isinstance(data["max_attempts"], dict):
        lines.append("[max_attempts]")
        for k, v in data["max_attempts"].items():
            lines.append(f"{k} = {_dump_toml_value(v)}")
        lines.append("")
    hc = data.get("hard_cap")
    if isinstance(hc, dict):
        for section, body in hc.items():
            if not isinstance(body, dict):
                continue
            lines.append(f"[hard_cap.{section}]")
            for k, v in body.items():
                lines.append(f"{k} = {_dump_toml_value(v)}")
            lines.append("")
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def _find_meta(
    sprint_dir: Path, kind: str, parent: str | None, sha: str
) -> dict[str, Any] | None:
    patterns = {
        "spec": "spec-*.md.meta.json",
        "solution_key": "solution_key-*.patch.meta.json",
        "oracle-draft": "oracle-draft-*.meta.json",
    }
    pat = patterns.get(kind)
    if not pat:
        return None
    for meta_path in sorted(sprint_dir.glob(pat)):
        try:
            doc = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if (
            doc.get("kind") == kind
            and doc.get("parent") == parent
            and doc.get("sha256") == sha
        ):
            return doc
    return None


def _write_meta(path: Path, kind: str, seq: int, parent: str | None, sha: str) -> None:
    doc = {"kind": kind, "seq": seq, "parent": parent, "sha256": sha}
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _stage_file(src: Path, dst: Path, mode: int) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() or dst.is_symlink():
        dst.unlink()
    shutil.copy2(src, dst)
    os.chmod(dst, mode)


def _copy_tree_modes(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, symlinks=False)
    for dirpath, _dns, fns in os.walk(dst):
        for fn in fns:
            full = Path(dirpath) / fn
            rel = full.relative_to(dst).as_posix()
            if rel == "probe.sh" or (
                rel.startswith("proofs/") and rel.endswith(".sh")
            ):
                os.chmod(full, 0o550)
            else:
                os.chmod(full, 0o440)


def _merge_proposal(layout: Layout, tag: str, outbox: Path) -> None:
    proposal_path: Path | None = None
    for name in ("sprint-proposal.toml", "sprint.toml"):
        p = outbox / name
        if p.is_file() and is_valid_proposal_filename(name):
            proposal_path = p
            break
    if proposal_path is None:
        return
    try:
        proposal = tomllib.loads(proposal_path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"Invalid sprint proposal TOML: {e}") from e
    current = load_sprint_toml(layout, tag)
    merged = dict(current)
    for k, v in proposal.items():
        if k in FROZEN_FIELDS:
            continue
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            nested = dict(merged[k])
            nested.update(v)
            merged[k] = nested
        else:
            merged[k] = v
    # Always restore frozen identity fields from the pre-merge record.
    for k in FROZEN_FIELDS:
        if k in current:
            merged[k] = current[k]
    _write_sprint_toml(layout.sprint_toml(tag), merged)


def _promote_architect(layout: Layout, tag: str) -> dict[str, Any]:
    outbox = layout.outbox(tag, "architect")
    if not outbox.is_dir():
        raise ValueError(f"Architect outbox missing for {tag}")
    sprint_dir = layout.sprint_dir(tag)
    promoted: list[dict[str, Any]] = []

    with state_lock(layout, tag):
        state = read_state(layout, tag)
        active_spec = state.get("active_spec")
        active_key = state.get("active_solution_key")
        active_draft = state.get("active_oracle_draft")

        spec_src = outbox / "spec-draft.md"
        if spec_src.is_file():
            sha = file_sha256(spec_src)
            existing = _find_meta(sprint_dir, "spec", None, sha)
            if existing:
                seq = int(existing["seq"])
                reused = True
            else:
                seq = reserve(layout, tag, "spec")
                name = format_artifact_filename("spec", seq)
                dest = sprint_dir / name
                shutil.copy2(spec_src, dest)
                os.chmod(dest, 0o440)
                _write_meta(sprint_dir / f"{name}.meta.json", "spec", seq, None, sha)
                reused = False
            active_spec = format_artifact_filename("spec", seq)
            promoted.append(
                {
                    "kind": "spec",
                    "id": active_spec,
                    "seq": seq,
                    "sha256": sha,
                    "reused": reused,
                }
            )

        key_src = outbox / "solution_key.patch"
        if key_src.is_file():
            if active_spec is None:
                raise ValueError("Cannot promote solution_key without active_spec")
            sha = file_sha256(key_src)
            existing = _find_meta(sprint_dir, "solution_key", active_spec, sha)
            if existing:
                seq = int(existing["seq"])
                reused = True
            else:
                seq = reserve(layout, tag, "solution_key")
                name = format_artifact_filename("solution_key", seq)
                dest = sprint_dir / name
                shutil.copy2(key_src, dest)
                os.chmod(dest, 0o440)
                _write_meta(
                    sprint_dir / f"{name}.meta.json",
                    "solution_key",
                    seq,
                    active_spec,
                    sha,
                )
                reused = False
            active_key = format_artifact_filename("solution_key", seq)
            promoted.append(
                {
                    "kind": "solution_key",
                    "id": active_key,
                    "seq": seq,
                    "sha256": sha,
                    "reused": reused,
                }
            )

        _merge_proposal(layout, tag, outbox)

        updates: dict[str, Any] = {
            "active_spec": active_spec,
            "active_solution_key": active_key,
            "active_oracle_draft": active_draft,
        }
        state = update_state(layout, tag, updates)

        inbox = layout.inbox(tag, "challenger")
        inbox.mkdir(parents=True, exist_ok=True)
        if active_spec:
            _stage_file(sprint_dir / active_spec, inbox / active_spec, 0o440)
        if active_key:
            _stage_file(sprint_dir / active_key, inbox / active_key, 0o440)
        staged_to = str(inbox)

    return {
        "sprint_tag": tag,
        "role": "architect",
        "promoted": promoted,
        "staged_to": staged_to,
        "active_spec": state.get("active_spec"),
        "active_solution_key": state.get("active_solution_key"),
        "active_oracle_draft": state.get("active_oracle_draft"),
    }


def _promote_challenger(layout: Layout, tag: str) -> dict[str, Any]:
    outbox = layout.outbox(tag, "challenger")
    draft_src = outbox / "oracle-draft"
    if not draft_src.is_dir():
        raise ValueError(f"Challenger outbox missing oracle-draft/ for {tag}")
    sprint_dir = layout.sprint_dir(tag)
    promoted: list[dict[str, Any]] = []

    with state_lock(layout, tag):
        state = read_state(layout, tag)
        active_spec = state.get("active_spec")
        if active_spec is None:
            raise ValueError("Cannot promote oracle-draft without active_spec")
        sha = manifest_sha256(draft_src)
        existing = _find_meta(sprint_dir, "oracle-draft", active_spec, sha)
        if existing:
            seq = int(existing["seq"])
            reused = True
            dest_name = format_artifact_filename("oracle-draft", seq)
            dest = sprint_dir / dest_name
        else:
            seq = reserve(layout, tag, "oracle-draft")
            dest_name = format_artifact_filename("oracle-draft", seq)
            dest = sprint_dir / dest_name
            _copy_tree_modes(draft_src, dest)
            _write_meta(
                sprint_dir / f"{dest_name}.meta.json",
                "oracle-draft",
                seq,
                active_spec,
                sha,
            )
            reused = False
            # Ensure modes even if copytree preserved umask oddly
            for dirpath, _dns, fns in os.walk(dest):
                for fn in fns:
                    full = Path(dirpath) / fn
                    rel = full.relative_to(dest).as_posix()
                    if rel == "probe.sh" or (
                        rel.startswith("proofs/") and rel.endswith(".sh")
                    ):
                        os.chmod(full, 0o550)
                    else:
                        st = os.lstat(full)
                        if stat.S_ISREG(st.st_mode):
                            os.chmod(full, 0o440)

        active_draft = dest_name
        promoted.append(
            {
                "kind": "oracle-draft",
                "id": active_draft,
                "seq": seq,
                "sha256": sha,
                "reused": reused,
            }
        )
        state = update_state(
            layout,
            tag,
            {
                "active_oracle_draft": active_draft,
            },
        )
        staged_to = str(dest)

    return {
        "sprint_tag": tag,
        "role": "challenger",
        "promoted": promoted,
        "staged_to": staged_to,
        "active_spec": state.get("active_spec"),
        "active_solution_key": state.get("active_solution_key"),
        "active_oracle_draft": state.get("active_oracle_draft"),
    }


def promote_role(layout: Layout, tag: str, role: str) -> dict[str, Any]:
    if role == "architect":
        return _promote_architect(layout, tag)
    if role == "challenger":
        return _promote_challenger(layout, tag)
    raise ValueError(f"Invalid promote role: {role!r}")
