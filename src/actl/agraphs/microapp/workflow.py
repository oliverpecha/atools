"""microapp.agraph task workflow with exit-code-2 self-repair."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

_HERE = Path(__file__).resolve()
_SRC = _HERE.parents[3]
_REPO = _SRC.parent
for _path in (str(_REPO), str(_SRC)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

try:
    from tctl.cas_state import read_state
    from tctl.protocol import EXIT_OK, EXIT_SELF_REPAIR
except ImportError:  # pragma: no cover
    from src.tctl.cas_state import read_state
    from src.tctl.protocol import EXIT_OK, EXIT_SELF_REPAIR

GRAPH_ID = "microapp.agraph"
DEFAULT_MAX_RETRIES = 3

AgentTurn = Callable[[int, Optional[str]], None]


@dataclass
class TurnRecord:
    turn: int
    exit_code: int
    stderr: str = ""
    stdout: str = ""


@dataclass
class MicroappRunResult:
    ok: bool
    artifact_id: str
    receipt: Optional[Dict[str, Any]] = None
    state: Optional[Dict[str, Any]] = None
    turns: List[TurnRecord] = field(default_factory=list)
    last_exit_code: int = 1


def _pythonpath_env(base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env = dict(os.environ if base is None else base)
    parts = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
    for path in (str(_SRC), str(_REPO)):
        if path not in parts:
            parts.insert(0, path)
    env["PYTHONPATH"] = os.pathsep.join(parts)
    return env


def tctl_bin() -> Path:
    return _REPO / "bin" / "tctl"


def run_tctl(
    args: Sequence[str],
    *,
    artifacts_dir: Path,
    env: Optional[Dict[str, str]] = None,
) -> subprocess.CompletedProcess[str]:
    cmd = [
        sys.executable,
        str(tctl_bin()),
        "--local-artifacts-dir",
        str(artifacts_dir),
        *args,
    ]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        env=_pythonpath_env(env),
        check=False,
    )


def _write_receipt(artifacts_dir: Path, artifact_id: str, receipt: Dict[str, Any]) -> Path:
    dest = artifacts_dir / "artifacts" / artifact_id / "artifact_ready.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return dest


def run_microapp(
    *,
    artifacts_dir: Path,
    entry: Path,
    title: str,
    artifact_id: str,
    agent_turn: AgentTurn,
    max_retries: int = DEFAULT_MAX_RETRIES,
    state_patch: Optional[Dict[str, Any]] = None,
) -> MicroappRunResult:
    """Orchestrate agent turns; repair in-loop when view publish returns exit 2.

    ``artifact_ready`` is emitted only after a verified publish (exit 0).
    """
    artifacts_dir = Path(artifacts_dir)
    entry = Path(entry)
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    feedback: Optional[str] = None
    records: List[TurnRecord] = []
    last_code = 1
    attempts = max(1, int(max_retries) + 1)

    for turn in range(1, attempts + 1):
        agent_turn(turn, feedback)
        proc = run_tctl(
            [
                "view",
                "publish",
                str(entry),
                "--title",
                title,
                "--artifact-id",
                artifact_id,
            ],
            artifacts_dir=artifacts_dir,
        )
        last_code = int(proc.returncode)
        records.append(
            TurnRecord(
                turn=turn,
                exit_code=last_code,
                stderr=proc.stderr or "",
                stdout=proc.stdout or "",
            )
        )
        if last_code == EXIT_OK:
            published: Dict[str, Any] = {}
            if proc.stdout.strip():
                try:
                    published = json.loads(proc.stdout.strip().splitlines()[-1])
                except json.JSONDecodeError:
                    published = {}
            patch = dict(state_patch or {"status": "ready", "title": title})
            patch_proc = run_tctl(
                [
                    "state",
                    "patch",
                    json.dumps(patch),
                    "--expect-rev",
                    "0",
                    "--schema-ver",
                    "1",
                    "--artifact-id",
                    artifact_id,
                ],
                artifacts_dir=artifacts_dir,
            )
            state = read_state(artifact_id, root=artifacts_dir)
            if patch_proc.returncode != EXIT_OK:
                # First publish may create state via compiler; retry from current rev.
                current_rev = int(state.get("rev", 0))
                patch_proc = run_tctl(
                    [
                        "state",
                        "patch",
                        json.dumps(patch),
                        "--expect-rev",
                        str(current_rev),
                        "--schema-ver",
                        "1",
                        "--artifact-id",
                        artifact_id,
                    ],
                    artifacts_dir=artifacts_dir,
                )
                state = read_state(artifact_id, root=artifacts_dir)
            receipt = {
                "type": "artifact_ready",
                "graph": GRAPH_ID,
                "artifact_id": artifact_id,
                "title": title,
                "dist_hash": published.get("dist_hash"),
                "index_html": published.get("index_html"),
                "turns": turn,
            }
            _write_receipt(artifacts_dir, artifact_id, receipt)
            return MicroappRunResult(
                ok=True,
                artifact_id=artifact_id,
                receipt=receipt,
                state=state,
                turns=records,
                last_exit_code=EXIT_OK,
            )
        if last_code == EXIT_SELF_REPAIR:
            feedback = (proc.stderr or proc.stdout or "view publish exit 2").strip()
            continue
        return MicroappRunResult(
            ok=False,
            artifact_id=artifact_id,
            receipt=None,
            state=None,
            turns=records,
            last_exit_code=last_code,
        )

    return MicroappRunResult(
        ok=False,
        artifact_id=artifact_id,
        receipt=None,
        state=None,
        turns=records,
        last_exit_code=last_code,
    )
