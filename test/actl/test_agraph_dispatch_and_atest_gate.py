"""End-to-end agraph Task Runner dispatch and bin/atest forbidden-tokens gate."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"
ATEST = REPO / "bin" / "atest"

# Retired tokens assembled so this file is not a live-repo scan fixture.
_W1 = "w1" + "-probe"
_TMUX = "atools" + "-tmux"

_DOMAINS = (
    ("coding", "coding.agraph"),
    ("microapp", "microapp.agraph"),
    ("clinical", "clinical.agraph"),
)


def _env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(SRC), str(REPO)])
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra:
        env.update(extra)
    return env


def _run(args: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
        env=env or _env(),
    )


def _run_runner(
    agraph: str,
    *,
    state_dir: Path,
    tid: str,
) -> subprocess.CompletedProcess[str]:
    return _run(
        [
            sys.executable,
            "-m",
            "actl.agraph_runner",
            "--agraph",
            agraph,
            "--tid",
            tid,
            "--json",
        ],
        env=_env({"ATOOLS_STATE_DIR": str(state_dir)}),
    )


def _write(root: Path, rel: str, body: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


@pytest.mark.parametrize("agraph,domain", _DOMAINS)
def test_agraph_runner_dispatches_domain_under_hermetic_state(
    agraph: str,
    domain: str,
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / "atools-state"
    tid = f"task-{agraph}"
    proc = _run_runner(agraph, state_dir=state_dir, tid=tid)
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["agraph"] == agraph
    assert payload["domain"] == domain

    task_root = state_dir / "tasks" / tid
    meta_path = task_root / "meta.json"
    graph_path = task_root / "graph_state.json"
    records_dir = task_root / "records"
    assert meta_path.is_file()
    assert graph_path.is_file()
    assert records_dir.is_dir()

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    graph_state = json.loads(graph_path.read_text(encoding="utf-8"))
    assert meta["tid"] == tid
    assert meta["agraph"] == agraph
    assert meta["domain"] == domain
    assert graph_state["tid"] == tid
    assert graph_state["domain"] == domain
    assert graph_state["status"] == "completed"
    records = sorted(records_dir.glob("*.json"))
    assert records, "expected domain step records"
    assert any(path.name.startswith("01_resolve") for path in records)

    if agraph == "coding":
        assert graph_state["guards"]
        assert "oracle_hash" in graph_state["guards"]
    elif agraph == "microapp":
        assert graph_state["graph"] == "microapp.agraph"
    else:
        assert graph_state["graph"] == "clinical.agraph"
        assert graph_state["domain_state"]["schema_ver"] == 1
        assert graph_state["domain_state"]["encounters"] == []


def test_agraph_runner_accepts_canonical_domain_suffix(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    proc = _run_runner("coding.agraph", state_dir=state_dir, tid="canon1")
    assert proc.returncode == 0, proc.stderr
    graph_state = json.loads(
        (state_dir / "tasks" / "canon1" / "graph_state.json").read_text(encoding="utf-8")
    )
    assert graph_state["domain"] == "coding.agraph"


def test_agraph_runner_rejects_unknown_agraph(tmp_path: Path) -> None:
    proc = _run_runner("not-a-domain", state_dir=tmp_path / "state", tid="bad1")
    assert proc.returncode != 0
    assert "unknown agraph" in (proc.stderr + proc.stdout)


def test_atest_help_lists_forbidden_tokens() -> None:
    proc = _run([str(ATEST), "--help"])
    assert proc.returncode == 0, proc.stderr
    assert "forbidden-tokens" in proc.stdout
    for token in ("fast", "domain", "gates", "e2e"):
        assert token in proc.stdout


def test_atest_forbidden_tokens_positive_clean_tree(tmp_path: Path) -> None:
    _write(tmp_path, "src/ok.py", "def ready() -> int:\n    return 1\n")
    _write(tmp_path, "README.md", "coding.agraph taxonomy\n")
    proc = _run([str(ATEST), "forbidden-tokens", str(tmp_path)])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.strip() == ""


def test_atest_forbidden_tokens_negative_reports_file_line_token(tmp_path: Path) -> None:
    _write(tmp_path, "src/live.py", f"MARKER = {_W1!r}\n")
    proc = _run([str(ATEST), "forbidden-tokens", str(tmp_path)])
    assert proc.returncode != 0
    diagnostic = proc.stdout + proc.stderr
    assert f"src/live.py:1: {_W1}" in diagnostic


def test_atest_forbidden_tokens_arm_m2_toggles_tmux(tmp_path: Path) -> None:
    _write(tmp_path, "bin/launch.sh", f"exec {_TMUX} attach\n")
    off = _run([str(ATEST), "forbidden-tokens", str(tmp_path)])
    assert off.returncode == 0, off.stdout + off.stderr
    on = _run([str(ATEST), "forbidden-tokens", "--arm-m2", str(tmp_path)])
    assert on.returncode != 0
    diagnostic = on.stdout + on.stderr
    assert f"bin/launch.sh:1: {_TMUX}" in diagnostic


def test_atest_existing_lanes_still_resolve() -> None:
    proc = _run([str(ATEST), "--dry-run", "fast"], env=_env({"ATEST_NO_LOCK": "1"}))
    assert proc.returncode == 0, proc.stderr
    assert "pytest" in proc.stdout
    unknown = _run([str(ATEST), "not-a-command"])
    assert unknown.returncode == 2
