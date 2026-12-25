"""Stage 4 escalation emission, resolution, sessions.tsv, and Invariant F."""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

from actl.errors import StateIntegrityError, UsageError
from actl.hashing import file_sha256, manifest_sha256
from actl.ids import format_artifact_filename, format_artifact_id
from actl.layout import Layout
from actl.routing import project_state, route
from actl.seq import read_state, reserve, update_state
from actl.session import session_meta
from actl.sprint import SESSIONS_HEADER, load_sprint_toml

TIMEOUT_EXITS = frozenset({124, 137})
ORACLE_STABLE = ("proofs", "probe.sh", "mutants", "solution_key.patch")


def classify_exit(exit_code: int | None) -> str | None:
    if exit_code in TIMEOUT_EXITS:
        return "session_cap"
    return None


def _atomic_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(obj, indent=2, sort_keys=True) + "\n").encode("utf-8")
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}"
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _limit(sprint: dict[str, Any], state: dict[str, Any], role: str) -> int:
    defaults = {"oracle": 3, "implementer": 2, "live": 2, "curator": 2}
    base = int((sprint.get("max_attempts") or {}).get(role, defaults[role]))
    grants = int((state.get("grants") or {}).get(role, 0))
    return base + grants


def emit_escalation(
    layout: Layout,
    tag: str,
    trigger: str,
    stage: str,
    *,
    evidence: list[str] | None = None,
    last_closure: str | None = None,
    apply_deltas: bool = False,
) -> dict[str, Any]:
    sprint = load_sprint_toml(layout, tag)
    state = read_state(layout, tag)
    decision = route(trigger, stage, sprint, state)
    seq = reserve(layout, tag, "escalation")
    role = stage if stage in ("oracle", "implementer", "live", "curator") else "implementer"
    used = int((state.get("attempts") or {}).get(role, 0))
    record = {
        "kind": "escalation",
        "seq": seq,
        "id": format_artifact_id("escalation", seq),
        "parent": state.get("active_contract"),
        "stage": stage,
        "trigger": trigger,
        "to": decision.to,
        "legal_actions": list(decision.legal_actions),
        "epoch": int(state.get("epoch") or 1),
        "contract": state.get("active_contract"),
        "attempts": {"used": used, "max": _limit(sprint, state, role)},
        "closures_submitted": int(state.get("closures_submitted") or 0),
        "hard_caps_tripped": int(state.get("hard_caps_tripped") or 0),
        "last_closure": last_closure,
        "evidence": list(evidence or []),
        "diff_stat": None,
        "log_tail": None,
        "oracle_review": state.get("oracle_review") if stage == "oracle" else None,
        "resolution": None,
        "minted_contract": None,
        "reason": decision.reason,
    }
    dest = layout.runs_dir(tag) / format_artifact_filename("escalation", seq)
    _atomic_json(dest, record)
    hold = trigger in ("session_cap", "blocked", "halt", "live_failed")
    updates: dict[str, Any] = {}
    if hold:
        updates = {"status": "hold", "active_stage": decision.active_stage}
    if apply_deltas:
        projected = project_state(state, decision)
        updates.update(
            {
                "attempts": projected["attempts"],
                "closures_submitted": projected["closures_submitted"],
                "hard_caps_tripped": projected["hard_caps_tripped"],
                "epoch": projected["epoch"],
            }
        )
    if updates:
        update_state(layout, tag, updates)
    return record


def _oracle_hashes(oracle_dir: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for name in ORACLE_STABLE:
        path = oracle_dir / name
        if path.is_dir():
            out[name] = manifest_sha256(path)
        elif path.is_file():
            out[name] = file_sha256(path)
    return out


def _mint_contract(layout: Layout, tag: str, oracle_id: str, qual_id: str, epoch: int) -> str:
    state = read_state(layout, tag)
    sprint = load_sprint_toml(layout, tag)
    sdir = layout.sprint_dir(tag)
    spec_name = str(state.get("active_spec") or "spec-001.md")
    cseq = reserve(layout, tag, "contract")
    cid = format_artifact_id("contract", cseq)
    dest = sdir / oracle_id
    contract = {
        "kind": "contract",
        "seq": cseq,
        "parent": state.get("active_contract"),
        "id": cid,
        "epoch": epoch,
        "base_sha": str(sprint["base_sha"]),
        "spec": {
            "seq": 1,
            "id": spec_name[:-3] if spec_name.endswith(".md") else spec_name,
            "sha256": file_sha256(sdir / spec_name) if (sdir / spec_name).is_file() else ("0" * 64),
        },
        "oracle": {
            "seq": int(oracle_id.rsplit("-", 1)[-1]),
            "id": oracle_id,
            "manifest_sha256": manifest_sha256(dest) if dest.is_dir() else ("0" * 64),
        },
        "qual": {
            "seq": int(qual_id.rsplit("-", 1)[-1]) if qual_id else 1,
            "id": qual_id or "qualification-001",
            "sha256": file_sha256(sdir / f"{qual_id}.json") if qual_id and (sdir / f"{qual_id}.json").is_file() else ("0" * 64),
        },
        "sprint_sha256": file_sha256(layout.sprint_toml(tag)),
        "scope": {
            "path": f"{oracle_id}/scope.txt",
            "sha256": file_sha256(dest / "scope.txt") if (dest / "scope.txt").is_file() else ("0" * 64),
        },
    }
    _atomic_json(sdir / format_artifact_filename("contract", cseq), contract)
    update_state(layout, tag, {"active_contract": f"{cid}.json", "active_oracle": oracle_id})
    return f"{cid}.json"


def update_scope_fast_path(
    layout: Layout,
    tag: str,
    new_scope_text: str,
) -> dict[str, Any]:
    state = read_state(layout, tag)
    sprint = load_sprint_toml(layout, tag)
    live_before = int((state.get("attempts") or {}).get("live", 0))
    oracle_name = str(state.get("active_oracle") or "")
    sdir = layout.sprint_dir(tag)
    src = sdir / oracle_name
    if not src.is_dir():
        raise StateIntegrityError("active oracle missing for update_scope")
    before = _oracle_hashes(src)
    if "ALLOW: **" in new_scope_text or "ALLOW: test/**" in new_scope_text:
        raise UsageError("update_scope rejects blanket ALLOW globs")
    oseq = reserve(layout, tag, "oracle")
    oid = format_artifact_id("oracle", oseq)
    dest = sdir / oid
    shutil.copytree(src, dest)
    (dest / "scope.txt").write_text(new_scope_text, encoding="utf-8")
    after = _oracle_hashes(dest)
    if before != after:
        raise StateIntegrityError("update_scope changed oracle artifacts other than scope.txt")
    qseq = reserve(layout, tag, "qualification")
    qid = format_artifact_id("qualification", qseq)
    prev_qual = None
    for path in sorted(sdir.glob("qualification-*.json")):
        try:
            prev_qual = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
    qual = dict(prev_qual or {})
    qual.update(
        {
            "kind": "qualification",
            "seq": qseq,
            "id": qid,
            "parent": oracle_name,
            "oracle": oid,
            "manifest_sha256": manifest_sha256(dest),
        }
    )
    _atomic_json(sdir / f"{qid}.json", qual)
    decision = route("update_scope", "implementer", sprint, {**state, "resolution": {"action": "update_scope"}})
    projected = project_state(state, decision)
    projected["attempts"]["live"] = live_before
    update_state(
        layout,
        tag,
        {
            "epoch": projected["epoch"],
            "attempts": projected["attempts"],
            "closures_submitted": projected["closures_submitted"],
            "status": "running",
            "active_stage": "implementer",
            "active_oracle": oid,
        },
    )
    minted = _mint_contract(layout, tag, oid, qid, int(projected["epoch"]))
    return {"oracle": oid, "qualification": qid, "contract": minted, "epoch": projected["epoch"]}


def apply_resolution(
    layout: Layout,
    tag: str,
    escalation_name: str,
    resolution: dict[str, Any],
    *,
    new_scope_text: str | None = None,
) -> dict[str, Any]:
    sprint = load_sprint_toml(layout, tag)
    state = read_state(layout, tag)
    path = layout.runs_dir(tag) / escalation_name
    if not path.is_file():
        raise UsageError(f"escalation record missing: {escalation_name}")
    record = json.loads(path.read_text(encoding="utf-8"))
    action = str(resolution.get("action") or "")
    legal = tuple(record.get("legal_actions") or ())
    if action not in legal and action not in ("resume", "abort"):
        raise UsageError(f"illegal resolution action {action!r}")
    state_view = dict(state)
    state_view["resolution"] = resolution
    decision = route(action if action else "resolution", str(record.get("stage") or "implementer"), sprint, state_view)
    record["resolution"] = resolution
    minted = None
    if decision.owner_review_required:
        update_state(layout, tag, {"status": "hold"})
        record["to"] = "owner"
        _atomic_json(path, record)
        return record
    if action == "update_scope":
        if not new_scope_text:
            raise UsageError("update_scope requires new scope.txt text")
        fast = update_scope_fast_path(layout, tag, new_scope_text)
        minted = fast["contract"]
    elif action == "grant_attempts":
        granted = resolution.get("attempts_granted") or {}
        n = int(granted.get("n") or 0) if isinstance(granted, dict) else int(granted or 0)
        stage = str((granted.get("stage") if isinstance(granted, dict) else None) or record.get("stage") or "implementer")
        grants = dict(state.get("grants") or {})
        grants[stage] = int(grants.get(stage, 0)) + n
        update_state(layout, tag, {"grants": grants, "status": "running", "active_stage": stage})
    elif action == "reopen_oracle":
        projected = project_state(state, decision)
        live_before = int((state.get("attempts") or {}).get("live", 0))
        projected["attempts"]["live"] = live_before
        update_state(
            layout,
            tag,
            {
                "epoch": projected["epoch"],
                "attempts": projected["attempts"],
                "closures_submitted": projected["closures_submitted"],
                "status": "running",
                "active_stage": "oracle",
            },
        )
    else:
        projected = project_state(state, decision)
        update_state(
            layout,
            tag,
            {
                "status": projected["status"],
                "active_stage": projected["active_stage"],
                "attempts": projected["attempts"],
                "epoch": projected["epoch"],
            },
        )
    record["minted_contract"] = minted
    _atomic_json(path, record)
    return record


def record_session_row(
    layout: Layout,
    tag: str,
    *,
    seq: int,
    session: str,
    role: str,
    exit_code: int | None,
) -> dict[str, str]:
    meta = session_meta(session)
    if not meta:
        ledger = layout.runs_dir(tag).parent / "runs-sessions" / role / f"{session}.json"
        if ledger.is_file():
            try:
                loaded = json.loads(ledger.read_text(encoding="utf-8"))
                meta = loaded if isinstance(loaded, dict) else {}
            except (OSError, json.JSONDecodeError):
                meta = {}
    row = {
        "engine": str(meta.get("resolved_engine") or ""),
        "model": str(meta.get("resolved_model") or ""),
        "model_family": str(meta.get("resolved_family") or ""),
    }
    path = layout.sessions_file(tag)
    if not path.is_file():
        path.write_text(SESSIONS_HEADER, encoding="utf-8")
    line = (
        f"{seq}\t{session}\t{role}\t{row['engine']}\t{row['model']}\t{row['model_family']}\t"
        f"\t\t\t\t{'' if exit_code is None else exit_code}\t\t\n"
    )
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line)
    return row


def _families_from_tsv(layout: Layout, tag: str) -> dict[str, str]:
    path = layout.sessions_file(tag)
    found: dict[str, str] = {}
    if not path.is_file():
        return found
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        return found
    header = lines[0].split("\t")
    try:
        role_i = header.index("role")
        fam_i = header.index("model_family")
    except ValueError:
        return found
    for line in lines[1:]:
        cols = line.split("\t")
        if len(cols) <= max(role_i, fam_i):
            continue
        found[cols[role_i]] = cols[fam_i]
    return found


def enforce_family_diversity(layout: Layout, tag: str, role: str, family: str) -> None:
    fam = (family or "").strip().lower()
    if not fam or fam == "unknown":
        raise StateIntegrityError("Invariant F: resolved_family missing or unknown")
    recorded = _families_from_tsv(layout, tag)
    if role == "implementer":
        other = (recorded.get("challenger") or "").strip().lower()
        if other and other == fam:
            raise StateIntegrityError(
                f"Invariant F: implementer family {fam!r} matches challenger"
            )
    if role == "challenger":
        other = (recorded.get("architect") or "").strip().lower()
        if other and other == fam:
            raise StateIntegrityError(
                f"Invariant F: challenger family {fam!r} matches architect"
            )


def maybe_escalate_after_verify(
    layout: Layout,
    tag: str,
    verification: dict[str, Any],
    session_info: dict[str, Any] | None,
) -> dict[str, Any] | None:
    sprint = load_sprint_toml(layout, tag)
    state = read_state(layout, tag)
    evidence = [str(verification.get("id") or "")]
    if verification.get("halt"):
        reason = str((verification.get("halt") or {}).get("reason") or "halt")
        state = dict(state)
        state["halt_reason"] = reason
        update_state(layout, tag, {"status": "hold"})
        return emit_escalation(layout, tag, "halt", "actl", evidence=evidence)
    hard = bool(session_info and session_info.get("hard_cap"))
    exit_code = None if session_info is None else session_info.get("exit_code")
    if hard or classify_exit(exit_code if isinstance(exit_code, int) else None) == "session_cap":
        return emit_escalation(layout, tag, "session_cap", "implementer", evidence=evidence)
    if verification.get("stage") == "blocked_check" and verification.get("exit_code") == 1:
        decision = route("blocked", "implementer", sprint, state)
        if decision.status == "hold":
            return emit_escalation(
                layout,
                tag,
                "blocked",
                "implementer",
                evidence=evidence,
                last_closure=verification.get("parent"),
            )
        return None
    if verification.get("exit_code") == 1:
        used = int((state.get("attempts") or {}).get("implementer", 0))
        if used >= _limit(sprint, state, "implementer"):
            return emit_escalation(layout, tag, "attempts_exhausted", "implementer", evidence=evidence)
    return None


def frozen_amend_allowed(layout: Layout, tag: str) -> bool:
    state = read_state(layout, tag)
    runs = layout.runs_dir(tag)
    if not runs.is_dir():
        return False
    for path in sorted(runs.glob("escalation-*.json"), reverse=True):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        resolution = doc.get("resolution") or {}
        if resolution.get("action") == "update_scope" and doc.get("minted_contract"):
            return int(state.get("epoch") or 1) >= 2
    return False
