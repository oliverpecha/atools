"""Generic Task Runner dispatcher for coding, microapp, and clinical agraphs."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from actl.agraphs import AgraphSpec, register_agraph, resolve_agraph

SUPPORTED_AGRAPHS: tuple[str, ...] = ("coding", "microapp", "clinical")
_TID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
_DEFAULT_STATE_DIR = "/var/lib/atools"


class MicroappAgraph:
    """Runtime AgraphSpec adapter for microapp.agraph."""

    name = "microapp"
    domain = "microapp.agraph"

    def workflow(self) -> Any:
        from actl.agraphs.microapp import workflow

        return workflow


class ClinicalAgraph:
    """Runtime AgraphSpec adapter for clinical.agraph."""

    name = "clinical"
    domain = "clinical.agraph"

    def workflow(self) -> Any:
        from actl.agraphs import clinical

        return clinical


_ADAPTERS_REGISTERED = False


def _ensure_dispatch_agraphs() -> None:
    """Register microapp and clinical adapters without mutating package files."""
    global _ADAPTERS_REGISTERED
    if _ADAPTERS_REGISTERED:
        return
    _ADAPTERS_REGISTERED = True
    for spec in (MicroappAgraph(), ClinicalAgraph()):
        try:
            existing = resolve_agraph(spec.name)
        except KeyError:
            register_agraph(spec)
            continue
        if getattr(existing, "name", None) != spec.name:
            register_agraph(spec)


def normalize_agraph_name(name: str) -> str:
    key = str(name or "").strip()
    if key.endswith(".agraph"):
        key = key[: -len(".agraph")]
    return key


def state_root() -> Path:
    raw = os.environ.get("ATOOLS_STATE_DIR") or _DEFAULT_STATE_DIR
    return Path(raw)


def mint_tid() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"t{stamp}"


def validate_tid(tid: str) -> str:
    value = str(tid or "").strip()
    if not value or not _TID_RE.fullmatch(value) or ".." in value:
        raise ValueError(f"invalid task id: {tid!r}")
    return value


def task_dir(tid: str, *, root: Path | None = None) -> Path:
    base = root if root is not None else state_root()
    return base / "tasks" / validate_tid(tid)


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _record(records_dir: Path, index: int, step: str, payload: dict[str, Any]) -> Path:
    dest = records_dir / f"{index:02d}_{step}.json"
    body = {"step": step, "index": index, **payload}
    _write_json(dest, body)
    return dest


def resolve_dispatch_agraph(name: str) -> AgraphSpec:
    """Resolve ``--agraph`` via the agraphs registry, loading domain packages."""
    _ensure_dispatch_agraphs()
    key = normalize_agraph_name(name)
    if key not in SUPPORTED_AGRAPHS:
        raise KeyError(f"unknown agraph: {name!r}")
    spec = resolve_agraph(key)
    # Import the domain package so dispatch always goes through src/actl/agraphs/.
    __import__(f"actl.agraphs.{key}")
    return spec


def _execute_coding(spec: AgraphSpec, records_dir: Path) -> dict[str, Any]:
    workflow = spec.workflow()
    guards = spec.guards() if hasattr(spec, "guards") else {}
    _record(
        records_dir,
        2,
        "load_workflow",
        {
            "domain": spec.domain,
            "workflow": getattr(workflow, "__name__", type(workflow).__name__),
            "has_check_guards": hasattr(workflow, "check_guards"),
        },
    )
    _record(
        records_dir,
        3,
        "bind_guards",
        {"guards": sorted(str(name) for name in guards)},
    )
    return {
        "status": "completed",
        "workflow": getattr(workflow, "__name__", type(workflow).__name__),
        "guards": sorted(str(name) for name in guards),
        "domain_state": {"ready": True},
    }


def _execute_microapp(spec: AgraphSpec, records_dir: Path) -> dict[str, Any]:
    workflow = spec.workflow()
    graph_id = getattr(workflow, "GRAPH_ID", spec.domain)
    has_runner = hasattr(workflow, "run_microapp")
    _record(
        records_dir,
        2,
        "load_workflow",
        {
            "domain": spec.domain,
            "graph": graph_id,
            "has_run_microapp": has_runner,
        },
    )
    _record(
        records_dir,
        3,
        "init_graph",
        {"graph": graph_id, "status": "initialized"},
    )
    return {
        "status": "completed",
        "workflow": getattr(workflow, "__name__", type(workflow).__name__),
        "graph": graph_id,
        "domain_state": {"graph": graph_id, "status": "initialized"},
    }


def _execute_clinical(spec: AgraphSpec, records_dir: Path) -> dict[str, Any]:
    workflow = spec.workflow()
    empty_state = workflow.empty_state()
    schema = getattr(workflow, "DOMAIN_SCHEMA", {})
    graph_id = getattr(workflow, "GRAPH_ID", spec.domain)
    _record(
        records_dir,
        2,
        "load_schema",
        {
            "domain": spec.domain,
            "graph": graph_id,
            "schema_ver": empty_state.get("schema_ver"),
        },
    )
    _record(
        records_dir,
        3,
        "init_state",
        {"graph": graph_id, "encounters": len(empty_state.get("encounters") or [])},
    )
    return {
        "status": "completed",
        "workflow": getattr(workflow, "__name__", type(workflow).__name__),
        "graph": graph_id,
        "schema_id": schema.get("id", graph_id),
        "domain_state": empty_state,
    }


_EXECUTORS = {
    "coding": _execute_coding,
    "microapp": _execute_microapp,
    "clinical": _execute_clinical,
}


def run_task(
    agraph: str,
    *,
    tid: str | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Create the task tree and execute domain steps for ``agraph``."""
    spec = resolve_dispatch_agraph(agraph)
    key = normalize_agraph_name(spec.name)
    task_id = validate_tid(tid) if tid else mint_tid()
    base = root if root is not None else state_root()
    dest = task_dir(task_id, root=base)
    records_dir = dest / "records"
    records_dir.mkdir(parents=True, exist_ok=True)

    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    meta = {
        "tid": task_id,
        "agraph": key,
        "domain": spec.domain,
        "created_at": created,
        "state_dir": str(base),
    }
    _write_json(dest / "meta.json", meta)
    _record(
        records_dir,
        1,
        "resolve",
        {"agraph": key, "domain": spec.domain, "tid": task_id},
    )

    executed = _EXECUTORS[key](spec, records_dir)
    graph_state = {
        "tid": task_id,
        "agraph": key,
        "domain": spec.domain,
        "status": executed["status"],
        "steps": ["resolve", "execute", "complete"],
        **{k: v for k, v in executed.items() if k != "status"},
    }
    _write_json(dest / "graph_state.json", graph_state)
    _record(
        records_dir,
        4,
        "complete",
        {"status": executed["status"], "domain": spec.domain},
    )
    return {
        "ok": True,
        "tid": task_id,
        "agraph": key,
        "domain": spec.domain,
        "task_dir": str(dest),
        "meta": meta,
        "graph_state": graph_state,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="actl.agraph_runner",
        description="Dispatch a Task Runner job to coding, microapp, or clinical.",
    )
    parser.add_argument(
        "--agraph",
        required=True,
        help="Domain agraph: coding | microapp | clinical",
    )
    parser.add_argument("--tid", default=None, help="Task id (minted when omitted)")
    parser.add_argument("--json", action="store_true", help="Print the run result as JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return 0 if code in (None, 0) else 2

    try:
        result = run_task(args.agraph, tid=args.tid)
    except (KeyError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # pragma: no cover - unexpected runner failure
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(result["task_dir"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
