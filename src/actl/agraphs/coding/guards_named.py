"""Semantic guard facade for the coding.agraph workflow.

Clean names wrap the existing Stage 1 ``actl.guards`` implementations so
callers can bind ``oracle_hash`` / ``closure`` / ``scope`` / ``tests`` /
``secrets`` / ``forbidden`` without using G1–G6 identifiers.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from actl.guards.g1_oracle_hash import run_g1
from actl.guards.g2_closure import run_g2_blocked_postcheck, run_g2_precheck
from actl.guards.g3_scope import run_g3
from actl.guards.g4_tests import run_g4
from actl.guards.g5_secrets import run_g5
from actl.guards.g6_forbidden import run_g6

# Semantic G1–G6 bindings. Direct aliases preserve signatures and identity.
oracle_hash = run_g1
closure = run_g2_precheck
closure_postcheck = run_g2_blocked_postcheck
scope = run_g3
tests = run_g4
secrets = run_g5
forbidden = run_g6

GUARD_BINDINGS: dict[str, Callable[..., Any]] = {
    "oracle_hash": oracle_hash,
    "closure": closure,
    "scope": scope,
    "tests": tests,
    "secrets": secrets,
    "forbidden": forbidden,
}


def oracle_lock(layout: Any, tag: str) -> dict[str, Any]:
    """Lock a qualified oracle and mint a contract (``actl.qualify.lock_oracle``)."""
    from actl.qualify import lock_oracle

    return lock_oracle(layout, tag)


def model_resolver(*args: Any, **kwargs: Any) -> Any:
    """Resolve a model/thinking spec when a resolver backend is importable.

    Looks up ``router.model_resolver`` lazily so ``actl`` stays free of a
    static internal import. Falls back to returning the requested model id.
    """
    import importlib

    try:
        backend = importlib.import_module("router.model_resolver")
    except ImportError:
        if args:
            return args[-1] if len(args) > 1 else args[0]
        return kwargs.get("model") or kwargs.get("resolved_model")
    for attr in ("resolve_thinking", "resolve_model", "resolve"):
        fn = getattr(backend, attr, None)
        if callable(fn):
            return fn(*args, **kwargs)
    return backend


def sandbox(worktree: Path | str) -> list[str]:
    """Return actl session sandbox argv for ``worktree``."""
    from actl.session import _sandbox_argv

    return list(_sandbox_argv(Path(worktree)))


__all__ = [
    "GUARD_BINDINGS",
    "closure",
    "closure_postcheck",
    "forbidden",
    "model_resolver",
    "oracle_hash",
    "oracle_lock",
    "sandbox",
    "scope",
    "secrets",
    "tests",
]
