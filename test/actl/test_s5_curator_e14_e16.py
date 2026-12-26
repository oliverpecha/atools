"""S5-E1: curator staging, contract-tag pin, E1.4–E1.6 mutant transfer."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from actl import cmd_gc, cli
from actl.curator import (
    check_e1_4, check_e1_5, check_e1_6, contract_tag_ref, curate_sprint,
    pin_contract_tag, stage_curator_inputs, verify_curation_plan,
)
from actl.hashing import canonical_json, file_sha256
from actl.layout import Layout
from actl.next import decide_next
from actl.seq import read_state, update_state
from actl.sprint import SESSIONS_HEADER

TAG = "2026-12-26_s5-curate"
SPEC, ORACLE = "spec-001", "oracle-001"
GIT_ENV = {
    "PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.test",
}


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", "-C", str(cwd), *args],
                          env=GIT_ENV, capture_output=True, text=True, check=True)
    return proc.stdout


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _msg(subject: str, extra: str = "") -> str:
    return f"{subject}\n\nSpec: {SPEC}\nOracle: {ORACLE}\n{extra}"


def _idle(_n: str) -> bool:
    return False


@pytest.fixture(autouse=True)
def _idle_probes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cmd_gc, "_probe_systemd", _idle)
    monkeypatch.setattr(cmd_gc, "_probe_tmux", _idle)


def _init_repo(repo: Path, *, extra_src: str = "", test_old: str | None = None) -> tuple[str, str]:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "t")
    _git(repo, "config", "user.email", "t@example.test")
    _write(repo / "src" / "app.py", "VALUE = 1\n\ndef ping():\n    return VALUE\n" + extra_src)
    _write(repo / "test" / "test_old.py", test_old or "def test_old():\n    assert True\n")
    _git(repo, "add", "-A"); _git(repo, "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD").strip()
    _write(repo / "src" / "app.py", "VALUE = 2\n\ndef ping():\n    return VALUE\n" + extra_src)
    _git(repo, "add", "-A"); _git(repo, "commit", "-q", "-m", "feat")
    return base, _git(repo, "rev-parse", "HEAD").strip()


def _diff(repo: Path, a: str, b: str) -> str:
    return _git(repo, "diff", a, b)


def _graduate(repo: Path, body: str) -> str:
    head = _git(repo, "rev-parse", "HEAD").strip()
    _write(repo / "test" / "test_graduated.py", body)
    _git(repo, "add", "-A"); _git(repo, "commit", "-q", "-m", "graduate")
    patch = _diff(repo, head, "HEAD")
    _git(repo, "reset", "--hard", head)
    return patch


def _plan(root: Path, feat: str, grad: str, trailers: str, review: str | None = None) -> Path:
    plan = root / "curation-plan"
    _write(plan / "diff-risk-review.md", review or "# Diff risk\n\nNo residual issues.\n")
    _write(plan / "backlog-proposal.md", "none\n")
    _write(plan / "plan" / "01-feature.patch", feat)
    _write(plan / "plan" / "01-feature.msg", _msg("feat(curation): apply feature"))
    _write(plan / "plan" / "02-graduate-tests.patch", grad)
    _write(plan / "plan" / "02-graduate-tests.msg", _msg("test(curation): graduate oracle proofs", trailers))
    return plan


def _oracle(dirpath: Path, mutants: dict[str, str], coverage: str, proofs: tuple[str, ...] = ("proofs/01_happy.sh",)) -> Path:
    dirpath.mkdir(parents=True, exist_ok=True)
    for name in proofs:
        _write(dirpath / name, "#!/bin/sh\nexit 0\n")
    for name, text in mutants.items():
        _write(dirpath / "mutants" / name, text)
    _write(dirpath / "coverage.md", coverage)
    _write(dirpath / "scope.txt", "ALLOW: src/**\nFROZEN: test/**\n")
    return dirpath


def _mut_patch(repo: Path, before: str, after: str) -> str:
    src = repo / "src" / "app.py"
    orig = src.read_text(encoding="utf-8")
    src.write_text(before, encoding="utf-8")
    _git(repo, "add", "-A")
    src.write_text(after, encoding="utf-8")
    patch = _git(repo, "diff")
    src.write_text(orig, encoding="utf-8")
    _git(repo, "checkout", "--", "src/app.py")
    return patch


HAPPY_TEST = "from app import ping\n\ndef test_happy():\n    assert ping() == 2\n"
TRAILER = "Graduated-Proof: proofs/01_happy.sh → test/test_graduated.py::test_happy\n"
KILL_SRC = "VALUE = 2\n\ndef ping():\n    return VALUE\n"
DEAD_SRC = "VALUE = 0\n\ndef ping():\n    return VALUE\n"
IMPORT_SRC = "VALUE = 2\n\ndef pong():\n    return VALUE\n"


def _happy_world(tmp: Path, *, test_old: str | None = None, extra_src: str = "") -> dict:
    repo = tmp / "repo"
    base, head = _init_repo(repo, extra_src=extra_src, test_old=test_old)
    feat = _diff(repo, base, head)
    grad = _graduate(repo, HAPPY_TEST)
    kill = _mut_patch(repo, KILL_SRC + extra_src, DEAD_SRC + extra_src)
    plan = _plan(tmp, feat, grad, TRAILER)
    oracle = _oracle(tmp / "oracle-001", {"m1.patch": kill}, "m1.patch -> proofs/01_happy.sh\n")
    return {"repo": repo, "base": base, "head": head, "plan": plan, "oracle": oracle, "feat": feat, "grad": grad}


def test_e1_4_all_green_fails(tmp_path: Path) -> None:
    world = _happy_world(tmp_path)
    _git(world["repo"], "checkout", "-q", "--detach", world["head"])
    grad = _graduate(world["repo"], "def test_happy():\n    assert True\n")
    plan = _plan(tmp_path / "g", world["feat"], grad, TRAILER)
    result = check_e1_4(world["repo"], world["base"], plan, oracle_proofs=("proofs/01_happy.sh",))
    assert result.ok is False
    assert "no graduated test is red" in " ".join(result.errors)


def test_e1_5_import_error_vacuous_fails(tmp_path: Path) -> None:
    world = _happy_world(tmp_path)
    bad = _mut_patch(world["repo"], KILL_SRC, IMPORT_SRC)
    _write(world["oracle"] / "mutants" / "m1.patch", bad)
    result = check_e1_5(world["repo"], world["base"], world["plan"], oracle_dir=world["oracle"], mutants=["m1.patch"])
    assert result.ok is False
    blob = " ".join(result.errors) + json.dumps(dict(result.details))
    assert "vacuous_collection_error" in blob


def test_e1_5_surviving_mutant_fails(tmp_path: Path) -> None:
    world = _happy_world(tmp_path)
    surv = _mut_patch(world["repo"], KILL_SRC, KILL_SRC + "UNUSED = 1\n")
    _write(world["oracle"] / "mutants" / "m1.patch", surv)
    result = check_e1_5(world["repo"], world["base"], world["plan"], oracle_dir=world["oracle"], mutants=["m1.patch"])
    assert result.ok is False
    assert any("surviving mutant" in e and "m1.patch" in e for e in result.errors)


def test_e1_6_legacy_regression_fails(tmp_path: Path) -> None:
    world = _happy_world(tmp_path, test_old="from app import ping\n\ndef test_old():\n    assert ping() == 1\n")
    result = check_e1_6(world["repo"], world["base"], world["plan"])
    assert result.ok is False


def test_e1_4_e1_5_mapped_kill_rule(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base, head = _init_repo(repo)
    feat = _diff(repo, base, head)
    body = (
        "from app import ping\n\n"
        "def test_a():\n    assert ping() == 2\n\n"
        "def test_b():\n    assert ping() != 99\n"
    )
    grad = _graduate(repo, body)
    trailers = (
        "Graduated-Proof: proofs/01_a.sh → test/test_graduated.py::test_a\n"
        "Graduated-Proof: proofs/02_b.sh → test/test_graduated.py::test_b\n"
    )
    plan = _plan(tmp_path, feat, grad, trailers)
    kill_a = _mut_patch(repo, KILL_SRC, DEAD_SRC)
    kill_b = _mut_patch(repo, KILL_SRC, "VALUE = 99\n\ndef ping():\n    return VALUE\n")
    oracle = _oracle(tmp_path / "oracle", {"ma.patch": kill_a, "mb.patch": kill_b},
                     "ma.patch -> proofs/01_a.sh\nmb.patch -> proofs/02_b.sh\n",
                     proofs=("proofs/01_a.sh", "proofs/02_b.sh"))
    e14 = check_e1_4(repo, base, plan, oracle_proofs=("proofs/01_a.sh", "proofs/02_b.sh"))
    assert e14.ok, e14.errors
    assert e14.details["outcomes"]["test/test_graduated.py::test_a"] == "red"
    assert e14.details["outcomes"]["test/test_graduated.py::test_b"] == "green"
    proofs = e14.details["graduated"]
    ok = check_e1_5(repo, base, plan, oracle_dir=oracle, mutants=["ma.patch", "mb.patch"],
                    green_at_base=e14.details["green"], graduated=proofs)
    assert ok.ok, ok.errors
    _write(oracle / "coverage.md", "ma.patch -> proofs/01_a.sh\nmb.patch -> proofs/01_a.sh\n")
    bad = check_e1_5(repo, base, plan, oracle_dir=oracle, mutants=["ma.patch", "mb.patch"],
                     green_at_base=e14.details["green"], graduated=proofs)
    assert bad.ok is False


def _sprint_toml(layout: Layout, base: str) -> None:
    layout.sprint_toml(TAG).write_text("\n".join([
        f'sprint_tag = "{TAG}"', f'base_sha = "{base}"', f'repo = "{layout.repo}"', 'status = "frozen"',
        'spec_source = "imported"', "after = []", 'live_run = "none"', 'approval_live_run = "architect"',
        'solution_key_exposure = "full"', "owner_review_triggers = []", "min_attempts_before_block = 2",
        "max_epochs = 3", 'repo_test_cmd = "python3 -m pytest test -q -rf"', "",
        "[max_attempts]", "oracle = 3", "implementer = 2", "live = 2", "curator = 2", "",
        "[hard_cap.implementer]", 'wall_clock = "45m"', "",
    ]), encoding="utf-8")


def _state(layout: Layout) -> None:
    layout.state_file(TAG).write_bytes(canonical_json({
        "run_id": "run-s5", "sprint_tag": TAG, "repo": layout.repo, "seq": 7, "epoch": 1,
        "status": "running", "active_stage": "implementer", "active_spec": "spec-001.md",
        "active_solution_key": None, "active_oracle_draft": None, "active_oracle": ORACLE,
        "active_contract": "contract-001.json",
        "attempts": {"oracle": 1, "implementer": 1, "live": 0, "curator": 0},
        "closures_submitted": 1, "hard_caps_tripped": 0,
        "grants": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0}, "tmux_sessions": [],
    }) + b"\n")


def make_layout(tmp: Path, world: dict) -> Layout:
    layout = Layout(tmp / "actl-root")
    layout.ensure_sprint_tree(TAG)
    dest = layout.target_repo
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(world["repo"]), str(dest)], check=True, env=GIT_ENV)
    _git(dest, "checkout", "-q", "--detach", world["head"])
    _state(layout); _sprint_toml(layout, world["base"])
    sdir = layout.sprint_dir(TAG)
    _write(sdir / "spec-001.md", "# spec\n")
    oracle = sdir / ORACLE
    _oracle(oracle, {"m1.patch": (world["oracle"] / "mutants" / "m1.patch").read_text(encoding="utf-8")},
            (world["oracle"] / "coverage.md").read_text(encoding="utf-8"))
    contract = {"kind": "contract", "seq": 1, "parent": None, "id": "contract-001", "epoch": 1,
                "base_sha": world["base"], "spec": {"seq": 1, "id": SPEC, "sha256": "c" * 64},
                "oracle": {"seq": 1, "id": ORACLE, "manifest_sha256": "c" * 64},
                "qual": {"seq": 1, "id": "qualification-001", "sha256": "c" * 64},
                "sprint_sha256": "c" * 64, "scope": {"path": "oracle-001/scope.txt", "sha256": "c" * 64}}
    _write(sdir / "contract-001.json", json.dumps(contract, indent=2) + "\n")
    qual = {"kind": "qualification", "seq": 1, "parent": None, "id": "qualification-001", "oracle": ORACLE,
            "spec": "spec-001.md", "base_sha": world["base"], "manifest_sha256": "c" * 64, "null_base": "red",
            "solution_key_guards": "green", "solution_key_green": "3/3", "solution_key_repo_test": "green",
            "mutants": [{"name": "m1.patch", "killed": True, "apply_error": False}], "diagnostic_case": "none"}
    _write(sdir / "qualification-001.json", json.dumps(qual, indent=2) + "\n")
    ver = {"kind": "verification", "seq": 7, "parent": "closure-006.json", "id": "verification-007",
           "stage": "offline", "oracle": ORACLE, "contract": "contract-001.json", "head": world["head"],
           "exit_code": 0, "steps": [], "failing_step": None, "failing_line": None, "tripwires": [],
           "halt": None, "session": None}
    _write(layout.runs_dir(TAG) / "verification-007.json", json.dumps(ver, indent=2) + "\n")
    _write(layout.runs_dir(TAG) / "closure-006.json", json.dumps({"notes": ["n1"], "backlog": ["b1"]}) + "\n")
    layout.sessions_file(TAG).write_text(
        SESSIONS_HEADER + "1\timpl-1\timplementer\tgoose\tm\tfam-a\t\t\t\t\t0\t\t\n"
        + "2\tchal-1\tchallenger\tgrok\tm\tfam-b\t\t\t\t\t0\t\t\n", encoding="utf-8")
    return layout


def test_full_happy_path_stage_verify_apply_closeout(tmp_path: Path) -> None:
    world = _happy_world(tmp_path)
    layout = make_layout(tmp_path, world)
    pin_contract_tag(layout, TAG, world["head"])
    digest = file_sha256(layout.sprint_dir(TAG) / "contract-001.json")
    assert contract_tag_ref(TAG, digest) == f"actl/{TAG}/{digest}"
    ctx = stage_curator_inputs(layout, TAG)
    inbox = layout.inbox(TAG, "curator")
    assert (inbox / "spec-001.md").is_file() and (inbox / "spec.md").is_file()
    assert (inbox / "approved.diff").is_file() and (inbox / "proofs" / "01_happy.sh").is_file()
    assert (inbox / "context.json").is_file()
    mirror = layout.root / "sprints" / layout.repo / TAG / "curator-inputs"
    assert (mirror / "context.json").is_file()
    for key in ("sprint_tag", "base_sha", "head_sha", "contract_id", "contract_sha256", "contract_tag",
                "spec_id", "oracle_id", "oracle_proofs", "notes", "backlog", "waived_mutants",
                "modified_legacy_tests", "modified_legacy_tests_diff", "same_family_pairs", "non_applying_mutants"):
        assert key in ctx
    out = layout.outbox(TAG, "curator") / "curation-plan"
    subprocess.run(["cp", "-a", str(world["plan"]), str(out)], check=True)
    report = verify_curation_plan(layout, TAG)
    assert report["ok"] is True, report
    result = curate_sprint(layout, TAG, verify=True)
    assert result["ok"] is True
    assert read_state(layout, TAG)["status"] == "hold"
    update_state(layout, TAG, {"status": "running"})
    applied = curate_sprint(layout, TAG, apply=True)
    assert applied["ok"] is True and len(applied["commits"]) == 2
    closed = curate_sprint(layout, TAG, closeout=True)
    assert closed["ok"] is True
    assert (layout.sprint_dir(TAG) / "closeout" / "closeout.md").is_file()
    assert (layout.records / layout.repo / "closeouts.tsv").is_file()
    assert not (layout.root / "sprints" / layout.repo / TAG).exists()


def test_divergent_mutant_rebase_and_test_touch_rejected(tmp_path: Path) -> None:
    world = _happy_world(tmp_path, extra_src="MARK = 1\n")
    orig = (
        "--- a/src/app.py\n+++ b/src/app.py\n@@ -1,4 +1,4 @@\n-VALUE = 9\n+VALUE = 0\n"
        " \n def ping():\n     return VALUE\n"
    )
    _write(world["oracle"] / "mutants" / "m1.patch", orig)
    layout = make_layout(tmp_path, world)
    ctx = stage_curator_inputs(layout, TAG)
    assert "m1.patch" in ctx["non_applying_mutants"]
    assert (layout.inbox(TAG, "curator") / "mutants" / "m1.patch").is_file()
    plan = world["plan"]
    good = _mut_patch(layout.target_repo, KILL_SRC + "MARK = 1\n", DEAD_SRC + "MARK = 1\n")
    _write(plan / "mutants-rebased" / "m1.patch", good)
    ok = check_e1_5(layout.target_repo, world["base"], plan, oracle_dir=world["oracle"], mutants=["m1.patch"])
    assert ok.ok, ok.errors
    evil = (
        "--- a/test/test_old.py\n+++ b/test/test_old.py\n@@ -1,2 +1,2 @@\n"
        " def test_old():\n-    assert True\n+    assert False\n"
    )
    _write(plan / "mutants-rebased" / "m1.patch", evil)
    bad = check_e1_5(layout.target_repo, world["base"], plan, oracle_dir=world["oracle"], mutants=["m1.patch"])
    assert bad.ok is False
    assert any("test/" in e for e in bad.errors)


def test_curator_budget_escalates_owner(tmp_path: Path) -> None:
    world = _happy_world(tmp_path)
    layout = make_layout(tmp_path, world)
    stage_curator_inputs(layout, TAG)
    empty = layout.outbox(TAG, "curator") / "curation-plan"
    empty.mkdir(parents=True)
    first = curate_sprint(layout, TAG, verify=True, curation_plan=empty)
    assert first["ok"] is False
    assert read_state(layout, TAG)["attempts"]["curator"] == 1
    assert read_state(layout, TAG)["status"] == "running"
    second = curate_sprint(layout, TAG, verify=True, curation_plan=empty)
    assert second["ok"] is False and second.get("escalated") is True
    st = read_state(layout, TAG)
    assert st["attempts"]["curator"] == 2 and st["status"] == "hold"
    recs = list(layout.runs_dir(TAG).glob("escalation-*.json"))
    assert recs
    doc = json.loads(recs[-1].read_text(encoding="utf-8"))
    assert doc["trigger"] == "attempts_exhausted" and doc["stage"] == "curator" and doc["to"] == "owner"


def test_cli_and_phase4_next(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = _happy_world(tmp_path)
    layout = make_layout(tmp_path, world)
    monkeypatch.setenv("ACTL_ROOT", str(layout.root))
    rc = cli.main(["curate", "--sprint", TAG, "--stage", "--json"])
    assert rc == 0
    update_state(layout, TAG, {"active_stage": "curator", "status": "running", "active_spec": "spec-001.md",
                               "active_solution_key": "solution_key-001.patch"})
    nxt = decide_next(layout, TAG)
    assert "curate" in nxt["command"]
    out = layout.outbox(TAG, "curator") / "curation-plan"
    subprocess.run(["cp", "-a", str(world["plan"]), str(out)], check=True)
    nxt2 = decide_next(layout, TAG)
    assert "--verify" in nxt2["command"]
    rc2 = cli.main(["curate", "--sprint", TAG, "--verify", "--json"])
    assert rc2 == 0
    assert read_state(layout, TAG)["status"] == "hold"
