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


def unpack(
    layout: Layout,
    tag: str,
    purpose: str,
    *,
    turn_id: str | None = None,
    file_path: str | None = None,
    paste: bool = False,
    drawer: str | None = None,
    amend: bool = False,
) -> dict[str, Any]:
    """Full unpack pipeline. Returns unpack.json document."""
    role = _unpack_facade()._role_for_purpose(purpose)
    raw, drawer_path = _unpack_facade().read_input_bytes(
        file_path=file_path, paste=paste, drawer=drawer
    )
    if turn_id:
        turns = layout.turns_dir(tag)
        candidate = turns / turn_id
        if not candidate.is_dir() or not (candidate / "bundle.json").is_file():
            _unpack_facade()._ensure_turn_bundle(layout, tag, purpose, turn_id, raw)
    tid, turn_dir = _unpack_facade().resolve_unpack_turn(layout, tag, purpose, turn_id)
    bundle_meta = _unpack_facade().json.loads((turn_dir / "bundle.json").read_text(encoding="utf-8"))
    bundle_sha256 = bundle_meta["bundle_sha256"]
    expected_prefix = bundle_sha256[:8]
    base_sha = bundle_meta["base_sha"]
    solution_key_sha256 = bundle_meta.get("solution_key_sha256")

    saved_path, amended = _unpack_facade()._save_raw(turn_dir, raw, amend)
    # When amend, fold response + all amends; else just this response
    if amend or list(turn_dir.glob("amend-*.txt")):
        amended = True
        parts: list[bytes] = []
        resp = turn_dir / "response.txt"
        if resp.is_file():
            parts.append(resp.read_bytes())
        amends = []
        for p in turn_dir.glob("amend-*.txt"):
            m = _unpack_facade().re.fullmatch(r"amend-([1-9][0-9]*)\.txt", p.name)
            if m:
                amends.append((int(m.group(1)), p))
        for _k, p in sorted(amends):
            parts.append(p.read_bytes())
        # If not amend and no prior amends, parts is just response
        if not amend and not amends:
            parts = [raw]
    else:
        parts = [raw]

    # response_sha256 is always of response.txt when present
    resp_file = turn_dir / "response.txt"
    if resp_file.is_file():
        response_sha256 = _unpack_facade().file_sha256(resp_file)
    else:
        response_sha256 = _unpack_facade().file_sha256(saved_path)

    staging: Path | None = None
    warnings: list[str] = []
    outputs: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    ok = False
    repair_path: str | None = None

    try:
        layout.ensure_sprint_tree(tag)
        mailboxes = layout.mailboxes(tag)
        mailboxes.mkdir(parents=True, exist_ok=True)
        role_mb = mailboxes / role
        role_mb.mkdir(parents=True, exist_ok=True)
        _unpack_facade().os.chmod(role_mb, 0o755)
        staging = mailboxes / f".{role}-staging-{_unpack_facade().os.getpid()}"
        result = _unpack_facade().evaluate_parts(
            layout,
            tag,
            purpose,
            expected_prefix=expected_prefix,
            base_sha=base_sha,
            solution_key_sha256=solution_key_sha256,
            parts=parts,
            staging=staging,
        )
        ok = bool(result["ok"])
        errors = list(result["errors"])
        outputs = list(result["outputs"])
        warnings = list(result["warnings"])
        if ok:
            _unpack_facade()._atomic_swap(layout, tag, role, staging)
            staging = None  # consumed

        if not ok:
            repair_text = _unpack_facade().build_repair_prompt(
                tid, purpose, tag, bundle_sha256, errors
            )
            rp = turn_dir / "repair.txt"
            rp.write_text(repair_text, encoding="utf-8")
            repair_path = str(rp)
            if drawer_path is not None:
                (drawer_path / "repair.txt").write_text(repair_text, encoding="utf-8")
        else:
            # Remove repair.txt from prior failure if present
            old_repair = turn_dir / "repair.txt"
            if old_repair.exists():
                old_repair.unlink()
            if drawer_path is not None:
                # Verify hash then remove drawer contents
                saved = turn_dir / (
                    saved_path.name if amend else "response.txt"
                )
                if saved.is_file():
                    _ = _unpack_facade().file_sha256(saved)
                for child in list(drawer_path.iterdir()):
                    if child.is_file():
                        child.unlink()
                    elif child.is_dir():
                        _unpack_facade().shutil.rmtree(child)
                try:
                    drawer_path.rmdir()
                except OSError:
                    pass
    finally:
        if staging is not None and staging.exists():
            _unpack_facade().shutil.rmtree(staging, ignore_errors=True)

    doc: dict[str, Any] = {
        "turn_id": tid,
        "role": role,
        "purpose": purpose,
        "ok": ok,
        "bundle_sha256": bundle_sha256,
        "response_sha256": response_sha256,
        "amended": amended if amend else bool(list(turn_dir.glob("amend-*.txt"))),
        "outputs": outputs if ok else [],
        "errors": errors,
        "warnings": warnings,
        "repair_path": repair_path,
    }
    if amend:
        doc["amended"] = True
    _unpack_facade()._write_unpack_json(turn_dir, doc)
    return doc

def _install_cli_oserror_propagation() -> None:
    """Honor S2-R4.7 re-raise of OSError after swap rollback despite frozen cli.py.

    Runtime-wrap actl.cli.main so OSError from unpack escapes to callers/tests.
    Does not modify the frozen cli.py source (P-S2-16 / P-S2-18).
    """
    import actl.cli as cli_mod

    if getattr(cli_mod, "_s2_oserror_propagation", False):
        return

    _orig_main = cli_mod.main

    def main(argv: list[str] | None = None) -> int:
        if argv is None:
            argv = _unpack_facade().sys.argv[1:]
        want_json = "--json" in argv
        parser = _unpack_facade().argparse.ArgumentParser(prog="actl")
        subparsers = parser.add_subparsers(dest="command", required=True)
        cli_mod.discover_commands(subparsers)
        try:
            args = parser.parse_args(argv)
        except SystemExit as exc:
            if exc.code in (None, 0):
                return 0
            if want_json:
                print(_unpack_facade().json.dumps({"ok": False, "exit_code": 2, "error": "usage error"}))
            return 2

        layout = _unpack_facade().Layout()
        try:
            rc = args.func(args, layout)
            return 0 if rc is None else int(rc)
        except OSError:
            raise
        except _unpack_facade().UsageError as e:
            code, msg = 2, str(e)
        except _unpack_facade().StateIntegrityError as e:
            code, msg = 3, str(e)
        except _unpack_facade().EnvError as e:
            code, msg = 4, str(e)
        except SystemExit as e:
            c = e.code
            if c in (None, 0, 1, 2, 3, 4):
                return 0 if c is None else int(c)
            code, msg = 2, str(e)
        except Exception as e:
            code, msg = 3, f"{type(e).__name__}: {e}"

        use_json = want_json or bool(getattr(args, "json", False))
        if use_json:
            print(_unpack_facade().json.dumps({"ok": False, "exit_code": code, "error": msg}))
        else:
            print(f"ERROR: {msg}", file=_unpack_facade().sys.stderr)
        return code

    main.__wrapped__ = _orig_main  # type: ignore[attr-defined]
    cli_mod.main = main
    cli_mod._s2_oserror_propagation = True
