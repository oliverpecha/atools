"""LiteLLM Python SDK adapter supporting 100+ providers, reasoning_effort, and streaming usage."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Dict, Optional, Tuple

from ..schema import AdapterResult, RunSpec, SuiteConfig
from .base import (
    BaseAdapter,
    HeartbeatFn,
    is_known_nvidia_404,
    load_secret_from_env_or_dotenv,
)

_PROVIDER_KEY_ENVS: Dict[str, Tuple[str, ...]] = {
    "nvidia_nim": ("NVIDIA_NIM_API_KEY", "NVIDIA_API_KEY", "NGC_API_KEY"),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "openrouter": ("OPENROUTER_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
    "anthropic": ("ANTHROPIC_API_KEY",),
}


def normalize_litellm_model(model: str) -> str:
    """Normalize atools provider:model syntax into LiteLLM provider/model syntax."""
    if model.startswith("nvidia:"):
        return "nvidia_nim/" + model.split(":", 1)[1]
    if model.startswith("google:"):
        return "gemini/" + model.split(":", 1)[1]
    if ":" in model and "/" not in model.split(":", 1)[0]:
        prov, rest = model.split(":", 1)
        return f"{prov}/{rest}"
    return model


def _resolve_key_envs(litellm_model: str, spec: RunSpec) -> Tuple[str, ...]:
    if spec.params.get("api_key_envs"):
        return tuple(spec.params["api_key_envs"])
    prov = litellm_model.split("/", 1)[0] if "/" in litellm_model else ""
    return _PROVIDER_KEY_ENVS.get(prov, (f"{prov.upper()}_API_KEY",) if prov else ())


class LiteLLMAdapter(BaseAdapter):
    name = "litellm"

    def preflight(self, spec: RunSpec) -> tuple[bool, str]:
        if is_known_nvidia_404(spec.model):
            return True, f"known NVIDIA NIM 404 (will emit clean 404 stub): {spec.model}"
        try:
            import litellm  # noqa: F401
        except ImportError:
            return (
                False,
                "litellm Python package not installed (install with `pip install litellm` "
                "or switch adapter to `direct_openai_sse`)",
            )
        litellm_model = normalize_litellm_model(spec.model)
        env_names = _resolve_key_envs(litellm_model, spec)
        has_key = True if not env_names else bool(load_secret_from_env_or_dotenv(env_names))
        if not has_key:
            return False, f"Missing API key in {env_names} for {litellm_model}"
        return True, f"litellm ready for {litellm_model} (key_present={has_key})"

    def run(
        self,
        suite: SuiteConfig,
        spec: RunSpec,
        staged_prompt: str,
        work_dir: Path,
        heartbeat: Optional[HeartbeatFn] = None,
    ) -> AdapterResult:
        if is_known_nvidia_404(spec.model):
            return AdapterResult(
                ok=False,
                exit_code=404,
                elapsed_sec=0.0,
                raw_output="",
                content="",
                extra_meta={"pre_filtered_404": True, "http_status": 404},
                error=f"NVIDIA NIM endpoint HTTP 404 (pre-filtered via model_resolver): {spec.model}",
            )

        try:
            import litellm
        except ImportError as exc:
            return AdapterResult(
                ok=False,
                exit_code=2,
                elapsed_sec=0.0,
                raw_output="",
                content="",
                error=f"litellm not installed (pip install litellm or use direct_openai_sse): {exc}",
            )

        litellm_model = normalize_litellm_model(spec.model)
        env_names = _resolve_key_envs(litellm_model, spec)
        api_key = load_secret_from_env_or_dotenv(env_names) if env_names else None

        messages = []
        if suite.system_prompt:
            messages.append({"role": "system", "content": suite.system_prompt})
        messages.append({"role": "user", "content": staged_prompt})

        kwargs: dict = {
            "model": litellm_model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
            "max_tokens": int(spec.params.get("max_tokens", 65536)),
            "temperature": float(spec.params.get("temperature", 0.2)),
            "timeout": int(spec.params.get("sock_timeout_sec", 600)),
        }
        if api_key:
            kwargs["api_key"] = api_key
        if "reasoning_effort" in spec.params:
            kwargs["reasoning_effort"] = spec.params["reasoning_effort"]
            allowed = list(spec.params.get("allowed_openai_params") or [])
            if "reasoning_effort" not in allowed:
                allowed.append("reasoning_effort")
            kwargs["allowed_openai_params"] = allowed
        elif spec.params.get("allowed_openai_params"):
            kwargs["allowed_openai_params"] = list(spec.params["allowed_openai_params"])
        if "api_base" in spec.params:
            kwargs["api_base"] = spec.params["api_base"]

        extra_body = dict(spec.params.get("extra_body") or {})
        if isinstance(spec.params.get("chat_template_kwargs"), dict):
            extra_body["chat_template_kwargs"] = spec.params["chat_template_kwargs"]
        if extra_body:
            kwargs["extra_body"] = extra_body

        hb_interval = float(spec.params.get("heartbeat_sec", 30))
        t0 = time.monotonic()
        last_hb = t0
        r_parts, c_parts = [], []
        r_chars = c_chars = 0
        finish_reason = None
        usage: dict = {}

        try:
            stream = litellm.completion(**kwargs)
            for chunk in stream:
                c_usage = getattr(chunk, "usage", None)
                if c_usage:
                    usage = c_usage.model_dump() if hasattr(c_usage, "model_dump") else dict(c_usage)
                choices = getattr(chunk, "choices", None) or []
                if choices:
                    c0 = choices[0]
                    if getattr(c0, "finish_reason", None):
                        finish_reason = c0.finish_reason
                    delta = getattr(c0, "delta", None)
                    if delta is not None:
                        rc = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None) or ""
                        if rc:
                            r_parts.append(rc)
                            r_chars += len(rc)
                        ct = getattr(delta, "content", None) or ""
                        if ct:
                            c_parts.append(ct)
                            c_chars += len(ct)
                now = time.monotonic()
                if heartbeat and (now - last_hb >= hb_interval):
                    last_hb = now
                    heartbeat(spec.slug, int(now - t0), r_chars, c_chars)
        except Exception as e:
            status_code = getattr(e, "status_code", None)
            return AdapterResult(
                ok=False,
                exit_code=404 if status_code == 404 else 1,
                elapsed_sec=round(time.monotonic() - t0, 1),
                raw_output=str(e),
                content="",
                extra_meta={"litellm_model": litellm_model, "http_status": status_code},
                error=f"{type(e).__name__}: {e}",
            )

        content = "".join(c_parts)
        reasoning = "".join(r_parts)
        run_dir = work_dir / "runs" / spec.slug
        run_dir.mkdir(parents=True, exist_ok=True)
        if reasoning:
            (run_dir / "reasoning.txt").write_text(reasoning, encoding="utf-8")

        return AdapterResult(
            ok=True,
            exit_code=0,
            elapsed_sec=round(time.monotonic() - t0, 1),
            raw_output=content,
            content=content,
            reasoning=reasoning,
            finish_reason=finish_reason,
            usage=usage,
            extra_meta={"litellm_model": litellm_model},
        )
