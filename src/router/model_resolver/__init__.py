"""Public package facade for router model discovery, resolution, and thinking policy."""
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

from router.model_resolver.discovery import (
    DEFAULT_ROUTE_PRIORITY,
    DEFAULT_CATALOG_TTL_SECONDS,
    ENGINE_ALIASES,
    PROVIDER_ENV_KEYS,
    CLI_BINARIES,
    get_config_path,
    get_catalog_path,
    get_env_file_path,
    load_env_keys,
    load_route_priority,
    canonical_engine,
    _has_provider_key,
    _find_cli_binary,
    _http_get_json,
    _NVIDIA_ENDPOINT_404_MODELS,
    _discover_nvidia_models,
    _discover_google_models,
    _discover_openrouter_catalog,
    _discover_openrouter_models,
    _discover_anthropic_models,
    _discover_openai_models,
    _discover_grok_cli_models,
    _discover_cursor_cli_models,
    _custom_goose_provider_path,
    _discover_custom_goose_models,
    discover_route_models,
    load_or_refresh_catalog,
)

from router.model_resolver.resolver import (
    _parse_model_spec,
    _format_dispatch_model,
    resolve_model,
    main,
)

from router.model_resolver.thinking import (
    _THINKING_ALIASES,
    _TIER_DEFAULT_THINKING,
    NIM_ORCHESTRATOR_POLICY,
    _MODEL_THINKING_SPECS,
    _DEFAULT_THINKING_SPEC,
    _infer_vendor,
    _infer_provider,
    _lookup_cached_model_meta,
    _thinking_spec_from_openrouter_meta,
    get_model_thinking_spec,
    _is_llm_proxy_active,
    check_engine_thinking_wire,
    resolve_thinking,
    get_reasoning_capability,
    resolve_reasoning_effort,
)
