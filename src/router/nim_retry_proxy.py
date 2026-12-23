#!/usr/bin/env python3
"""Scoped localhost pre-first-byte retry proxy for NVIDIA NIM (/v1/*)."""
from __future__ import annotations

import http.client
import json
import os
import random
import ssl
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

BIND_HOST = os.environ.get("NIM_PROXY_HOST", "127.0.0.1")
BIND_PORT = int(os.environ.get("NIM_PROXY_PORT", "18432"))
UPSTREAM_BASE = os.environ.get("NIM_PROXY_UPSTREAM", "https://integrate.api.nvidia.com")
LOG_PATH = os.environ.get("NIM_PROXY_LOG", "/var/log/atools/nim_retry_proxy.jsonl")
MAX_CONCURRENCY = int(os.environ.get("NIM_PROXY_MAX_CONCURRENCY", "2"))
UPSTREAM_TIMEOUT = int(os.environ.get("NIM_PROXY_UPSTREAM_TIMEOUT", "300"))
BACKOFF_SCHEDULE = (15.0, 30.0, 60.0, 90.0, 120.0)
MAX_TOTAL_BACKOFF = 360.0
RETRYABLE_STATUSES = {429, 502, 503, 504, 529}

_UP = urlparse(UPSTREAM_BASE)
_SSL_CTX = ssl.create_default_context()
_SEM = threading.BoundedSemaphore(MAX_CONCURRENCY)
_LOG_LOCK = threading.Lock()


def _log_event(record: Dict[str, object]) -> None:
    record["ts"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = json.dumps(record, ensure_ascii=True)
    with _LOG_LOCK:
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


def _extract_model(body: bytes) -> str:
    if not body:
        return ""
    try:
        obj = json.loads(body.decode("utf-8", errors="ignore"))
        if isinstance(obj, dict):
            return str(obj.get("model") or "")
    except Exception:
        pass
    return ""


def _filtered_req_headers(raw_headers) -> Dict[str, str]:
    skip = {"host", "content-length", "connection", "transfer-encoding", "accept-encoding"}
    out: Dict[str, str] = {}
    for k, v in raw_headers.items():
        if k.lower() in skip:
            continue
        out[k] = v
    out["Host"] = _UP.netloc
    out["Accept-Encoding"] = "identity"
    return out


class NimProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        return

    def do_GET(self) -> None:
        self.close_connection = True
        if self.path == "/health":
            payload = b"{\"ok\": true}\n"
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

    def _open_upstream(self) -> http.client.HTTPConnection:
        if _UP.scheme == "https":
            return http.client.HTTPSConnection(
                _UP.hostname, _UP.port or 443, timeout=UPSTREAM_TIMEOUT, context=_SSL_CTX
            )
        return http.client.HTTPConnection(
            _UP.hostname, _UP.port or 80, timeout=UPSTREAM_TIMEOUT
        )

    def _proxy(self, method: str) -> None:
        self.close_connection = True
        t0 = time.monotonic()
        cl_raw = self.headers.get("Content-Length")
        body = self.rfile.read(int(cl_raw)) if cl_raw else b""
        req_headers = _filtered_req_headers(self.headers)
        if body:
            req_headers["Content-Length"] = str(len(body))
        model = _extract_model(body)

        statuses: List[int] = []
        backoff_total = 0.0
        attempts = 0
        final_status = 0
        req_id = ""
        ttfb_ms = 0
        midstream_err = ""

        with _SEM:
            conn: Optional[http.client.HTTPConnection] = None
            resp: Optional[http.client.HTTPResponse] = None
            last_err_body = b""
            last_err_headers: List[Tuple[str, str]] = []

            for attempt in range(len(BACKOFF_SCHEDULE) + 1):
                attempts = attempt + 1
                try:
                    conn = self._open_upstream()
                    conn.request(method, self.path, body=body if body else None, headers=req_headers)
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
                        jitter = random.uniform(0.85, 1.15)
                        wait_s = round(base_wait * jitter, 2)
                        if backoff_total + wait_s > MAX_TOTAL_BACKOFF:
                            final_status = status
                            break
                        backoff_total += wait_s
                        time.sleep(wait_s)
                        continue

                    # Pre-first-byte commit: forward headers and stream body directly (no mid-stream replay).
                    final_status = status
                    ttfb_ms = int((time.monotonic() - t0) * 1000)
                    self.send_response(status, resp.reason)
                    hop_by_hop = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers", "transfer-encoding", "upgrade", "date", "server"}
                    has_cl = any(k.lower() == "content-length" for k, _ in hdrs)
                    for k, v in hdrs:
                        if k.lower() in hop_by_hop:
                            continue
                        self.send_header(k, v)
                    use_chunked = not has_cl
                    if use_chunked:
                        self.send_header("Transfer-Encoding", "chunked")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    try:
                        while True:
                            chunk = resp.read1(4096)
                            if not chunk:
                                break
                            if use_chunked:
                                self.wfile.write(f"{len(chunk):x}\r\n".encode("ascii"))
                                self.wfile.write(chunk)
                                self.wfile.write(b"\r\n")
                            else:
                                self.wfile.write(chunk)
                            self.wfile.flush()
                        if use_chunked:
                            self.wfile.write(b"0\r\n\r\n")
                            self.wfile.flush()
                    except Exception as exc:
                        midstream_err = f"{type(exc).__name__}: {exc}"
                    finally:
                        conn.close()
                        conn = None
                    _log_event({
                        "method": method,
                        "path": self.path,
                        "model": model,
                        "attempts": attempts,
                        "statuses": statuses,
                        "backoff_sec": round(backoff_total, 2),
                        "ttfb_ms": ttfb_ms,
                        "total_ms": int((time.monotonic() - t0) * 1000),
                        "final_status": final_status,
                        "request_id": req_id,
                        "midstream_error": midstream_err,
                    })
                    return
                except Exception as exc:
                    statuses.append(-1)
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            pass
                        conn = None
                    last_err_body = f"nim_retry_proxy upstream error: {type(exc).__name__}: {exc}\n".encode("utf-8")
                    if attempt < len(BACKOFF_SCHEDULE):
                        wait_s = round(BACKOFF_SCHEDULE[attempt] * random.uniform(0.85, 1.15), 2)
                        if backoff_total + wait_s <= MAX_TOTAL_BACKOFF:
                            backoff_total += wait_s
                            time.sleep(wait_s)
                            continue
                    final_status = 502
                    break

            # Exhausted pre-first-byte retries; surface last upstream status cleanly.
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
            _log_event({
                "method": method,
                "path": self.path,
                "model": model,
                "attempts": attempts,
                "statuses": statuses,
                "backoff_sec": round(backoff_total, 2),
                "ttfb_ms": int((time.monotonic() - t0) * 1000),
                "total_ms": int((time.monotonic() - t0) * 1000),
                "final_status": status_out,
                "request_id": req_id,
                "exhausted": True,
            })


def main() -> None:
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    server = ThreadingHTTPServer((BIND_HOST, BIND_PORT), NimProxyHandler)
    server.daemon_threads = True
    print(f"nim_retry_proxy listening on http://{BIND_HOST}:{BIND_PORT} -> {UPSTREAM_BASE}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
