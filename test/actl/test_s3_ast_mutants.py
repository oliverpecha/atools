"""S3-E: diff-scoped AST mutants wired into qualify Q5."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
GOLDEN = REPO / "fixtures" / "golden"
TAG = "2026-10-16_public-profiles"


def _git_env() -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "LC_ALL": "C",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "actl",
        "GIT_AUTHOR_EMAIL": "actl@example.test",
        "GIT_COMMITTER_NAME": "actl",
        "GIT_COMMITTER_EMAIL": "actl@example.test",
        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00+0000",
        "GIT_COMMITTER_DATE": "2026-01-01T00:00:00+0000",
    }


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", "-C", str(cwd), *args],
        env=_git_env(),
        check=True,
        capture_output=True,
    )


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


def _golden_keyed_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    proc = subprocess.run(
        ["bash", str(GOLDEN / "build_golden.sh"), str(repo)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    base = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    subprocess.run(
        ["git", "-C", str(repo), "apply", str(GOLDEN / "sprint" / "solution_key.patch")],
        check=True,
        capture_output=True,
    )
    return repo, base


def test_added_python_lines_skips_tests_and_untouched_files(tmp_path):
    from actl.ast_mutants import added_python_lines, is_test_path

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    (repo / "src").mkdir()
    (repo / "tests").mkdir()
    (repo / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "src" / "keep.py").write_text("KEEP = 1\n", encoding="utf-8")
    (repo / "tests" / "test_app.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "base")
    base = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    (repo / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    (repo / "tests" / "test_app.py").write_text("def test_ok():\n    assert True\n\ndef test_new():\n    assert True\n", encoding="utf-8")
    added = added_python_lines(repo, base)
    assert set(added) == {"src/app.py"}
    assert added["src/app.py"] == {1}
    assert is_test_path("tests/test_app.py")
    assert is_test_path("pkg/test/helpers.py")
    assert not is_test_path("src/app.py")


def test_generate_mutants_is_deterministic_and_diff_scoped(tmp_path):
    from actl.ast_mutants import generate_mutants

    repo, base = _golden_keyed_repo(tmp_path)
    first = generate_mutants(repo, base)
    second = generate_mutants(repo, base)
    assert [row["name"] for row in first] == [row["name"] for row in second]
    assert first
    assert all(row["name"].startswith("ast:") for row in first)
    assert all(row["path"] in {"api/profile.py", "api/users.py"} for row in first)
    assert all("mutmut.mutation.trampoline" not in row["source"] for row in first)
    assert all("@_mutmut_mutated" not in row["source"] for row in first)
    avatar = [row for row in first if row["path"] == "api/profile.py" and row["line"] == 13]
    assert avatar
    assert generate_mutants(repo, base, limit=0) == []


def test_q5_records_ast_kill_and_survive_on_golden(tmp_path):
    from actl.ast_mutants import AST_PREFIX
    from actl.qualify import qualify_oracle
    from actl.schemas import validate

    layout = _install(tmp_path)
    doc = qualify_oracle(layout, TAG)
    assert validate("qualification", doc) == []
    ast_rows = [row for row in doc["mutants"] if str(row["name"]).startswith(AST_PREFIX)]
    challenger = [row for row in doc["mutants"] if str(row["name"]).endswith(".patch")]
    assert challenger
    assert ast_rows
    assert any(row["killed"] is True for row in ast_rows)
    survivors = [row["name"] for row in ast_rows if row["killed"] is False and row["apply_error"] is False]
    assert survivors
    by_name = {row["name"]: row for row in doc["mutants"]}
    assert by_name["contact_leak.patch"]["killed"] is True
    assert by_name["avatar_drop.patch"]["killed"] is False


def test_q5_skips_ast_execution_when_guards_fail(tmp_path, monkeypatch):
    from actl import qualify as q
    from actl.ast_mutants import AST_PREFIX

    layout = _install(tmp_path)
    sdir = layout.sprint_dir(TAG)
    scope = sdir / "oracle-draft-003" / "scope.txt"
    scope.write_text(scope.read_text(encoding="utf-8") + "ALLOW: test/test_hollow.py\n", encoding="utf-8")
    key = sdir / "solution_key-002.patch"
    hollow = (
        "diff --git a/test/test_hollow.py b/test/test_hollow.py\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/test/test_hollow.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+def test_hollow():\n"
        "+    pass\n"
    )
    key.write_text(key.read_text(encoding="utf-8") + hollow, encoding="utf-8")

    class _Step:
        def __init__(self, code: int) -> None:
            self.exit_code = code

    monkeypatch.setattr(q, "run_o1", lambda *_a, **_k: [_Step(1)])
    monkeypatch.setattr(q, "run_o2", lambda *_a, **_k: [_Step(0)])
    doc = q.qualify_oracle(layout, TAG)
    ast_rows = [row for row in doc["mutants"] if str(row["name"]).startswith(AST_PREFIX)]
    assert ast_rows
    assert all(row["killed"] is False and row["apply_error"] is False for row in ast_rows)
    assert doc["diagnostic_case"] == "solution_key_conflict"


def test_golden_clean_lock_passes_when_ast_kill_rate_meets_floor(tmp_path):
    from actl.ast_mutants import AST_PREFIX, MIN_AST_KILL_RATE, q5_passed
    from actl.qualify import lock_oracle, qualify_oracle

    layout = _install(tmp_path)
    draft = layout.sprint_dir(TAG) / "oracle-draft-003"
    (draft / "mutants" / "avatar_drop.patch").unlink()
    doc = qualify_oracle(layout, TAG)
    ast_rows = [row for row in doc["mutants"] if str(row["name"]).startswith(AST_PREFIX)]
    challenger = [row for row in doc["mutants"] if str(row["name"]).endswith(".patch")]
    killed = sum(1 for row in ast_rows if row["killed"] is True)
    assert ast_rows
    assert challenger and all(row["killed"] and not row["apply_error"] for row in challenger)
    assert killed / len(ast_rows) >= MIN_AST_KILL_RATE
    assert q5_passed(doc["mutants"]) is True
    assert doc["diagnostic_case"] == "none"
    locked = lock_oracle(layout, TAG)
    assert locked["locked"] is True


def test_weak_oracle_fails_q5_even_when_challenger_mutants_all_killed(tmp_path):
    from actl.ast_mutants import AST_PREFIX, MIN_AST_KILL_RATE, q5_passed
    from actl.qualify import lock_oracle, qualify_oracle

    layout = _install(tmp_path)
    draft = layout.sprint_dir(TAG) / "oracle-draft-003"
    (draft / "mutants" / "avatar_drop.patch").unlink()
    (draft / "proofs" / "01_public.sh").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    doc = qualify_oracle(layout, TAG)
    ast_rows = [row for row in doc["mutants"] if str(row["name"]).startswith(AST_PREFIX)]
    challenger = [row for row in doc["mutants"] if str(row["name"]).endswith(".patch")]
    killed = sum(1 for row in ast_rows if row["killed"] is True)
    assert challenger and all(row["killed"] and not row["apply_error"] for row in challenger)
    assert ast_rows
    assert killed / len(ast_rows) < MIN_AST_KILL_RATE
    assert q5_passed(doc["mutants"]) is False
    assert doc["diagnostic_case"] == "pure_oracle_failure"
    routed = lock_oracle(layout, TAG)
    assert routed["locked"] is False
    assert routed["route"] == "architect_review"


def test_q5_passed_requires_challenger_and_ast_floor():
    from actl.ast_mutants import q5_passed

    assert q5_passed([]) is True
    challenger = [{"name": "contact_leak.patch", "killed": True, "apply_error": False}]
    assert q5_passed(challenger) is True
    weak_ast = challenger + [
        {"name": f"ast:api.profile.py:13:{i:03d}", "killed": i < 7, "apply_error": False} for i in range(10)
    ]
    assert q5_passed(weak_ast) is False
    strong_ast = challenger + [
        {"name": f"ast:api.profile.py:13:{i:03d}", "killed": i < 8, "apply_error": False} for i in range(10)
    ]
    assert q5_passed(strong_ast) is True
    apply_err = challenger + [{"name": "ast:api.profile.py:13:000", "killed": True, "apply_error": True}]
    assert q5_passed(apply_err) is False
    unkilled_patch = [{"name": "avatar_drop.patch", "killed": False, "apply_error": False}]
    assert q5_passed(unkilled_patch) is False


def test_generate_mutants_stride_samples_without_truncated_sentinel(tmp_path):
    from actl.ast_mutants import generate_mutants

    repo, base = _golden_keyed_repo(tmp_path)
    full = generate_mutants(repo, base)
    sampled = generate_mutants(repo, base, limit=5)
    assert len(full) > 5
    assert len(sampled) == 5
    assert all(row["name"].startswith("ast:") and "truncated" not in row["name"] for row in sampled)
    assert len({row["name"] for row in sampled}) == 5
    expected = [full[(i * len(full)) // 5]["name"] for i in range(5)]
    assert [row["name"] for row in sampled] == expected
    assert len({(row["path"], row["line"]) for row in sampled}) >= 3
    assert sampled[0]["name"] != sampled[-1]["name"]
    assert sampled[0]["name"] == full[0]["name"]
    assert sampled[-1]["name"] == full[(4 * len(full)) // 5]["name"]


def test_ast_proofs_short_circuit_on_first_nonzero_script(tmp_path, monkeypatch):
    from actl import ast_mutants as am

    repo, base = _golden_keyed_repo(tmp_path)
    draft = tmp_path / "draft"
    proofs = draft / "proofs"
    proofs.mkdir(parents=True)
    (proofs / "01_first.sh").write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
    (proofs / "02_second.sh").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    (draft / "probe.sh").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    seen: list[str] = []

    def _fake_run_o1(oracle, wt, timeout_s=60, target_cmd=None):
        names = sorted(p.name for p in (Path(oracle) / "proofs").glob("*.sh"))
        if (Path(oracle) / "probe.sh").is_file():
            names.append("probe.sh")
        seen.extend(names)

        class _Step:
            exit_code = 1 if names == ["01_first.sh"] else 0

        return [_Step()]

    monkeypatch.setattr(am, "run_o1", _fake_run_o1)
    key = tmp_path / "solution_key.patch"
    subprocess.run(
        ["git", "-C", str(repo), "diff", base],
        check=True,
        capture_output=True,
    )
    # Re-apply via checkout of current dirty tree: write a dummy key that git apply can use.
    diff = subprocess.check_output(["git", "-C", str(repo), "diff", base])
    key.write_bytes(diff)
    subprocess.run(["git", "-C", str(repo), "checkout", "--", "."], check=True, capture_output=True)

    def _apply(wt: Path, patch: Path) -> bool:
        proc = subprocess.run(
            ["git", "-C", str(wt), "apply", str(patch)],
            capture_output=True,
        )
        return proc.returncode == 0

    rows = am.ast_mutant_rows(repo, base, key, draft, True, _apply, timeout_s=5, limit=3)
    assert rows
    assert all(row["killed"] is True for row in rows)
    assert seen
    assert set(seen) == {"01_first.sh"}
    assert "02_second.sh" not in seen
    assert "probe.sh" not in seen


def test_bounds_and_timeout_constants():
    from actl import ast_mutants as am

    assert am.MAX_MUTANTS <= 64
    assert am.PROOF_TIMEOUT_S <= 30
    assert am.MIN_AST_KILL_RATE == 0.80
    assert am.MAX_MUTANTS >= 1
    assert am.PROOF_TIMEOUT_S >= 1
