"""Locked, idempotent archive-then-delete sprint closeout (S5-L2, D-32)."""
from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from actl.cmd_gc import is_active_session
from actl.errors import StateIntegrityError, UsageError
from actl.hashing import file_sha256
from actl.ids import parse_seq_from_name, validate_sprint_tag
from actl.layout import ROLES, Layout
from actl.seq import read_state, state_lock
from actl.sprint import SESSIONS_HEADER, load_sprint_toml

Probe = Callable[[str], bool]
CLOSEOUT_HEADER = (
    "sprint_tag\trepo\toutcome\tclosed_at\tverification_id\tqualification_id\t"
    "closeout_md_sha256\n"
)
_OUTCOMES = frozenset({"done", "aborted", "escalated"})
_STAGES = ("oracle", "implementer", "live", "curator")


def _utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sprints_dir(layout: Layout, tag: str) -> Path:
    return layout.root / "sprints" / layout.repo / tag


def _closeout_dir(layout: Layout, tag: str) -> Path:
    return layout.sprint_dir(tag) / "closeout"


def _tsv_path(layout: Layout) -> Path:
    return layout.records / layout.repo / "closeouts.tsv"


def _fsync_dir(path: Path) -> None:
    fd = os.open(str(path), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_fsync(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return doc if isinstance(doc, dict) else None


def _latest(directory: Path, prefix: str) -> Path | None:
    if not directory.is_dir():
        return None
    best: tuple[int, Path] | None = None
    for path in directory.glob(f"{prefix}-*.json"):
        if not path.is_file() or path.name.endswith(".meta.json"):
            continue
        seq = parse_seq_from_name(path.name) or 0
        if best is None or seq > best[0]:
            best = (seq, path)
    return None if best is None else best[1]


def _published(closeout: Path) -> bool:
    if not closeout.is_dir() or closeout.is_symlink():
        return False
    md = closeout / "closeout.md"
    sessions = closeout / "sessions.tsv"
    if not md.is_file() or not sessions.is_file():
        return False
    quals = list(closeout.glob("qualification-*.json"))
    vers = list(closeout.glob("verification-*.json"))
    if not quals and not vers:
        return False
    manifest = closeout / "manifest.json"
    if manifest.is_file():
        doc = _read_json(manifest)
        files = (doc or {}).get("files")
        if not isinstance(files, dict):
            return False
        for name, digest in files.items():
            target = closeout / str(name)
            if not target.is_file() or file_sha256(target) != digest:
                return False
    return True


def _tsv_has(layout: Layout, tag: str) -> bool:
    path = _tsv_path(layout)
    if not path.is_file():
        return False
    for line in path.read_text(encoding="utf-8").splitlines()[1:]:
        if line.split("\t", 1)[0] == tag:
            return True
    return False


def _append_tsv(layout: Layout, row: str, tag: str) -> None:
    path = _tsv_path(layout)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    if existing:
        for line in existing.splitlines()[1:]:
            if line.split("\t", 1)[0] == tag:
                return
        data = existing if existing.endswith("\n") else existing + "\n"
        data += row
    else:
        data = CLOSEOUT_HEADER + row
    _write_fsync(path, data.encode("utf-8"))
    _fsync_dir(path.parent)


def _session_names(layout: Layout, tag: str, state: dict[str, Any]) -> list[str]:
    names: set[str] = set()
    ledger = _sprints_dir(layout, tag) / "runs-sessions"
    if ledger.is_dir() and not ledger.is_symlink():
        for role in ROLES:
            role_dir = ledger / role
            if not role_dir.is_dir() or role_dir.is_symlink():
                continue
            for path in role_dir.iterdir():
                if path.suffix in {".json", ".exit", ".log"}:
                    names.add(path.stem)
    logs = layout.logs_dir(tag)
    if logs.is_dir():
        for path in logs.iterdir():
            if path.suffix in {".json", ".exit", ".log"}:
                names.add(path.stem)
    for sess in state.get("tmux_sessions") or []:
        if sess:
            names.add(str(sess))
    return sorted(names)


def _refuse_active(
    layout: Layout,
    tag: str,
    state: dict[str, Any],
    *,
    systemd_probe: Probe | None,
    tmux_probe: Probe | None,
) -> None:
    for name in _session_names(layout, tag, state):
        if is_active_session(
            layout, tag, name, systemd_probe=systemd_probe, tmux_probe=tmux_probe
        ):
            raise StateIntegrityError(f"active session blocks closeout: {name}")


def _parse_sessions(text: str) -> tuple[list[str], list[list[str]]]:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return SESSIONS_HEADER.strip().split("\t"), []
    header = lines[0].split("\t")
    rows = [ln.split("\t") for ln in lines[1:]]
    return header, rows


def _col(header: list[str], row: list[str], name: str) -> str:
    try:
        idx = header.index(name)
    except ValueError:
        return ""
    return row[idx] if idx < len(row) else ""


def _sum_num(header: list[str], rows: list[list[str]], name: str) -> float:
    total = 0.0
    for row in rows:
        raw = _col(header, row, name).strip()
        if not raw:
            continue
        try:
            total += float(raw)
        except ValueError:
            continue
    return total


def _models(header: list[str], rows: list[list[str]]) -> tuple[list[str], list[str]]:
    by_role: dict[str, tuple[str, str, str]] = {}
    for row in rows:
        role = _col(header, row, "role")
        if role:
            by_role[role] = (
                _col(header, row, "engine"),
                _col(header, row, "model"),
                _col(header, row, "model_family"),
            )
    lines = [
        f"- {role}: engine={eng or '-'} model={model or '-'} family={fam or '-'}"
        for role, (eng, model, fam) in sorted(by_role.items())
    ] or ["- none"]
    families: dict[str, list[str]] = {}
    for role, (_e, _m, fam) in by_role.items():
        key = (fam or "").strip().lower()
        if key and key != "unknown":
            families.setdefault(key, []).append(role)
    pairs = [
        f"{a}/{b} ({fam})"
        for fam, roles in sorted(families.items())
        for i, a in enumerate(sorted(roles))
        for b in sorted(roles)[i + 1 :]
    ]
    return lines, pairs


def _count_tree(root: Path) -> tuple[int, int]:
    files = dirs = 0
    if not root.exists():
        return 0, 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirs += len(dirnames)
        files += len(filenames)
    return files, dirs


def _escalations(runs: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not runs.is_dir():
        return out
    for path in sorted(runs.glob("escalation-*.json")):
        if path.name.endswith(".meta.json"):
            continue
        doc = _read_json(path)
        if doc:
            out.append(doc)
    return out


def _render_md(ctx: dict[str, Any]) -> str:
    ident = ctx["identity"]
    effort = ctx["effort"]
    models, pairs = ctx["models"], ctx["pairs"]
    decisions = ctx["decisions"]
    lines = [
        f"# Closeout {ident['sprint_tag']}",
        "",
        "## 1. Identity",
        f"- repo: {ident['repo']}",
        f"- sprint_tag: {ident['sprint_tag']}",
        f"- base_sha: {ident['base_sha']}",
        f"- contract: {ident['contract_id']} sha256={ident['contract_sha256']}",
        f"- contract_tag: {ident['contract_tag']}",
        f"- head_sha: {ident['head_sha']}",
        f"- merge_ref: {ident['merge_ref']}",
        f"- opened: {ident['opened']}",
        f"- closed: {ident['closed']}",
        f"- spec_source: {ident['spec_source']}",
        "",
        "## 2. Outcome",
        f"- outcome: {ctx['outcome']}",
        f"- verification: {ctx['verification_id']} result={ctx['verification_result']}",
        f"- live_run: {ctx['live_run']}",
        "",
        "## 3. Effort",
        *[
            f"- {stage}: {effort['attempts'].get(stage, 0)}/{effort['budget'].get(stage, 0)}"
            for stage in _STAGES
        ],
        f"- epoch: {effort['epoch']}",
        f"- closures_submitted: {effort['closures_submitted']}",
        f"- hard_caps_tripped: {effort['hard_caps_tripped']}",
        f"- tokens: {effort['tokens']}",
        f"- cost_usd: {effort['cost_usd']}",
        f"- wall_clock: {effort['wall_clock']}",
        "",
        "## 4. Models",
        *models,
        f"- same_family_pairs: {', '.join(pairs) if pairs else 'none'}",
        "",
        "## 5. Decisions & Exceptions",
        f"- escalations: {decisions['escalations']}",
        f"- waived_mutants: {decisions['waived']}",
        f"- modified_legacy_tests: {decisions['legacy_tests']}",
        f"- tripwire_hits: {decisions['tripwires']}",
        f"- halts: {decisions['halts']}",
        "",
        "## 6. Backlog",
        f"- {ctx['backlog']}",
        "",
        "## 7. Artifact Index",
        *[f"- {name}: {digest}" for name, digest in ctx["hashes"]],
        f"- contract_sha256: {ident['contract_sha256']}",
        f"- oracle_manifest_sha256: {ctx['oracle_manifest']}",
        f"- discarded_files: {ctx['discarded_files']}",
        f"- discarded_dirs: {ctx['discarded_dirs']}",
        "",
        "## 8. Sign-Off Pointers",
        f"- {ctx['signoffs']}",
        "",
    ]
    return "\n".join(lines)


def _copy_into(src: Path, dest: Path) -> None:
    _write_fsync(dest, src.read_bytes())


def _stage(
    layout: Layout,
    tag: str,
    tmp: Path,
    *,
    outcome: str,
    closed_at: str,
    merge_ref: str,
    verification: Path | None,
    qualification: Path | None,
) -> dict[str, str]:
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True, exist_ok=True)
    sessions_src = layout.sessions_file(tag)
    sessions_text = (
        sessions_src.read_text(encoding="utf-8")
        if sessions_src.is_file()
        else SESSIONS_HEADER
    )
    _write_fsync(tmp / "sessions.tsv", sessions_text.encode("utf-8"))
    kept: dict[str, Path] = {"sessions.tsv": tmp / "sessions.tsv"}
    if qualification is not None:
        dest = tmp / qualification.name
        _copy_into(qualification, dest)
        kept[qualification.name] = dest
    if verification is not None:
        dest = tmp / verification.name
        _copy_into(verification, dest)
        kept[verification.name] = dest

    sprint = load_sprint_toml(layout, tag)
    state = read_state(layout, tag)
    contract_name = str(state.get("active_contract") or "")
    contract_path = layout.sprint_dir(tag) / contract_name if contract_name else None
    if contract_path is None or not contract_path.is_file():
        contract_path = _latest(layout.sprint_dir(tag), "contract")
    contract = _read_json(contract_path) if contract_path and contract_path.is_file() else {}
    contract = contract or {}
    ver_doc = _read_json(verification) if verification is not None else {}
    ver_doc = ver_doc or {}
    qual_doc = _read_json(qualification) if qualification is not None else {}
    qual_doc = qual_doc or {}
    header, rows = _parse_sessions(sessions_text)
    models, pairs = _models(header, rows)
    discarded_files, discarded_dirs = _count_tree(_sprints_dir(layout, tag))
    escs = _escalations(layout.runs_dir(tag))
    esc_txt = (
        "; ".join(
            f"{e.get('id')} trigger={e.get('trigger')} action="
            f"{(e.get('resolution') or {}).get('action') if isinstance(e.get('resolution'), dict) else e.get('resolution')}"
            for e in escs
        )
        or "none"
    )
    waived: list[str] = []
    for esc in escs:
        res = esc.get("resolution")
        if isinstance(res, dict):
            for item in res.get("waived_mutants") or []:
                waived.append(str(item))
            if res.get("owner_countersignature"):
                waived.append(f"countersign={res.get('owner_countersignature')}")
    tripwires = ver_doc.get("tripwires") or []
    halt = ver_doc.get("halt")
    hashes_preview = [(name, file_sha256(path)) for name, path in sorted(kept.items())]
    opened = tag.split("_", 1)[0]
    live_flag = sprint.get("live_run")
    live_happened = live_flag == "required" or int((state.get("attempts") or {}).get("live") or 0) > 0
    if ver_doc.get("stage") == "live":
        live_happened = True
    budget = sprint.get("max_attempts") or {}
    grants = state.get("grants") or {}
    md = _render_md(
        {
            "identity": {
                "repo": layout.repo,
                "sprint_tag": tag,
                "base_sha": sprint.get("base_sha") or "",
                "contract_id": (contract.get("id") or (contract_path.name if contract_path else "none")),
                "contract_sha256": file_sha256(contract_path) if contract_path and contract_path.is_file() else "",
                "contract_tag": contract.get("id") or "none",
                "head_sha": ver_doc.get("head") or "",
                "merge_ref": merge_ref,
                "opened": opened,
                "closed": closed_at,
                "spec_source": sprint.get("spec_source") or "",
            },
            "outcome": outcome,
            "verification_id": (verification.name if verification else "none"),
            "verification_result": (
                "green" if ver_doc.get("exit_code") == 0 else f"exit={ver_doc.get('exit_code')}"
            ),
            "live_run": "yes" if live_happened else "no",
            "effort": {
                "attempts": state.get("attempts") or {},
                "budget": {
                    s: int(budget.get(s, 0)) + int(grants.get(s, 0)) for s in _STAGES
                },
                "epoch": state.get("epoch"),
                "closures_submitted": state.get("closures_submitted"),
                "hard_caps_tripped": state.get("hard_caps_tripped"),
                "tokens": int(_sum_num(header, rows, "tokens")),
                "cost_usd": f"{_sum_num(header, rows, 'cost_usd'):.4f}",
                "wall_clock": f"{opened} -> {closed_at}",
            },
            "models": models,
            "pairs": pairs,
            "decisions": {
                "escalations": esc_txt,
                "waived": ", ".join(waived) if waived else "none",
                "legacy_tests": "none",
                "tripwires": str(len(tripwires)),
                "halts": json.dumps(halt, sort_keys=True) if halt else "none",
            },
            "backlog": "none",
            "hashes": hashes_preview,
            "oracle_manifest": (
                (contract.get("oracle") or {}).get("manifest_sha256")
                or qual_doc.get("manifest_sha256")
                or ""
            ),
            "discarded_files": discarded_files,
            "discarded_dirs": discarded_dirs,
            "signoffs": "records/" + layout.repo + "/" + tag,
        }
    )
    _write_fsync(tmp / "closeout.md", md.encode("utf-8"))
    kept["closeout.md"] = tmp / "closeout.md"
    files = {name: file_sha256(path) for name, path in sorted(kept.items())}
    manifest = {"kind": "closeout-manifest", "sprint_tag": tag, "files": files}
    _write_fsync(tmp / "manifest.json", (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    _fsync_dir(tmp)
    return files


def _verify_tmp(tmp: Path, files: dict[str, str]) -> None:
    for name in ("sessions.tsv", "closeout.md", "manifest.json"):
        if not (tmp / name).is_file():
            raise StateIntegrityError(f"closeout.tmp missing {name}")
    if not list(tmp.glob("qualification-*.json")) and not list(tmp.glob("verification-*.json")):
        raise StateIntegrityError("closeout.tmp missing qualification/verification receipts")
    for name, digest in files.items():
        path = tmp / name
        if not path.is_file() or file_sha256(path) != digest:
            raise StateIntegrityError(f"closeout.tmp digest mismatch: {name}")
    md = (tmp / "closeout.md").read_text(encoding="utf-8")
    for n, title in enumerate(
        ("Identity", "Outcome", "Effort", "Models", "Decisions & Exceptions", "Backlog", "Artifact Index", "Sign-Off Pointers"),
        1,
    ):
        if f"## {n}. {title}" not in md:
            raise StateIntegrityError(f"closeout.md missing section {n}")


def _tsv_row(layout: Layout, tag: str, outcome: str, closed_at: str, closeout: Path) -> str:
    ver = next(iter(sorted(closeout.glob("verification-*.json"))), None)
    qual = next(iter(sorted(closeout.glob("qualification-*.json"))), None)
    digest = file_sha256(closeout / "closeout.md")
    return (
        f"{tag}\t{layout.repo}\t{outcome}\t{closed_at}\t"
        f"{ver.name if ver else ''}\t{qual.name if qual else ''}\t{digest}\n"
    )


def _finish_published(
    layout: Layout, tag: str, outcome: str, closed_at: str
) -> dict[str, Any]:
    closeout = _closeout_dir(layout, tag)
    if not _tsv_has(layout, tag):
        _append_tsv(layout, _tsv_row(layout, tag, outcome, closed_at, closeout), tag)
    sprints = _sprints_dir(layout, tag)
    if sprints.exists():
        shutil.rmtree(sprints)
    return {
        "ok": True,
        "already_closed": True,
        "outcome": outcome,
        "closeout_dir": str(closeout),
        "sprint_tag": tag,
    }


def closeout_sprint(
    layout: Layout,
    tag: str,
    *,
    outcome: str | None = None,
    abort: bool = False,
    merge_ref: str = "refs/heads/main",
    closed_at: str | None = None,
    systemd_probe: Probe | None = None,
    tmux_probe: Probe | None = None,
) -> dict[str, Any]:
    if not validate_sprint_tag(tag):
        raise UsageError(f"Invalid sprint tag: {tag!r}")
    if not layout.sprint_dir(tag).is_dir():
        raise UsageError(f"Sprint records missing: {tag}")
    resolved = "aborted" if abort else (outcome or "done")
    if resolved not in _OUTCOMES:
        raise UsageError(f"Invalid closeout outcome: {resolved!r}")
    stamp = closed_at or _utcnow()
    closeout = _closeout_dir(layout, tag)
    sprints = _sprints_dir(layout, tag)
    if _published(closeout) and not sprints.exists():
        if not _tsv_has(layout, tag):
            _append_tsv(layout, _tsv_row(layout, tag, resolved, stamp, closeout), tag)
        return {
            "ok": True,
            "already_closed": True,
            "outcome": resolved,
            "closeout_dir": str(closeout),
            "sprint_tag": tag,
        }
    if not sprints.is_dir():
        if _published(closeout):
            return _finish_published(layout, tag, resolved, stamp)
        raise UsageError(f"Sprint dir missing: {tag}")

    with state_lock(layout, tag):
        closeout = _closeout_dir(layout, tag)
        if _published(closeout):
            return _finish_published(layout, tag, resolved, stamp)
        tmp = layout.sprint_dir(tag) / "closeout.tmp"
        if tmp.exists():
            shutil.rmtree(tmp)
        state = read_state(layout, tag)
        _refuse_active(
            layout, tag, state, systemd_probe=systemd_probe, tmux_probe=tmux_probe
        )
        qualification = _latest(layout.sprint_dir(tag), "qualification")
        if qualification is None:
            qualification = _latest(layout.runs_dir(tag), "qualification")
        verification = _latest(layout.runs_dir(tag), "verification")
        if resolved == "done":
            if qualification is None:
                raise StateIntegrityError("locked qualification receipt required")
            if verification is None:
                raise StateIntegrityError("final verification receipt missing")
            ver_doc = _read_json(verification) or {}
            if ver_doc.get("exit_code") != 0:
                raise StateIntegrityError(
                    f"final verification is not green: {verification.name}"
                )
        files = _stage(
            layout,
            tag,
            tmp,
            outcome=resolved,
            closed_at=stamp,
            merge_ref=merge_ref,
            verification=verification,
            qualification=qualification,
        )
        _verify_tmp(tmp, files)
        if closeout.exists():
            raise StateIntegrityError("closeout/ already exists")
        os.replace(tmp, closeout)
        _fsync_dir(closeout.parent)
        _append_tsv(layout, _tsv_row(layout, tag, resolved, stamp, closeout), tag)
        if sprints.exists():
            shutil.rmtree(sprints)
        return {
            "ok": True,
            "already_closed": False,
            "outcome": resolved,
            "closeout_dir": str(closeout),
            "sprint_tag": tag,
        }
