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

from router.model_resolver.discovery import _NVIDIA_ENDPOINT_404_MODELS

def _mr_facade():
    mod = sys.modules.get("router.model_resolver")
    if mod is None:
        import router.model_resolver as mod
    return mod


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
    # --- xAI Grok reasoning models ---
    ("*", "grok-4.7", {"vendor": "x-ai", "mode": "configurable", "levels": ("low", "medium", "high", "xhigh"), "floor": "low", "can_disable": False}),
    ("*", "grok-4.6", {"vendor": "x-ai", "mode": "configurable", "levels": ("low", "medium", "high", "xhigh"), "floor": "low", "can_disable": False}),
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
    cpath = catalog_path or _mr_facade().get_catalog_path()
    if not cpath.is_file():
        return None
    try:
        cached = _mr_facade().json.loads(cpath.read_text(encoding="utf-8"))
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
        aliases = _mr_facade()._THINKING_ALIASES
        for eff in raw_efforts:
            e = aliases.get(str(eff).strip().lower(), str(eff).strip().lower())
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
        cached_meta = _mr_facade()._lookup_cached_model_meta(prov, raw_mod, catalog_path=catalog_path)
        if cached_meta is not None:
            return _mr_facade()._thinking_spec_from_openrouter_meta(raw_mod, cached_meta)
    for rule_prov, rule_sub, spec in _mr_facade()._MODEL_THINKING_SPECS:
        if rule_prov != "*" and rule_prov != prov:
            continue
        if rule_sub in mod:
            out = dict(spec)
            out.setdefault("supported", out.get("mode", "none") != "none")
            return out
    return dict(_mr_facade()._DEFAULT_THINKING_SPEC)

def _is_llm_proxy_active(provider: str) -> bool:
    env = _mr_facade().os.environ
    explicit = env.get("ATOOLS_LLM_PROXY_ACTIVE", "").strip()
    if explicit:
        return explicit == "1"
    if (
        env.get("ATOOLS_LLM_PROXY", "").strip() == "0"
        or env.get("ATOOLS_NIM_PROXY", "").strip() == "0"
        or env.get("ATOOLS_TEST_MODE", "").strip() == "1"
        or env.get("PYTEST_CURRENT_TEST")
    ):
        return False
    if provider not in ("google_flex", "gemini_flex"):
        cfg = _mr_facade().Path(f"/root/.config/goose/custom_providers/{provider}_proxy.json")
        if not cfg.is_file():
            return False
    port = int(env.get("LLM_PROXY_PORT") or env.get("NIM_PROXY_PORT") or "18432")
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
    eng = _mr_facade().canonical_engine(engine) or (engine or "goose").strip().lower()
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

    if eng == "grok":
        return True, ""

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

    proxy_active = _mr_facade()._is_llm_proxy_active(prov)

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
    eng = _mr_facade().canonical_engine(engine) or (engine or "goose").strip().lower()
    prov = (provider or "").strip().lower()
    mod = (model or "").strip()
    if ":" in mod and not prov:
        prov, mod = mod.split(":", 1)
        prov = prov.strip().lower()

    spec = _mr_facade().get_model_thinking_spec(prov, mod)
    vendor = _mr_facade()._infer_vendor(prov, mod, spec)
    prov = _mr_facade()._infer_provider(prov, mod, eng, vendor)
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
        if raw_req == "xhigh" and "xhigh" in levels:
            norm = "xhigh"
        else:
            norm = _mr_facade()._THINKING_ALIASES.get(raw_req, raw_req)
    elif mode == "opt_in" and spec.get("default_level"):
        norm = str(spec["default_level"])
    elif mode == "always_on":
        norm = floor
    elif role_norm == "L2":
        norm = "low"
    elif role_norm == "L1":
        tier_eff = _mr_facade()._TIER_DEFAULT_THINKING.get((tier or "balanced").strip().lower(), "medium")
        norm = "medium" if tier_eff == "low" else tier_eff
    else:
        norm = _mr_facade()._TIER_DEFAULT_THINKING.get((tier or "balanced").strip().lower(), "medium")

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

    wire_supported, wire_gap = _mr_facade().check_engine_thinking_wire(eng, prov, vendor, mod, spec)
    fail_fast = bool(raw_req and not wire_supported)
    error = wire_gap if fail_fast else ""

    env: Dict[str, str] = {}
    if wire_supported:
        env["ATOOLS_THINKING"] = norm
        if eng == "goose":
            env["GOOSE_THINKING_EFFORT"] = "off" if norm == "none" else norm

    result: Dict[str, Any] = {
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
    if eng == "grok" and raw_req and wire_supported:
        from router.grok_cli import rewrite_grok_model_for_thinking
        result["dispatch_model"] = rewrite_grok_model_for_thinking(mod, norm)
        result["override_tier"] = "direct"
    return result

# Compatibility aliases
get_reasoning_capability = get_model_thinking_spec

resolve_reasoning_effort = resolve_thinking
