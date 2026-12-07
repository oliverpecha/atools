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


def _postparse(
    purpose: str,
    staging: Path,
    layout: Layout,
    tag: str,
) -> tuple[list[EnvelopeError], list[str]]:
    warnings: list[str] = []

    # Size limits on all outputs
    for dirpath, _dns, fns in _unpack_facade().os.walk(staging):
        for fn in fns:
            full = Path(dirpath) / fn
            data = full.read_bytes()
            rel = full.relative_to(staging).as_posix()
            if len(data) > _unpack_facade().MAX_OUTPUT_BYTES or b"\x00" in data:
                return (
                    [
                        _unpack_facade().EnvelopeError(
                            "E_SIZE",
                            rel,
                            "output exceeds 1 MiB or contains NUL",
                        )
                    ],
                    warnings,
                )

    req = _unpack_facade()._required_error(purpose, staging, layout, tag)
    # Required check is last in post-parse vocabulary order for reporting, but
    # we still validate content of present files first for better diagnostics
    # when required is satisfied. Precedence among post-parse is unspecified
    # beyond being after patchsynth; report first found.

    if purpose in ("architect-intake", "architect-review"):
        for name in ("sprint-proposal.toml", "sprint.toml"):
            p = staging / name
            if not p.is_file():
                continue
            try:
                doc = _unpack_facade().tomllib.loads(p.read_text(encoding="utf-8"))
            except _unpack_facade().tomllib.TOMLDecodeError as e:
                return (
                    [_unpack_facade().EnvelopeError("E_TOML", name, f"invalid TOML: {e}")],
                    warnings,
                )
            verrs = _unpack_facade().schemas.validate("sprint-proposal", doc)
            if verrs:
                return (
                    [
                        _unpack_facade().EnvelopeError(
                            "E_SCHEMA",
                            name,
                            verrs[0]["message"],
                            detail=_unpack_facade().json.dumps(verrs),
                        )
                    ],
                    warnings,
                )

    if purpose == "architect-review" or (staging / "oracle-decision.json").is_file():
        p = staging / "oracle-decision.json"
        if p.is_file():
            try:
                doc = _unpack_facade().json.loads(p.read_text(encoding="utf-8"))
            except _unpack_facade().json.JSONDecodeError as e:
                return (
                    [_unpack_facade().EnvelopeError("E_JSON", "oracle-decision.json", str(e))],
                    warnings,
                )
            verrs = _unpack_facade().schemas.validate("oracle-decision", doc)
            if verrs:
                return (
                    [
                        _unpack_facade().EnvelopeError(
                            "E_SCHEMA",
                            "oracle-decision.json",
                            verrs[0]["message"],
                            detail=_unpack_facade().json.dumps(verrs),
                        )
                    ],
                    warnings,
                )

    if purpose == "challenger":
        scope_path = staging / "oracle-draft" / "scope.txt"
        if scope_path.is_file():
            try:
                rules = _unpack_facade().scope_mod.parse(scope_path.read_text(encoding="utf-8"))
                verr = _unpack_facade().scope_mod.validate(rules)
            except ValueError as e:
                return (
                    [_unpack_facade().EnvelopeError("E_SCOPE", "oracle-draft/scope.txt", str(e))],
                    warnings,
                )
            if verr:
                return (
                    [
                        _unpack_facade().EnvelopeError(
                            "E_SCOPE",
                            "oracle-draft/scope.txt",
                            verr[0],
                            detail="; ".join(verr),
                        )
                    ],
                    warnings,
                )

        cov = staging / "oracle-draft" / "coverage.md"
        if cov.is_file():
            cerr = _unpack_facade()._validate_coverage(
                cov.read_text(encoding="utf-8"),
                staging,
                _unpack_facade()._active_spec_text(layout, tag, staging),
            )
            if cerr:
                return [cerr], warnings

        scripts: list[Path] = []
        probe = staging / "oracle-draft" / "probe.sh"
        if probe.is_file():
            scripts.append(probe)
        proofs = staging / "oracle-draft" / "proofs"
        if proofs.is_dir():
            scripts.extend(sorted(proofs.glob("*.sh")))
        for sp in scripts:
            _unpack_facade().os.chmod(sp, 0o755)
            serr, sw = _unpack_facade()._check_shell(sp)
            warnings.extend(sw)
            if serr:
                rel = sp.relative_to(staging).as_posix()
                serr.path = rel
                return [serr], warnings

    if req:
        return [req], warnings
    return [], warnings

def _collect_outputs(staging: Path) -> list[dict[str, Any]]:
    outs: list[dict[str, Any]] = []
    for dirpath, _dns, fns in _unpack_facade().os.walk(staging):
        for fn in sorted(fns):
            full = Path(dirpath) / fn
            rel = full.relative_to(staging).as_posix()
            st = _unpack_facade().os.lstat(full)
            outs.append(
                {
                    "path": rel,
                    "sha256": _unpack_facade().file_sha256(full),
                    "bytes": st.st_size,
                    "executable": bool(st.st_mode & _unpack_facade().stat.S_IXUSR),
                }
            )
    outs.sort(key=lambda o: o["path"])
    return outs

def _atomic_swap(layout: Layout, tag: str, role: str, staging: Path) -> None:
    mailboxes = layout.mailboxes(tag)
    outbox = layout.outbox(tag, role)
    prev = mailboxes / f".{role}-outbox.prev"
    with _unpack_facade().state_lock(layout, tag):
        if prev.exists():
            if not outbox.exists():
                _unpack_facade().os.rename(prev, outbox)
            else:
                _unpack_facade().shutil.rmtree(prev)
        if outbox.exists():
            _unpack_facade().os.rename(outbox, prev)
        try:
            _unpack_facade().os.rename(staging, outbox)
            _unpack_facade().os.chmod(outbox, 0o770)
        except OSError:
            # Restore prior outbox. Prefer rename; if rename-to-outbox is itself
            # failing (crash-injection spies), fall back to copytree so the
            # prior generation is recovered before re-raising (S2-R4.7).
            if prev.exists() and not outbox.exists():
                try:
                    _unpack_facade().os.rename(prev, outbox)
                except OSError:
                    _unpack_facade().shutil.copytree(prev, outbox)
                    _unpack_facade().shutil.rmtree(prev, ignore_errors=True)
            raise
        if prev.exists():
            _unpack_facade().shutil.rmtree(prev)

def _write_unpack_json(turn_dir: Path, doc: dict[str, Any]) -> None:
    (turn_dir / "unpack.json").write_text(
        _unpack_facade().json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

def _err_rank(code: str) -> int:
    order = [
        "E_TRUNCATED",
        "E_SYNTAX_MARKER",
        "E_BUNDLE_MISMATCH",
        "E_PATH",
        "E_DUPLICATE",
        "E_SIZE",
    ]
    try:
        return order.index(code)
    except ValueError:
        return 100

def evaluate_parts(
    layout: Layout,
    tag: str,
    purpose: str,
    *,
    expected_prefix: str,
    base_sha: str,
    solution_key_sha256: str | None,
    parts: list[bytes],
    staging: Path,
) -> dict[str, Any]:
    """Parse, synthesize, and post-parse into staging (no outbox swap / turn writes)."""
    from actl.envelope import validate_output_path, validate_patch_file_path

    parsed_block_lists: list[list[_unpack_facade().FileBlock | _unpack_facade().PatchBlock]] = []
    primary_err: _unpack_facade().EnvelopeError | None = None
    always_keep = frozenset(
        {"E_TRUNCATED", "E_SYNTAX_MARKER", "E_BUNDLE_MISMATCH", "E_DUPLICATE"}
    )
    for part in parts:
        text = _unpack_facade().normalize_response(part)
        result = _unpack_facade().parse_response(
            text, purpose=purpose, expected_bundle_prefix=expected_prefix
        )
        if result.errors:
            err = result.errors[0]
            if err.code in always_keep:
                if primary_err is None or _unpack_facade()._err_rank(err.code) < _unpack_facade()._err_rank(
                    primary_err.code
                ):
                    primary_err = err
            elif len(parts) == 1:
                if primary_err is None or _unpack_facade()._err_rank(err.code) < _unpack_facade()._err_rank(
                    primary_err.code
                ):
                    primary_err = err
        parsed_block_lists.append(result.blocks)

    file_blocks, patch_blocks = _unpack_facade()._fold_blocks(parsed_block_lists)

    if primary_err is None or _unpack_facade()._err_rank(primary_err.code) > _unpack_facade()._err_rank("E_PATH"):
        union_err: _unpack_facade().EnvelopeError | None = None
        seen: dict[str, str] = {}
        for fb in file_blocks:
            perr = validate_output_path(fb.path, purpose)
            if perr:
                union_err = _unpack_facade().EnvelopeError("E_PATH", fb.path, perr)
                break
            key = fb.path.lower()
            if key in seen:
                union_err = _unpack_facade().EnvelopeError(
                    "E_DUPLICATE", fb.path, f"duplicate FILE path {fb.path!r}"
                )
                break
            seen[key] = fb.path
            raw_b = fb.body.encode("utf-8", errors="surrogateescape")
            if len(raw_b) > _unpack_facade().MAX_OUTPUT_BYTES or "\x00" in fb.body:
                union_err = _unpack_facade().EnvelopeError("E_SIZE", fb.path, "size/NUL")
                break
        if union_err is None:
            for pb in patch_blocks:
                oerr = validate_output_path(pb.out, purpose)
                if oerr:
                    union_err = _unpack_facade().EnvelopeError("E_PATH", pb.out, oerr)
                    break
                ferr = validate_patch_file_path(pb.file, purpose)
                if ferr:
                    union_err = _unpack_facade().EnvelopeError("E_PATH", pb.file, ferr)
                    break
        if union_err is not None:
            if primary_err is None or _unpack_facade()._err_rank(union_err.code) < _unpack_facade()._err_rank(
                primary_err.code
            ):
                primary_err = union_err

    if (
        primary_err is None or _unpack_facade()._err_rank(primary_err.code) > _unpack_facade()._err_rank("E_DUPLICATE")
    ) and purpose == "architect-intake":
        names = {fb.path for fb in file_blocks}
        if "sprint.toml" in names and "sprint-proposal.toml" in names:
            dup = _unpack_facade().EnvelopeError(
                "E_DUPLICATE",
                "sprint.toml",
                "both policy filenames present",
            )
            if primary_err is None or _unpack_facade()._err_rank(dup.code) < _unpack_facade()._err_rank(primary_err.code):
                primary_err = dup

    warnings: list[str] = []
    outputs: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    ok = False

    if primary_err is not None:
        errors = [primary_err.as_dict()]
    else:
        if staging.exists():
            _unpack_facade().shutil.rmtree(staging)
        _unpack_facade().os.mkdir(staging, 0o770)
        _unpack_facade().os.chmod(staging, 0o770)
        synth_errs = _unpack_facade().synthesize(
            target_repo=layout.target_repo,
            sprint_dir=layout.sprint_dir(tag),
            base_sha=base_sha,
            solution_key_sha256=solution_key_sha256,
            file_blocks=file_blocks,
            patch_blocks=patch_blocks,
            staging=staging,
        )
        if synth_errs:
            errors = [synth_errs[0].as_dict()]
        else:
            post_errs, warnings = _unpack_facade()._postparse(purpose, staging, layout, tag)
            if post_errs:
                errors = [post_errs[0].as_dict()]
            else:
                outputs = _unpack_facade()._collect_outputs(staging)
                ok = True

    return {
        "ok": ok,
        "errors": errors,
        "outputs": outputs,
        "warnings": warnings,
    }
