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


DEFAULT_ROUTE_PRIORITY: List[str] = [
    "goose/nvidia",
    "goose/google",
    "grok/native",
    "goose/openrouter",
    "claude/native",
    "codex/native",
]

DEFAULT_CATALOG_TTL_SECONDS = 3600

ENGINE_ALIASES: Dict[str, str] = {
    "grok": "grok",
    "grok-cli": "grok",
    "cursor": "grok",
    "cursor-agent": "grok",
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
    "xai": ("XAI_API_KEY",),
}

CLI_BINARIES: Dict[str, Tuple[str, ...]] = {
    "grok": ("grok",),
    "claude": ("claude",),
    "codex": ("codex",),
    "agy": ("agy",),
    "goose": ("goose",),
}

def get_config_path() -> Path:
    explicit = _mr_facade().os.environ.get("ATOOLS_CONFIG")
    if explicit:
        return Path(explicit).expanduser()
    primary = Path.home() / ".atools" / "arouter" / "config.json"
    if primary.is_file():
        return primary
    return Path.home() / ".atools" / "arouter-config.json"

def get_catalog_path() -> Path:
    return Path(
        _mr_facade().os.environ.get("ATOOLS_MODEL_CATALOG", str(Path.home() / ".atools" / "model_catalog.json"))
    ).expanduser()

def get_env_file_path() -> Path:
    return Path(_mr_facade().os.environ.get("ATOOLS_ENV_FILE", "/root/.env"))

def load_env_keys(env_file: Optional[Path] = None) -> Dict[str, str]:
    """Return merged env vars from env_file (/root/.env) and os.environ (os.environ wins)."""
    merged: Dict[str, str] = {}
    ef = env_file or _mr_facade().get_env_file_path()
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
    for k, v in _mr_facade().os.environ.items():
        if v:
            merged[k] = v
    return merged

def load_route_priority(config_path: Optional[Path] = None) -> List[str]:
    cfg_path = config_path or _mr_facade().get_config_path()
    if cfg_path.is_file():
        try:
            data = _mr_facade().json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                rp = data.get("route_priority")
                if isinstance(rp, list) and all(isinstance(x, str) and "/" in x for x in rp):
                    out: List[str] = []
                    for item in rp:
                        norm = "grok/native" if item.strip().lower() in ("cursor/native", "cursor-agent/native") else item
                        if norm not in out:
                            out.append(norm)
                    return out
        except Exception:
            pass
    return list(_mr_facade().DEFAULT_ROUTE_PRIORITY)

def canonical_engine(engine: Optional[str]) -> Optional[str]:
    if not engine:
        return None
    low = engine.strip().lower()
    return _mr_facade().ENGINE_ALIASES.get(low, low)

def _has_provider_key(provider: str, env_map: Dict[str, str]) -> Optional[str]:
    for key_name in _mr_facade().PROVIDER_ENV_KEYS.get(provider, ()):
        val = env_map.get(key_name, "").strip()
        if val:
            return val
    return None

def _find_cli_binary(engine: str) -> Optional[str]:
    if engine == "grok":
        from router.grok_cli import resolve_grok_binary
        binary, _err = resolve_grok_binary(
            env=_mr_facade().os.environ,
            which_fn=_mr_facade().shutil.which,
        )
        return binary
    for candidate in _mr_facade().CLI_BINARIES.get(engine, (engine,)):
        found = _mr_facade().shutil.which(candidate)
        if found:
            return found
    return None

def _http_get_json(url: str, headers: Optional[Dict[str, str]] = None, timeout: float = 8.0) -> Any:
    req = _mr_facade().urllib.request.Request(url, headers=headers or {}, method="GET")
    with _mr_facade().urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return _mr_facade().json.loads(raw)

# Models advertised by NIM /v1/models that return HTTP 404 on /v1/chat/completions
_NVIDIA_ENDPOINT_404_MODELS = frozenset({
    "google/gemma-3-12b-it",
    "google/gemma-3-4b-it",
})

def _discover_nvidia_models(api_key: str) -> List[str]:
    data = _mr_facade()._http_get_json(
        "https://integrate.api.nvidia.com/v1/models",
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
    )
    items = data.get("data", []) if isinstance(data, dict) else []
    return sorted({
        str(m["id"]).strip()
        for m in items
        if isinstance(m, dict)
        and m.get("id")
        and str(m["id"]).strip().lower() not in _mr_facade()._NVIDIA_ENDPOINT_404_MODELS
    })

def _discover_google_models(api_key: str) -> List[str]:
    data = _mr_facade()._http_get_json(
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
    data = _mr_facade()._http_get_json(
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
    models, _ = _mr_facade()._discover_openrouter_catalog(api_key)
    return models

def _discover_anthropic_models(api_key: str) -> List[str]:
    data = _mr_facade()._http_get_json(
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
    data = _mr_facade()._http_get_json(
        "https://api.openai.com/v1/models",
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
    )
    items = data.get("data", []) if isinstance(data, dict) else []
    return sorted({str(m["id"]).strip() for m in items if isinstance(m, dict) and m.get("id")})

def _discover_grok_cli_models(binary: str, env_map: Optional[Dict[str, str]] = None) -> List[str]:
    from router.grok_cli import expand_grok_discovered_models, parse_grok_models_output
    run_env = dict(_mr_facade().os.environ)
    if env_map:
        run_env.update(env_map)
    try:
        res = _mr_facade().subprocess.run(
            [binary, "models"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env=run_env,
        )
    except Exception:
        return []
    if res.returncode != 0:
        return []
    return expand_grok_discovered_models(parse_grok_models_output(res.stdout, res.stderr))


def _discover_cursor_cli_models(binary: str) -> List[str]:
    """Deprecated compatibility alias forwarding to _discover_grok_cli_models."""
    return _mr_facade()._discover_grok_cli_models(binary)

def _custom_goose_provider_path(provider: str) -> Path:
    cand = _mr_facade().Path.home() / ".config" / "goose" / "custom_providers" / f"{provider}.json"
    if cand.is_file():
        return cand
    return _mr_facade().Path("/root/.config/goose/custom_providers") / f"{provider}.json"


def _discover_custom_goose_models(provider: str, env_map: Dict[str, str]) -> Optional[List[str]]:
    cfg = _mr_facade()._custom_goose_provider_path(provider)
    if not cfg.is_file():
        return None
    try:
        data = _mr_facade().json.loads(cfg.read_text(encoding="utf-8"))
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
    engine = _mr_facade().canonical_engine(engine) or engine

    if engine == "goose":
        if not _mr_facade()._find_cli_binary("goose"):
            return None
        if provider in ("google_flex", "gemini_flex"):
            g_key = _mr_facade()._has_provider_key("google", env_map)
            if g_key:
                try:
                    base_models = _mr_facade()._discover_google_models(g_key)
                except Exception:
                    base_models = []
                custom_models = _mr_facade()._discover_custom_goose_models(provider, env_map) or []
                merged = set(base_models) | {f"{m}-flex" for m in base_models if m.startswith("gemini-")} | set(custom_models)
                return sorted(merged)
        custom_models = _mr_facade()._discover_custom_goose_models(provider, env_map)
        if custom_models is not None:
            return custom_models
        api_key = _mr_facade()._has_provider_key(provider, env_map)
        if not api_key:
            return None
        try:
            if provider == "nvidia":
                return _mr_facade()._discover_nvidia_models(api_key)
            if provider == "google":
                return _mr_facade()._discover_google_models(api_key)
            if provider == "openrouter":
                return _mr_facade()._discover_openrouter_models(api_key)
            if provider == "anthropic":
                return _mr_facade()._discover_anthropic_models(api_key)
            if provider == "openai":
                return _mr_facade()._discover_openai_models(api_key)
        except Exception:
            return []
        return []

    # Local CLI engines (cursor/native, claude/native, codex/native, agy/native)
    binary = _mr_facade()._find_cli_binary(engine)
    if not binary:
        return None
    if engine == "grok":
        return _mr_facade()._discover_grok_cli_models(binary, env_map=env_map)
    if engine == "claude":
        api_key = _mr_facade()._has_provider_key("anthropic", env_map)
        if api_key:
            try:
                return _mr_facade()._discover_anthropic_models(api_key)
            except Exception:
                return []
        return []
    if engine == "codex":
        api_key = _mr_facade()._has_provider_key("openai", env_map)
        if api_key:
            try:
                return _mr_facade()._discover_openai_models(api_key)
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
    cpath = catalog_path or _mr_facade().get_catalog_path()
    route_list = list(routes) if routes is not None else _mr_facade().load_route_priority()
    now = _mr_facade().time.time()

    if not force_refresh and cpath.is_file():
        try:
            cached = _mr_facade().json.loads(cpath.read_text(encoding="utf-8"))
            if (
                isinstance(cached, dict)
                and isinstance(cached.get("routes"), dict)
                and (now - float(cached.get("fetched_at", 0))) < ttl_seconds
                and not ("grok/native" in route_list and "grok/native" not in cached["routes"] and "cursor/native" in cached["routes"])
            ):
                return cached
        except Exception:
            pass

    env_map = _mr_facade().load_env_keys(env_file=env_file)
    discovered: Dict[str, List[str]] = {}
    metadata: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for route in route_list:
        if route == "goose/openrouter" and _mr_facade()._find_cli_binary("goose"):
            api_key = _mr_facade()._has_provider_key("openrouter", env_map)
            if api_key:
                try:
                    models, meta = _mr_facade()._discover_openrouter_catalog(api_key)
                    discovered[route] = models
                    metadata[route] = meta
                except Exception:
                    discovered[route] = []
                continue
        models = _mr_facade().discover_route_models(route, env_map)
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
        cpath.write_text(_mr_facade().json.dumps(payload, indent=2), encoding="utf-8")
    except OSError:
        pass
    return payload
