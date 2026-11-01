"""actl replay — pure scratch re-evaluation (S2-R8)."""
from __future__ import annotations

import json
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

from actl.errors import UsageError
from actl.ids import validate_sprint_tag
from actl.layout import Layout
from actl.turns import resolve_turn
from actl.unpack import evaluate_parts


def resolve_replay_sprint(layout: Layout, tag: str | None) -> str:
    """A-3 / S2-R8.2: auto-select sole sprint under sprints/{repo}/."""
    if tag is not None:
        if not validate_sprint_tag(tag):
            raise UsageError(f"Invalid sprint tag: {tag!r}")
        return tag
    base = layout.root / "sprints" / layout.repo
    if not base.is_dir():
        raise UsageError("No sprints found; pass --sprint TAG")
    tags = sorted(
        p.name
        for p in base.iterdir()
        if p.is_dir() and validate_sprint_tag(p.name)
    )
    if len(tags) == 1:
        return tags[0]
    if not tags:
        raise UsageError("No sprints found; pass --sprint TAG")
    raise UsageError(
        f"Multiple sprints found ({len(tags)}); pass --sprint TAG"
    )


def _fold_turn_parts(turn_dir: Path) -> list[bytes]:
    parts: list[bytes] = []
    resp = turn_dir / "response.txt"
    if resp.is_file():
        parts.append(resp.read_bytes())
    amends: list[tuple[int, Path]] = []
    for p in turn_dir.glob("amend-*.txt"):
        m = re.fullmatch(r"amend-([1-9][0-9]*)\.txt", p.name)
        if m:
            amends.append((int(m.group(1)), p))
    for _k, p in sorted(amends):
        parts.append(p.read_bytes())
    if not parts:
        raise UsageError(f"No response.txt/amends in {turn_dir}")
    return parts


def _cmp_errors(
    stored: list[dict[str, Any]], replayed: list[dict[str, Any]]
) -> list[str]:
    diffs: list[str] = []
    s = [(e.get("code"), e.get("path")) for e in stored]
    r = [(e.get("code"), e.get("path")) for e in replayed]
    if s != r:
        diffs.append(f"errors: stored={s!r} replayed={r!r}")
    return diffs


def _cmp_outputs(
    stored: list[dict[str, Any]], replayed: list[dict[str, Any]]
) -> list[str]:
    def key(o: dict[str, Any]) -> tuple[str, str, bool]:
        return (
            str(o.get("path", "")),
            str(o.get("sha256", "")),
            bool(o.get("executable", False)),
        )

    s = sorted(key(o) for o in stored)
    r = sorted(key(o) for o in replayed)
    diffs: list[str] = []
    if s != r:
        diffs.append(f"outputs: stored={s!r} replayed={r!r}")
    return diffs


def replay_turn(
    layout: Layout, turn_id: str, tag: str | None = None
) -> dict[str, Any]:
    resolved_tag = resolve_replay_sprint(layout, tag)
    try:
        turn_dir = resolve_turn(layout, resolved_tag, turn_id)
    except FileNotFoundError as e:
        raise UsageError(str(e)) from e
    except ValueError as e:
        raise UsageError(str(e)) from e

    unpack_path = turn_dir / "unpack.json"
    if not unpack_path.is_file():
        raise UsageError(f"unpack.json missing for {turn_id}")
    stored = json.loads(unpack_path.read_text(encoding="utf-8"))

    bundle_meta = json.loads((turn_dir / "bundle.json").read_text(encoding="utf-8"))
    purpose = str(bundle_meta["purpose"])
    expected_prefix = str(bundle_meta["bundle_sha256"])[:8]
    base_sha = str(bundle_meta["base_sha"])
    solution_key_sha256 = bundle_meta.get("solution_key_sha256")
    parts = _fold_turn_parts(turn_dir)

    scratch = Path(tempfile.mkdtemp(prefix="actl-replay-", dir="/tmp"))
    staging = scratch / "staging"
    try:
        result = evaluate_parts(
            layout,
            resolved_tag,
            purpose,
            expected_prefix=expected_prefix,
            base_sha=base_sha,
            solution_key_sha256=solution_key_sha256,
            parts=parts,
            staging=staging,
        )
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

    diffs: list[str] = []
    stored_ok = bool(stored.get("ok"))
    replayed_ok = bool(result["ok"])
    if stored_ok != replayed_ok:
        diffs.append(f"ok: stored={stored_ok} replayed={replayed_ok}")
    diffs.extend(_cmp_errors(list(stored.get("errors") or []), list(result["errors"])))
    diffs.extend(
        _cmp_outputs(list(stored.get("outputs") or []), list(result["outputs"]))
    )
    match = len(diffs) == 0
    return {
        "turn_id": turn_id,
        "match": match,
        "stored_ok": stored_ok,
        "replayed_ok": replayed_ok,
        "diffs": diffs,
    }
