"""Tests for docs/guide/deploy_coupling.json and src/bash/lib/deploy_drift.sh."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST = REPO_ROOT / "docs/guide/deploy_coupling.json"
DRIFT_SH = REPO_ROOT / "src/bash/lib/deploy_drift.sh"


def test_deploy_coupling_manifest_valid():
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert data["version"] == 1
    deps = data["deployments"]
    assert len(deps) >= 4
    ids = set()
    for item in deps:
        assert item["id"] not in ids
        ids.add(item["id"])
        assert (REPO_ROOT / item["source"]).is_file(), f"missing source: {item['source']}"
        assert item["target"].startswith("/")
        assert item["sync_cmd"].strip()


def test_deploy_drift_checker_detects_match_drift_and_missing(tmp_path):
    repo = tmp_path / "repo"
    host = tmp_path / "host"
    repo.mkdir()
    host.mkdir()
    (repo / "a.conf").write_text("same\n", encoding="utf-8")
    (host / "a.conf").write_text("same\n", encoding="utf-8")
    (repo / "b.conf").write_text("new\n", encoding="utf-8")
    (host / "b.conf").write_text("old\n", encoding="utf-8")
    (repo / "c.conf").write_text("missing\n", encoding="utf-8")

    manifest = tmp_path / "deploy_coupling.json"
    manifest.write_text(
        json.dumps(
            {
                "version": 1,
                "deployments": [
                    {"id": "ok-a", "source": "a.conf", "target": str(host / "a.conf"), "sync_cmd": "cp a"},
                    {"id": "drift-b", "source": "b.conf", "target": str(host / "b.conf"), "sync_cmd": "cp b"},
                    {"id": "miss-c", "source": "c.conf", "target": str(host / "c.conf"), "sync_cmd": "cp c"},
                ],
            }
        ),
        encoding="utf-8",
    )
    script = f'set -euo pipefail\nsource "{DRIFT_SH}"\n_abash_deploy_drift_lines "{repo}" "{manifest}"\n'
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "ok-a" not in out
    assert "[DRIFT] drift-b:" in out and "cp b" in out
    assert "[DRIFT] miss-c:" in out and "missing" in out and "cp c" in out
