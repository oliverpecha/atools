"""Zero-dependency OpenAI-compatible SSE adapter (proven on NVIDIA NIM GLM-5.3-Flash)."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, Optional

from ..schema import AdapterResult, RunSpec, SuiteConfig
from .base import (
    BaseAdapter,
    HeartbeatFn,
    is_known_nvidia_404,
    load_secret_from_env_or_dotenv,
)

PROVIDER_DEFAULTS: Dict[str, tuple[str, tuple[str, ...]]] = {
    "nvidia": ("https://integrate.api.nvidia.com/v1/chat/completions", ("NVIDIA_API_KEY", "NGC_API_KEY")),
    "openrouter": ("https://openrouter.ai/api/v1/chat/completions", ("OPENROUTER_API_KEY",)),
    "openai": ("https://api.openai.com/v1/chat/completions", ("OPENAI_API_KEY",)),
    "ollama": ("http://127.0.0.1:11434/v1/chat/completions", ()),
    "vllm": ("http://127.0.0.1:8000/v1/chat/completions", ()),
}


def _normalize_chat_url(raw_url: str) -> str:
    u = raw_url.strip().rstrip("/")
    if not u:
        return ""
    if u.endswith("/chat/completions"):
        return u
    if u.endswith("/v1"):
        return u + "/chat/completions"
    return u + "/v1/chat/completions"


def _resolve_endpoint(spec: RunSpec) -> tuple[str, str, str, tuple[str, ...]]:
    if ":" in spec.model:
        provider, model_id = spec.model.split(":", 1)
    else:
        provider, model_id = str(spec.params.get("provider") or "nvidia"), spec.model
    default_url, default_envs = PROVIDER_DEFAULTS.get(
        provider,
        ("", (f"{provider.upper()}_API_KEY",)),
    )
    explicit_url = spec.params.get("api_url") or spec.params.get("api_base")
    api_url = _normalize_chat_url(str(explicit_url)) if explicit_url else default_url
    env_names = tuple(spec.params.get("api_key_envs") or default_envs)
    return provider, api_url, model_id, env_names


class DirectOpenAISSEAdapter(BaseAdapter):
    name = "direct_openai_sse"

    def preflight(self, spec: RunSpec) -> tuple[bool, str]:
        if is_known_nvidia_404(spec.model):
            return True, f"known NVIDIA NIM 404 (will emit clean 404 stub): {spec.model}"
        _, api_url, _, env_names = _resolve_endpoint(spec)
        if not api_url:
            return False, "No api_url/api_base configured for provider"
        if env_names and not load_secret_from_env_or_dotenv(env_names):
            return False, f"Missing API key in {env_names}"
        auth_note = "key_present=True" if env_names else "auth=none"
        return True, f"endpoint={api_url} {auth_note}"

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

        _, api_url, model_id, env_names = _resolve_endpoint(spec)
        if not api_url:
            return AdapterResult(
                ok=False,
                exit_code=2,
                elapsed_sec=0.0,
                raw_output="",
                content="",
                error="No api_url/api_base configured for direct_openai_sse",
            )

        api_key = load_secret_from_env_or_dotenv(env_names) if env_names else ""
        if env_names and not api_key:
            return AdapterResult(
                ok=False,
                exit_code=2,
                elapsed_sec=0.0,
                raw_output="",
                content="",
                error=f"Missing API key ({env_names})",
            )

        messages = []
        if suite.system_prompt:
            messages.append({"role": "system", "content": suite.system_prompt})
        messages.append({"role": "user", "content": staged_prompt})

        payload: dict = {
            "model": model_id,
            "messages": messages,
            "max_tokens": int(spec.params.get("max_tokens", 65536)),
            "temperature": float(spec.params.get("temperature", 0.2)),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if "reasoning_effort" in spec.params:
            payload["reasoning_effort"] = spec.params["reasoning_effort"]
        if isinstance(spec.params.get("chat_template_kwargs"), dict):
            payload["chat_template_kwargs"] = spec.params["chat_template_kwargs"]
        if isinstance(spec.params.get("extra_body"), dict):
            payload.update(spec.params["extra_body"])

        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        req = urllib.request.Request(
            api_url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )

        sock_timeout = int(spec.params.get("sock_timeout_sec", 600))
        hb_interval = float(spec.params.get("heartbeat_sec", 30))
        t0 = time.monotonic()
        last_hb = t0
        r_parts, c_parts = [], []
        r_chars = c_chars = 0
        finish_reason = None
        usage: dict = {}

        try:
            with urllib.request.urlopen(req, timeout=sock_timeout) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        obj = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(obj.get("usage"), dict):
                        usage = obj["usage"]
                    choices = obj.get("choices") or []
                    if choices:
                        c0 = choices[0]
                        if c0.get("finish_reason"):
                            finish_reason = c0["finish_reason"]
                        delta = c0.get("delta") or {}
                        rc = delta.get("reasoning_content") or delta.get("reasoning") or ""
                        if rc:
                            r_parts.append(rc)
                            r_chars += len(rc)
                        ct = delta.get("content") or ""
                        if ct:
                            c_parts.append(ct)
                            c_chars += len(ct)
                    now = time.monotonic()
                    if heartbeat and (now - last_hb >= hb_interval):
                        last_hb = now
                        heartbeat(spec.slug, int(now - t0), r_chars, c_chars)
        except urllib.error.HTTPError as e:
            err_body = ""
            try:
                err_body = e.read().decode("utf-8", errors="replace")[:600]
            except Exception:
                pass
            return AdapterResult(
                ok=False,
                exit_code=404 if e.code == 404 else 1,
                elapsed_sec=round(time.monotonic() - t0, 1),
                raw_output=err_body,
                content="",
                extra_meta={"api_url": api_url, "wire_model": model_id, "http_status": e.code},
                error=f"HTTP {e.code}: {err_body}",
            )
        except Exception as e:
            return AdapterResult(
                ok=False,
                exit_code=1,
                elapsed_sec=round(time.monotonic() - t0, 1),
                raw_output=str(e),
                content="",
                extra_meta={"api_url": api_url, "wire_model": model_id},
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
            extra_meta={"api_url": api_url, "wire_model": model_id},
        )
