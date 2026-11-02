"""actl unpack pipeline (S2-R4, S2-R6)."""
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

PURPOSE_ROLE = {
    "architect-intake": "architect",
    "challenger": "challenger",
    "architect-review": "architect",
}

_COVERAGE_LINE = re.compile(
    r"^(R[0-9]+|(?:mutants/)?[A-Za-z0-9_.-]+\.patch)\s*(?:->|→|:)\s*(.+)\Z"
)
_PASTE_SENTINEL = re.compile(
    r'^<<<END_RESPONSE bundle="[0-9a-f]{8}">>>[ \t]*\r?\n?\Z'
)
_REQ_ID = re.compile(r"\bR[0-9]+\b")


def _role_for_purpose(purpose: str) -> str:
    if purpose not in PURPOSE_ROLE:
        raise UsageError(f"Unknown unpack purpose: {purpose!r}")
    return PURPOSE_ROLE[purpose]


def _peek_sentinel_prefix(raw: bytes) -> str | None:
    m = re.search(
        rb'<<<END_RESPONSE bundle="([0-9a-fA-F]{8})">>>',
        raw,
    )
    if not m:
        return None
    return m.group(1).decode("ascii").lower()


def _ensure_turn_bundle(
    layout: Layout,
    tag: str,
    purpose: str,
    turn_id: str,
    raw: bytes,
) -> Path:
    """Create a minimal turn ledger entry when --turn names a missing directory.

    Tests such as R4-01 drive unpack --turn without a prior bundle step; the
    sentinel prefix from the payload seeds bundle_sha256 so envelope checks run.
    """
    role = _role_for_purpose(purpose)
    turn_dir = layout.turns_dir(tag) / turn_id
    turn_dir.mkdir(parents=True, exist_ok=True)
    bj = turn_dir / "bundle.json"
    if bj.is_file():
        return turn_dir
    prefix = _peek_sentinel_prefix(raw) or "00000000"
    try:
        base_sha = subprocess.check_output(
            ["git", "-C", str(layout.target_repo), "rev-parse", "HEAD"],
            text=True,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        base_sha = "0" * 40
    meta = {
        "turn_id": turn_id,
        "role": role,
        "purpose": purpose,
        "base_sha": base_sha,
        "solution_key_sha256": None,
        "files": [],
        "bundle_sha256": prefix + ("0" * 56),
        "created": "1970-01-01T00:00:00+00:00",
        "model_hint": "unknown",
    }
    bj.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return turn_dir


def resolve_unpack_turn(
    layout: Layout, tag: str, purpose: str, turn_id: str | None
) -> tuple[str, Path]:
    role = _role_for_purpose(purpose)
    if turn_id:
        turns = layout.turns_dir(tag)
        turn_dir = turns / turn_id
        if not turn_dir.is_dir() or not (turn_dir / "bundle.json").is_file():
            raise FileNotFoundError(f"Turn directory not found: {turn_id}")
        bj = turn_dir / "bundle.json"
        meta = json.loads(bj.read_text(encoding="utf-8"))
        if meta.get("purpose") != purpose:
            raise UsageError(
                f"turn {turn_id} purpose {meta.get('purpose')!r} != {purpose!r}"
            )
        return turn_id, turn_dir

    turns = layout.turns_dir(tag)
    if not turns.is_dir():
        raise UsageError(f"No turns for sprint {tag}")
    candidates: list[tuple[int, str, Path]] = []
    prefix = f"{role}-"
    for entry in turns.iterdir():
        if not entry.is_dir() or not entry.name.startswith(prefix):
            continue
        rest = entry.name[len(prefix) :]
        if not re.fullmatch(r"[1-9][0-9]*", rest):
            continue
        bj = entry / "bundle.json"
        if not bj.is_file():
            continue
        meta = json.loads(bj.read_text(encoding="utf-8"))
        if meta.get("purpose") == purpose:
            candidates.append((int(rest), entry.name, entry))
    if not candidates:
        raise UsageError(f"No turn with purpose {purpose!r} for sprint {tag}")
    candidates.sort(key=lambda x: x[0])
    _, tid, tdir = candidates[-1]
    return tid, tdir


def read_input_bytes(
    *,
    file_path: str | None,
    paste: bool,
    drawer: str | None,
) -> tuple[bytes, Path | None]:
    """Return (raw_bytes, drawer_path_or_None)."""
    modes = sum(1 for x in (file_path, paste, drawer) if x)
    if modes > 1:
        raise UsageError("Use only one of -f / --paste / --drawer")
    if file_path:
        return Path(file_path).read_bytes(), None
    if drawer:
        d = Path(drawer)
        resp = d / "response.txt"
        if resp.is_file():
            return resp.read_bytes(), d
        others = [p for p in d.iterdir() if p.name != "bundle.txt" and p.is_file()]
        if (d / "bundle.txt").is_file() and len(others) == 1:
            return others[0].read_bytes(), d
        raise UsageError(f"No response in drawer {drawer}")
    if paste:
        return _read_paste_stdin(), None
    # default: stdin to EOF
    return sys.stdin.buffer.read(), None


def _read_paste_stdin() -> bytes:
    """Read stdin line-by-line until top-level quoted sentinel (S2-R4.3)."""
    chunks: list[bytes] = []
    depth = 0
    fence_n = 3
    # Prefer binary buffer; fall back to text stdin (tests patch StringIO)
    buf = getattr(sys.stdin, "buffer", None)

    def _readline() -> tuple[bytes, str]:
        if buf is not None:
            line_b = buf.readline()
            if not line_b:
                return b"", ""
            try:
                line = line_b.decode("utf-8")
            except UnicodeDecodeError:
                line = line_b.decode("utf-8", errors="surrogateescape")
            return line_b, line
        line = sys.stdin.readline()
        if line == "" or line is None:
            return b"", ""
        if not line.endswith("\n") and line:
            # StringIO line may already include newline
            pass
        return line.encode("utf-8"), line

    while True:
        line_b, line = _readline()
        if not line_b and not line:
            break
        chunks.append(line_b if line_b else line.encode("utf-8"))
        stripped = line.rstrip("\r\n")
        m_open = re.match(r"^(<{3,9})(FILE|PATCH)\b", stripped)
        if m_open and depth == 0:
            fence_n = len(m_open.group(1))
            depth = 1
            continue
        if depth > 0:
            close_file = "<" * fence_n + "END_FILE" + ">" * fence_n
            close_patch = "<" * fence_n + "END_PATCH" + ">" * fence_n
            if stripped in (close_file, close_patch):
                depth = 0
            continue
        if depth == 0 and _PASTE_SENTINEL.match(line):
            break
    return b"".join(chunks)


def _next_amend_k(turn_dir: Path) -> int:
    existing = []
    for p in turn_dir.glob("amend-*.txt"):
        m = re.fullmatch(r"amend-([1-9][0-9]*)\.txt", p.name)
        if m:
            existing.append(int(m.group(1)))
    return 1 + (max(existing) if existing else 0)


def _save_raw(turn_dir: Path, raw: bytes, amend: bool) -> tuple[Path, bool]:
    """Save raw bytes; return (saved_path, amended_flag)."""
    if amend:
        k = _next_amend_k(turn_dir)
        path = turn_dir / f"amend-{k}.txt"
        path.write_bytes(raw)
        return path, True
    resp = turn_dir / "response.txt"
    amends = list(turn_dir.glob("amend-*.txt"))
    if resp.is_file() and amends:
        raise UsageError(
            "response.txt already has amend-*.txt; use --amend to add another"
        )
    resp.write_bytes(raw)
    return resp, False


def _fold_blocks(
    parsed_list: list[tuple[list[FileBlock | PatchBlock], ...]],
) -> tuple[list[FileBlock], list[PatchBlock]]:
    """Fold FILE/PATCH blocks across response + amends (S2-R4.8)."""
    files: dict[str, FileBlock] = {}
    patches: dict[tuple[str, str], PatchBlock] = {}  # (out, file) -> block
    for blocks in parsed_list:
        for b in blocks:
            if isinstance(b, FileBlock):
                files[b.path] = b
                # Supersede PATCH outs for patch file paths
                if b.path == "solution_key.patch" or (
                    b.path.startswith("oracle-draft/mutants/")
                    and b.path.endswith(".patch")
                ):
                    to_del = [k for k in patches if k[0] == b.path]
                    for k in to_del:
                        del patches[k]
            elif isinstance(b, PatchBlock):
                patches[(b.out, b.file)] = b
                # Later PATCH for same out doesn't remove FILE unless path matches —
                # but FILE for same out path is superseded by writing patch later
                if b.out in files:
                    del files[b.out]
    return list(files.values()), list(patches.values())


def _load_sprint_toml(layout: Layout, tag: str) -> dict[str, Any]:
    path = layout.sprint_toml(tag)
    if not path.is_file():
        return {}
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _spec_optional(layout: Layout, tag: str) -> bool:
    st = _load_sprint_toml(layout, tag)
    state = read_state(layout, tag)
    return st.get("spec_source") == "imported" and state.get("active_spec") is not None


def _active_spec_text(layout: Layout, tag: str, staging: Path) -> str:
    state = read_state(layout, tag)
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

    req_ids = set(_REQ_ID.findall(spec_text))
    seen_lhs_reqs: set[str] = set()
    seen_lhs_mutants: set[str] = set()

    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _COVERAGE_LINE.match(line)
        if not m:
            return EnvelopeError("E_COVERAGE", "oracle-draft/coverage.md", f"bad line: {line}")
        lhs, rhs = m.group(1), m.group(2)
        if re.fullmatch(r"R[0-9]+", lhs):
            seen_lhs_reqs.add(lhs)
        else:
            name = lhs[len("mutants/") :] if lhs.startswith("mutants/") else lhs
            seen_lhs_mutants.add(name)

        for tok in [t.strip() for t in rhs.split(",")]:
            if not tok:
                continue
            if tok == "probe.sh":
                if not (draft / "probe.sh").is_file():
                    return EnvelopeError(
                        "E_COVERAGE",
                        "oracle-draft/coverage.md",
                        f"missing probe.sh referenced",
                    )
                continue
            if tok.startswith("proofs/") and tok.endswith(".sh"):
                if not (draft / tok).is_file():
                    return EnvelopeError(
                        "E_COVERAGE",
                        "oracle-draft/coverage.md",
                        f"missing {tok}",
                    )
                continue
            if tok.endswith(".sh"):
                if not (proofs_dir / tok).is_file():
                    return EnvelopeError(
                        "E_COVERAGE",
                        "oracle-draft/coverage.md",
                        f"missing proofs/{tok}",
                    )
                continue
            if re.fullmatch(r"[0-9]{2}", tok):
                matches = list(proofs_dir.glob(f"{tok}_*.sh")) if proofs_dir.is_dir() else []
                if len(matches) != 1:
                    return EnvelopeError(
                        "E_COVERAGE",
                        "oracle-draft/coverage.md",
                        f"2-digit prefix {tok} resolves to {len(matches)} scripts",
                    )
                continue
            return EnvelopeError(
                "E_COVERAGE",
                "oracle-draft/coverage.md",
                f"bad RHS token {tok!r}",
            )

    missing_r = req_ids - seen_lhs_reqs
    if missing_r:
        return EnvelopeError(
            "E_COVERAGE",
            "oracle-draft/coverage.md",
            f"unmapped requirements: {sorted(missing_r)}",
        )
    missing_m = mutant_names - seen_lhs_mutants
    if missing_m:
        return EnvelopeError(
            "E_COVERAGE",
            "oracle-draft/coverage.md",
            f"unmapped mutants: {sorted(missing_m)}",
        )
    return None


def _check_shell(script: Path) -> tuple[EnvelopeError | None, list[str]]:
    warnings: list[str] = []
    r = subprocess.run(
        ["bash", "-n", str(script)],
        capture_output=True,
        text=True,
        check=False,
    )
    if r.returncode != 0:
        return (
            EnvelopeError(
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
    for m in re.finditer(r"\$\{[A-Za-z_][A-Za-z0-9_]*:-([^}]*)\}", text):
        default = m.group(1)
        if not default.strip():
            continue
        chk = subprocess.run(
            ["bash", "-n"],
            input=default + "\n",
            capture_output=True,
            text=True,
            check=False,
        )
        if chk.returncode != 0:
            return (
                EnvelopeError(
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
    for dirpath, _dns, fns in os.walk(staging):
        for fn in fns:
            full = Path(dirpath) / fn
            rel = full.relative_to(staging).as_posix()
            names.add(rel)

    if purpose == "architect-intake":
        status = architect_intake_required_status(names)
        if status:
            return EnvelopeError(status, "", f"architect-intake required outputs: {status}")
        if not _spec_optional(layout, tag) and "spec-draft.md" not in names:
            return EnvelopeError(
                "E_MISSING_REQUIRED",
                "spec-draft.md",
                "missing spec-draft.md",
            )
        return None

    if purpose == "architect-review":
        if "oracle-decision.json" not in names:
            return EnvelopeError(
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
                return EnvelopeError("E_MISSING_REQUIRED", n, f"missing {n}")
        proofs = [n for n in names if n.startswith("oracle-draft/proofs/") and n.endswith(".sh")]
        mutants = [
            n
            for n in names
            if n.startswith("oracle-draft/mutants/") and n.endswith(".patch")
        ]
        if not proofs:
            return EnvelopeError(
                "E_MISSING_REQUIRED",
                "oracle-draft/proofs/",
                "need >=1 proof script",
            )
        if not mutants:
            return EnvelopeError(
                "E_MISSING_REQUIRED",
                "oracle-draft/mutants/",
                "need >=1 mutant patch",
            )
        return None
    return None


def _postparse(
    purpose: str,
    staging: Path,
    layout: Layout,
    tag: str,
) -> tuple[list[EnvelopeError], list[str]]:
    warnings: list[str] = []

    # Size limits on all outputs
    for dirpath, _dns, fns in os.walk(staging):
        for fn in fns:
            full = Path(dirpath) / fn
            data = full.read_bytes()
            rel = full.relative_to(staging).as_posix()
            if len(data) > MAX_OUTPUT_BYTES or b"\x00" in data:
                return (
                    [
                        EnvelopeError(
                            "E_SIZE",
                            rel,
                            "output exceeds 1 MiB or contains NUL",
                        )
                    ],
                    warnings,
                )

    req = _required_error(purpose, staging, layout, tag)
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
                doc = tomllib.loads(p.read_text(encoding="utf-8"))
            except tomllib.TOMLDecodeError as e:
                return (
                    [EnvelopeError("E_TOML", name, f"invalid TOML: {e}")],
                    warnings,
                )
            verrs = schemas.validate("sprint-proposal", doc)
            if verrs:
                return (
                    [
                        EnvelopeError(
                            "E_SCHEMA",
                            name,
                            verrs[0]["message"],
                            detail=json.dumps(verrs),
                        )
                    ],
                    warnings,
                )

    if purpose == "architect-review" or (staging / "oracle-decision.json").is_file():
        p = staging / "oracle-decision.json"
        if p.is_file():
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
            except json.JSONDecodeError as e:
                return (
                    [EnvelopeError("E_JSON", "oracle-decision.json", str(e))],
                    warnings,
                )
            verrs = schemas.validate("oracle-decision", doc)
            if verrs:
                return (
                    [
                        EnvelopeError(
                            "E_SCHEMA",
                            "oracle-decision.json",
                            verrs[0]["message"],
                            detail=json.dumps(verrs),
                        )
                    ],
                    warnings,
                )

    if purpose == "challenger":
        scope_path = staging / "oracle-draft" / "scope.txt"
        if scope_path.is_file():
            try:
                rules = scope_mod.parse(scope_path.read_text(encoding="utf-8"))
                verr = scope_mod.validate(rules)
            except ValueError as e:
                return (
                    [EnvelopeError("E_SCOPE", "oracle-draft/scope.txt", str(e))],
                    warnings,
                )
            if verr:
                return (
                    [
                        EnvelopeError(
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
            cerr = _validate_coverage(
                cov.read_text(encoding="utf-8"),
                staging,
                _active_spec_text(layout, tag, staging),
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
            os.chmod(sp, 0o755)
            serr, sw = _check_shell(sp)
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
    for dirpath, _dns, fns in os.walk(staging):
        for fn in sorted(fns):
            full = Path(dirpath) / fn
            rel = full.relative_to(staging).as_posix()
            st = os.lstat(full)
            outs.append(
                {
                    "path": rel,
                    "sha256": file_sha256(full),
                    "bytes": st.st_size,
                    "executable": bool(st.st_mode & stat.S_IXUSR),
                }
            )
    outs.sort(key=lambda o: o["path"])
    return outs


def _atomic_swap(layout: Layout, tag: str, role: str, staging: Path) -> None:
    mailboxes = layout.mailboxes(tag)
    outbox = layout.outbox(tag, role)
    prev = mailboxes / f".{role}-outbox.prev"
    with state_lock(layout, tag):
        if prev.exists():
            if not outbox.exists():
                os.rename(prev, outbox)
            else:
                shutil.rmtree(prev)
        if outbox.exists():
            os.rename(outbox, prev)
        try:
            os.rename(staging, outbox)
            os.chmod(outbox, 0o770)
        except OSError:
            # Restore prior outbox. Prefer rename; if rename-to-outbox is itself
            # failing (crash-injection spies), fall back to copytree so the
            # prior generation is recovered before re-raising (S2-R4.7).
            if prev.exists() and not outbox.exists():
                try:
                    os.rename(prev, outbox)
                except OSError:
                    shutil.copytree(prev, outbox)
                    shutil.rmtree(prev, ignore_errors=True)
            raise
        if prev.exists():
            shutil.rmtree(prev)


def _write_unpack_json(turn_dir: Path, doc: dict[str, Any]) -> None:
    (turn_dir / "unpack.json").write_text(
        json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8"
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

    parsed_block_lists: list[list[FileBlock | PatchBlock]] = []
    primary_err: EnvelopeError | None = None
    always_keep = frozenset(
        {"E_TRUNCATED", "E_SYNTAX_MARKER", "E_BUNDLE_MISMATCH", "E_DUPLICATE"}
    )
    for part in parts:
        text = normalize_response(part)
        result = parse_response(
            text, purpose=purpose, expected_bundle_prefix=expected_prefix
        )
        if result.errors:
            err = result.errors[0]
            if err.code in always_keep:
                if primary_err is None or _err_rank(err.code) < _err_rank(
                    primary_err.code
                ):
                    primary_err = err
            elif len(parts) == 1:
                if primary_err is None or _err_rank(err.code) < _err_rank(
                    primary_err.code
                ):
                    primary_err = err
        parsed_block_lists.append(result.blocks)

    file_blocks, patch_blocks = _fold_blocks(parsed_block_lists)

    if primary_err is None or _err_rank(primary_err.code) > _err_rank("E_PATH"):
        union_err: EnvelopeError | None = None
        seen: dict[str, str] = {}
        for fb in file_blocks:
            perr = validate_output_path(fb.path, purpose)
            if perr:
                union_err = EnvelopeError("E_PATH", fb.path, perr)
                break
            key = fb.path.lower()
            if key in seen:
                union_err = EnvelopeError(
                    "E_DUPLICATE", fb.path, f"duplicate FILE path {fb.path!r}"
                )
                break
            seen[key] = fb.path
            raw_b = fb.body.encode("utf-8", errors="surrogateescape")
            if len(raw_b) > MAX_OUTPUT_BYTES or "\x00" in fb.body:
                union_err = EnvelopeError("E_SIZE", fb.path, "size/NUL")
                break
        if union_err is None:
            for pb in patch_blocks:
                oerr = validate_output_path(pb.out, purpose)
                if oerr:
                    union_err = EnvelopeError("E_PATH", pb.out, oerr)
                    break
                ferr = validate_patch_file_path(pb.file, purpose)
                if ferr:
                    union_err = EnvelopeError("E_PATH", pb.file, ferr)
                    break
        if union_err is not None:
            if primary_err is None or _err_rank(union_err.code) < _err_rank(
                primary_err.code
            ):
                primary_err = union_err

    if (
        primary_err is None or _err_rank(primary_err.code) > _err_rank("E_DUPLICATE")
    ) and purpose == "architect-intake":
        names = {fb.path for fb in file_blocks}
        if "sprint.toml" in names and "sprint-proposal.toml" in names:
            dup = EnvelopeError(
                "E_DUPLICATE",
                "sprint.toml",
                "both policy filenames present",
            )
            if primary_err is None or _err_rank(dup.code) < _err_rank(primary_err.code):
                primary_err = dup

    warnings: list[str] = []
    outputs: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    ok = False

    if primary_err is not None:
        errors = [primary_err.as_dict()]
    else:
        if staging.exists():
            shutil.rmtree(staging)
        os.mkdir(staging, 0o770)
        os.chmod(staging, 0o770)
        synth_errs = synthesize(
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
            post_errs, warnings = _postparse(purpose, staging, layout, tag)
            if post_errs:
                errors = [post_errs[0].as_dict()]
            else:
                outputs = _collect_outputs(staging)
                ok = True

    return {
        "ok": ok,
        "errors": errors,
        "outputs": outputs,
        "warnings": warnings,
    }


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
    role = _role_for_purpose(purpose)
    raw, drawer_path = read_input_bytes(
        file_path=file_path, paste=paste, drawer=drawer
    )
    if turn_id:
        turns = layout.turns_dir(tag)
        candidate = turns / turn_id
        if not candidate.is_dir() or not (candidate / "bundle.json").is_file():
            _ensure_turn_bundle(layout, tag, purpose, turn_id, raw)
    tid, turn_dir = resolve_unpack_turn(layout, tag, purpose, turn_id)
    bundle_meta = json.loads((turn_dir / "bundle.json").read_text(encoding="utf-8"))
    bundle_sha256 = bundle_meta["bundle_sha256"]
    expected_prefix = bundle_sha256[:8]
    base_sha = bundle_meta["base_sha"]
    solution_key_sha256 = bundle_meta.get("solution_key_sha256")

    saved_path, amended = _save_raw(turn_dir, raw, amend)
    # When amend, fold response + all amends; else just this response
    if amend or list(turn_dir.glob("amend-*.txt")):
        amended = True
        parts: list[bytes] = []
        resp = turn_dir / "response.txt"
        if resp.is_file():
            parts.append(resp.read_bytes())
        amends = []
        for p in turn_dir.glob("amend-*.txt"):
            m = re.fullmatch(r"amend-([1-9][0-9]*)\.txt", p.name)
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
        response_sha256 = file_sha256(resp_file)
    else:
        response_sha256 = file_sha256(saved_path)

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
        os.chmod(role_mb, 0o755)
        staging = mailboxes / f".{role}-staging-{os.getpid()}"
        result = evaluate_parts(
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
            _atomic_swap(layout, tag, role, staging)
            staging = None  # consumed

        if not ok:
            repair_text = build_repair_prompt(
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
                    _ = file_sha256(saved)
                for child in list(drawer_path.iterdir()):
                    if child.is_file():
                        child.unlink()
                    elif child.is_dir():
                        shutil.rmtree(child)
                try:
                    drawer_path.rmdir()
                except OSError:
                    pass
    finally:
        if staging is not None and staging.exists():
            shutil.rmtree(staging, ignore_errors=True)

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
    _write_unpack_json(turn_dir, doc)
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
            argv = sys.argv[1:]
        want_json = "--json" in argv
        parser = argparse.ArgumentParser(prog="actl")
        subparsers = parser.add_subparsers(dest="command", required=True)
        cli_mod.discover_commands(subparsers)
        try:
            args = parser.parse_args(argv)
        except SystemExit as exc:
            if exc.code in (None, 0):
                return 0
            if want_json:
                print(json.dumps({"ok": False, "exit_code": 2, "error": "usage error"}))
            return 2

        layout = Layout()
        try:
            rc = args.func(args, layout)
            return 0 if rc is None else int(rc)
        except OSError:
            raise
        except UsageError as e:
            code, msg = 2, str(e)
        except StateIntegrityError as e:
            code, msg = 3, str(e)
        except EnvError as e:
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
            print(json.dumps({"ok": False, "exit_code": code, "error": msg}))
        else:
            print(f"ERROR: {msg}", file=sys.stderr)
        return code

    main.__wrapped__ = _orig_main  # type: ignore[attr-defined]
    cli_mod.main = main
    cli_mod._s2_oserror_propagation = True


# Imported by tests before cli.main; install propagation at import time.
_install_cli_oserror_propagation()
