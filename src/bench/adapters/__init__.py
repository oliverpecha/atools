"""Adapter registry for abench engines."""
from __future__ import annotations

from typing import Dict, Optional, Type

from .arouter_goose import ArouterGooseAdapter
from .base import (
    BaseAdapter,
    HeartbeatFn,
    get_nvidia_404_models,
    is_known_nvidia_404,
    load_secret_from_env_or_dotenv,
)
from .cursor_cli import CursorCliAdapter
from .grok_cli import GrokCliAdapter
from .direct_openai_sse import DirectOpenAISSEAdapter
from .litellm_adapter import LiteLLMAdapter

ADAPTER_REGISTRY: Dict[str, Type[BaseAdapter]] = {
    "arouter_goose": ArouterGooseAdapter,
    "litellm": LiteLLMAdapter,
    "direct_openai_sse": DirectOpenAISSEAdapter,
    "grok_cli": GrokCliAdapter,
    "cursor_cli": CursorCliAdapter,
}


def register_adapter(name: str, adapter_cls: Type[BaseAdapter]) -> None:
    """Register a custom or drop-in adapter class by name."""
    ADAPTER_REGISTRY[name] = adapter_cls


def get_adapter(name: str) -> Optional[Type[BaseAdapter]]:
    return ADAPTER_REGISTRY.get(name)


__all__ = [
    "ADAPTER_REGISTRY",
    "BaseAdapter",
    "HeartbeatFn",
    "get_adapter",
    "get_nvidia_404_models",
    "is_known_nvidia_404",
    "load_secret_from_env_or_dotenv",
    "register_adapter",
]
