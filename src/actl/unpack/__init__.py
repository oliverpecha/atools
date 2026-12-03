"""Public package facade for actl turn bundle unpacking, spec validation, and part evaluation."""
from __future__ import annotations
import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any
from actl import schemas
from actl import scope as scope_mod
from actl.envelope import (
    MAX_OUTPUT_BYTES,
    EnvelopeError,
    FileBlock,
    PatchBlock,
    normalize_response,
    parse_response,
)
from actl.errors import EnvError, StateIntegrityError, UsageError
from actl.hashing import file_sha256
from actl.layout import Layout
from actl.patchsynth import synthesize
from actl.repair import build_repair_prompt
from actl.seq import read_state, state_lock
from actl.turns import (
    architect_intake_required_status,
    latest_turn,
    resolve_turn,
)

from actl.unpack.bundle_io import (
    PURPOSE_ROLE,
    _PASTE_SENTINEL,
    _role_for_purpose,
    _peek_sentinel_prefix,
    _ensure_turn_bundle,
    resolve_unpack_turn,
    read_input_bytes,
    _read_paste_stdin,
    _next_amend_k,
    _save_raw,
    _fold_blocks,
)

from actl.unpack.spec_validation import (
    _COVERAGE_LINE,
    _REQ_ID,
    _load_sprint_toml,
    _spec_optional,
    _active_spec_text,
    _validate_coverage,
    _check_shell,
    _required_error,
)

from actl.unpack.parser import (
    _postparse,
    _collect_outputs,
    _atomic_swap,
    _write_unpack_json,
    _err_rank,
    evaluate_parts,
)

from actl.unpack.runner import (
    unpack,
    _install_cli_oserror_propagation,
)

_install_cli_oserror_propagation()
