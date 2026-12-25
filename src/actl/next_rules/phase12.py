"""Phase 1–2 next rules (S2-R10)."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from actl.layout import Layout
from actl.seq import read_state
from actl.turns import latest_turn

PRIORITY = 10


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return doc if isinstance(doc, dict) else None


def _turn_purpose(turn_dir: Path) -> str | None:
    meta = _read_json(turn_dir / "bundle.json")
    if not meta:
        return None
    purpose = meta.get("purpose")
    return purpose if isinstance(purpose, str) else None


def _latest_any_turn(layout: Layout, tag: str) -> tuple[str, Path] | None:
    """Highest turn across roles by (role priority then n) — prefer by mtime/name scan."""
    turns = layout.turns_dir(tag)
    if not turns.is_dir():
        return None
    best: tuple[int, int, str, Path] | None = None
    # Role order for tie-breaks does not matter; use numeric n as primary and name.
    for entry in turns.iterdir():
        if not entry.is_dir():
            continue
        m = re.fullmatch(r"(architect|challenger|curator)-([1-9][0-9]*)", entry.name)
        if not m:
            continue
        n = int(m.group(2))
        # Prefer higher n; on tie prefer lexicographically later turn_id
        key = (n, entry.name)
        if best is None or key > (best[0], best[2]):
            best = (n, 0, entry.name, entry)
    if best is None:
        return None
    return best[2], best[3]


def _courier_response_for_tag(layout: Layout, tag: str) -> bool:
    courier = os.environ.get("ACTL_COURIER_DIR", "").strip()
    if not courier:
        return False
    root = Path(courier)
    if not root.is_dir():
        return False
    needle = f"__{layout.repo}__{tag}__"
    for entry in root.iterdir():
        if not entry.is_dir():
            continue
        if needle not in entry.name:
            continue
        if (entry / "response.txt").is_file():
            return True
    return False


def _action(action: str, command: str, reason: str) -> dict[str, str]:
    return {"action": action, "command": command, "reason": reason}


def evaluate(
    layout: Layout, tag: str, session_probe: Any = None
) -> dict[str, str] | None:
    state = read_state(layout, tag)
    if state.get("active_contract") is not None:
        return None

    # 1. Unpack failed (repair.txt on a turn with ok == False)
    turns = layout.turns_dir(tag)
    if turns.is_dir():
        failed: list[tuple[int, str, Path, str]] = []
        for entry in turns.iterdir():
            if not entry.is_dir():
                continue
            m = re.fullmatch(
                r"(architect|challenger|curator)-([1-9][0-9]*)", entry.name
            )
            if not m:
                continue
            unpack = _read_json(entry / "unpack.json")
            if not unpack or unpack.get("ok") is not False:
                continue
            if not (entry / "repair.txt").is_file():
                continue
            purpose = _turn_purpose(entry) or unpack.get("purpose")
            if not isinstance(purpose, str):
                continue
            failed.append((int(m.group(2)), entry.name, entry, purpose))
        if failed:
            failed.sort(key=lambda t: t[0])
            _n, turn_id, _td, purpose = failed[-1]
            return _action(
                "repair",
                f"actl unpack {purpose} --sprint {tag} --turn {turn_id} --amend",
                f"Turn {turn_id} failed unpack; apply repair via --amend",
            )

    # 2. Response waiting for unpack
    latest = _latest_any_turn(layout, tag)
    if latest is not None:
        turn_id, turn_dir = latest
        purpose = _turn_purpose(turn_dir)
        if (
            purpose
            and (turn_dir / "response.txt").is_file()
            and not (turn_dir / "unpack.json").is_file()
        ):
            return _action(
                f"unpack_{purpose.replace('-', '_')}",
                f"actl unpack {purpose} --sprint {tag}",
                f"Response ready to unpack for {turn_id}",
            )
    if _courier_response_for_tag(layout, tag):
        # Prefer purpose from latest bundled turn if available
        purpose = "architect-intake"
        turn_id = "courier"
        if latest is not None:
            tid, tdir = latest
            p = _turn_purpose(tdir)
            if p:
                purpose = p
                turn_id = tid
        return _action(
            f"unpack_{purpose.replace('-', '_')}",
            f"actl unpack {purpose} --sprint {tag}",
            f"Response ready to unpack for {turn_id}",
        )

    active_spec = state.get("active_spec")
    active_key = state.get("active_solution_key")
    active_draft = state.get("active_oracle_draft")
    active_oracle = state.get("active_oracle")

    # 3. Architect intake needed
    if active_spec is None or active_key is None:
        arch_out = layout.outbox(tag, "architect")
        has_key = (arch_out / "solution_key.patch").is_file()
        has_spec = (arch_out / "spec-draft.md").is_file()
        # When not imported, require spec-draft; when imported, key alone may suffice.
        # Spec: "solution_key.patch (and spec-draft.md when not imported)"
        from actl.sprint import load_sprint_toml

        try:
            sprint = load_sprint_toml(layout, tag)
        except (OSError, ValueError, FileNotFoundError):
            sprint = {}
        imported = sprint.get("spec_source") == "imported" and active_spec is not None
        ready = has_key and (has_spec or imported or active_spec is not None)
        # Fresh draft: need both files in outbox
        if active_spec is None and active_key is None:
            ready = has_key and has_spec
        if ready and (active_spec is None or active_key is None):
            if has_key and (has_spec or active_spec is not None):
                return _action(
                    "promote_architect",
                    f"actl promote architect --sprint {tag}",
                    "Architect intake outputs unpacked and ready to promote",
                )
        # Intake turn without unpack.json
        lt = latest_turn(layout, tag, "architect")
        if lt is not None:
            _n, tdir = lt
            purpose = _turn_purpose(tdir)
            if purpose == "architect-intake" and not (tdir / "unpack.json").is_file():
                return _action(
                    "unpack_architect_intake",
                    f"actl unpack architect-intake --sprint {tag}",
                    "Awaiting architect-intake response unpack",
                )
        return _action(
            "bundle_architect_intake",
            f"actl bundle architect-intake --sprint {tag}",
            "Missing active spec or solution key",
        )

    # 4. Challenger oracle draft needed
    if active_draft is None:
        chal_out = layout.outbox(tag, "challenger") / "oracle-draft"
        if chal_out.is_dir():
            return _action(
                "promote_challenger",
                f"actl promote challenger --sprint {tag}",
                "Challenger oracle draft unpacked and ready to promote",
            )
        lt = latest_turn(layout, tag, "challenger")
        if lt is not None:
            _n, tdir = lt
            if not (tdir / "unpack.json").is_file():
                return _action(
                    "unpack_challenger",
                    f"actl unpack challenger --sprint {tag}",
                    "Awaiting challenger response unpack",
                )
        return _action(
            "bundle_challenger",
            f"actl bundle challenger --sprint {tag}",
            "Spec and solution key ready; bundle challenger",
        )

    # 5. Architect review / Stage 3 handoff
    if active_draft is not None and active_oracle is None:
        sdir = layout.sprint_dir(tag)
        quals = sorted(sdir.glob("qualification-*.json"))
        if quals:
            decision_path = layout.outbox(tag, "architect") / "oracle-decision.json"
            if decision_path.is_file():
                doc = _read_json(decision_path) or {}
                decision = doc.get("decision")
                if decision == "lock_oracle":
                    return _action(
                        "qualify_lock",
                        f"actl lock --sprint {tag}",
                        "Ready for Stage 3 oracle lock and contract minting",
                    )
                if decision == "revise_oracle":
                    return _action(
                        "bundle_challenger",
                        f"actl bundle challenger --sprint {tag}",
                        "Architect requested oracle revision",
                    )
            # Review turn without unpack?
            # Prefer architect turns with purpose architect-review
            if turns.is_dir():
                review_turns: list[tuple[int, Path]] = []
                for entry in turns.iterdir():
                    if not entry.is_dir():
                        continue
                    m = re.fullmatch(r"architect-([1-9][0-9]*)", entry.name)
                    if not m:
                        continue
                    if _turn_purpose(entry) == "architect-review":
                        review_turns.append((int(m.group(1)), entry))
                if review_turns:
                    review_turns.sort(key=lambda t: t[0])
                    _n, tdir = review_turns[-1]
                    if not (tdir / "unpack.json").is_file():
                        return _action(
                            "unpack_architect_review",
                            f"actl unpack architect-review --sprint {tag}",
                            "Awaiting architect-review response unpack",
                        )
            return _action(
                "bundle_architect_review",
                f"actl bundle architect-review --sprint {tag}",
                "Qualification complete; bundle architect-review",
            )
        return _action(
            "ready_for_qualification",
            f"actl qualify --sprint {tag}",
            "Oracle draft promoted; ready for Stage 3 qualification",
        )

    return None
