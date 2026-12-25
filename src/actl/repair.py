"""Repair prompt generation (S2-R7)."""
from __future__ import annotations

from typing import Any


def build_repair_prompt(
    turn_id: str,
    purpose: str,
    tag: str,
    bundle_sha256: str,
    errors: list[dict[str, Any]],
) -> str:
    """Build repair.txt content with no oracle leakage (S2-R7)."""
    prefix = bundle_sha256[:8] if bundle_sha256 else ""
    lines: list[str] = [
        f"Unpack failed for turn {turn_id} ({purpose}).",
        "Fix the problems listed below and reply with only the blocks that must change",
        f"(for `actl unpack {purpose} --sprint {tag} --amend`).",
        "",
    ]
    for i, err in enumerate(errors, start=1):
        code = str(err.get("code") or "")
        path = str(err.get("path") or "")
        message = str(err.get("message") or "")
        detail = err.get("detail")
        lines.append(f"{i}. {code}")
        lines.append(f"path: {path}")
        lines.append(f"message: {message}")
        if detail is not None and str(detail):
            detail_s = str(detail)
            lines.append("detail:")
            lines.append(detail_s)
            # Ensure SEARCH snippet / candidate lines are visible even if
            # detail formatting varies — re-emit common fields plainly.
            if code in ("E_SEARCH_NOMATCH", "E_SEARCH_MULTI"):
                if "SEARCH:" in detail_s:
                    # already includes SEARCH block
                    pass
                elif "SEARCH" not in detail_s:
                    lines.append("SEARCH:")
                    lines.append("(see detail)")
        lines.append("")

    lines.append(
        "Reminders: scope.txt lines are ALLOW: <glob> or FROZEN: <glob>; "
        "coverage.md maps R<n> or <mutant>.patch to proofs with ->, →, or :. "
        "Do not wrap the reply in a ````text fence."
    )
    lines.append("")
    lines.append(
        "Reply with only the blocks that must change, and end with the exact sentinel:"
    )
    lines.append(f'<<<END_RESPONSE bundle="{prefix}">>>')
    lines.append("")
    return "\n".join(lines)
