"""tctl core: CAS state, CSP lint, esbuild compiler, and NDJSON protocol."""
from __future__ import annotations

from .cas_state import (
    CasConflictError,
    artifact_dir,
    merge_patch,
    patch_meta,
    patch_state,
    publish_meta,
    read_meta,
    read_state,
)
from .compiler import CompileResult, compile_view, heavy_lock_path
from .csp_lint import LintFinding, lint_path, lint_text
from .protocol import (
    EXIT_CAS_CONFLICT,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_SELF_REPAIR,
    SOCK_NAME,
    AskRequest,
    ProtocolError,
    StatePatchRequest,
    ViewPublishRequest,
    WireResponse,
    decode_ndjson,
    encode_ndjson,
    make_response,
    parse_request,
)

__all__ = [
    "EXIT_OK",
    "EXIT_ERROR",
    "EXIT_SELF_REPAIR",
    "EXIT_CAS_CONFLICT",
    "SOCK_NAME",
    "AskRequest",
    "StatePatchRequest",
    "ViewPublishRequest",
    "WireResponse",
    "ProtocolError",
    "encode_ndjson",
    "decode_ndjson",
    "parse_request",
    "make_response",
    "CasConflictError",
    "artifact_dir",
    "merge_patch",
    "patch_state",
    "patch_meta",
    "publish_meta",
    "read_state",
    "read_meta",
    "CompileResult",
    "compile_view",
    "heavy_lock_path",
    "LintFinding",
    "lint_text",
    "lint_path",
]
