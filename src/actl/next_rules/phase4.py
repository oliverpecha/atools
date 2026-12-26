"""Phase 4 next-rules for curator stage (S5-E1)."""
from __future__ import annotations

from actl.layout import Layout
from actl.seq import read_state

PRIORITY = 25


def evaluate(layout: Layout, tag: str) -> dict[str, str] | None:
    state = read_state(layout, tag)
    stage = state.get("active_stage")
    if stage not in ("curator", "closeout"):
        return None
    if state.get("status") != "running":
        return None
    if stage == "closeout":
        return {
            "action": "closeout",
            "command": f"actl curate --sprint {tag} --closeout",
            "reason": "Phase 4 closeout archive-then-delete",
        }
    plan = layout.outbox(tag, "curator") / "curation-plan"
    if plan.is_dir():
        return {
            "action": "verify_curation",
            "command": f"actl curate --sprint {tag} --verify",
            "reason": "Curation plan present; run Edge 1 E1.1-E1.6",
        }
    inbox = layout.inbox(tag, "curator")
    if not (inbox / "context.json").is_file():
        return {
            "action": "stage_curator",
            "command": f"actl curate --sprint {tag} --stage",
            "reason": "Phase 3 green; stage curator-inputs",
        }
    return {
        "action": "dispatch_curator",
        "command": f"actl curate --sprint {tag} --stage",
        "reason": "Awaiting curator curation-plan",
    }
