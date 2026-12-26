"""S5-L1: curator validators E1.1–E1.3 and Graduated-Proof parser."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from actl.curation_checks import (
    check_e1_1,
    check_e1_2,
    check_e1_3,
    parse_graduated_proofs,
    run_static_curation_checks,
)

SPEC = "spec-s5"
ORACLE = "oracle-s5"
PROOFS = ("proofs/01_happy.sh", "proofs/02_edge.sh")
GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.test",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.test",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
}


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-C", str(cwd), *args],
        env={**GIT_ENV, "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _msg(subject: str, extra: str = "") -> str:
    body = f"{subject}\n\nSpec: {SPEC}\nOracle: {ORACLE}\n"
    return body + extra


def _init_repo(tmp: Path) -> tuple[Path, str, str]:
    repo = tmp / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "t")
    _git(repo, "config", "user.email", "t@example.test")
    _write(repo / "src" / "app.py", "VALUE = 1\n")
    _write(repo / "test" / "test_old.py", "def test_old():\n    assert True\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD").strip()
    _write(repo / "src" / "app.py", "VALUE = 2\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "feat1")
    feat1 = _git(repo, "rev-parse", "HEAD").strip()
    _write(repo / "src" / "app.py", "VALUE = 3\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "feat2")
    contract = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "tag", "contract-tag", contract)
    patch1 = _git(repo, "diff", base, feat1)
    patch2 = _git(repo, "diff", feat1, contract)
    _write(repo / "test" / "test_graduated.py", "def test_happy():\n    assert True\n\nclass TestEdge:\n    def test_edge(self):\n        assert True\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "graduate")
    graduate = _git(repo, "rev-parse", "HEAD").strip()
    patch3 = _git(repo, "diff", contract, graduate)
    _git(repo, "checkout", "-q", "--detach", base)
    return repo, base, contract, patch1, patch2, patch3  # type: ignore[return-value]


def _plan(
    tmp: Path,
    patch1: str,
    patch2: str,
    patch3: str,
    *,
    review: str | None = None,
    graduate_extra: str | None = None,
    msg01: str | None = None,
) -> Path:
    root = tmp / "curation-plan"
    plan = root / "plan"
    plan.mkdir(parents=True)
    _write(root / "diff-risk-review.md", review or "# Diff risk\n\nNo residual issues.\n")
    _write(root / "backlog-proposal.md", "none\n")
    _write(plan / "01-serializer.patch", patch1)
    _write(plan / "01-serializer.msg", msg01 or _msg("feat(curation): apply serializer"))
    _write(plan / "02-followup.patch", patch2)
    _write(plan / "02-followup.msg", _msg("feat(curation): finish serializer"))
    extra = graduate_extra or (
        "Graduated-Proof: proofs/01_happy.sh → test/test_graduated.py::test_happy\n"
        "Graduated-Proof: proofs/02_edge.sh -> test/test_graduated.py::TestEdge::test_edge\n"
    )
    _write(plan / "03-graduate-tests.patch", patch3)
    _write(plan / "03-graduate-tests.msg", _msg("test(curation): graduate oracle proofs", extra))
    return root


@pytest.fixture
def happy(tmp_path: Path):
    repo, base, contract, p1, p2, p3 = _init_repo(tmp_path)
    plan = _plan(tmp_path, p1, p2, p3)
    return repo, base, contract, plan


def test_parse_both_arrows_and_class_nodes():
    text = (
        "Graduated-Proof: proofs/01_happy.sh → test/test_graduated.py::test_happy\n"
        "Graduated-Proof: 02_edge.sh -> test/nested/test_edge.py::TestEdge::test_edge\n"
    )
    rows = parse_graduated_proofs(text, oracle_proofs=PROOFS)
    assert [r.test_name for r in rows] == ["test_happy", "test_edge"]
    assert rows[1].test_file == "test/nested/test_edge.py"


@pytest.mark.parametrize(
    "node",
    [
        "test/../src/app.py::test_x",
        "/test/test_graduated.py::test_happy",
        "src/app.py::test_happy",
        "test/test_graduated.py",
        "test/test_graduated.py::",
        "test/test_graduated.py::test happy",
        "test/test_graduated.py::test_happy;rm",
    ],
)
def test_parse_rejects_traversal_and_malformed_nodes(node: str):
    text = f"Graduated-Proof: proofs/01_happy.sh → {node}\n"
    with pytest.raises(ValueError):
        parse_graduated_proofs(text, oracle_proofs=("proofs/01_happy.sh",))


def test_happy_path_e1_1_e1_2_e1_3(happy):
    repo, base, contract, plan = happy
    report = run_static_curation_checks(
        plan, repo, base, "contract-tag", spec_id=SPEC, oracle_id=ORACLE, oracle_proofs=PROOFS
    )
    assert report.ok, (report.e1_1.errors, report.e1_2.errors, report.e1_3.errors)
    assert report.e1_2.actual_tree == report.e1_2.expected_tree
    assert {g.proof_script for g in report.graduated} == set(PROOFS)


def test_e1_1_orphan_patch(happy, tmp_path: Path):
    repo, base, contract, plan = happy
    _write(plan / "plan" / "04-extra.patch", "diff --git a/x b/x\n")
    result = check_e1_1(plan, spec_id=SPEC, oracle_id=ORACLE, oracle_proofs=PROOFS)
    assert not result.ok
    assert any("orphan" in e for e in result.errors)


def test_e1_1_out_of_order_numbering(happy):
    repo, base, contract, plan = happy
    (plan / "plan" / "02-followup.patch").rename(plan / "plan" / "04-followup.patch")
    (plan / "plan" / "02-followup.msg").rename(plan / "plan" / "04-followup.msg")
    result = check_e1_1(plan, spec_id=SPEC, oracle_id=ORACLE, oracle_proofs=PROOFS)
    assert not result.ok
    assert any("contiguous" in e or "graduate-tests" in e for e in result.errors)


def test_e1_1_missing_spec_oracle(happy):
    repo, base, contract, plan = happy
    _write(plan / "plan" / "01-serializer.msg", "feat(curation): apply serializer\n")
    result = check_e1_1(plan, spec_id=SPEC, oracle_id=ORACLE, oracle_proofs=PROOFS)
    assert not result.ok
    assert any("Spec:" in e for e in result.errors)
    assert any("Oracle:" in e for e in result.errors)


def test_e1_1_missing_graduated_proof_for_edge(happy):
    repo, base, contract, plan = happy
    _write(
        plan / "plan" / "03-graduate-tests.msg",
        _msg(
            "test(curation): graduate oracle proofs",
            "Graduated-Proof: proofs/01_happy.sh → test/test_graduated.py::test_happy\n",
        ),
    )
    result = check_e1_1(plan, spec_id=SPEC, oracle_id=ORACLE, oracle_proofs=PROOFS)
    assert not result.ok
    assert any("02_edge.sh" in e for e in result.errors)


def test_e1_1_missing_waived_mutants_section(happy):
    repo, base, contract, plan = happy
    result = check_e1_1(
        plan, spec_id=SPEC, oracle_id=ORACLE, oracle_proofs=PROOFS, waived_mutants=["m1.patch"]
    )
    assert not result.ok
    assert any("Waived Mutants" in e for e in result.errors)


def test_e1_1_missing_legacy_diff(happy):
    repo, base, contract, plan = happy
    diff = "diff --git a/test/test_old.py b/test/test_old.py\n-old\n+new\n"
    result = check_e1_1(
        plan,
        spec_id=SPEC,
        oracle_id=ORACLE,
        oracle_proofs=PROOFS,
        modified_legacy_tests=["test/test_old.py"],
        modified_legacy_tests_diff=diff,
    )
    assert not result.ok
    assert any("Modified Legacy Tests" in e or "verbatim" in e for e in result.errors)


def test_e1_1_missing_same_family_section(happy):
    repo, base, contract, plan = happy
    result = check_e1_1(
        plan,
        spec_id=SPEC,
        oracle_id=ORACLE,
        oracle_proofs=PROOFS,
        same_family_pairs=["implementer/curator"],
    )
    assert not result.ok
    assert any("Same-Family Pairs" in e for e in result.errors)


def test_e1_2_one_byte_tree_mismatch(happy):
    repo, base, contract, plan = happy
    text = (plan / "plan" / "02-followup.patch").read_text(encoding="utf-8")
    (plan / "plan" / "02-followup.patch").write_text(text.replace("VALUE = 3", "VALUE = 4"), encoding="utf-8")
    result = check_e1_2(repo, base, "contract-tag", plan)
    assert not result.ok
    assert result.expected_tree and result.actual_tree
    assert result.expected_tree != result.actual_tree
    assert result.diff_paths


def test_e1_2_apply_failure_leaves_repo_clean(happy):
    repo, base, contract, plan = happy
    before = _git(repo, "status", "--porcelain")
    head = _git(repo, "rev-parse", "HEAD").strip()
    (plan / "plan" / "01-serializer.patch").write_text("this is not a patch\n", encoding="utf-8")
    result = check_e1_2(repo, base, "contract-tag", plan)
    assert not result.ok
    assert result.failing_patch == "01-serializer.patch"
    assert _git(repo, "status", "--porcelain") == before
    assert _git(repo, "rev-parse", "HEAD").strip() == head


def test_e1_3_modifying_existing_test(happy, tmp_path: Path):
    repo, base, contract, plan = happy
    _git(repo, "checkout", "-q", "--detach", "contract-tag")
    _write(repo / "test" / "test_old.py", "def test_old():\n    assert False\n")
    _git(repo, "add", "-A")
    bad = _git(repo, "diff", "--cached", "contract-tag")
    _git(repo, "checkout", "-q", "--detach", base)
    (plan / "plan" / "03-graduate-tests.patch").write_text(bad, encoding="utf-8")
    result = check_e1_3(repo, base, "contract-tag", plan, oracle_proofs=PROOFS)
    assert not result.ok


def test_e1_3_touching_src(happy):
    repo, base, contract, plan = happy
    _git(repo, "checkout", "-q", "--detach", "contract-tag")
    _write(repo / "src" / "foo.py", "X = 1\n")
    _git(repo, "add", "-A")
    bad = _git(repo, "diff", "--cached", "contract-tag")
    _git(repo, "checkout", "-q", "--detach", base)
    (plan / "plan" / "03-graduate-tests.patch").write_text(bad, encoding="utf-8")
    result = check_e1_3(repo, base, "contract-tag", plan, oracle_proofs=PROOFS)
    assert not result.ok
    assert any("src/foo.py" in p for p in result.diff_paths) or any("src/foo.py" in e for e in result.errors)
