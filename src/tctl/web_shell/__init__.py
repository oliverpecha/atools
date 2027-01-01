"""Mobile Safari 75/25 workspace shell served at http://localhost:8787/."""
from __future__ import annotations

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from tctl.cas_state import CasConflictError, patch_state, read_state
from tctl.csp_lint import lint_text
from tctl.ref_artifacts import compile_reference_artifacts

from .shell_assets import CHROME_FRACTION, SHELL_ORIGIN, STAGE_FRACTION, render_shell

__all__ = [
    "CHROME_FRACTION",
    "SHELL_ORIGIN",
    "STAGE_FRACTION",
    "render_shell",
    "serve",
    "make_server",
]


_SESSIONS: Dict[str, Dict[str, Any]] = {}
_EVENT_SEQ = 0
_EVENT_LOG: list[Dict[str, Any]] = []
_LOCK = threading.Lock()
_EVENT_READY = threading.Condition(_LOCK)


def _json_bytes(payload: Any) -> bytes:
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")


class WorkspaceHandler(BaseHTTPRequestHandler):
    server_version = "tctl-web-shell/1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
        return

    def _root(self) -> Path:
        return Path(getattr(self.server, "tctl_root"))

    def _send(self, code: int, body: bytes, content_type: str, extra: Optional[list[Tuple[str, str]]] = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra:
            for key, value in extra:
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(length) if length else b"{}"
        if not raw:
            return {}
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        if path in {"/", "/index.html"}:
            html = render_shell()
            findings = lint_text(html, "shell.html")
            if findings:
                self._send(500, b"csp\n", "text/plain; charset=utf-8")
                return
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path.startswith("/v1/artifacts/") and path.endswith("/state"):
            aid = path[len("/v1/artifacts/") : -len("/state")]
            envelope = read_state(aid, root=self._root())
            self._send(200, _json_bytes(envelope), "application/json; charset=utf-8")
            return
        if path.startswith("/v1/artifacts/") and path.endswith("/dist"):
            aid = path[len("/v1/artifacts/") : -len("/dist")]
            dist_root = self._root() / "artifacts" / aid / "dist"
            index = None
            if dist_root.is_dir():
                hashes = sorted(p for p in dist_root.iterdir() if p.is_dir())
                if hashes:
                    candidate = hashes[-1] / "index.html"
                    if candidate.is_file():
                        index = candidate
            if index is None:
                self._send(404, b"missing dist\n", "text/plain; charset=utf-8")
                return
            self._send(200, index.read_bytes(), "text/html; charset=utf-8")
            return
        if path.startswith("/v1/runs/") and path.endswith("/events"):
            self._sse(parse_qs(parsed.query))
            return
        self._send(404, b"not found\n", "text/plain; charset=utf-8")

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/v1/auth/cookie":
            body = self._read_json()
            token = str(body.get("token") or "")
            if not token:
                self._send(400, _json_bytes({"ok": False}), "application/json; charset=utf-8")
                return
            with _LOCK:
                _SESSIONS[token] = {"artifact_id": body.get("artifact_id")}
            cookie = "tctl_auth=" + token + "; HttpOnly; Path=/; SameSite=Lax"
            self._send(
                200,
                _json_bytes({"ok": True, "artifact_id": body.get("artifact_id")}),
                "application/json; charset=utf-8",
                extra=[("Set-Cookie", cookie)],
            )
            return
        if path == "/v1/actions":
            self._actions()
            return
        self._send(404, b"not found\n", "text/plain; charset=utf-8")

    def _actions(self) -> None:
        body = self._read_json()
        body.pop("allow_always", None)
        body.pop("allowAlways", None)
        kind = str(body.get("type") or body.get("action") or "")
        if kind in {"state_patch", "statePatch"}:
            aid = str(body.get("aid") or body.get("artifact_id") or "")
            patch = body.get("patch") or body.get("payload") or {}
            if not isinstance(patch, dict):
                self._send(400, _json_bytes({"ok": False}), "application/json; charset=utf-8")
                return
            try:
                envelope = patch_state(
                    aid,
                    patch,
                    expect_rev=int(body.get("expect_rev") or 0),
                    schema_ver=int(body.get("schema_ver") or 1),
                    root=self._root(),
                )
            except CasConflictError as exc:
                self._send(
                    409,
                    _json_bytes({"ok": False, "error": str(exc), "conflict": True}),
                    "application/json; charset=utf-8",
                )
                return
            except (ValueError, TypeError) as exc:
                self._send(400, _json_bytes({"ok": False, "error": str(exc)}), "application/json; charset=utf-8")
                return
            self._push_event("state_patch", {"aid": aid, "rev": envelope.get("rev")})
            self._send(200, _json_bytes(envelope), "application/json; charset=utf-8")
            return
        self._push_event(kind or "action", body)
        self._send(200, _json_bytes({"ok": True}), "application/json; charset=utf-8")

    def _push_event(self, kind: str, payload: Dict[str, Any]) -> None:
        global _EVENT_SEQ
        with _EVENT_READY:
            _EVENT_SEQ += 1
            _EVENT_LOG.append(
                {
                    "seq": _EVENT_SEQ,
                    "ts_ms": int(time.time() * 1000),
                    "kind": kind,
                    "payload": payload,
                }
            )
            _EVENT_READY.notify_all()

    def _sse(self, query: Dict[str, list[str]]) -> None:
        after = 0
        if query.get("after_seq"):
            try:
                after = int(query["after_seq"][0])
            except ValueError:
                after = 0
        last_header = self.headers.get("Last-Event-ID")
        if last_header:
            try:
                after = max(after, int(last_header))
            except ValueError:
                pass
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        hello = {"seq": after, "ts_ms": int(time.time() * 1000), "kind": "hello", "payload": {"ok": True}}
        try:
            self.wfile.write(("data: " + json.dumps(hello, ensure_ascii=False) + "\n\n").encode("utf-8"))
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            return
        deadline = time.time() + 25.0
        while time.time() < deadline:
            with _EVENT_READY:
                frames = [frame for frame in _EVENT_LOG if int(frame["seq"]) > after]
                if not frames:
                    remaining = max(0.05, deadline - time.time())
                    _EVENT_READY.wait(timeout=min(1.0, remaining))
                    frames = [frame for frame in _EVENT_LOG if int(frame["seq"]) > after]
            if not frames:
                try:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    return
                continue
            for frame in frames:
                blob = "id: " + str(frame["seq"]) + "\ndata: " + json.dumps(frame, ensure_ascii=False) + "\n\n"
                try:
                    self.wfile.write(blob.encode("utf-8"))
                except (BrokenPipeError, ConnectionResetError):
                    return
                after = int(frame["seq"])
            try:
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return


def make_server(
    host: str = "127.0.0.1",
    port: int = 8787,
    *,
    root: Optional[os.PathLike[str] | str] = None,
) -> ThreadingHTTPServer:
    tctl_root = Path(root) if root is not None else Path(os.environ.get("TCTL_ROOT") or Path.cwd())
    tctl_root.mkdir(parents=True, exist_ok=True)
    compile_reference_artifacts(root=tctl_root)
    httpd = ThreadingHTTPServer((host, port), WorkspaceHandler)
    setattr(httpd, "tctl_root", tctl_root)
    return httpd


def serve(
    host: str = "127.0.0.1",
    port: int = 8787,
    *,
    root: Optional[os.PathLike[str] | str] = None,
) -> None:
    httpd = make_server(host, port, root=root)
    httpd.serve_forever()
