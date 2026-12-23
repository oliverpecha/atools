"""B-1 stand-ins: empty, always-pass, always-fail, and solution-key conflict drafts."""
from __future__ import annotations

import shutil
from pathlib import Path

from helpers import TAG, install_golden


def _prepare_draft(tmp_path: Path, draft_name: str):
    from actl.layout import Layout
    from actl.seq import update_state

    install_golden(tmp_path)
    layout = Layout(tmp_path)
    sdir = layout.sprint_dir(TAG)
    draft = sdir / draft_name
    shutil.copytree(sdir / "oracle-003", draft)
    update_state(
        layout,
        TAG,
        {
            "active_oracle": None,
            "active_contract": None,
            "active_oracle_draft": draft_name,
            "active_stage": "oracle",
            "status": "draft",
        },
    )
    return layout, draft


def _strip_scripts(draft: Path) -> None:
    proofs = draft / "proofs"
    if proofs.is_dir():
        for script in proofs.glob("*.sh"):
            script.unlink()
    probe = draft / "probe.sh"
    if probe.is_file():
        probe.unlink()


def _write_proof(draft: Path, name: str, body: str) -> None:
    proofs = draft / "proofs"
    proofs.mkdir(exist_ok=True)
    path = proofs / name
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


def test_b1_empty_oracle_draft(tmp_path):
    from actl.qualify import qualify_oracle

    layout, draft = _prepare_draft(tmp_path, "oracle-draft-001")
    _strip_scripts(draft)
    assert (draft / "scope.txt").is_file()
    assert (draft / "coverage.md").is_file()
    assert list((draft / "proofs").glob("*.sh")) == []
    assert not (draft / "probe.sh").is_file()

    doc = qualify_oracle(layout, TAG)
    assert doc["null_base"] == "green" or doc["solution_key_green"] == "0/3"
    assert doc["diagnostic_case"] != "none"


def test_b1_always_pass_proof(tmp_path):
    from actl.qualify import qualify_oracle

    layout, draft = _prepare_draft(tmp_path, "oracle-draft-002")
    _strip_scripts(draft)
    _write_proof(draft, "01_noop.sh", "#!/usr/bin/env bash\nexit 0\n")

    doc = qualify_oracle(layout, TAG)
    assert doc["null_base"] == "green"
    assert doc["solution_key_green"] == "3/3"
    assert doc["diagnostic_case"] == "pure_oracle_failure"


def test_b1_always_fail_proof(tmp_path):
    from actl.qualify import qualify_oracle

    layout, draft = _prepare_draft(tmp_path, "oracle-draft-003")
    _strip_scripts(draft)
    _write_proof(draft, "01_fail.sh", "#!/usr/bin/env bash\nexit 1\n")

    doc = qualify_oracle(layout, TAG)
    assert doc["null_base"] == "red"
    assert doc["solution_key_green"] == "0/3"
    assert doc["diagnostic_case"] == "solution_key_conflict"


def test_b1_solution_key_conflict(tmp_path):
    from actl.qualify import qualify_oracle
    from actl.schemas import validate

    layout, draft = _prepare_draft(tmp_path, "oracle-draft-004")
    (draft / "scope.txt").write_text(
        "FROZEN: test/**\nFROZEN: api/profile.py\nALLOW: api/users.py\n",
        encoding="utf-8",
    )

    doc = qualify_oracle(layout, TAG)
    assert doc["solution_key_guards"] == "red"
    assert doc["diagnostic_case"] == "solution_key_conflict"
    assert validate("qualification", doc) == []
