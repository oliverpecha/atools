from __future__ import annotations

import http.client
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from router import llm_proxy


class _MockUpstreamState:
    def __init__(self) -> None:
        self.requests = []
        self.fail_503_once = False


def _start_mock_upstream(state: _MockUpstreamState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            return

        def do_POST(self):
            cl = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(cl) if cl else b""
            parsed = json.loads(body.decode("utf-8")) if body else {}
            state.requests.append({"path": self.path, "body": parsed, "headers": dict(self.headers)})

            if self.path.endswith("/chat/completions") and parsed.get("model") == "flaky-503" and state.fail_503_once:
                state.fail_503_once = False
                err = b'{"error": "busy"}'
                self.send_response(503)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(err)
                return

            if parsed.get("model") == "stall-sse":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    for _ in range(25):
                        chunk = b": keepalive\n\n"
                        self.wfile.write(f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n")
                        self.wfile.flush()
                        time.sleep(0.1)
                except Exception:
                    return
                return

            out = json.dumps({"echo_path": self.path, "echo_body": parsed}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(out)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


@pytest.fixture()
def proxy_env(tmp_path):
    state = _MockUpstreamState()
    up_srv = _start_mock_upstream(state)
    up_port = up_srv.server_address[1]
    log_file = tmp_path / "llm_proxy.jsonl"

    llm_proxy.configure_runtime(
        upstreams={
            "nvidia": llm_proxy.UpstreamConfig("nvidia", f"http://127.0.0.1:{up_port}", 2, "openai"),
            "openrouter": llm_proxy.UpstreamConfig("openrouter", f"http://127.0.0.1:{up_port}/api", 4, "openrouter"),
        },
        log_path=str(log_file),
        stream_idle_timeout=0.5,
        upstream_timeout=5.0,
        backoff_schedule=(0.05,),
    )
    proxy_srv = ThreadingHTTPServer(("127.0.0.1", 0), llm_proxy.LlmProxyHandler)
    proxy_srv.daemon_threads = True
    t = threading.Thread(target=proxy_srv.serve_forever, daemon=True)
    t.start()
    try:
        yield proxy_srv.server_address[1], state, log_file
    finally:
        proxy_srv.shutdown()
        proxy_srv.server_close()
        up_srv.shutdown()
        up_srv.server_close()


def _read_logs(log_file, expected: int, timeout: float = 1.0):
    deadline = time.monotonic() + timeout
    while True:
        if log_file.exists():
            lines = [line for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()]
            if len(lines) >= expected:
                return [json.loads(line) for line in lines]
        if time.monotonic() >= deadline:
            lines = [line for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()] if log_file.exists() else []
            return [json.loads(line) for line in lines]
        time.sleep(0.01)


def test_health_and_multi_upstream_thinking_injection(proxy_env):
    port, state, log_file = proxy_env

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", "/health")
    resp = conn.getresponse()
    health = json.loads(resp.read().decode("utf-8"))
    conn.close()
    assert resp.status == 200
    assert health["ok"] is True
    assert set(health["upstreams"]) == {"nvidia", "openrouter"}

    # OpenRouter path-encoded effort -> injects {"reasoning": {"effort": "high"}}
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(
        "POST",
        "/openrouter/effort/high/v1/chat/completions",
        body=json.dumps({"model": "amazon/ergo-1.0", "messages": []}),
        headers={"Content-Type": "application/json"},
    )
    resp = conn.getresponse()
    data = json.loads(resp.read().decode("utf-8"))
    conn.close()
    assert resp.status == 200
    assert data["echo_path"] == "/api/v1/chat/completions"
    assert data["echo_body"]["reasoning"] == {"effort": "high"}

    # NVIDIA header effort -> injects {"reasoning_effort": "medium"}
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(
        "POST",
        "/nvidia/v1/chat/completions",
        body=json.dumps({"model": "moonshotai/kimi-k3.1-pro", "messages": []}),
        headers={"Content-Type": "application/json", "X-Atools-Reasoning-Effort": "medium"},
    )
    resp = conn.getresponse()
    data = json.loads(resp.read().decode("utf-8"))
    conn.close()
    assert resp.status == 200
    assert data["echo_path"] == "/v1/chat/completions"
    assert data["echo_body"]["reasoning_effort"] == "medium"

    # Legacy /v1/ alias routes to nvidia
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(
        "POST",
        "/v1/chat/completions",
        body=json.dumps({"model": "z-ai/glm-4.7", "messages": []}),
        headers={"Content-Type": "application/json"},
    )
    resp = conn.getresponse()
    data = json.loads(resp.read().decode("utf-8"))
    conn.close()
    assert resp.status == 200
    assert data["echo_path"] == "/v1/chat/completions"
    assert "reasoning_effort" not in data["echo_body"]

    logs = _read_logs(log_file, 3)
    assert [r["provider"] for r in logs] == ["openrouter", "nvidia", "nvidia"]
    assert [r["injected_effort"] for r in logs] == ["high", "medium", ""]


def test_pre_first_byte_retry_and_sse_keepalive_idle_timeout(proxy_env):
    port, state, log_file = proxy_env
    state.fail_503_once = True

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(
        "POST",
        "/nvidia/v1/chat/completions",
        body=json.dumps({"model": "flaky-503", "messages": []}),
        headers={"Content-Type": "application/json"},
    )
    resp = conn.getresponse()
    _ = resp.read()
    conn.close()
    assert resp.status == 200

    # Keepalive-only SSE stream must abort near stream_idle_timeout (0.5s)
    t0 = time.monotonic()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(
        "POST",
        "/openrouter/v1/chat/completions",
        body=json.dumps({"model": "stall-sse", "messages": [], "stream": True}),
        headers={"Content-Type": "application/json"},
    )
    resp = conn.getresponse()
    try:
        _ = resp.read()
    except Exception:
        pass
    conn.close()
    elapsed = time.monotonic() - t0
    assert elapsed < 2.0

    logs = _read_logs(log_file, 2)
    assert logs[0]["attempts"] == 2
    assert logs[0]["statuses"] == [503, 200]
    assert "stream_idle_timeout" in logs[1]["midstream_error"]


def test_google_native_flex_injects_service_tier_and_preserves_thinking_config():
    from router import llm_proxy

    raw = json.dumps({
        "contents": [{"role": "user", "parts": [{"text": "hi"}]}],
        "generationConfig": {
            "maxOutputTokens": 65536,
            "thinkingConfig": {"thinkingLevel": "medium", "includeThoughts": True},
        },
    }).encode("utf-8")
    out_bytes, model, injected = llm_proxy.maybe_inject_thinking(
        raw,
        "/v1beta/models/gemini-4-hydrogen-flex:streamGenerateContent?alt=sse",
        "google_native_flex",
        "medium",
    )
    payload = json.loads(out_bytes.decode("utf-8"))
    assert model == "gemini-4-hydrogen"
    assert injected == "medium"
    assert payload["serviceTier"] == "flex"
    assert payload["generationConfig"]["thinkingConfig"] == {
        "thinkingLevel": "medium",
        "includeThoughts": True,
    }


def test_openrouter_anthropic_cache_control_with_effort():
    from router import llm_proxy

    raw = json.dumps({"model": "anthropic/claude-sonnet-5.5", "messages": []}).encode("utf-8")
    out, model, injected = llm_proxy.maybe_inject_thinking(
        raw, "/api/v1/chat/completions", "openrouter", "medium"
    )
    payload = json.loads(out.decode("utf-8"))
    assert model == "anthropic/claude-sonnet-5.5"
    assert injected == "medium"
    assert payload["reasoning"] == {"effort": "medium"}
    assert payload["cache_control"] == {"type": "ephemeral"}


def test_openrouter_anthropic_cache_control_without_effort():
    from router import llm_proxy

    raw = json.dumps({"model": "anthropic/claude-sonnet-5.5", "messages": []}).encode("utf-8")
    out, model, injected = llm_proxy.maybe_inject_thinking(
        raw, "/api/v1/chat/completions", "openrouter", ""
    )
    payload = json.loads(out.decode("utf-8"))
    assert model == "anthropic/claude-sonnet-5.5"
    assert injected == ""
    assert payload["cache_control"] == {"type": "ephemeral"}
    assert "reasoning" not in payload


def test_openrouter_anthropic_preserves_caller_cache_control():
    from router import llm_proxy

    custom_cc = {"type": "ephemeral", "ttl": "1h"}
    raw = json.dumps(
        {"model": "anthropic/claude-sonnet-5.5", "messages": [], "cache_control": custom_cc}
    ).encode("utf-8")
    out, _model, injected = llm_proxy.maybe_inject_thinking(
        raw, "/api/v1/chat/completions", "openrouter", ""
    )
    payload = json.loads(out.decode("utf-8"))
    assert injected == ""
    assert payload["cache_control"] == custom_cc


def test_openrouter_non_anthropic_and_nvidia_no_cache_control():
    from router import llm_proxy

    for style, model_name in [
        ("openrouter", "mistralai/mistral-large-4"),
        ("openrouter", "openai/gpt-5"),
        ("openai", "anthropic/claude-sonnet-5.5"),
    ]:
        raw = json.dumps({"model": model_name, "messages": []}).encode("utf-8")
        out, _model, _injected = llm_proxy.maybe_inject_thinking(
            raw, "/api/v1/chat/completions", style, ""
        )
        payload = json.loads(out.decode("utf-8"))
        assert "cache_control" not in payload
