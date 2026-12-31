"""NDJSON wire protocol for tctl.sock and process exit codes."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Mapping, Optional, Type, Union

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_SELF_REPAIR = 2
EXIT_CAS_CONFLICT = 3

SOCK_NAME = "tctl.sock"


class ProtocolError(ValueError):
    """Raised when an NDJSON frame cannot be decoded."""


def _as_dict(obj: Any) -> Dict[str, Any]:
    if isinstance(obj, Mapping):
        return dict(obj)
    raise ProtocolError("NDJSON frame must be a JSON object")


@dataclass
class AskRequest:
    prompt: str
    id: Optional[str] = None
    schema: Optional[Dict[str, Any]] = None
    type: str = "ask"

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        return {k: v for k, v in payload.items() if v is not None}


@dataclass
class StatePatchRequest:
    aid: str
    expect_rev: int
    schema_ver: int
    patch: Dict[str, Any]
    type: str = "state_patch"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ViewPublishRequest:
    aid: str
    source: str
    expect_dist_hash: Optional[str] = None
    type: str = "view_publish"

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        return {k: v for k, v in payload.items() if v is not None}


@dataclass
class WireResponse:
    type: str
    exit_code: int
    ok: bool
    body: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        out = {"type": self.type, "exit_code": self.exit_code, "ok": self.ok}
        out.update(self.body)
        return out


Request = Union[AskRequest, StatePatchRequest, ViewPublishRequest]

_REQUEST_TYPES: Dict[str, Type[Any]] = {
    "ask": AskRequest,
    "state_patch": StatePatchRequest,
    "view_publish": ViewPublishRequest,
}


def encode_ndjson(message: Union[Request, WireResponse, Mapping[str, Any]]) -> str:
    if hasattr(message, "to_dict"):
        payload = message.to_dict()  # type: ignore[union-attr]
    else:
        payload = _as_dict(message)
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"


def decode_ndjson(line: str) -> Dict[str, Any]:
    text = line.strip()
    if not text:
        raise ProtocolError("empty NDJSON frame")
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ProtocolError(f"invalid NDJSON: {exc}") from exc
    return _as_dict(obj)


def parse_request(line: str) -> Request:
    obj = decode_ndjson(line)
    kind = obj.get("type")
    cls = _REQUEST_TYPES.get(str(kind))
    if cls is None:
        raise ProtocolError(f"unknown request type: {kind!r}")
    data = dict(obj)
    data.pop("type", None)
    try:
        if cls is AskRequest:
            return AskRequest(
                prompt=str(data["prompt"]),
                id=data.get("id"),
                schema=data.get("schema"),
            )
        if cls is StatePatchRequest:
            patch = data["patch"]
            if not isinstance(patch, dict):
                raise ProtocolError("state_patch.patch must be an object")
            return StatePatchRequest(
                aid=str(data["aid"]),
                expect_rev=int(data["expect_rev"]),
                schema_ver=int(data["schema_ver"]),
                patch=patch,
            )
        return ViewPublishRequest(
            aid=str(data["aid"]),
            source=str(data["source"]),
            expect_dist_hash=data.get("expect_dist_hash"),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ProtocolError(f"malformed {kind} request: {exc}") from exc


def make_response(req_type: str, exit_code: int, **body: Any) -> WireResponse:
    return WireResponse(
        type=f"{req_type}_result",
        exit_code=int(exit_code),
        ok=int(exit_code) == EXIT_OK,
        body=body,
    )
