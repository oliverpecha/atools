"""Stage 3 qualify/lock: golden Q1–Q5, architect review route, clean lock."""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
GOLDEN = REPO / "fixtures" / "golden"
TAG = "2026-10-16_public-profiles"
HOLLOW = """diff --git a/test/test_hollow.py b/test/test_hollow.py
new file mode 100644
--- /dev/null
+++ b/test/test_hollow.py
@@ -0,0 +1,2 @@
+def test_hollow():
+    pass
"""


def _install(tmp_path: Path):
    from actl.layout import Layout
    from actl.seq import update_state

    root = tmp_path / "root"
    proc = subprocess.run(
        ["bash", str(GOLDEN / "build_golden.sh"), "--install-sprint", str(root), "--tag", TAG],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    layout = Layout(root)
    sdir = layout.sprint_dir(TAG)
    shutil.copytree(sdir / "oracle-003", sdir / "oracle-draft-003")
    update_state(
        layout,
        TAG,
        {
            "active_oracle": None,
            "active_contract": None,
            "active_oracle_draft": "oracle-draft-003",
            "active_stage": "oracle",
            "status": "draft",
        },
    )
    return layout


def _by_name(rows: list[dict]) -> dict[str, dict]:
    return {row["name"]: row for row in rows}


def test_parse_coverage_map_mutant_lines_only():
    from actl.qualify import parse_coverage_map

    mapped = parse_coverage_map(GOLDEN / "sprint" / "oracle" / "coverage.md")
    assert mapped["contact_leak.patch"] == ["02_no_email.sh"]
    assert mapped["avatar_drop.patch"] == ["01_public.sh"]
    assert "R1" not in mapped
    assert all(name.endswith(".patch") for name in mapped)


def test_golden_q1_q5_mapped_proofs_and_g4(tmp_path, monkeypatch):
    from actl import qualify as q
    from actl.hashing import manifest_sha256
    from actl.schemas import validate
    from actl.seq import read_state

    layout = _install(tmp_path)
    draft = layout.sprint_dir(TAG) / "oracle-draft-003"
    shutil.copyfile(draft / "mutants" / "contact_leak.patch", draft / "mutants" / "zz_unmapped.patch")
    calls = {"draft": 0}
    real_o1 = q.run_o1

    def _wrapped(oracle_dir, worktree, *args, **kwargs):
        if Path(oracle_dir).resolve() == draft.resolve():
            calls["draft"] += 1
        return real_o1(oracle_dir, worktree, *args, **kwargs)

    monkeypatch.setattr(q, "run_o1", _wrapped)
    before = int(read_state(layout, TAG)["attempts"]["oracle"])
    doc = q.qualify_oracle(layout, TAG)
    mutants = _by_name(doc["mutants"])
    assert doc["null_base"] == "red"
    assert doc["solution_key_guards"] == "green"
    assert doc["solution_key_green"] == "3/3"
    assert calls["draft"] == 4
    assert doc["solution_key_repo_test"] == "green"
    assert mutants["contact_leak.patch"]["killed"] is True
    assert mutants["private_200.patch"]["killed"] is True
    assert mutants["photo_count_off.patch"]["killed"] is True
    assert mutants["avatar_drop.patch"] == {"name": "avatar_drop.patch", "killed": False, "apply_error": False}
    assert mutants["zz_unmapped.patch"] == {"name": "zz_unmapped.patch", "killed": False, "apply_error": False}
    assert doc["diagnostic_case"] == "pure_oracle_failure"
    assert doc["manifest_sha256"] == manifest_sha256(draft)
    assert validate("qualification", doc) == []
    path = layout.sprint_dir(TAG) / f"{doc['id']}.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o440
    assert int(read_state(layout, TAG)["attempts"]["oracle"]) == before + 1
    assert not list(Path("/tmp").glob(f"actl-qwt-{os.getpid()}-*"))

    def _boom(*_a, **_k):
        raise AssertionError("fresh qualification must not be recomputed")

    monkeypatch.setattr(q, "qualify_oracle", _boom)
    routed = q.lock_oracle(layout, TAG)
    assert routed["locked"] is False
    assert routed["route"] == "architect_review"
    assert routed["qualification"]["diagnostic_case"] == "pure_oracle_failure"
    state = read_state(layout, TAG)
    assert state["active_oracle"] is None
    assert state["active_contract"] is None
    assert state["active_oracle_draft"] == "oracle-draft-003"


def test_g4_hollow_test_fails_q2_and_skips_mutants(tmp_path, monkeypatch):
    from actl import qualify as q

    layout = _install(tmp_path)
    sdir = layout.sprint_dir(TAG)
    scope = sdir / "oracle-draft-003" / "scope.txt"
    scope.write_text(scope.read_text(encoding="utf-8") + "ALLOW: test/test_hollow.py\n", encoding="utf-8")
    key = sdir / "solution_key-002.patch"
    key.write_text(key.read_text(encoding="utf-8") + HOLLOW, encoding="utf-8")

    class _Step:
        def __init__(self, code: int) -> None:
            self.exit_code = code

    monkeypatch.setattr(q, "run_o1", lambda *_a, **_k: [_Step(1)])
    monkeypatch.setattr(q, "run_o2", lambda *_a, **_k: [_Step(0)])
    doc = q.qualify_oracle(layout, TAG)
    assert doc["solution_key_guards"] == "red"
    assert doc["diagnostic_case"] == "solution_key_conflict"
    assert doc["mutants"]
    assert all(row["killed"] is False and row["apply_error"] is False for row in doc["mutants"])


def test_revise_oracle_refuses_lock(tmp_path, monkeypatch):
    from actl.errors import UsageError
    from actl import qualify as q

    layout = _install(tmp_path)
    decision = layout.outbox(TAG, "architect") / "oracle-decision.json"
    decision.parent.mkdir(parents=True, exist_ok=True)
    decision.write_text(json.dumps({"decision": "revise_oracle", "feedback": "tighten"}), encoding="utf-8")
    monkeypatch.setattr(q, "qualify_oracle", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no qual")))
    with pytest.raises(UsageError, match="revise_oracle"):
        q.lock_oracle(layout, TAG)


def test_clean_lock_mints_oracle_contract_and_implementer(tmp_path):
    import tomllib

    from actl import qualify as q
    from actl.schemas import validate
    from actl.seq import read_state

    layout = _install(tmp_path)
    draft = layout.sprint_dir(TAG) / "oracle-draft-003"
    (draft / "mutants" / "avatar_drop.patch").unlink()
    result = q.lock_oracle(layout, TAG)
    assert result["locked"] is True
    oracle = result["oracle"]
    contract = result["contract"]
    assert validate("contract", contract) == []
    sdir = layout.sprint_dir(TAG)
    oracle_dir = sdir / oracle
    assert oracle_dir.is_dir()
    assert stat.S_IMODE((oracle_dir / "probe.sh").stat().st_mode) == 0o550
    assert stat.S_IMODE((oracle_dir / "proofs" / "01_public.sh").stat().st_mode) == 0o550
    assert stat.S_IMODE((oracle_dir / "coverage.md").stat().st_mode) == 0o440
    assert (sdir / f"{contract['id']}.json").is_file()
    qual = json.loads((sdir / f"{contract['qual']['id']}.json").read_text(encoding="utf-8"))
    assert qual["diagnostic_case"] == "none"
    assert qual["solution_key_green"] == "3/3"
    assert _by_name(qual["mutants"])["contact_leak.patch"]["killed"] is True
    state = read_state(layout, TAG)
    assert state["status"] == "running"
    assert state["active_stage"] == "implementer"
    assert state["active_oracle"] == oracle
    assert state["active_oracle_draft"] is None
    assert state["active_contract"] == f"{contract['id']}.json"
    sprint = tomllib.loads(layout.sprint_toml(TAG).read_text(encoding="utf-8"))
    assert sprint["status"] == "frozen"
    assert contract["sprint_sha256"]
    assert not list(Path("/tmp").glob(f"actl-qwt-{os.getpid()}-*"))


def test_commands_register_and_json(tmp_path, monkeypatch, capsys):
    from actl import cli, cmd_lock, cmd_qualify

    parser = __import__("argparse").ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    stems = cli.discover_commands(sub)
    assert "cmd_qualify" in stems and "cmd_lock" in stems
    monkeypatch.setattr(cmd_qualify, "qualify_oracle", lambda *_a, **_k: {"id": "qualification-009", "diagnostic_case": "none"})
    monkeypatch.setattr(
        cmd_lock,
        "lock_oracle",
        lambda *_a, **_k: {"locked": True, "oracle": "oracle-010", "contract": {"id": "contract-011"}},
    )
    layout = _install(tmp_path)
    qualify_args = parser.parse_args(["qualify", "--sprint", TAG, "--json"])
    assert cmd_qualify.handler(qualify_args, layout) == 0
    assert json.loads(capsys.readouterr().out)["id"] == "qualification-009"
    lock_args = parser.parse_args(["lock", "--sprint", TAG, "--json"])
    assert cmd_lock.handler(lock_args, layout) == 0
    assert json.loads(capsys.readouterr().out)["locked"] is True


def test_combined_loc_under_300():
    files = [REPO / "src/actl/qualify.py", REPO / "src/actl/cmd_qualify.py", REPO / "src/actl/cmd_lock.py"]
    total = sum(len(path.read_text(encoding="utf-8").splitlines()) for path in files)
    assert total < 300, total


def test_missing_actives_raise(tmp_path):
    from actl.errors import StateIntegrityError
    from actl.qualify import qualify_oracle
    from actl.seq import update_state

    layout = _install(tmp_path)
    update_state(layout, TAG, {"active_solution_key": None})
    with pytest.raises(StateIntegrityError, match="active_solution_key"):
        qualify_oracle(layout, TAG)
