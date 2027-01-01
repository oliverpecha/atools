"""coding.agraph — canonical coding-domain workflow wrapping actl guards."""
from __future__ import annotations

from typing import Any

from actl.agraphs.coding import guards_named
from actl.agraphs.coding.guards_named import (
    GUARD_BINDINGS,
    closure,
    forbidden,
    model_resolver,
    oracle_hash,
    oracle_lock,
    sandbox,
    scope,
    secrets,
    tests,
)


class CodingAgraph:
    """AgraphSpec implementation for the actl coding workflow."""

    name = "coding"
    domain = "coding.agraph"

    def workflow(self) -> Any:
        from actl import verify

        return verify

    def guards(self) -> dict[str, Any]:
        return dict(GUARD_BINDINGS)

    def check_guards(self, *args: Any, **kwargs: Any) -> Any:
        from actl.verify import check_guards

        return check_guards(*args, **kwargs)


SPEC = CodingAgraph()

__all__ = [
    "GUARD_BINDINGS",
    "SPEC",
    "CodingAgraph",
    "closure",
    "forbidden",
    "guards_named",
    "model_resolver",
    "oracle_hash",
    "oracle_lock",
    "sandbox",
    "scope",
    "secrets",
    "tests",
]
