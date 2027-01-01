"""In-sandbox tctl CLI: ask / state patch / view publish."""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

_HERE = Path(__file__).resolve()
_SRC = _HERE.parents[1]
_REPO = _SRC.parent
for _path in (str(_REPO), str(_SRC)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

try:
    from tctl.cas_state import CasConflictError, patch_state, read_state
    from tctl.compiler import compile_view
    from tctl.protocol import (
        EXIT_CAS_CONFLICT,
        EXIT_ERROR,
        EXIT_OK,
        EXIT_SELF_REPAIR,
        decode_ndjson,
        encode_ndjson,
    )
except ImportError:  # pragma: no cover - clean-env fallback
    from src.tctl.cas_state import CasConflictError, patch_state, read_state
    from src.tctl.compiler import compile_view
    from src.tctl.protocol import (
        EXIT_CAS_CONFLICT,
        EXIT_ERROR,
        EXIT_OK,
        EXIT_SELF_REPAIR,
        decode_ndjson,
        encode_ndjson,
    )


DEFAULT_ASK_TIMEOUT = 180
DEFAULT_SCHEMA_VER = 1
DEFAULT_ARTIFACT_ID = "default"


class TctlArgumentParser(argparse.ArgumentParser):
    """Usage errors exit 1 so they are not confused with self-repair (2)."""

    def error(self, message: str) -> None:  # type: ignore[override]
        self.print_usage(sys.stderr)
        self.exit(EXIT_ERROR, f"{self.prog}: error: {message}\n")


def _ensure_pythonpath() -> None:
    parts = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
    for path in (str(_SRC), str(_REPO)):
        if path not in parts:
            parts.insert(0, path)
    os.environ["PYTHONPATH"] = os.pathsep.join(parts)


def _artifact_id(explicit: Optional[str]) -> str:
    if explicit:
        return explicit
    return (
        os.environ.get("TCTL_ARTIFACT_ID")
        or os.environ.get("ATOOLS_ARTIFACT_ID")
        or DEFAULT_ARTIFACT_ID
    )


def _parse_json(raw: str, label: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid {label} JSON: {exc}") from exc


def _sock_path() -> Optional[str]:
    value = os.environ.get("ATOOLS_TCTL_SOCK")
    if value:
        return value
    return None


def _use_socket() -> bool:
    path = _sock_path()
    return bool(path)


def _recv_line(conn: socket.socket, timeout: float) -> str:
    conn.settimeout(timeout)
    chunks: List[bytes] = []
    while True:
        piece = conn.recv(4096)
        if not piece:
            break
        chunks.append(piece)
        if b"\n" in piece:
            break
    blob = b"".join(chunks)
    if not blob:
        raise ConnectionError("empty tctl.sock response")
    line, _, _rest = blob.partition(b"\n")
    return line.decode("utf-8")


def _rpc(payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
    path = _sock_path()
    if not path:
        raise RuntimeError("ATOOLS_TCTL_SOCK is not set")
    frame = encode_ndjson(payload).encode("utf-8")
    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        conn.settimeout(timeout)
        conn.connect(path)
        conn.sendall(frame)
        try:
            conn.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        line = _recv_line(conn, timeout)
    finally:
        conn.close()
    return decode_ndjson(line)


def _emit_response(resp: Dict[str, Any]) -> int:
    code = int(resp.get("exit_code", EXIT_ERROR))
    stderr = resp.get("stderr") or resp.get("error") or ""
    if stderr and code != EXIT_OK:
        text = str(stderr)
        sys.stderr.write(text if text.endswith("\n") else text + "\n")
    body = {k: v for k, v in resp.items() if k not in {"stderr"}}
    sys.stdout.write(json.dumps(body, ensure_ascii=False) + "\n")
    return code


def _local_root(args: argparse.Namespace) -> Path:
    if getattr(args, "local_artifacts_dir", None):
        return Path(args.local_artifacts_dir)
    env = os.environ.get("TCTL_ROOT")
    if env:
        return Path(env)
    raise RuntimeError(
        "no ATOOLS_TCTL_SOCK and no --local-artifacts-dir / TCTL_ROOT for local fallback"
    )


def cmd_ask(args: argparse.Namespace) -> int:
    schema = _parse_json(args.schema, "schema")
    if not isinstance(schema, dict):
        raise ValueError("schema must be a JSON object")
    default = None
    if args.default is not None:
        default = _parse_json(args.default, "default")
    timeout = float(args.timeout)
    payload: Dict[str, Any] = {
        "type": "ask",
        "prompt": args.title,
        "title": args.title,
        "schema": schema,
        "timeout": int(args.timeout),
    }
    if default is not None:
        payload["default"] = default
    if _use_socket():
        resp = _rpc(payload, timeout=timeout)
        return _emit_response(resp)
    answer = default if default is not None else {}
    sys.stdout.write(json.dumps({"ok": True, "exit_code": EXIT_OK, "answer": answer}) + "\n")
    return EXIT_OK


def cmd_state_patch(args: argparse.Namespace) -> int:
    patch = _parse_json(args.patch, "patch")
    if not isinstance(patch, dict):
        raise ValueError("state patch must be a JSON object")
    aid = _artifact_id(args.artifact_id)
    schema_ver = int(args.schema_ver)
    expect_rev = int(args.expect_rev)
    payload = {
        "type": "state_patch",
        "aid": aid,
        "expect_rev": expect_rev,
        "schema_ver": schema_ver,
        "patch": patch,
    }
    if _use_socket():
        resp = _rpc(payload, timeout=30.0)
        return _emit_response(resp)
    root = _local_root(args)
    try:
        state = patch_state(
            aid,
            patch,
            expect_rev=expect_rev,
            schema_ver=schema_ver,
            root=root,
        )
    except CasConflictError as exc:
        sys.stderr.write(str(exc) + "\n")
        sys.stdout.write(
            json.dumps({"ok": False, "exit_code": EXIT_CAS_CONFLICT, "error": str(exc)})
            + "\n"
        )
        return EXIT_CAS_CONFLICT
    sys.stdout.write(
        json.dumps({"ok": True, "exit_code": EXIT_OK, "state": state}, ensure_ascii=False)
        + "\n"
    )
    return EXIT_OK


def cmd_view_publish(args: argparse.Namespace) -> int:
    aid = _artifact_id(args.artifact_id)
    source = str(Path(args.entry))
    payload: Dict[str, Any] = {
        "type": "view_publish",
        "aid": aid,
        "source": source,
        "title": args.title,
    }
    if args.expect_dist_hash is not None:
        payload["expect_dist_hash"] = args.expect_dist_hash
    if _use_socket():
        resp = _rpc(payload, timeout=120.0)
        return _emit_response(resp)
    root = _local_root(args)
    result = compile_view(
        aid,
        source,
        root=root,
        expect_dist_hash=args.expect_dist_hash,
        require_expect_dist_hash=args.expect_dist_hash is not None,
    )
    body: Dict[str, Any] = {
        "ok": result.exit_code == EXIT_OK,
        "exit_code": result.exit_code,
        "title": args.title,
        "aid": aid,
    }
    if result.dist_hash:
        body["dist_hash"] = result.dist_hash
    if result.index_html is not None:
        body["index_html"] = str(result.index_html)
    if result.schema_ver is not None:
        body["schema_ver"] = result.schema_ver
    if result.stderr and result.exit_code != EXIT_OK:
        body["stderr"] = result.stderr
    sys.stdout.write(json.dumps(body, ensure_ascii=False) + "\n")
    if result.exit_code == EXIT_SELF_REPAIR and result.stderr:
        # compile_view already wrote diagnostics; keep stderr populated.
        pass
    return int(result.exit_code)


def build_parser() -> argparse.ArgumentParser:
    common = TctlArgumentParser(add_help=False)
    common.add_argument(
        "--local-artifacts-dir",
        default=None,
        help="Host/test fallback artifacts root (direct cas_state/compiler)",
    )
    parser = TctlArgumentParser(prog="tctl", parents=[common])
    sub = parser.add_subparsers(dest="command", required=True)

    ask = sub.add_parser("ask", parents=[common])
    ask.add_argument("--title", required=True)
    ask.add_argument("--schema", required=True)
    ask.add_argument("--default", default=None)
    ask.add_argument("--timeout", type=int, default=DEFAULT_ASK_TIMEOUT)
    ask.set_defaults(func=cmd_ask)

    state = sub.add_parser("state", parents=[common])
    state_sub = state.add_subparsers(dest="state_command", required=True)
    patch = state_sub.add_parser("patch", parents=[common])
    patch.add_argument("patch")
    patch.add_argument("--expect-rev", type=int, required=True)
    patch.add_argument("--schema-ver", type=int, default=DEFAULT_SCHEMA_VER)
    patch.add_argument("--artifact-id", default=None)
    patch.set_defaults(func=cmd_state_patch)

    view = sub.add_parser("view", parents=[common])
    view_sub = view.add_subparsers(dest="view_command", required=True)
    publish = view_sub.add_parser("publish", parents=[common])
    publish.add_argument("entry")
    publish.add_argument("--title", required=True)
    publish.add_argument("--artifact-id", default=None)
    publish.add_argument("--expect-dist-hash", default=None)
    publish.set_defaults(func=cmd_view_publish)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    _ensure_pythonpath()
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        code = exc.code
        if code in (None, 0):
            return EXIT_OK
        return int(code) if isinstance(code, int) else EXIT_ERROR
    try:
        return int(args.func(args))
    except (ValueError, RuntimeError, OSError, ConnectionError) as exc:
        sys.stderr.write(str(exc) + "\n")
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
