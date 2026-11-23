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

DEFAULT_ROUTE_PRIORITY: List[str] = [
    "goose/nvidia",
    "goose/google",
    "cursor/native",
    "goose/openrouter",
    "claude/native",
    "codex/native",
]

DEFAULT_CATALOG_TTL_SECONDS = 3600

ENGINE_ALIASES: Dict[str, str] = {
    "cursor": "cursor",
    "cursor-agent": "cursor",
    "claude": "claude",
    "claude-code": "claude",
    "codex": "codex",
    "openai-codex": "codex",
    "agy": "agy",
    "google-agy": "agy",
    "goose": "goose",
}

PROVIDER_ENV_KEYS: Dict[str, Tuple[str, ...]] = {
    "nvidia": ("NVIDIA_API_KEY",),
    "google": ("GOOGLE_API_KEY", "GEMINI_API_KEY"),
    "openrouter": ("OPENROUTER_API_KEY",),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
}

CLI_BINARIES: Dict[str, Tuple[str, ...]] = {
    "cursor": ("cursor-agent", "cursor", "agent"),
    "claude": ("claude",),
    "codex": ("codex",),
    "agy": ("agy",),
    "goose": ("goose",),
}


def get_config_path() -> Path:
    return Path(
        os.environ.get("ATOOLS_CONFIG", str(Path.home() / ".atools" / "arouter-config.json"))
    ).expanduser()


def get_catalog_path() -> Path:
    return Path(
        os.environ.get("ATOOLS_MODEL_CATALOG", str(Path.home() / ".atools" / "model_catalog.json"))
    ).expanduser()


def get_env_file_path() -> Path:
    return Path(os.environ.get("ATOOLS_ENV_FILE", "/root/.env"))


def load_env_keys(env_file: Optional[Path] = None) -> Dict[str, str]:
    """Return merged env vars from env_file (/root/.env) and os.environ (os.environ wins)."""
    merged: Dict[str, str] = {}
    ef = env_file or get_env_file_path()
    if ef.is_file():
        try:
            for raw_line in ef.read_text(encoding="utf-8", errors="replace").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[len("export "):].strip()
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and v:
                    merged[k] = v
        except OSError:
            pass
    for k, v in os.environ.items():
        if v:
            merged[k] = v
    return merged


def load_route_priority(config_path: Optional[Path] = None) -> List[str]:
    cfg_path = config_path or get_config_path()
    if cfg_path.is_file():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                rp = data.get("route_priority")
                if isinstance(rp, list) and all(isinstance(x, str) and "/" in x for x in rp):
                    return list(rp)
        except Exception:
            pass
    return list(DEFAULT_ROUTE_PRIORITY)


def canonical_engine(engine: Optional[str]) -> Optional[str]:
    if not engine:
        return None
    low = engine.strip().lower()
    return ENGINE_ALIASES.get(low, low)


def _has_provider_key(provider: str, env_map: Dict[str, str]) -> Optional[str]:
    for key_name in PROVIDER_ENV_KEYS.get(provider, ()):
        val = env_map.get(key_name, "").strip()
        if val:
            return val
    return None


def _find_cli_binary(engine: str) -> Optional[str]:
    for candidate in CLI_BINARIES.get(engine, (engine,)):
        found = shutil.which(candidate)
        if found:
            return found
    return None


def _http_get_json(url: str, headers: Optional[Dict[str, str]] = None, timeout: float = 8.0) -> Any:
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw)


def _discover_nvidia_models(api_key: str) -> List[str]:
    data = _http_get_json(
        "https://integrate.api.nvidia.com/v1/models",
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
    )
    items = data.get("data", []) if isinstance(data, dict) else []
    return sorted({str(m["id"]).strip() for m in items if isinstance(m, dict) and m.get("id")})


def _discover_google_models(api_key: str) -> List[str]:
    data = _http_get_json(
        f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}",
        headers={"Accept": "application/json"},
    )
    items = data.get("models", []) if isinstance(data, dict) else []
    models = set()
    for m in items:
        if not isinstance(m, dict):
            continue
        methods = m.get("supportedGenerationMethods") or []
        if methods and "generateContent" not in methods:
            continue
        name = str(m.get("name", "")).strip()
        if name.startswith("models/"):
            name = name[len("models/"):]
        if name:
            models.add(name)
    return sorted(models)


def _discover_openrouter_models(api_key: str) -> List[str]:
    data = _http_get_json(
        "https://openrouter.ai/api/v1/models",
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
    )
    items = data.get("data", []) if isinstance(data, dict) else []
    return sorted({str(m["id"]).strip() for m in items if isinstance(m, dict) and m.get("id")})


def _discover_anthropic_models(api_key: str) -> List[str]:
    data = _http_get_json(
        "https://api.anthropic.com/v1/models",
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "Accept": "application/json",
        },
    )
    items = data.get("data", []) if isinstance(data, dict) else []
    return sorted({str(m["id"]).strip() for m in items if isinstance(m, dict) and m.get("id")})


def _discover_openai_models(api_key: str) -> List[str]:
    data = _http_get_json(
        "https://api.openai.com/v1/models",
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
    )
    items = data.get("data", []) if isinstance(data, dict) else []
    return sorted({str(m["id"]).strip() for m in items if isinstance(m, dict) and m.get("id")})


def _discover_cursor_cli_models(binary: str) -> List[str]:
    try:
        res = subprocess.run(
            [binary, "--list-models"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except Exception:
        return []
    if res.returncode != 0:
        return []
    models = set()
    ansi_re = re.compile(r"\[[0-9;]*[A-Za-z]")
    for raw_line in res.stdout.splitlines():
        line = ansi_re.sub("", raw_line).strip()
        if not line or line.lower().startswith(("available", "models", "tip:", "usage:")):
            continue
        # Lines typically look like: "gpt-5 - GPT-5 ..." or "auto - Auto"
        token = line.split()[0].strip(",:")
        if re.match(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$", token):
            models.add(token)
    return sorted(models)


def discover_route_models(route: str, env_map: Dict[str, str]) -> Optional[List[str]]:
    """Return list of models for an eligible route, or None if route is ineligible."""
    if "/" not in route:
        return None
    engine, provider = route.split("/", 1)
    engine = canonical_engine(engine) or engine

    if engine == "goose":
        if not _find_cli_binary("goose"):
            return None
        api_key = _has_provider_key(provider, env_map)
        if not api_key:
            return None
        try:
            if provider == "nvidia":
                return _discover_nvidia_models(api_key)
            if provider == "google":
                return _discover_google_models(api_key)
            if provider == "openrouter":
                return _discover_openrouter_models(api_key)
            if provider == "anthropic":
                return _discover_anthropic_models(api_key)
            if provider == "openai":
                return _discover_openai_models(api_key)
        except Exception:
            return []
        return []

    # Local CLI engines (cursor/native, claude/native, codex/native, agy/native)
    binary = _find_cli_binary(engine)
    if not binary:
        return None
    if engine == "cursor":
        return _discover_cursor_cli_models(binary)
    if engine == "claude":
        api_key = _has_provider_key("anthropic", env_map)
        if api_key:
            try:
                return _discover_anthropic_models(api_key)
            except Exception:
                return []
        return []
    if engine == "codex":
        api_key = _has_provider_key("openai", env_map)
        if api_key:
            try:
                return _discover_openai_models(api_key)
            except Exception:
                return []
        return []
    return []


def load_or_refresh_catalog(
    routes: Optional[List[str]] = None,
    ttl_seconds: int = DEFAULT_CATALOG_TTL_SECONDS,
    force_refresh: bool = False,
    catalog_path: Optional[Path] = None,
    env_file: Optional[Path] = None,
) -> Dict[str, Any]:
    cpath = catalog_path or get_catalog_path()
    route_list = list(routes) if routes is not None else load_route_priority()
    now = time.time()

    if not force_refresh and cpath.is_file():
        try:
            cached = json.loads(cpath.read_text(encoding="utf-8"))
            if (
                isinstance(cached, dict)
                and isinstance(cached.get("routes"), dict)
                and (now - float(cached.get("fetched_at", 0))) < ttl_seconds
            ):
                return cached
        except Exception:
            pass

    env_map = load_env_keys(env_file=env_file)
    discovered: Dict[str, List[str]] = {}
    for route in route_list:
        models = discover_route_models(route, env_map)
        if models is not None:
            discovered[route] = models

    payload = {
        "fetched_at": now,
        "ttl_seconds": ttl_seconds,
        "routes": discovered,
    }
    try:
        cpath.parent.mkdir(parents=True, exist_ok=True)
        cpath.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except OSError:
        pass
    return payload


def _parse_model_spec(model_spec: str) -> Tuple[Optional[str], str]:
    raw = model_spec.strip()
    if ":" in raw:
        prefix, rest = raw.split(":", 1)
        pref_low = prefix.strip().lower()
        if pref_low in ("nvidia", "google", "openrouter", "anthropic", "openai", "native"):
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

    explicit_provider, bare_model = _parse_model_spec(model_spec)
    eng_filter = canonical_engine(explicit_engine)
    route_priority = load_route_priority(config_path=config_path)

    catalog = load_or_refresh_catalog(
        routes=route_priority,
        force_refresh=force_refresh,
        catalog_path=catalog_path,
        env_file=env_file,
    )
    route_models: Dict[str, List[str]] = catalog.get("routes", {})

    eligible_routes: List[str] = []
    for route in route_priority:
        if route not in route_models:
            continue
        r_eng, r_prov = route.split("/", 1)
        if eng_filter and canonical_engine(r_eng) != eng_filter:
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
                "dispatch_model": _format_dispatch_model(r_eng, r_prov, bare_model),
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
                    "dispatch_model": _format_dispatch_model(r_eng, r_prov, m),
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

    close = difflib.get_close_matches(bare_model, unique_pool, n=5, cutoff=0.35)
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
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("Usage: python3 -m router.model_resolver resolve <model> [engine] | refresh", file=sys.stderr)
        return 1
    cmd = args[0]
    if cmd == "refresh":
        cat = load_or_refresh_catalog(force_refresh=True)
        for r, ms in cat.get("routes", {}).items():
            print(f"{r}: {len(ms)} models")
        return 0
    if cmd == "thinking":
        import json as _json
        spec = sys.argv[2] if len(sys.argv) > 2 else ""
        tier = sys.argv[3] if len(sys.argv) > 3 else "balanced"
        req = sys.argv[4] if len(sys.argv) > 4 else ""
        role = sys.argv[5] if len(sys.argv) > 5 else ""
        prov = ""
        mod = spec
        if ":" in spec:
            prov, mod = spec.split(":", 1)
        res = resolve_reasoning_effort(prov, mod, tier=tier, requested=req or None, role=role or None)
        print(_json.dumps(res))
        return 0

    if cmd == "resolve":
        if len(args) < 2:
            print("Usage: python3 -m router.model_resolver resolve <model> [engine]", file=sys.stderr)
            return 1
        model_spec = args[1]
        eng = args[2] if len(args) > 2 and args[2] != "" else None
        try:
            res = resolve_model(model_spec, explicit_engine=eng)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(f"{res['engine']}|{res['dispatch_model']}|{res['route']}")
        return 0
    print(f"Unknown subcommand: {cmd}", file=sys.stderr)
    return 1




# ---------------------------------------------------------------------------
# Model reasoning / thinking capability registry
# ---------------------------------------------------------------------------

_EFFORT_ALIASES: Dict[str, str] = {
    "off": "none",
    "disable": "none",
    "disabled": "none",
    "false": "none",
    "0": "none",
    "none": "none",
    "minimal": "minimal",
    "min": "minimal",
    "low": "low",
    "med": "medium",
    "medium": "medium",
    "high": "high",
    "max": "high",
    "xhigh": "high",
}

_TIER_DEFAULT_EFFORT: Dict[str, str] = {
    "cheap": "low",
    "balanced": "medium",
    "smart": "high",
    "auto": "medium",
}

# Ordered prefix/substring rules: (provider_or_star, model_substring, capability_dict)
_REASONING_CAPABILITIES: List[Tuple[str, str, Dict[str, Any]]] = [
    (
        "nvidia",
        "mistral-large-4",
        {
            "levels": ("low", "medium", "high"),
            "floor": "low",
            "can_disable": False,
            "transport": "openai_reasoning_effort",
        },
    ),
    (
        "google",
        "gemini-3",
        {
            "levels": ("none", "minimal", "low", "medium", "high"),
            "floor": "none",
            "can_disable": True,
            "transport": "gemini_env",
        },
    ),
    (
        "openai",
        "o1",
        {
            "levels": ("low", "medium", "high"),
            "floor": "low",
            "can_disable": False,
            "transport": "openai_reasoning_effort",
        },
    ),
    (
        "openai",
        "o3",
        {
            "levels": ("low", "medium", "high"),
            "floor": "low",
            "can_disable": False,
            "transport": "openai_reasoning_effort",
        },
    ),
    (
        "*",
        "deepseek-r1",
        {
            "levels": ("low", "medium", "high"),
            "floor": "low",
            "can_disable": False,
            "transport": "openai_reasoning_effort",
        },
    ),
]

_DEFAULT_REASONING_CAP: Dict[str, Any] = {
    "supported": False,
    "levels": (),
    "floor": None,
    "can_disable": True,
    "transport": "none",
    "level_map": {},
}


def get_reasoning_capability(provider: str, model: str) -> Dict[str, Any]:
    """Return the reasoning capability spec for (provider, model)."""
    prov = (provider or "").strip().lower()
    mod = (model or "").strip().lower()
    if ":" in mod and not prov:
        prov, mod = mod.split(":", 1)
    for rule_prov, rule_sub, cap in _REASONING_CAPABILITIES:
        if rule_prov != "*" and rule_prov != prov:
            continue
        if rule_sub in mod:
            return dict(cap)
    return dict(_DEFAULT_REASONING_CAP)


def resolve_reasoning_effort(
    provider: str,
    model: str,
    tier: str = "balanced",
    requested: Optional[str] = None,
    role: Optional[str] = None,
) -> Dict[str, Any]:
    """Resolve effective reasoning_effort with graceful floor clamping and env export."""
    prov = (provider or "").strip().lower()
    mod = (model or "").strip()
    if ":" in mod and not prov:
        prov, mod = mod.split(":", 1)
        prov = prov.strip().lower()

    cap = get_reasoning_capability(prov, mod)
    supported = cap.get("supported", True)
    transport = str(cap.get("transport") or "none")
    raw_req = (requested or "").strip().lower()

    if not supported or transport == "none":
        reason = f"{prov}:{mod} does not advertise thinking levels; omitting provider param" if raw_req else ""
        return {
            "provider": prov,
            "model": mod,
            "effort": None,
            "vendor_effort": None,
            "supported": False,
            "clamped": bool(raw_req),
            "reason": reason,
            "transport": "none",
            "env": {},
        }

    levels = tuple(cap.get("levels") or ("low", "medium", "high"))
    floor = str(cap.get("floor") or levels[0])
    level_map = dict(cap.get("level_map") or {})

    role_norm = (role or "").strip().upper()
    if raw_req:
        norm = _EFFORT_ALIASES.get(raw_req, raw_req)
    elif role_norm == "L2":
        norm = "low"
    elif role_norm == "L1":
        tier_eff = _TIER_DEFAULT_EFFORT.get((tier or "balanced").strip().lower(), "medium")
        norm = "medium" if tier_eff == "low" else tier_eff
    else:
        norm = _TIER_DEFAULT_EFFORT.get((tier or "balanced").strip().lower(), "medium")

    clamped = False
    reason = ""
    if norm not in levels:
        if norm == "none" and not cap.get("can_disable", True):
            norm = floor
            clamped = True
            reason = f"{prov}:{mod} does not support disabling thinking; clamped to '{floor}'"
        elif norm == "minimal" and "minimal" not in levels:
            norm = "low" if "low" in levels else floor
            clamped = True
            reason = f"{prov}:{mod} does not support 'minimal'; clamped to '{norm}'"
        else:
            norm = floor if floor in levels else levels[0]
            clamped = True
            reason = f"unsupported thinking level '{raw_req or norm}' for {prov}:{mod}; clamped to '{norm}'"

    vendor_val = str(level_map.get(norm, norm))
    env: Dict[str, str] = {"ATOOLS_REASONING_EFFORT": norm}
    if transport == "gemini_env":
        env["GEMINI3_THINKING_LEVEL"] = vendor_val
    elif transport == "openai_reasoning_effort":
        env["GOOSE_REASONING_EFFORT"] = vendor_val

    return {
        "provider": prov,
        "model": mod,
        "effort": norm,
        "vendor_effort": vendor_val,
        "supported": True,
        "clamped": clamped,
        "reason": reason,
        "transport": transport,
        "env": env,
    }


if __name__ == "__main__":
    sys.exit(main())
