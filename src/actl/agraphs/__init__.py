"""Agraph domain registry: resolve typed workflow packages by name."""
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class AgraphSpec(Protocol):
    """Canonical contract for a domain agraph package."""

    name: str
    domain: str

    def workflow(self) -> Any:
        """Return the domain workflow facade."""
        ...


_REGISTRY: dict[str, AgraphSpec] = {}
_LOADED = False


def register_agraph(spec: AgraphSpec) -> AgraphSpec:
    """Register an agraph under its short name and canonical domain."""
    name = str(getattr(spec, "name", "") or "").strip()
    domain = str(getattr(spec, "domain", "") or "").strip()
    if not name:
        raise ValueError("agraph spec requires a non-empty name")
    _REGISTRY[name] = spec
    if domain:
        _REGISTRY[domain] = spec
        if domain.endswith(".agraph"):
            _REGISTRY[domain[: -len(".agraph")]] = spec
    return spec


def _ensure_builtin_agraphs() -> None:
    global _LOADED
    if _LOADED:
        return
    _LOADED = True
    from actl.agraphs import coding as coding_agraph

    spec = getattr(coding_agraph, "SPEC", None)
    if spec is not None:
        register_agraph(spec)


def resolve_agraph(name: str) -> AgraphSpec:
    """Return the registered agraph for ``name`` (``coding`` or ``coding.agraph``)."""
    _ensure_builtin_agraphs()
    key = str(name or "").strip()
    if not key:
        raise KeyError("agraph name is empty")
    if key in _REGISTRY:
        return _REGISTRY[key]
    if not key.endswith(".agraph") and f"{key}.agraph" in _REGISTRY:
        return _REGISTRY[f"{key}.agraph"]
    raise KeyError(f"unknown agraph: {name!r}")


def registered_agraphs() -> tuple[str, ...]:
    """Return sorted unique short names of registered agraphs."""
    _ensure_builtin_agraphs()
    names = {
        spec.name
        for spec in _REGISTRY.values()
        if getattr(spec, "name", None)
    }
    return tuple(sorted(names))


__all__ = [
    "AgraphSpec",
    "register_agraph",
    "registered_agraphs",
    "resolve_agraph",
]
