"""End-to-end tctl CLI, Unix tctl.sock round-trip, and microapp.agraph self-repair."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SRC = _REPO_ROOT / "src"
for _path in (str(_REPO_ROOT), str(_SRC)):
    if _path not in sys.path:
        sys.path.insert(0, _path)
_pp = os.environ.get("PYTHONPATH", "")
_parts = [p for p in _pp.split(os.pathsep) if p]
for _path in (str(_SRC), str(_REPO_ROOT)):
    if _path not in _parts:
        _parts.insert(0, _path)
os.environ["PYTHONPATH"] = os.pathsep.join(_parts)

import tctl  # noqa: E402
import src.tctl  # noqa: E402
from tctl.cas_state import read_meta, read_state  # noqa: E402
from tctl.protocol import (  # noqa: E402
    EXIT_CAS_CONFLICT,
    EXIT_OK,
    EXIT_SELF_REPAIR,
    decode_ndjson,
    encode_ndjson,
)

import pytest  # noqa: E402

from actl.agraphs.clinical import DOMAIN_SCHEMA, GRAPH_ID as CLINICAL_GRAPH, empty_state  # noqa: E402
from actl.agraphs.microapp.workflow import run_microapp  # noqa: E402

BIN_TCTL = _REPO_ROOT / "bin" / "tctl"

VALID_TSX = """\
const title: string = "tctl";
const view = <div className="app">{title}</div>;
document.body.setAttribute("data-title", title);
void view;
"""

BROKEN_TSX = """\
const title: string = "tctl";
const view = <div className="app">{title}</div>
const oops = <span>
"""

WEBKIT_TSX = """\
const view = <div>bridge</div>;
window.webkit.messageHandlers.tctl.postMessage("x");
void view;
"""

FIXED_TSX = """\
const title: string = "repaired";
const view = <main>{title}</main>;
document.body.setAttribute("data-title", title);
void view;
"""


def _env(extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(_SRC), str(_REPO_ROOT)])
    env.pop("ATOOLS_TCTL_SOCK", None)
    if extra:
        env.update(extra)
    return env


def _run_tctl(
    args: List[str],
    *,
    artifacts: Path,
    extra_env: Optional[Dict[str, str]] = None,
    use_module: bool = False,
) -> subprocess.CompletedProcess[str]:
    if use_module:
        cmd = [sys.executable, "-m", "tctl.cli", "--local-artifacts-dir", str(artifacts), *args]
    else:
        cmd = [str(BIN_TCTL), "--local-artifacts-dir", str(artifacts), *args]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        env=_env(extra_env),
        cwd=str(_REPO_ROOT),
        check=False,
    )


@pytest.fixture
def tctl_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    lock = tmp_path / "heavy.lock"
    lock.write_text("", encoding="utf-8")
    monkeypatch.setenv("ATOOLS_HEAVY_LOCK", str(lock))
    monkeypatch.setenv("TCTL_ROOT", str(tmp_path))
    monkeypatch.delenv("ATOOLS_TCTL_SOCK", raising=False)
    return tmp_path


def test_clean_env_imports_and_bin_executable() -> None:
    assert tctl.EXIT_OK == 0
    assert src.tctl.EXIT_SELF_REPAIR == 2
    assert BIN_TCTL.is_file()
    assert os.access(BIN_TCTL, os.X_OK)
    mode = BIN_TCTL.stat().st_mode & 0o777
    assert mode == 0o755


def test_cli_ask_local_default(tctl_root: Path) -> None:
    proc = _run_tctl(
        [
            "ask",
            "--title",
            "Ready?",
            "--schema",
            '{"type":"object"}',
            "--default",
            '{"ok":true}',
            "--timeout",
            "5",
        ],
        artifacts=tctl_root,
    )
    assert proc.returncode == EXIT_OK, proc.stderr
    body = json.loads(proc.stdout.strip().splitlines()[-1])
    assert body["answer"] == {"ok": True}


def test_cli_state_patch_ok_and_cas_conflict(tctl_root: Path) -> None:
    first = _run_tctl(
        [
            "state",
            "patch",
            '{"alpha":1}',
            "--expect-rev",
            "0",
            "--schema-ver",
            "1",
            "--artifact-id",
            "cli-cas",
        ],
        artifacts=tctl_root,
    )
    assert first.returncode == EXIT_OK, first.stderr
    state = read_state("cli-cas", root=tctl_root)
    assert state["rev"] == 1
    assert state["data"]["alpha"] == 1

    conflict = _run_tctl(
        [
            "state",
            "patch",
            '{"alpha":9}',
            "--expect-rev",
            "0",
            "--schema-ver",
            "1",
            "--artifact-id",
            "cli-cas",
        ],
        artifacts=tctl_root,
    )
    assert conflict.returncode == EXIT_CAS_CONFLICT
    assert "CAS" in conflict.stderr or "collision" in conflict.stderr or "mismatch" in conflict.stderr


def test_cli_view_publish_exit_codes(tctl_root: Path, tmp_path: Path) -> None:
    good = tmp_path / "good.tsx"
    good.write_text(VALID_TSX, encoding="utf-8")
    ok = _run_tctl(
        ["view", "publish", str(good), "--title", "Demo", "--artifact-id", "cli-view"],
        artifacts=tctl_root,
    )
    assert ok.returncode == EXIT_OK, ok.stderr
    published = json.loads(ok.stdout.strip().splitlines()[-1])
    assert published["dist_hash"]
    meta = read_meta("cli-view", root=tctl_root)
    assert meta["dist_hash"] == published["dist_hash"]
    index_html = Path(published["index_html"])
    assert index_html.is_file()

    broken = tmp_path / "broken.tsx"
    broken.write_text(BROKEN_TSX, encoding="utf-8")
    bad = _run_tctl(
        ["view", "publish", str(broken), "--title", "Broken", "--artifact-id", "cli-broken"],
        artifacts=tctl_root,
    )
    assert bad.returncode == EXIT_SELF_REPAIR
    err = bad.stderr
    assert err.strip()
    assert any(ch.isdigit() for ch in err)
    assert ":" in err

    webkit = tmp_path / "webkit.tsx"
    webkit.write_text(WEBKIT_TSX, encoding="utf-8")
    csp = _run_tctl(
        ["view", "publish", str(webkit), "--title", "CSP", "--artifact-id", "cli-csp"],
        artifacts=tctl_root,
    )
    assert csp.returncode == EXIT_SELF_REPAIR
    assert "window.webkit" in csp.stderr or "messageHandlers" in csp.stderr

    stale = _run_tctl(
        [
            "view",
            "publish",
            str(good),
            "--title",
            "Demo",
            "--artifact-id",
            "cli-view",
            "--expect-dist-hash",
            "0" * 64,
        ],
        artifacts=tctl_root,
    )
    assert stale.returncode == EXIT_CAS_CONFLICT


def test_cli_module_invocation(tctl_root: Path) -> None:
    proc = _run_tctl(
        [
            "ask",
            "--title",
            "Module",
            "--schema",
            '{"type":"object"}',
            "--default",
            '{"via":"module"}',
        ],
        artifacts=tctl_root,
        use_module=True,
    )
    assert proc.returncode == EXIT_OK, proc.stderr
    body = json.loads(proc.stdout.strip().splitlines()[-1])
    assert body["answer"]["via"] == "module"


class _MockTctlSock:
    def __init__(self, path: Path, responder):
        self.path = path
        self.responder = responder
        self.requests: List[Dict[str, Any]] = []
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()

    def start(self) -> None:
        if self.path.exists():
            self.path.unlink()
        self._sock.bind(str(self.path))
        self._sock.listen(8)
        self._sock.settimeout(0.2)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                chunks: List[bytes] = []
                conn.settimeout(2.0)
                try:
                    while True:
                        piece = conn.recv(4096)
                        if not piece:
                            break
                        chunks.append(piece)
                        if b"\n" in piece:
                            break
                except socket.timeout:
                    pass
                line = b"".join(chunks).decode("utf-8")
                req = decode_ndjson(line)
                self.requests.append(req)
                resp = self.responder(req)
                conn.sendall(encode_ndjson(resp).encode("utf-8"))

    def close(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        if self.path.exists():
            self.path.unlink()


def test_unix_sock_round_trip(tctl_root: Path, tmp_path: Path) -> None:
    sock_path = tmp_path / "tctl.sock"

    def responder(req: Dict[str, Any]) -> Dict[str, Any]:
        kind = req.get("type")
        if kind == "ask":
            return {
                "type": "ask_result",
                "exit_code": 0,
                "ok": True,
                "answer": {"title": req.get("title") or req.get("prompt")},
            }
        if kind == "state_patch":
            if int(req.get("expect_rev", -1)) != 0:
                return {
                    "type": "state_patch_result",
                    "exit_code": 3,
                    "ok": False,
                    "stderr": "CAS conflict",
                }
            return {
                "type": "state_patch_result",
                "exit_code": 0,
                "ok": True,
                "state": {"rev": 1, "data": req.get("patch")},
            }
        if kind == "view_publish":
            source = Path(str(req.get("source")))
            text = source.read_text(encoding="utf-8") if source.is_file() else ""
            if "oops" in text or "window.webkit" in text:
                return {
                    "type": "view_publish_result",
                    "exit_code": 2,
                    "ok": False,
                    "stderr": f"{source}:3:1: JSX/CSP error\n",
                }
            if req.get("expect_dist_hash") == "deadbeef":
                return {
                    "type": "view_publish_result",
                    "exit_code": 3,
                    "ok": False,
                    "stderr": "expect_dist_hash mismatch\n",
                }
            return {
                "type": "view_publish_result",
                "exit_code": 0,
                "ok": True,
                "dist_hash": "abc123",
            }
        return {"type": "error", "exit_code": 1, "ok": False, "stderr": "unknown"}

    server = _MockTctlSock(sock_path, responder)
    server.start()
    try:
        extra = {"ATOOLS_TCTL_SOCK": str(sock_path)}
        ask = subprocess.run(
            [
                str(BIN_TCTL),
                "ask",
                "--title",
                "SockAsk",
                "--schema",
                '{"type":"object"}',
            ],
            capture_output=True,
            text=True,
            env=_env(extra),
            cwd=str(_REPO_ROOT),
            check=False,
        )
        assert ask.returncode == EXIT_OK, ask.stderr
        ask_body = json.loads(ask.stdout.strip().splitlines()[-1])
        assert ask_body["answer"]["title"] == "SockAsk"

        patch_ok = subprocess.run(
            [
                str(BIN_TCTL),
                "state",
                "patch",
                '{"k":1}',
                "--expect-rev",
                "0",
                "--artifact-id",
                "sock",
            ],
            capture_output=True,
            text=True,
            env=_env(extra),
            cwd=str(_REPO_ROOT),
            check=False,
        )
        assert patch_ok.returncode == EXIT_OK, patch_ok.stderr

        patch_cas = subprocess.run(
            [
                str(BIN_TCTL),
                "state",
                "patch",
                '{"k":2}',
                "--expect-rev",
                "9",
                "--artifact-id",
                "sock",
            ],
            capture_output=True,
            text=True,
            env=_env(extra),
            cwd=str(_REPO_ROOT),
            check=False,
        )
        assert patch_cas.returncode == EXIT_CAS_CONFLICT

        good = tmp_path / "sock-good.tsx"
        good.write_text(VALID_TSX, encoding="utf-8")
        pub_ok = subprocess.run(
            [
                str(BIN_TCTL),
                "view",
                "publish",
                str(good),
                "--title",
                "SockView",
                "--artifact-id",
                "sock",
            ],
            capture_output=True,
            text=True,
            env=_env(extra),
            cwd=str(_REPO_ROOT),
            check=False,
        )
        assert pub_ok.returncode == EXIT_OK, pub_ok.stderr

        broken = tmp_path / "sock-broken.tsx"
        broken.write_text(BROKEN_TSX, encoding="utf-8")
        pub_bad = subprocess.run(
            [
                str(BIN_TCTL),
                "view",
                "publish",
                str(broken),
                "--title",
                "SockBroken",
                "--artifact-id",
                "sock",
            ],
            capture_output=True,
            text=True,
            env=_env(extra),
            cwd=str(_REPO_ROOT),
            check=False,
        )
        assert pub_bad.returncode == EXIT_SELF_REPAIR
        assert "3:1" in pub_bad.stderr or "JSX" in pub_bad.stderr

        kinds = [req.get("type") for req in server.requests]
        assert "ask" in kinds
        assert "state_patch" in kinds
        assert "view_publish" in kinds
    finally:
        server.close()


def test_microapp_agraph_self_repair_loop(tctl_root: Path, tmp_path: Path) -> None:
    entry = tmp_path / "micro.tsx"
    feedbacks: List[Optional[str]] = []

    def agent_turn(turn: int, feedback: Optional[str]) -> None:
        feedbacks.append(feedback)
        if turn == 1:
            entry.write_text(BROKEN_TSX, encoding="utf-8")
        else:
            assert feedback, "expected exit-2 diagnostics on repair turn"
            assert any(ch.isdigit() for ch in feedback)
            entry.write_text(FIXED_TSX, encoding="utf-8")

    result = run_microapp(
        artifacts_dir=tctl_root,
        entry=entry,
        title="MicroApp",
        artifact_id="micro1",
        agent_turn=agent_turn,
        max_retries=3,
        state_patch={"status": "ready", "title": "MicroApp"},
    )
    assert result.ok
    assert result.last_exit_code == EXIT_OK
    assert result.turns[0].exit_code == EXIT_SELF_REPAIR
    assert result.turns[-1].exit_code == EXIT_OK
    assert result.receipt is not None
    assert result.receipt["type"] == "artifact_ready"
    receipt_path = tctl_root / "artifacts" / "micro1" / "artifact_ready.json"
    assert receipt_path.is_file()
    meta = read_meta("micro1", root=tctl_root)
    assert meta["dist_hash"]
    dist = tctl_root / "artifacts" / "micro1" / "dist" / meta["dist_hash"] / "index.html"
    assert dist.is_file()
    state = read_state("micro1", root=tctl_root)
    assert state["rev"] >= 1
    assert state["data"]["status"] == "ready"
    assert (tctl_root / "artifacts" / "micro1" / "state.json").is_file()
    assert feedbacks[0] is None
    assert feedbacks[1]


def test_clinical_agraph_typed_skeleton() -> None:
    assert CLINICAL_GRAPH == "clinical.agraph"
    assert DOMAIN_SCHEMA["schema_ver"] == 1
    state = empty_state()
    assert state["schema_ver"] == 1
    assert state["encounters"] == []
    assert "patient" in DOMAIN_SCHEMA["properties"]
