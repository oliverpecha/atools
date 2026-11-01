"""Turn ledger allocation and courier helpers (S2-R1)."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from actl import seq
from actl.ids import validate_sprint_tag

if TYPE_CHECKING:
    from actl.layout import Layout

VALID_ROLES = ("architect", "challenger", "curator")
_TURN_ID_RE = re.compile(r"^(architect|challenger|curator)-([1-9][0-9]*)\Z")
_PROPOSAL_NAMES = frozenset({"sprint-proposal.toml", "sprint.toml"})


def _check_role(role: str) -> str:
    if role not in VALID_ROLES:
        raise ValueError(f"Unknown turn role: {role!r}")
    return role


def _check_tag(tag: str) -> str:
    if not isinstance(tag, str) or not validate_sprint_tag(tag):
        raise ValueError(f"Invalid sprint tag: {tag!r}")
    return tag


def _existing_ns(turns_dir: Path, role: str) -> list[int]:
    nums: list[int] = []
    if not turns_dir.is_dir():
        return nums
    prefix = f"{role}-"
    for entry in turns_dir.iterdir():
        name = entry.name
        if not name.startswith(prefix):
            continue
        rest = name[len(prefix) :]
        if re.fullmatch(r"[1-9][0-9]*", rest) and entry.is_dir():
            nums.append(int(rest))
    return nums


def allocate_turn(layout: Layout, tag: str, role: str) -> tuple[int, Path]:
    """Allocate the next turn directory under state_lock (S2-R1.2)."""
    _check_role(role)
    _check_tag(tag)
    with seq.state_lock(layout, tag):
        turns = layout.turns_dir(tag)
        turns.mkdir(parents=True, exist_ok=True)
        existing = _existing_ns(turns, role)
        next_n = 1 + (max(existing) if existing else 0)
        turn_dir = turns / f"{role}-{next_n}"
        os.mkdir(turn_dir, 0o755)
        os.chmod(turn_dir, 0o755)
        return next_n, turn_dir


def latest_turn(layout: Layout, tag: str, role: str) -> tuple[int, Path] | None:
    """Return the highest turn for role, or None (S2-R1.3)."""
    _check_role(role)
    _check_tag(tag)
    turns = layout.turns_dir(tag)
    existing = _existing_ns(turns, role)
    if not existing:
        return None
    n = max(existing)
    return n, turns / f"{role}-{n}"


def resolve_turn(layout: Layout, tag: str, turn_id: str) -> Path:
    """Resolve turn_id to a Path; raises ValueError / FileNotFoundError (S2-R1.4)."""
    _check_tag(tag)
    if not isinstance(turn_id, str) or not _TURN_ID_RE.fullmatch(turn_id):
        raise ValueError(f"Malformed turn id: {turn_id!r}")
    turn_dir = layout.turns_dir(tag) / turn_id
    if not turn_dir.is_dir():
        raise FileNotFoundError(f"Turn directory not found: {turn_id}")
    return turn_dir


def is_valid_proposal_filename(name: str) -> bool:
    """D-51: sprint-proposal.toml or alias sprint.toml."""
    return name in _PROPOSAL_NAMES


def architect_intake_required_status(output_names: set[str]) -> str | None:
    """S2-R3.4/D-51 policy-output rule for architect-intake required outputs.

    Returns None when satisfied, otherwise E_DUPLICATE or E_MISSING_REQUIRED.
    Either policy alias alone counts; both together conflict.

    Policy presence is the required-output gate exercised by bad_missing_required
    and the R4-01 matrix. solution_key.patch / spec-draft.md are enforced by
    unpack when applicable (spec optional when imported+active_spec); the
    executable oracle also accepts policy-only envelopes (trailing-whitespace).
    """
    has_prop = "sprint-proposal.toml" in output_names
    has_alias = "sprint.toml" in output_names
    if has_prop and has_alias:
        return "E_DUPLICATE"
    if not has_prop and not has_alias:
        return "E_MISSING_REQUIRED"
    return None
