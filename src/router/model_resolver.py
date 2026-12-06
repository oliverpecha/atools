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
    "google_flex": ("GOOGLE_API_KEY", "GEMINI_API_KEY"),
    "gemini_flex": ("GOOGLE_API_KEY", "GEMINI_API_KEY"),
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


# Models advertised by NIM /v1/models that return HTTP 404 on /v1/chat/completions
_NVIDIA_ENDPOINT_404_MODELS = frozenset({
    "google/gemma-3-12b-it",
    "google/gemma-3-4b-it",
})


def _discover_nvidia_models(api_key: str) -> List[str]:
    data = _http_get_json(
        "https://integrate.api.nvidia.com/v1/models",
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
    )
    items = data.get("data", []) if isinstance(data, dict) else []
    return sorted({
        str(m["id"]).strip()
        for m in items
        if isinstance(m, dict)
        and m.get("id")
        and str(m["id"]).strip().lower() not in _NVIDIA_ENDPOINT_404_MODELS
    })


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


def _discover_openrouter_catalog(api_key: str) -> Tuple[List[str], Dict[str, Dict[str, Any]]]:
    data = _http_get_json(
        "https://openrouter.ai/api/v1/models",
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
    )
    items = data.get("data", []) if isinstance(data, dict) else []
    ids = set()
    meta: Dict[str, Dict[str, Any]] = {}
    for m in items:
        if not isinstance(m, dict) or not m.get("id"):
            continue
        mid = str(m["id"]).strip()
        ids.add(mid)
        entry: Dict[str, Any] = {}
        if m.get("context_length") is not None:
            entry["context_length"] = m.get("context_length")
        sp = m.get("supported_parameters")
        if isinstance(sp, list):
            entry["supported_parameters"] = [str(p) for p in sp]
        if "reasoning" in m:
            entry["reasoning"] = m.get("reasoning")
        meta[mid] = entry
    return sorted(ids), meta


def _discover_openrouter_models(api_key: str) -> List[str]:
    models, _ = _discover_openrouter_catalog(api_key)
    return models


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


def _custom_goose_provider_path(provider: str) -> Path:
    cand = Path.home() / ".config" / "goose" / "custom_providers" / f"{provider}.json"
    if cand.is_file():
        return cand
    return Path("/root/.config/goose/custom_providers") / f"{provider}.json"


def _discover_custom_goose_models(provider: str, env_map: Dict[str, str]) -> Optional[List[str]]:
    cfg = _custom_goose_provider_path(provider)
    if not cfg.is_file():
        return None
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
    except Exception:
        return None
    key_env = str(data.get("api_key_env") or "").strip()
    if key_env and not env_map.get(key_env):
        return None
    models = []
    for item in data.get("models") or []:
        if isinstance(item, dict) and item.get("name"):
            models.append(str(item["name"]))
        elif isinstance(item, str) and item:
            models.append(item)
    return models


def discover_route_models(route: str, env_map: Dict[str, str]) -> Optional[List[str]]:
    """Return list of models for an eligible route, or None if route is ineligible."""
    if "/" not in route:
        return None
    engine, provider = route.split("/", 1)
    engine = canonical_engine(engine) or engine

    if engine == "goose":
        if not _find_cli_binary("goose"):
            return None
        if provider in ("google_flex", "gemini_flex"):
            g_key = _has_provider_key("google", env_map)
            if g_key:
                try:
                    base_models = _discover_google_models(g_key)
                except Exception:
                    base_models = []
                custom_models = _discover_custom_goose_models(provider, env_map) or []
                merged = set(base_models) | {f"{m}-flex" for m in base_models if m.startswith("gemini-")} | set(custom_models)
                return sorted(merged)
        custom_models = _discover_custom_goose_models(provider, env_map)
        if custom_models is not None:
            return custom_models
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
    metadata: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for route in route_list:
        if route == "goose/openrouter" and _find_cli_binary("goose"):
            api_key = _has_provider_key("openrouter", env_map)
            if api_key:
                try:
                    models, meta = _discover_openrouter_catalog(api_key)
                    discovered[route] = models
                    metadata[route] = meta
                except Exception:
                    discovered[route] = []
                continue
        models = discover_route_models(route, env_map)
        if models is not None:
            discovered[route] = models

    payload = {
        "fetched_at": now,
        "ttl_seconds": ttl_seconds,
        "routes": discovered,
        "metadata": metadata,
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
        if pref_low in ("nvidia", "google", "google_flex", "gemini_flex", "openrouter", "anthropic", "openai", "native") or _custom_goose_provider_path(pref_low).is_file():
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
    effective_priority = list(route_priority)
    if explicit_provider in ("google_flex", "gemini_flex") and f"goose/{explicit_provider}" not in effective_priority:
        effective_priority.append(f"goose/{explicit_provider}")
        if f"goose/{explicit_provider}" not in route_models:
            env_map = load_env_keys(env_file=env_file)
            dm = discover_route_models(f"goose/{explicit_provider}", env_map)
            if dm is not None:
                route_models[f"goose/{explicit_provider}"] = dm
    for route in effective_priority:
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
        spec = args[1] if len(args) > 1 else ""
        tier = args[2] if len(args) > 2 else "balanced"
        req = args[3] if len(args) > 3 else ""
        role = args[4] if len(args) > 4 else ""
        engine = args[5] if len(args) > 5 else "goose"
        prov = ""
        mod = spec
        if ":" in spec:
            prov, mod = spec.split(":", 1)
        res = resolve_thinking(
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
# Unified 5-axis / 2-layer thinking capability & engine wire registry
#
# Axes: (engine, provider, vendor, model, thinking)
#   Layer 1: Model thinking capability (pure model/endpoint truth, engine-agnostic)
#   Layer 2: Engine wire adapter (verified runtime support for installed CLI)
# Boundaries:
#   CLI flag       : --thinking <none|minimal|low|medium|high>
#   Router env/meta: ATOOLS_THINKING -> meta.json["thinking"]
#   Goose wire env : GOOSE_THINKING_EFFORT (single native Goose >=1.61.1 knob; none -> off)
# ---------------------------------------------------------------------------

_THINKING_ALIASES: Dict[str, str] = {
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

_TIER_DEFAULT_THINKING: Dict[str, str] = {
    "cheap": "low",
    "balanced": "medium",
    "smart": "high",
    "auto": "medium",
    "direct": "medium",
}

# NIM operational notes (2026-11-27 90s slow-model & rate-limit probe):
# - Slow NIM endpoints (kimi-k3.1-pro, minimax-m3.1-flash, glm-5.3-flash) time out
#   at 90s on non-streaming /v1/chat/completions and 429 on concurrent bursts.
# - Never inject custom chat_template_kwargs overrides; rely on Goose native SSE
#   streaming (stream=true) and sequential scheduling (concurrency=1, >=15s cooldown,
#   fail-closed per-model timeout).
NIM_ORCHESTRATOR_POLICY: Dict[str, Any] = {
    "concurrency": 1,
    "cooldown_seconds": 15,
    "per_model_timeout_seconds": 90,
    "fail_closed_on_timeout": True,
    "endpoint_404_models": sorted(_NVIDIA_ENDPOINT_404_MODELS),
    "slow_streaming_only_models": [
        "moonshotai/kimi-k3.1-pro",
        "minimaxai/minimax-m3.1-flash",
        "z-ai/glm-5.3-flash",
    ],
}

# Layer 1: Ordered model-thinking capability rules:
# (provider_or_star, model_substring, spec_dict) — most specific first.
_MODEL_THINKING_SPECS: List[Tuple[str, str, Dict[str, Any]]] = [
    # --- Google Gemini 4 family (low/medium/high, cannot disable) ---
    ("*", "gemini-4-neon", {"vendor": "google", "mode": "configurable", "levels": ("low", "medium", "high"), "floor": "low", "can_disable": False}),
    ("*", "gemini-4-hydrogen", {"vendor": "google", "mode": "configurable", "levels": ("low", "medium", "high"), "floor": "low", "can_disable": False}),
    ("*", "gemini-4-carbon", {"vendor": "google", "mode": "configurable", "levels": ("low", "medium", "high"), "floor": "low", "can_disable": False}),
    ("*", "gemini-4-", {"vendor": "google", "mode": "configurable", "levels": ("low", "medium", "high"), "floor": "low", "can_disable": False}),
    # --- Google Gemini 3 family ---
    ("*", "gemini-3.8-flash", {"vendor": "google", "mode": "configurable", "levels": ("low", "medium", "high"), "floor": "low", "can_disable": False}),
    ("*", "gemini-3", {"vendor": "google", "mode": "configurable", "levels": ("none", "minimal", "low", "medium", "high"), "floor": "none", "can_disable": True}),
    # --- Anthropic Claude thinking models ---
    ("*", "claude-opus-5", {"vendor": "anthropic", "mode": "configurable", "levels": ("none", "low", "medium", "high"), "floor": "none", "can_disable": True}),
    ("*", "claude-fable-5", {"vendor": "anthropic", "mode": "configurable", "levels": ("none", "low", "medium", "high"), "floor": "none", "can_disable": True}),
    ("*", "claude-sonnet-5", {"vendor": "anthropic", "mode": "configurable", "levels": ("none", "low", "medium", "high"), "floor": "none", "can_disable": True}),
    ("*", "claude-opus-4", {"vendor": "anthropic", "mode": "configurable", "levels": ("none", "low", "medium", "high"), "floor": "none", "can_disable": True}),
    ("*", "claude-sonnet-4", {"vendor": "anthropic", "mode": "configurable", "levels": ("none", "low", "medium", "high"), "floor": "none", "can_disable": True}),
    ("*", "claude-3.7-sonnet", {"vendor": "anthropic", "mode": "configurable", "levels": ("none", "low", "medium", "high"), "floor": "none", "can_disable": True}),
    # --- OpenAI reasoning models ---
    ("*", "gpt-5", {"vendor": "openai", "mode": "configurable", "levels": ("low", "medium", "high"), "floor": "low", "can_disable": False}),
    ("*", "o4", {"vendor": "openai", "mode": "configurable", "levels": ("low", "medium", "high"), "floor": "low", "can_disable": False}),
    ("*", "o3", {"vendor": "openai", "mode": "configurable", "levels": ("low", "medium", "high"), "floor": "low", "can_disable": False}),
    ("*", "o1", {"vendor": "openai", "mode": "configurable", "levels": ("low", "medium", "high"), "floor": "low", "can_disable": False}),
    # --- NVIDIA NIM & Open-Weight reasoning models (probed 2026-11-27) ---
    ("*", "mistral-large-4", {"vendor": "mistralai", "mode": "configurable", "levels": ("low", "medium", "high"), "floor": "low", "can_disable": False}),
    ("*", "laguna-xs-2.1", {"vendor": "poolside", "mode": "opt_in", "levels": ("none", "high"), "floor": "none", "default_level": "none", "can_disable": True}),
    ("*", "step-5-preview", {"vendor": "stepfun-ai", "mode": "always_on", "levels": ("high",), "floor": "high", "can_disable": False}),
    ("*", "nemotron-3-ultra-550b-a55b", {"vendor": "nvidia", "mode": "always_on", "levels": ("high",), "floor": "high", "can_disable": False}),
    ("*", "nemotron-3.5-super-vl-120b-a12b", {"vendor": "nvidia", "mode": "always_on", "levels": ("high",), "floor": "high", "can_disable": False}),
    ("*", "nemotron-3-nano-omni-30b-a3b-reasoning", {"vendor": "nvidia", "mode": "always_on", "levels": ("high",), "floor": "high", "can_disable": False}),
    ("*", "nemotron-3.5-lightning-30b-a3b", {"vendor": "nvidia", "mode": "always_on", "levels": ("high",), "floor": "high", "can_disable": False}),
    ("*", "nemotron-3.5-bolt-e4b", {"vendor": "nvidia", "supported": False, "mode": "none", "levels": (), "floor": None, "can_disable": True}),
    ("*", "deepseek-r1", {"vendor": "deepseek", "mode": "configurable", "levels": ("low", "medium", "high"), "floor": "low", "can_disable": False}),
]

_DEFAULT_THINKING_SPEC: Dict[str, Any] = {
    "supported": False,
    "mode": "none",
    "levels": (),
    "floor": None,
    "can_disable": True,
}


def _infer_vendor(provider: str, model: str, spec: Optional[Dict[str, Any]] = None) -> str:
    if spec and spec.get("vendor"):
        return str(spec["vendor"]).strip().lower()
    if "/" in model:
        return model.split("/", 1)[0].strip().lower()
    ml = model.lower()
    if "gemini" in ml or "gemma" in ml:
        return "google"
    if "claude" in ml:
        return "anthropic"
    if ml.startswith(("gpt-", "o1", "o3", "o4")):
        return "openai"
    if "mistral" in ml:
        return "mistralai"
    if "deepseek" in ml:
        return "deepseek"
    if "grok" in ml:
        return "x-ai"
    return provider or "unknown"


def _infer_provider(provider: str, model: str, engine: str, vendor: str) -> str:
    if provider:
        return provider
    if engine == "goose":
        if vendor in ("google", "anthropic", "openai"):
            return vendor
        if "/" in model:
            return "nvidia"
        return "google"
    return "native"


def _lookup_cached_model_meta(
    provider: str, model: str, catalog_path: Optional[Path] = None
) -> Optional[Dict[str, Any]]:
    if provider != "openrouter":
        return None
    cpath = catalog_path or get_catalog_path()
    if not cpath.is_file():
        return None
    try:
        cached = json.loads(cpath.read_text(encoding="utf-8"))
    except Exception:
        return None
    meta_map = (cached.get("metadata") or {}).get("goose/openrouter")
    if not isinstance(meta_map, dict):
        return None
    entry = meta_map.get(model)
    if isinstance(entry, dict):
        return entry
    ml = model.lower()
    for k, v in meta_map.items():
        if str(k).lower() == ml and isinstance(v, dict):
            return v
    return None


def _thinking_spec_from_openrouter_meta(model: str, meta: Dict[str, Any]) -> Dict[str, Any]:
    vendor = model.split("/", 1)[0].strip().lower() if "/" in model else "openrouter"
    params = {str(p).lower() for p in (meta.get("supported_parameters") or [])}
    reasoning = meta.get("reasoning")
    has_reasoning = (
        "reasoning" in params
        or "reasoning_effort" in params
        or isinstance(reasoning, dict)
    )
    if not has_reasoning:
        return {
            "vendor": vendor,
            "supported": False,
            "mode": "none",
            "levels": (),
            "floor": None,
            "can_disable": True,
            "source": "openrouter_catalog",
        }

    rdict = reasoning if isinstance(reasoning, dict) else {}
    mandatory = bool(rdict.get("mandatory", False))
    raw_efforts = rdict.get("supported_efforts")
    if isinstance(raw_efforts, list) and raw_efforts:
        norm_levels = []
        for eff in raw_efforts:
            e = _THINKING_ALIASES.get(str(eff).strip().lower(), str(eff).strip().lower())
            if e and e not in norm_levels:
                norm_levels.append(e)
        levels = tuple(norm_levels) if norm_levels else ("low", "medium", "high")
    else:
        levels = ("low", "medium", "high") if mandatory else ("none", "low", "medium", "high")

    can_disable = (not mandatory) and ("none" in levels)
    if not can_disable and "none" in levels:
        levels = tuple(l for l in levels if l != "none") or ("low", "medium", "high")
    floor = "none" if can_disable else levels[0]
    return {
        "vendor": vendor,
        "supported": True,
        "mode": "configurable",
        "levels": levels,
        "floor": floor,
        "can_disable": can_disable,
        "source": "openrouter_catalog",
    }


def get_model_thinking_spec(
    provider: str, model: str, catalog_path: Optional[Path] = None
) -> Dict[str, Any]:
    """Layer 1: Return engine-agnostic thinking capability spec for (provider, model)."""
    prov = (provider or "").strip().lower()
    raw_mod = (model or "").strip()
    mod = raw_mod.lower()
    if ":" in mod and not prov:
        prov, raw_mod = raw_mod.split(":", 1)
        prov = prov.strip().lower()
        mod = raw_mod.strip().lower()

    if prov == "openrouter":
        cached_meta = _lookup_cached_model_meta(prov, raw_mod, catalog_path=catalog_path)
        if cached_meta is not None:
            return _thinking_spec_from_openrouter_meta(raw_mod, cached_meta)

    for rule_prov, rule_sub, spec in _MODEL_THINKING_SPECS:
        if rule_prov != "*" and rule_prov != prov:
            continue
        if rule_sub in mod:
            out = dict(spec)
            out.setdefault("supported", out.get("mode", "none") != "none")
            return out
    return dict(_DEFAULT_THINKING_SPEC)


def _is_llm_proxy_active(provider: str) -> bool:
    explicit = os.environ.get("ATOOLS_LLM_PROXY_ACTIVE", "").strip()
    if explicit:
        return explicit == "1"
    if (
        os.environ.get("ATOOLS_LLM_PROXY", "").strip() == "0"
        or os.environ.get("ATOOLS_NIM_PROXY", "").strip() == "0"
        or os.environ.get("ATOOLS_TEST_MODE", "").strip() == "1"
        or os.environ.get("PYTEST_CURRENT_TEST")
    ):
        return False
    if provider not in ("google_flex", "gemini_flex"):
        cfg = Path(f"/root/.config/goose/custom_providers/{provider}_proxy.json")
        if not cfg.is_file():
            return False
    port = int(os.environ.get("LLM_PROXY_PORT") or os.environ.get("NIM_PROXY_PORT") or "18432")
    import socket
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.05):
            return True
    except OSError:
        return False


def check_engine_thinking_wire(
    engine: str,
    provider: str,
    vendor: str,
    model: str,
    spec: Dict[str, Any],
) -> Tuple[bool, str]:
    """Layer 2: Empirically verified wire forwarding status for (engine, provider, model)."""
    eng = canonical_engine(engine) or (engine or "goose").strip().lower()
    prov = (provider or "").strip().lower()
    ml = (model or "").strip().lower()
    mode = str(spec.get("mode") or "none")

    if not spec.get("supported", False) or mode == "none":
        return False, f"{prov}:{model} does not support configurable thinking levels"

    if mode == "always_on":
        return (
            False,
            f"{prov}:{model} runs always-on reasoning by default with no configurable thinking level control",
        )

    if eng != "goose":
        return (
            False,
            f"engine '{eng}' does not have a verified --thinking wire adapter for {prov}:{model}",
        )

    # Verified Goose 1.61.1 wire matrix (empirical loopback HTTP capture):
    # - google: gemini-3* -> generationConfig.thinkingConfig.thinkingLevel (SUPPORTED)
    # - google: gemini-4-* -> generationConfig.thinkingConfig.thinkingLevel (SUPPORTED in Goose >=1.61.1, PR #13673)
    # - anthropic: claude-* -> output_config.effort / thinking.type=disabled (SUPPORTED)
    # - openai: o1/o3/o4/gpt-5 -> reasoning.effort (SUPPORTED)
    # - openrouter: anthropic/* -> reasoning.effort (SUPPORTED)
    # - openrouter: google/gemini-4* -> reasoning unverified on wire (UPSTREAM GOOSE GAP)
    # - nvidia (OpenAiCompatibleProvider): GOOSE_THINKING_EFFORT omitted on /v1/chat/completions (UPSTREAM GOOSE GAP)
    if prov == "google":
        if "gemini-4-" in ml or "gemini-3" in ml:
            return True, ""
        return (
            False,
            f"upstream Goose 1.61.1 google provider has no verified thinkingConfig wire mapping for {model}",
        )

    if prov == "anthropic" and vendor == "anthropic":
        return True, ""

    if prov == "openai" and vendor == "openai":
        return True, ""

    proxy_active = _is_llm_proxy_active(prov)

    if prov == "openrouter":
        if proxy_active:
            return True, ""
        if "gemini-4-" in ml:
            return (
                False,
                (
                    f"upstream Goose omits reasoning on the wire for openrouter:{model}; "
                    f"enable atools-llm-proxy (ATOOLS_LLM_PROXY_ACTIVE=1) or omit --thinking"
                ),
            )
        if vendor in ("anthropic", "openai") or "gemini-3" in ml:
            return True, ""
        return (
            False,
            f"upstream Goose openrouter provider has no native reasoning wire mapping for {model}; enable atools-llm-proxy",
        )

    if prov == "nvidia":
        if proxy_active:
            return True, ""
        return (
            False,
            (
                f"upstream Goose OpenAiCompatibleProvider omits reasoning_effort on "
                f"/v1/chat/completions for nvidia:{model}; enable atools-llm-proxy (ATOOLS_LLM_PROXY_ACTIVE=1)"
            ),
        )

    if prov in ("gemini_flex", "google_flex"):
        if proxy_active:
            return True, ""
        return (
            False,
            (
                f"{prov}:{model} requires active atools-llm-proxy (ATOOLS_LLM_PROXY_ACTIVE=1) on :18432 to inject serviceTier=flex natively"
            ),
        )

    return (
        False,
        f"upstream Goose 1.60.1 provider '{prov}' has no verified thinking wire forwarding for {model}",
    )


def resolve_thinking(
    provider: str,
    model: str,
    tier: str = "balanced",
    requested: Optional[str] = None,
    role: Optional[str] = None,
    engine: str = "goose",
) -> Dict[str, Any]:
    """Resolve unified (engine, provider, vendor, model, thinking) with fail-fast wire checks."""
    eng = canonical_engine(engine) or (engine or "goose").strip().lower()
    prov = (provider or "").strip().lower()
    mod = (model or "").strip()
    if ":" in mod and not prov:
        prov, mod = mod.split(":", 1)
        prov = prov.strip().lower()

    spec = get_model_thinking_spec(prov, mod)
    vendor = _infer_vendor(prov, mod, spec)
    prov = _infer_provider(prov, mod, eng, vendor)
    supported = bool(spec.get("supported", False))
    mode = str(spec.get("mode") or "none")
    raw_req = (requested or "").strip().lower()

    if not supported or mode == "none":
        gap_msg = f"{prov}:{mod} does not support thinking levels"
        return {
            "engine": eng,
            "provider": prov,
            "vendor": vendor,
            "model": mod,
            "mode": mode,
            "thinking": None,
            "effort": None,
            "supported": False,
            "wire_supported": False,
            "fail_fast": bool(raw_req),
            "error": gap_msg if raw_req else "",
            "clamped": False,
            "reason": "",
            "env": {},
        }

    levels = tuple(spec.get("levels") or ("low", "medium", "high"))
    floor = str(spec.get("floor") or levels[0])
    role_norm = (role or "").strip().upper()

    if raw_req:
        norm = _THINKING_ALIASES.get(raw_req, raw_req)
    elif mode == "opt_in" and spec.get("default_level"):
        norm = str(spec["default_level"])
    elif mode == "always_on":
        norm = floor
    elif role_norm == "L2":
        norm = "low"
    elif role_norm == "L1":
        tier_eff = _TIER_DEFAULT_THINKING.get((tier or "balanced").strip().lower(), "medium")
        norm = "medium" if tier_eff == "low" else tier_eff
    else:
        norm = _TIER_DEFAULT_THINKING.get((tier or "balanced").strip().lower(), "medium")

    clamped = False
    reason = ""
    if norm not in levels:
        if norm == "none" and not spec.get("can_disable", True):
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

    wire_supported, wire_gap = check_engine_thinking_wire(eng, prov, vendor, mod, spec)
    fail_fast = bool(raw_req and not wire_supported)
    error = wire_gap if fail_fast else ""

    env: Dict[str, str] = {}
    if wire_supported:
        env["ATOOLS_THINKING"] = norm
        if eng == "goose":
            env["GOOSE_THINKING_EFFORT"] = "off" if norm == "none" else norm

    return {
        "engine": eng,
        "provider": prov,
        "vendor": vendor,
        "model": mod,
        "mode": mode,
        "thinking": norm,
        "effort": norm,
        "supported": True,
        "wire_supported": wire_supported,
        "fail_fast": fail_fast,
        "error": error,
        "clamped": clamped,
        "reason": reason,
        "env": env,
    }


# Compatibility aliases
get_reasoning_capability = get_model_thinking_spec
resolve_reasoning_effort = resolve_thinking


if __name__ == "__main__":
    sys.exit(main())
