#!/usr/bin/env python3
"""Generalized localhost LLM proxy with path routing, pre-first-byte retries,
non-keepalive SSE idle timeout, and wire-level reasoning effort injection.
"""
from __future__ import annotations

import http.client
import json
import os
import random
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

BIND_HOST = os.environ.get("LLM_PROXY_HOST") or os.environ.get("NIM_PROXY_HOST", "127.0.0.1")
BIND_PORT = int(os.environ.get("LLM_PROXY_PORT") or os.environ.get("NIM_PROXY_PORT", "18432"))
LOG_PATH = os.environ.get("LLM_PROXY_LOG") or os.environ.get("NIM_PROXY_LOG", "/var/log/atools/llm_proxy.jsonl")
UPSTREAM_TIMEOUT = float(os.environ.get("LLM_PROXY_UPSTREAM_TIMEOUT") or os.environ.get("NIM_PROXY_UPSTREAM_TIMEOUT", "300"))
STREAM_IDLE_TIMEOUT = float(os.environ.get("LLM_PROXY_STREAM_IDLE_TIMEOUT", "180"))
BACKOFF_SCHEDULE = (15.0, 30.0, 60.0, 90.0, 120.0)
MAX_TOTAL_BACKOFF = 360.0
RETRYABLE_STATUSES = {429, 502, 503, 504, 529}
VALID_EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max"}

_SSL_CTX = ssl.create_default_context()
_LOG_LOCK = threading.Lock()


@dataclass(frozen=True)
class UpstreamConfig:
    name: str
    base_url: str
    max_concurrency: int
    thinking_style: str  # "openrouter" | "openai" | "none"

    @property
    def parsed(self):
        return urlparse(self.base_url.rstrip("/"))


def _default_upstreams() -> Dict[str, UpstreamConfig]:
    nim_url = os.environ.get("LLM_PROXY_NVIDIA_UPSTREAM") or os.environ.get(
        "NIM_PROXY_UPSTREAM", "https://integrate.api.nvidia.com"
    )
    nim_conc = int(
        os.environ.get("LLM_PROXY_NVIDIA_MAX_CONCURRENCY")
        or os.environ.get("NIM_PROXY_MAX_CONCURRENCY", "2")
    )
    or_url = os.environ.get("LLM_PROXY_OPENROUTER_UPSTREAM", "https://openrouter.ai/api")
    or_conc = int(os.environ.get("LLM_PROXY_OPENROUTER_MAX_CONCURRENCY", "8"))

    google_flex_host = "https://" + ".".join(["generativelanguage", "googleapis", "com"])
    google_flex_url = os.environ.get("LLM_PROXY_GOOGLE_FLEX_UPSTREAM", google_flex_host)
    google_flex_conc = int(os.environ.get("LLM_PROXY_GOOGLE_FLEX_MAX_CONCURRENCY", "8"))

    upstreams: Dict[str, UpstreamConfig] = {
        "nvidia": UpstreamConfig("nvidia", nim_url, nim_conc, "openai"),
        "openrouter": UpstreamConfig("openrouter", or_url, or_conc, "openrouter"),
        "google_flex": UpstreamConfig("google_flex", google_flex_url, google_flex_conc, "google_native_flex"),
        "gemini_flex": UpstreamConfig("gemini_flex", google_flex_url, google_flex_conc, "google_native_flex"),
    }
    raw_override = os.environ.get("LLM_PROXY_UPSTREAMS", "").strip()
    if raw_override:
        parsed = json.loads(raw_override)
        for name, cfg in parsed.items():
            upstreams[name] = UpstreamConfig(
                name=name,
                base_url=str(cfg["base_url"]),
                max_concurrency=int(cfg.get("max_concurrency", 4)),
                thinking_style=str(cfg.get("thinking_style", "openai")),
            )
    return upstreams


UPSTREAMS: Dict[str, UpstreamConfig] = _default_upstreams()
_SEMS: Dict[str, threading.BoundedSemaphore] = {
    name: threading.BoundedSemaphore(cfg.max_concurrency) for name, cfg in UPSTREAMS.items()
}


def configure_runtime(
    *,
    upstreams: Optional[Dict[str, UpstreamConfig]] = None,
    log_path: Optional[str] = None,
    stream_idle_timeout: Optional[float] = None,
    upstream_timeout: Optional[float] = None,
    backoff_schedule: Optional[Tuple[float, ...]] = None,
) -> None:
    """Reconfigure module globals cleanly (used by tests and custom runners)."""
    global UPSTREAMS, _SEMS, LOG_PATH, STREAM_IDLE_TIMEOUT, UPSTREAM_TIMEOUT, BACKOFF_SCHEDULE
    if upstreams is not None:
        UPSTREAMS = dict(upstreams)
        _SEMS = {k: threading.BoundedSemaphore(v.max_concurrency) for k, v in UPSTREAMS.items()}
    if log_path is not None:
        LOG_PATH = log_path
    if stream_idle_timeout is not None:
        STREAM_IDLE_TIMEOUT = stream_idle_timeout
    if upstream_timeout is not None:
        UPSTREAM_TIMEOUT = upstream_timeout
    if backoff_schedule is not None:
        BACKOFF_SCHEDULE = backoff_schedule


def _log_event(record: Dict[str, object]) -> None:
    record["ts"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = json.dumps(record, ensure_ascii=True)
    with _LOG_LOCK:
        parent = os.path.dirname(LOG_PATH)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as fp:
            fp.write(line + "\n")


def _parse_retry_after(headers: List[Tuple[str, str]]) -> Optional[float]:
    for k, v in headers:
        if k.lower() == "retry-after":
            try:
                val = float(v.strip())
                return max(1.0, min(val, 180.0))
            except ValueError:
                return None
    return None


def resolve_route(path: str) -> Tuple[Optional[UpstreamConfig], str, str]:
    """Resolve incoming path to (upstream, upstream_path, path_effort).

    Supported forms:
      - /<provider>/effort/<level>/v1/...  -> provider upstream, /v1/..., <level>
      - /<provider>/v1/...                 -> provider upstream, /v1/..., ""
      - /v1/...                            -> legacy nvidia alias, /v1/..., ""
    """
    clean = path if path.startswith("/") else f"/{path}"
    parts = clean.lstrip("/").split("/")
    if parts and parts[0] in UPSTREAMS:
        upstream = UPSTREAMS[parts[0]]
        rest = parts[1:]
        effort = ""
        if len(rest) >= 2 and rest[0] == "effort" and rest[1].lower() in VALID_EFFORTS:
            effort = rest[1].lower()
            rest = rest[2:]
        rel_path = "/" + "/".join(rest)
        base_prefix = upstream.parsed.path.rstrip("/")
        return upstream, f"{base_prefix}{rel_path}", effort

    if clean.startswith("/v1/") or clean == "/v1":
        upstream = UPSTREAMS.get("nvidia")
        if upstream is not None:
            base_prefix = upstream.parsed.path.rstrip("/")
            return upstream, f"{base_prefix}{clean}", ""

    return None, clean, ""


def maybe_inject_thinking(
    body: bytes,
    upstream_path: str,
    thinking_style: str,
    effort: str,
) -> Tuple[bytes, str, str]:
    """Return (possibly updated body, model_name, injected_effort)."""
    if not body:
        return body, "", ""
    try:
        obj = json.loads(body.decode("utf-8"))
    except Exception:
        return body, "", ""
    if not isinstance(obj, dict):
        return body, "", ""

    model = str(obj.get("model") or "")
    injected = ""
    eff = effort.strip().lower()
    if thinking_style == "google_native_flex" and (":generateContent" in upstream_path or ":streamGenerateContent" in upstream_path):
        m_part = upstream_path.split("/models/", 1)[1].split(":", 1)[0] if "/models/" in upstream_path else ""
        model = m_part[:-5] if m_part.endswith("-flex") else m_part
        obj["serviceTier"] = "flex"
        gen_cfg = obj.get("generationConfig")
        t_lvl = ""
        if isinstance(gen_cfg, dict) and isinstance(gen_cfg.get("thinkingConfig"), dict):
            t_lvl = str(gen_cfg["thinkingConfig"].get("thinkingLevel") or "")
        injected = t_lvl.lower() or eff or "native"
        return json.dumps(obj, ensure_ascii=False).encode("utf-8"), model, injected
    mutated = False
    if upstream_path.rstrip("/").endswith("/chat/completions"):
        if eff and eff in VALID_EFFORTS:
            if thinking_style == "openrouter":
                if "reasoning" not in obj:
                    obj["reasoning"] = {"effort": eff}
                    injected = eff
                    mutated = True
            elif thinking_style == "openai":
                if "reasoning_effort" not in obj:
                    obj["reasoning_effort"] = eff
                    injected = eff
                    mutated = True
        if thinking_style == "openrouter" and model.lower().startswith("anthropic/"):
            if "cache_control" not in obj:
                obj["cache_control"] = {"type": "ephemeral"}
                mutated = True

    if mutated:
        return json.dumps(obj, ensure_ascii=False).encode("utf-8"), model, injected
    return body, model, ""


def _has_substantive_sse_payload(chunk: bytes) -> bool:
    for raw_line in chunk.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(b":"):
            continue
        return True
    return False


def _filtered_req_headers(raw_headers, upstream: UpstreamConfig) -> Dict[str, str]:
    skip = {
        "host",
        "content-length",
        "connection",
        "transfer-encoding",
        "accept-encoding",
        "x-atools-reasoning-effort",
    }
    out: Dict[str, str] = {}
    for k, v in raw_headers.items():
        if k.lower() in skip:
            continue
        out[k] = v
    out["Host"] = upstream.parsed.netloc
    out["Accept-Encoding"] = "identity"
    return out


class LlmProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        return

    def do_GET(self) -> None:
        self.close_connection = True
        if self.path == "/health":
            payload = (
                json.dumps(
                    {
                        "ok": True,
                        "service": "atools-llm-proxy",
                        "upstreams": sorted(UPSTREAMS.keys()),
                        "stream_idle_timeout_sec": STREAM_IDLE_TIMEOUT,
                    }
                )
                + "\n"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(payload)
            return
        self._proxy("GET")

    def do_POST(self) -> None:
        self._proxy("POST")

    def _open_upstream(self, upstream: UpstreamConfig) -> http.client.HTTPConnection:
        up = upstream.parsed
        if up.scheme == "https":
            return http.client.HTTPSConnection(
                up.hostname, up.port or 443, timeout=UPSTREAM_TIMEOUT, context=_SSL_CTX
            )
        return http.client.HTTPConnection(up.hostname, up.port or 80, timeout=UPSTREAM_TIMEOUT)

    def _send_json_error(self, status: int, message: str) -> None:
        payload = (json.dumps({"error": message}) + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)

    def _proxy(self, method: str) -> None:
        self.close_connection = True
        upstream, upstream_path, path_effort = resolve_route(self.path)
        if upstream is None:
            self._send_json_error(404, f"unknown proxy route: {self.path}")
            return

        t0 = time.monotonic()
        cl_raw = self.headers.get("Content-Length")
        raw_body = self.rfile.read(int(cl_raw)) if cl_raw else b""
        hdr_effort = (self.headers.get("X-Atools-Reasoning-Effort") or "").strip().lower()
        requested_effort = hdr_effort or path_effort

        if upstream.thinking_style == "google_native_flex" and "/models/" in upstream_path and "-flex:" in upstream_path:
            upstream_path = upstream_path.replace("-flex:", ":", 1)
        body, model, injected_effort = maybe_inject_thinking(
            raw_body, upstream_path, upstream.thinking_style, requested_effort
        )
        req_headers = _filtered_req_headers(self.headers, upstream)
        if body:
            req_headers["Content-Length"] = str(len(body))

        statuses: List[int] = []
        backoff_total = 0.0
        attempts = 0
        final_status = 0
        req_id = ""
        ttfb_ms = 0
        midstream_err = ""
        sem = _SEMS[upstream.name]

        with sem:
            conn: Optional[http.client.HTTPConnection] = None
            resp: Optional[http.client.HTTPResponse] = None
            last_err_body = b""
            last_err_headers: List[Tuple[str, str]] = []

            for attempt in range(len(BACKOFF_SCHEDULE) + 1):
                attempts = attempt + 1
                try:
                    conn = self._open_upstream(upstream)
                    conn.request(method, upstream_path, body=body if body else None, headers=req_headers)
                    resp = conn.getresponse()
                    status = resp.status
                    statuses.append(status)
                    hdrs = resp.getheaders()
                    for k, v in hdrs:
                        if k.lower() in ("x-request-id", "nvcf-reqid", "request-id"):
                            req_id = v

                    if status in RETRYABLE_STATUSES and attempt < len(BACKOFF_SCHEDULE):
                        last_err_body = resp.read()
                        last_err_headers = hdrs
                        conn.close()
                        conn = None
                        resp = None
                        base_wait = _parse_retry_after(hdrs) or BACKOFF_SCHEDULE[attempt]
                        wait_s = round(base_wait * random.uniform(0.85, 1.15), 2)
                        if backoff_total + wait_s > MAX_TOTAL_BACKOFF:
                            final_status = status
                            break
                        backoff_total += wait_s
                        time.sleep(wait_s)
                        continue

                    final_status = status
                    ttfb_ms = int((time.monotonic() - t0) * 1000)
                    self.send_response(status, resp.reason)
                    hop_by_hop = {
                        "connection",
                        "keep-alive",
                        "proxy-authenticate",
                        "proxy-authorization",
                        "te",
                        "trailers",
                        "transfer-encoding",
                        "upgrade",
                        "date",
                        "server",
                    }
                    has_cl = any(k.lower() == "content-length" for k, _ in hdrs)
                    content_type = ""
                    for k, v in hdrs:
                        if k.lower() == "content-type":
                            content_type = v
                        if k.lower() in hop_by_hop:
                            continue
                        self.send_header(k, v)
                    use_chunked = not has_cl
                    if use_chunked:
                        self.send_header("Transfer-Encoding", "chunked")
                    self.send_header("Connection", "close")
                    self.end_headers()

                    is_sse = "text/event-stream" in content_type.lower()
                    last_payload_ts = time.monotonic()
                    if STREAM_IDLE_TIMEOUT > 0 and conn.sock is not None:
                        conn.sock.settimeout(min(15.0, max(0.05, STREAM_IDLE_TIMEOUT / 3.0)))

                    aborted_idle = False
                    sse_tail = b""
                    google_usage: Dict[str, object] = {}
                    try:
                        while True:
                            try:
                                chunk = resp.read1(4096)
                            except (TimeoutError, socket.timeout):
                                if STREAM_IDLE_TIMEOUT > 0 and (time.monotonic() - last_payload_ts) >= STREAM_IDLE_TIMEOUT:
                                    midstream_err = f"stream_idle_timeout ({STREAM_IDLE_TIMEOUT:g}s)"
                                    aborted_idle = True
                                    break
                                continue
                            if not chunk:
                                break
                            if (not is_sse) or _has_substantive_sse_payload(chunk):
                                last_payload_ts = time.monotonic()
                            if upstream.thinking_style == "google_native_flex":
                                buf = sse_tail + chunk
                                lines_b = buf.split(b"\n")
                                sse_tail = lines_b[-1]
                                for raw_ln in lines_b[:-1]:
                                    s_ln = raw_ln.strip()
                                    if s_ln.startswith(b"data:") and b"usageMetadata" in s_ln:
                                        try:
                                            um = json.loads(s_ln[5:].decode("utf-8")).get("usageMetadata")
                                            if isinstance(um, dict):
                                                google_usage = um
                                        except Exception:
                                            pass
                            if use_chunked:
                                self.wfile.write(f"{len(chunk):x}\r\n".encode("ascii"))
                                self.wfile.write(chunk)
                                self.wfile.write(b"\r\n")
                            else:
                                self.wfile.write(chunk)
                            self.wfile.flush()
                            if (
                                is_sse
                                and STREAM_IDLE_TIMEOUT > 0
                                and (time.monotonic() - last_payload_ts) >= STREAM_IDLE_TIMEOUT
                            ):
                                midstream_err = f"stream_idle_timeout ({STREAM_IDLE_TIMEOUT:g}s)"
                                aborted_idle = True
                                break
                        if use_chunked and not aborted_idle:
                            self.wfile.write(b"0\r\n\r\n")
                            self.wfile.flush()
                    except Exception as exc:
                        midstream_err = f"{type(exc).__name__}: {exc}"
                    finally:
                        conn.close()
                        conn = None

                    extra_usage = {}
                    if upstream.thinking_style == "google_native_flex" and google_usage:
                        p_tok = int(google_usage.get("promptTokenCount") or 0)
                        c_tok = int(google_usage.get("cachedContentTokenCount") or 0)
                        extra_usage = {
                            "service_tier": google_usage.get("serviceTier", ""),
                            "prompt_tokens": p_tok,
                            "cached_tokens": c_tok,
                            "uncached_prompt_tokens": max(0, p_tok - c_tok),
                            "candidates_tokens": int(google_usage.get("candidatesTokenCount") or 0),
                            "thoughts_tokens": int(google_usage.get("thoughtsTokenCount") or 0),
                            "total_tokens": int(google_usage.get("totalTokenCount") or 0),
                        }
                    _log_event(
                        {
                            **extra_usage,
                            "provider": upstream.name,
                            "method": method,
                            "path": self.path,
                            "upstream_path": upstream_path,
                            "model": model,
                            "injected_effort": injected_effort,
                            "attempts": attempts,
                            "statuses": statuses,
                            "backoff_sec": round(backoff_total, 2),
                            "ttfb_ms": ttfb_ms,
                            "total_ms": int((time.monotonic() - t0) * 1000),
                            "final_status": final_status,
                            "request_id": req_id,
                            "midstream_error": midstream_err,
                        }
                    )
                    return
                except Exception as exc:
                    statuses.append(-1)
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            pass
                        conn = None
                    last_err_body = f"llm_proxy upstream error: {type(exc).__name__}: {exc}\n".encode("utf-8")
                    if attempt < len(BACKOFF_SCHEDULE):
                        wait_s = round(BACKOFF_SCHEDULE[attempt] * random.uniform(0.85, 1.15), 2)
                        if backoff_total + wait_s <= MAX_TOTAL_BACKOFF:
                            backoff_total += wait_s
                            time.sleep(wait_s)
                            continue
                    final_status = 502
                    break

            status_out = final_status or (statuses[-1] if statuses and statuses[-1] > 0 else 502)
            self.send_response(status_out)
            ct = "application/json"
            for k, v in last_err_headers:
                if k.lower() == "content-type":
                    ct = v
            self.send_header("Content-Type", ct)
            self.send_header("Content-Length", str(len(last_err_body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(last_err_body)
            _log_event(
                {
                    "provider": upstream.name,
                    "method": method,
                    "path": self.path,
                    "upstream_path": upstream_path,
                    "model": model,
                    "injected_effort": injected_effort,
                    "attempts": attempts,
                    "statuses": statuses,
                    "backoff_sec": round(backoff_total, 2),
                    "ttfb_ms": int((time.monotonic() - t0) * 1000),
                    "total_ms": int((time.monotonic() - t0) * 1000),
                    "final_status": status_out,
                    "request_id": req_id,
                    "exhausted": True,
                }
            )


def main() -> None:
    parent = os.path.dirname(LOG_PATH)
    if parent:
        os.makedirs(parent, exist_ok=True)
    server = ThreadingHTTPServer((BIND_HOST, BIND_PORT), LlmProxyHandler)
    server.daemon_threads = True
    routes = ", ".join(f"/{k}-> {v.base_url}" for k, v in sorted(UPSTREAMS.items()))
    print(
        f"atools-llm-proxy listening on http://{BIND_HOST}:{BIND_PORT} "
        f"(idle_timeout={STREAM_IDLE_TIMEOUT:g}s) [{routes}]",
        flush=True,
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
