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

def _unpack_facade():
    mod = sys.modules.get("actl.unpack")
    if mod is None:
        import actl.unpack as mod
    return mod


_COVERAGE_LINE = re.compile(
    r"^(R[0-9]+|(?:mutants/)?[A-Za-z0-9_.-]+\.patch)\s*(?:->|→|:)\s*(.+)\Z"
)

_REQ_ID = re.compile(r"\bR[0-9]+\b")

def _load_sprint_toml(layout: Layout, tag: str) -> dict[str, Any]:
    path = layout.sprint_toml(tag)
    if not path.is_file():
        return {}
    return _unpack_facade().tomllib.loads(path.read_text(encoding="utf-8"))

def _spec_optional(layout: Layout, tag: str) -> bool:
    st = _unpack_facade()._load_sprint_toml(layout, tag)
    state = _unpack_facade().read_state(layout, tag)
    return st.get("spec_source") == "imported" and state.get("active_spec") is not None

def _active_spec_text(layout: Layout, tag: str, staging: Path) -> str:
    state = _unpack_facade().read_state(layout, tag)
    active = state.get("active_spec")
    if active:
        p = layout.sprint_dir(tag) / active
        if p.is_file():
            return p.read_text(encoding="utf-8")
    draft = staging / "spec-draft.md"
    if draft.is_file():
        return draft.read_text(encoding="utf-8")
    return ""

def _validate_coverage(
    text: str, staging: Path, spec_text: str
) -> EnvelopeError | None:
    draft = staging / "oracle-draft"
    mutants_dir = draft / "mutants"
    proofs_dir = draft / "proofs"
    mutant_names = set()
    if mutants_dir.is_dir():
        mutant_names = {p.name for p in mutants_dir.glob("*.patch")}

    req_ids = set(_unpack_facade()._REQ_ID.findall(spec_text))
    seen_lhs_reqs: set[str] = set()
    seen_lhs_mutants: set[str] = set()

    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _unpack_facade()._COVERAGE_LINE.match(line)
        if not m:
            return _unpack_facade().EnvelopeError("E_COVERAGE", "oracle-draft/coverage.md", f"bad line: {line}")
        lhs, rhs = m.group(1), m.group(2)
        if _unpack_facade().re.fullmatch(r"R[0-9]+", lhs):
            seen_lhs_reqs.add(lhs)
        else:
            name = lhs[len("mutants/") :] if lhs.startswith("mutants/") else lhs
            seen_lhs_mutants.add(name)

        for tok in [t.strip() for t in rhs.split(",")]:
            if not tok:
                continue
            if tok == "probe.sh":
                if not (draft / "probe.sh").is_file():
                    return _unpack_facade().EnvelopeError(
                        "E_COVERAGE",
                        "oracle-draft/coverage.md",
                        f"missing probe.sh referenced",
                    )
                continue
            if tok.startswith("proofs/") and tok.endswith(".sh"):
                if not (draft / tok).is_file():
                    return _unpack_facade().EnvelopeError(
                        "E_COVERAGE",
                        "oracle-draft/coverage.md",
                        f"missing {tok}",
                    )
                continue
            if tok.endswith(".sh"):
                if not (proofs_dir / tok).is_file():
                    return _unpack_facade().EnvelopeError(
                        "E_COVERAGE",
                        "oracle-draft/coverage.md",
                        f"missing proofs/{tok}",
                    )
                continue
            if _unpack_facade().re.fullmatch(r"[0-9]{2}", tok):
                matches = list(proofs_dir.glob(f"{tok}_*.sh")) if proofs_dir.is_dir() else []
                if len(matches) != 1:
                    return _unpack_facade().EnvelopeError(
                        "E_COVERAGE",
                        "oracle-draft/coverage.md",
                        f"2-digit prefix {tok} resolves to {len(matches)} scripts",
                    )
                continue
            return _unpack_facade().EnvelopeError(
                "E_COVERAGE",
                "oracle-draft/coverage.md",
                f"bad RHS token {tok!r}",
            )

    missing_r = req_ids - seen_lhs_reqs
    if missing_r:
        return _unpack_facade().EnvelopeError(
            "E_COVERAGE",
            "oracle-draft/coverage.md",
            f"unmapped requirements: {sorted(missing_r)}",
        )
    missing_m = mutant_names - seen_lhs_mutants
    if missing_m:
        return _unpack_facade().EnvelopeError(
            "E_COVERAGE",
            "oracle-draft/coverage.md",
            f"unmapped mutants: {sorted(missing_m)}",
        )
    return None

def _check_shell(script: Path) -> tuple[EnvelopeError | None, list[str]]:
    warnings: list[str] = []
    r = _unpack_facade().subprocess.run(
        ["bash", "-n", str(script)],
        capture_output=True,
        text=True,
        check=False,
    )
    if r.returncode != 0:
        return (
            _unpack_facade().EnvelopeError(
                "E_SHELL_SYNTAX",
                str(script.name),
                "bash -n failed",
                detail=r.stderr or r.stdout,
            ),
            warnings,
        )
    text = script.read_text(encoding="utf-8", errors="replace")
    # bash -n does not syntax-check ${VAR:-word} defaults inside quotes.
    # Validate those defaults as standalone fragments so fixtures like
    # bad_shell_syntax (default `if [[ then`) are rejected.
    for m in _unpack_facade().re.finditer(r"\$\{[A-Za-z_][A-Za-z0-9_]*:-([^}]*)\}", text):
        default = m.group(1)
        if not default.strip():
            continue
        chk = _unpack_facade().subprocess.run(
            ["bash", "-n"],
            input=default + "\n",
            capture_output=True,
            text=True,
            check=False,
        )
        if chk.returncode != 0:
            return (
                _unpack_facade().EnvelopeError(
                    "E_SHELL_SYNTAX",
                    str(script.name),
                    "bash -n failed on parameter-expansion default",
                    detail=chk.stderr or default,
                ),
                warnings,
            )
    first = text.splitlines()[0] if text.splitlines() else ""
    if not first.startswith("#!"):
        warnings.append(f"{script.name}: missing shebang")
    if "set -euo pipefail" not in text and "set -uo pipefail" not in text:
        warnings.append(f"{script.name}: missing set -euo/-uo pipefail")
    return None, warnings

def _required_error(
    purpose: str,
    staging: Path,
    layout: Layout,
    tag: str,
) -> EnvelopeError | None:
    names: set[str] = set()
    for dirpath, _dns, fns in _unpack_facade().os.walk(staging):
        for fn in fns:
            full = Path(dirpath) / fn
            rel = full.relative_to(staging).as_posix()
            names.add(rel)

    if purpose == "architect-intake":
        status = _unpack_facade().architect_intake_required_status(names)
        if status:
            return _unpack_facade().EnvelopeError(status, "", f"architect-intake required outputs: {status}")
        if not _unpack_facade()._spec_optional(layout, tag) and "spec-draft.md" not in names:
            return _unpack_facade().EnvelopeError(
                "E_MISSING_REQUIRED",
                "spec-draft.md",
                "missing spec-draft.md",
            )
        return None

    if purpose == "architect-review":
        if "oracle-decision.json" not in names:
            return _unpack_facade().EnvelopeError(
                "E_MISSING_REQUIRED",
                "oracle-decision.json",
                "missing oracle-decision.json",
            )
        return None

    if purpose == "challenger":
        need = [
            "oracle-draft/probe.sh",
            "oracle-draft/scope.txt",
            "oracle-draft/coverage.md",
            "oracle-draft/oracle-critique.md",
        ]
        for n in need:
            if n not in names:
                return _unpack_facade().EnvelopeError("E_MISSING_REQUIRED", n, f"missing {n}")
        proofs = [n for n in names if n.startswith("oracle-draft/proofs/") and n.endswith(".sh")]
        mutants = [
            n
            for n in names
            if n.startswith("oracle-draft/mutants/") and n.endswith(".patch")
        ]
        if not proofs:
            return _unpack_facade().EnvelopeError(
                "E_MISSING_REQUIRED",
                "oracle-draft/proofs/",
                "need >=1 proof script",
            )
        if not mutants:
            return _unpack_facade().EnvelopeError(
                "E_MISSING_REQUIRED",
                "oracle-draft/mutants/",
                "need >=1 mutant patch",
            )
        return None
    return None
