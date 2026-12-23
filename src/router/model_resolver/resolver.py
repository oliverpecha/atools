import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

def _mr_facade():
    mod = sys.modules.get("router.model_resolver")
    if mod is None:
        import router.model_resolver as mod
    return mod


def _parse_model_spec(model_spec: str) -> Tuple[Optional[str], str]:
    raw = model_spec.strip()
    if ":" in raw:
        prefix, rest = raw.split(":", 1)
        pref_low = prefix.strip().lower()
        if pref_low in ("nvidia", "google", "google_flex", "gemini_flex", "openrouter", "anthropic", "openai", "native") or _mr_facade()._custom_goose_provider_path(pref_low).is_file():
            return pref_low, rest.strip()
    return None, raw

def _format_dispatch_model(engine: str, provider: str, model_id: str) -> str:
    if engine == "goose":
        return f"{provider}:{model_id}"
    return model_id

def resolve_model(
    model_spec: str,
    explicit_engine: Optional[str] = None,
    config_path: Optional[Path] = None,
    catalog_path: Optional[Path] = None,
    env_file: Optional[Path] = None,
    force_refresh: bool = False,
) -> Dict[str, str]:
    """
    Resolve --model <model_or_provider:model> deterministically against eligible
    routes in route_priority order. Raises ValueError with closest candidates if unmatched.
    """
    if not model_spec or not model_spec.strip():
        raise ValueError("Model specification cannot be empty.")

    explicit_provider, bare_model = _mr_facade()._parse_model_spec(model_spec)
    eng_filter = _mr_facade().canonical_engine(explicit_engine)
    route_priority = _mr_facade().load_route_priority(config_path=config_path)

    catalog = _mr_facade().load_or_refresh_catalog(
        routes=route_priority,
        force_refresh=force_refresh,
        catalog_path=catalog_path,
        env_file=env_file,
    )
    route_models: Dict[str, List[str]] = catalog.get("routes", {})

    eligible_routes: List[str] = []
    effective_priority = list(route_priority)
    if explicit_provider in ("google_flex", "gemini_flex") and f"goose/{explicit_provider}" not in effective_priority:
        effective_priority.append(f"goose/{explicit_provider}")
        if f"goose/{explicit_provider}" not in route_models:
            env_map = _mr_facade().load_env_keys(env_file=env_file)
            dm = _mr_facade().discover_route_models(f"goose/{explicit_provider}", env_map)
            if dm is not None:
                route_models[f"goose/{explicit_provider}"] = dm
    for route in effective_priority:
        if route not in route_models:
            continue
        r_eng, r_prov = route.split("/", 1)
        if eng_filter and _mr_facade().canonical_engine(r_eng) != eng_filter:
            continue
        if explicit_provider and r_prov != explicit_provider:
            continue
        eligible_routes.append(route)

    # Exact match in route_priority order
    for route in eligible_routes:
        models = route_models.get(route, [])
        if bare_model in models:
            r_eng, r_prov = route.split("/", 1)
            return {
                "engine": r_eng,
                "provider": r_prov,
                "route": route,
                "model": bare_model,
                "dispatch_model": _mr_facade()._format_dispatch_model(r_eng, r_prov, bare_model),
            }

    # Case-insensitive exact match fallback in route_priority order
    bare_low = bare_model.lower()
    for route in eligible_routes:
        for m in route_models.get(route, []):
            if m.lower() == bare_low:
                r_eng, r_prov = route.split("/", 1)
                return {
                    "engine": r_eng,
                    "provider": r_prov,
                    "route": route,
                    "model": m,
                    "dispatch_model": _mr_facade()._format_dispatch_model(r_eng, r_prov, m),
                }

    # Build closest valid candidates from eligible routes (or all active routes if filters yielded none)
    candidate_pool: List[str] = []
    pool_routes = eligible_routes if eligible_routes else [r for r in route_priority if r in route_models]
    for route in pool_routes:
        r_eng, r_prov = route.split("/", 1)
        for m in route_models.get(route, []):
            candidate_pool.append(f"{r_prov}:{m}" if r_eng == "goose" else m)

    # Deduplicate preserving priority order
    seen = set()
    unique_pool = []
    for c in candidate_pool:
        if c not in seen:
            seen.add(c)
            unique_pool.append(c)

    close = _mr_facade().difflib.get_close_matches(bare_model, unique_pool, n=5, cutoff=0.35)
    if not close and unique_pool:
        # Substring fallback
        sub = [c for c in unique_pool if bare_low in c.lower()]
        close = sub[:5] if sub else unique_pool[:5]

    hint_routes = ", ".join(eligible_routes) if eligible_routes else "none"
    msg = f"Model '{model_spec}' not found in eligible routes ({hint_routes})."
    if close:
        msg += " Closest valid candidates: " + ", ".join(close)
    raise ValueError(msg)

def main(argv: Optional[List[str]] = None) -> int:
    args = list(_mr_facade().sys.argv[1:] if argv is None else argv)
    if not args:
        print("Usage: python3 -m router.model_resolver resolve <model> [engine] | refresh", file=_mr_facade().sys.stderr)
        return 1
    cmd = args[0]
    if cmd == "refresh":
        cat = _mr_facade().load_or_refresh_catalog(force_refresh=True)
        for r, ms in cat.get("routes", {}).items():
            print(f"{r}: {len(ms)} models")
        return 0
    if cmd == "thinking":
        import json as _json
        spec = args[1] if len(args) > 1 else ""
        tier = args[2] if len(args) > 2 else "balanced"
        req = args[3] if len(args) > 3 else ""
        role = args[4] if len(args) > 4 else ""
        engine = args[5] if len(args) > 5 else "goose"
        prov = ""
        mod = spec
        if ":" in spec:
            prov, mod = spec.split(":", 1)
        res = _mr_facade().resolve_thinking(
            prov,
            mod,
            tier=tier,
            requested=req or None,
            role=role or None,
            engine=engine or "goose",
        )
        print(_json.dumps(res))
        return 0

    if cmd == "resolve":
        if len(args) < 2:
            print("Usage: python3 -m router.model_resolver resolve <model> [engine]", file=_mr_facade().sys.stderr)
            return 1
        model_spec = args[1]
        eng = args[2] if len(args) > 2 and args[2] != "" else None
        try:
            res = _mr_facade().resolve_model(model_spec, explicit_engine=eng)
        except ValueError as exc:
            print(str(exc), file=_mr_facade().sys.stderr)
            return 2
        print(f"{res['engine']}|{res['dispatch_model']}|{res['route']}")
        return 0
    print(f"Unknown subcommand: {cmd}", file=_mr_facade().sys.stderr)
    return 1
