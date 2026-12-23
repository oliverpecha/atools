"""Public package facade for actl verification gates, test runners, and output sanitization."""
from __future__ import annotations
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import tempfile
import time
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from actl.guards.g1_oracle_hash import run_g1
from actl.guards.g2_closure import run_g2_blocked_postcheck, run_g2_precheck
from actl.guards.g3_scope import run_g3
from actl.guards.g4_tests import run_g4
from actl.guards.g5_secrets import run_g5
from actl.guards.g6_forbidden import run_g6
from actl.hashing import file_sha256
from actl.ids import format_artifact_filename, parse_seq_from_name
from actl.layout import Layout
from actl.schemas import StepResult, validate
from actl.seq import read_state, reserve, update_state
from actl import stage as oracle_stage
from actl.sprint import load_sprint_toml

# Re-export
__all__ = [
    "StepResult",
    "sanitize_failing_line",
    "run_selftests",
    "check_guards",
    "run_o1",
    "run_o2",
    "verify_impl",
]

from actl.verify.sanitization import (
    _discover_repo_root,
    REPO_ROOT,
    _CSI_RE,
    _OSC_RE,
    _scrub_secrets,
    sanitize_failing_line,
    _empty_sha,
    _sha_bytes,
    _allowlisted_env,
    _failing_line_from_output,
)

from actl.verify.runners import (
    run_o1,
    _validate_o2_cmd,
    run_o2,
    _junit_stem,
    check_guards,
    run_selftests,
)

from actl.verify.orchestrator import (
    _resolve_worktree,
    _git_head,
    _git_diff,
    _atomic_write_verification,
    _atomic_write_json,
    verify_impl,
)

