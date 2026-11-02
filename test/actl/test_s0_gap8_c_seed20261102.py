# Authored-by: Grok (Cursor Auto), T1 R9, Reviewed-by: pending (independent GPT/Claude review required)
"""Killing tests for T1 shard c survivors (seed 20261102010000)."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
import pytest


def _git_env() -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_AUTHOR_NAME": "Gap8C",
        "GIT_AUTHOR_EMAIL": "gap8c@example.test",
        "GIT_COMMITTER_NAME": "Gap8C",
        "GIT_COMMITTER_EMAIL": "gap8c@example.test",
        "GIT_AUTHOR_DATE": "2026-11-02T00:00:00+0000",
        "GIT_COMMITTER_DATE": "2026-11-02T00:00:00+0000",
    }


def _init_git_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    env = _git_env()
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "init", "-q"],
        cwd=path,
        check=True,
        env=env,
    )
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "config", "user.name", "Gap8C"],
        cwd=path,
        check=True,
        env=env,
    )
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "config", "user.email", "gap8c@example.test"],
        cwd=path,
        check=True,
        env=env,
    )
    (path / "README").write_text("init\n", encoding="utf-8")
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "add", "README"],
        cwd=path,
        check=True,
        env=env,
    )
    subprocess.run(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-q",
            "-m",
            "init",
        ],
        cwd=path,
        check=True,
        env=env,
    )


def _sprint(tmp_path: Path):
    from actl.layout import Layout
    from actl.seq import reconstruct

    layout = Layout(tmp_path / "actl-root")
    tag = "2026-11-02_gap8c"
    layout.ensure_sprint_tree(tag)
    reconstruct(layout, tag)
    return layout, tag


def _write_jsonl_user(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"role": "user", "message": text}) + "\n", encoding="utf-8")


def test_write_meta_json_indent_2_kills_indent_3(tmp_path: Path) -> None:
    from actl.promote import _write_meta

    dest = tmp_path / "spec-001.md.meta.json"
    sha = "a" * 64
    _write_meta(dest, "spec", 1, None, sha)
    got = dest.read_text(encoding="utf-8")
    want = (
        json.dumps(
            {"kind": "spec", "parent": None, "seq": 1, "sha256": sha},
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    assert got == want
    assert "\n  " in got
    assert "\n   \"" not in got


def test_copy_tree_modes_proofs_and_not_or_kills_non_sh_chmod(tmp_path: Path) -> None:
    from actl.promote import _copy_tree_modes

    src = tmp_path / "src"
    dst = tmp_path / "dst"
    (src / "proofs").mkdir(parents=True)
    (src / "proofs" / "01.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    (src / "proofs" / "notes.txt").write_text("not a script\n", encoding="utf-8")
    (src / "extra.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    (src / "probe.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    _copy_tree_modes(src, dst)
    notes_mode = stat.S_IMODE(os.lstat(dst / "proofs" / "notes.txt").st_mode)
    extra_mode = stat.S_IMODE(os.lstat(dst / "extra.sh").st_mode)
    proof_mode = stat.S_IMODE(os.lstat(dst / "proofs" / "01.sh").st_mode)
    probe_mode = stat.S_IMODE(os.lstat(dst / "probe.sh").st_mode)
    assert notes_mode == 0o440
    assert extra_mode == 0o440
    assert proof_mode == 0o550
    assert probe_mode == 0o550


def test_promote_architect_inbox_mkdir_exist_ok_true_kills_false(tmp_path: Path) -> None:
    from actl.promote import promote_role

    layout, tag = _sprint(tmp_path)
    inbox = layout.inbox(tag, "challenger")
    assert inbox.is_dir()
    outbox = layout.outbox(tag, "architect")
    (outbox / "spec-draft.md").write_text("# Spec\nR1: ok\n", encoding="utf-8")
    result = promote_role(layout, tag, "architect")
    assert result["role"] == "architect"
    assert inbox.is_dir()


def test_promote_architect_inbox_mkdir_parents_true_kills_false(tmp_path: Path) -> None:
    import shutil

    from actl.promote import promote_role

    layout, tag = _sprint(tmp_path)
    shutil.rmtree(layout.mailboxes(tag) / "challenger")
    outbox = layout.outbox(tag, "architect")
    (outbox / "spec-draft.md").write_text("# Spec\nR1: ok\n", encoding="utf-8")
    result = promote_role(layout, tag, "architect")
    assert result["role"] == "architect"
    assert layout.inbox(tag, "challenger").is_dir()


def test_promote_challenger_proofs_and_not_or_kills_chmod_on_non_sh(tmp_path: Path) -> None:
    from actl.promote import promote_role
    from actl.seq import update_state

    layout, tag = _sprint(tmp_path)
    update_state(layout, tag, {"active_spec": "spec-001.md"})
    (layout.sprint_dir(tag) / "spec-001.md").write_text("# Spec\nR1\n", encoding="utf-8")
    draft = layout.outbox(tag, "challenger") / "oracle-draft"
    (draft / "proofs").mkdir(parents=True)
    (draft / "proofs" / "01.sh").write_text("#!/bin/bash\necho 1\n", encoding="utf-8")
    (draft / "proofs" / "notes.txt").write_text("readme\n", encoding="utf-8")
    (draft / "extra.sh").write_text("#!/bin/bash\necho x\n", encoding="utf-8")
    (draft / "probe.sh").write_text("#!/bin/bash\necho probe\n", encoding="utf-8")
    promote_role(layout, tag, "challenger")
    dest = layout.sprint_dir(tag) / "oracle-draft-001"
    notes_mode = stat.S_IMODE(os.lstat(dest / "proofs" / "notes.txt").st_mode)
    extra_mode = stat.S_IMODE(os.lstat(dest / "extra.sh").st_mode)
    assert notes_mode == 0o440
    assert extra_mode == 0o440


def test_validate_coverage_not_is_file_kills_not_deleted_when_proof_exists(
    tmp_path: Path,
) -> None:
    from actl.unpack import _validate_coverage

    staging = tmp_path / "staging"
    proofs = staging / "oracle-draft" / "proofs"
    proofs.mkdir(parents=True)
    (proofs / "01_public.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    text = "R1 -> proofs/01_public.sh\n"
    err = _validate_coverage(text, staging, "See R1 in the spec.\n")
    assert err is None


def test_check_shell_not_shebang_kills_not_deleted_on_present_shebang(
    tmp_path: Path,
) -> None:
    from actl.unpack import _check_shell

    script = tmp_path / "probe.sh"
    script.write_text("#!/bin/bash\nset -euo pipefail\necho ok\n", encoding="utf-8")
    err, warnings = _check_shell(script)
    assert err is None
    assert not any("shebang" in w for w in warnings)


def test_postparse_architect_review_eq_or_file_is_equivalent(tmp_path: Path) -> None:
    """unpack.py:567 purpose== vs != is equivalent given the inner is_file() guard.

    Inputs tried (unmutated): architect-review with and without oracle-decision.json;
    challenger with and without the file. Validation runs iff the file exists,
    matching `purpose != "architect-review" or file exists` because of the OR
    with is_file() plus the inner `if p.is_file()` (no extra side effects).
    """
    from actl.unpack import _postparse

    layout, tag = _sprint(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "oracle-draft").mkdir()
    errs, _warns = _postparse("challenger", staging, layout, tag)
    assert any(e.code == "E_MISSING_REQUIRED" for e in errs)
    decision = {
        "decision": "lock_oracle",
        "feedback": None,
    }
    (staging / "oracle-decision.json").write_text(json.dumps(decision), encoding="utf-8")
    errs2, _w2 = _postparse("challenger", staging, layout, tag)
    assert not any(e.code == "E_JSON" for e in errs2)


def test_atomic_swap_not_outbox_exists_kills_not_deleted_when_both_present(
    tmp_path: Path,
) -> None:
    import shutil

    from actl.unpack import _atomic_swap

    layout, tag = _sprint(tmp_path)
    role = "architect"
    outbox = layout.outbox(tag, role)
    outbox.mkdir(parents=True, exist_ok=True)
    (outbox / "old-out.txt").write_text("current-outbox\n", encoding="utf-8")
    prev = layout.mailboxes(tag) / f".{role}-outbox.prev"
    if prev.exists():
        shutil.rmtree(prev)
    prev.mkdir()
    (prev / "stale.txt").write_text("stale-prev\n", encoding="utf-8")
    staging = layout.mailboxes(tag) / f".{role}-staging-gap8c"
    staging.mkdir()
    (staging / "new.txt").write_text("staged\n", encoding="utf-8")
    _atomic_swap(layout, tag, role, staging)
    swapped = layout.outbox(tag, role)
    assert (swapped / "new.txt").read_text(encoding="utf-8") == "staged\n"
    assert not (swapped / "stale.txt").exists()
    assert not (swapped / "old-out.txt").exists()


def test_unpack_amend_or_glob_kills_and_when_leftover_amends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.unpack as unpack_mod

    layout, tag = _sprint(tmp_path)
    turn_dir = layout.turns_dir(tag) / "architect-1"
    turn_dir.mkdir(parents=True)
    bundle = {
        "bundle_sha256": "abcd1234" + ("0" * 56),
        "base_sha": "0" * 40,
        "solution_key_sha256": None,
        "purpose": "architect-intake",
        "turn_id": "architect-1",
        "role": "architect",
    }
    (turn_dir / "bundle.json").write_text(json.dumps(bundle), encoding="utf-8")
    (turn_dir / "amend-1.txt").write_bytes(b"AMEND-BODY")
    raw_file = tmp_path / "raw.txt"
    raw_file.write_bytes(b"RESPONSE-BODY")
    captured: dict[str, list[bytes]] = {}

    def fake_evaluate_parts(layout, tag, purpose, **kwargs):
        captured["parts"] = list(kwargs["parts"])
        return {"ok": False, "errors": [], "outputs": [], "warnings": []}

    monkeypatch.setattr(unpack_mod, "evaluate_parts", fake_evaluate_parts)
    unpack_mod.unpack(
        layout,
        tag,
        "architect-intake",
        turn_id="architect-1",
        file_path=str(raw_file),
        amend=False,
    )
    parts = captured.get("parts")
    assert parts is not None
    assert b"AMEND-BODY" in parts
    assert b"RESPONSE-BODY" in parts


def test_discover_repo_root_name_eq_src_kills_ne(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.verify import _discover_repo_root

    repo = tmp_path / "overlay"
    src = repo / "src"
    src.mkdir(parents=True)
    cfg = repo / "config"
    cfg.mkdir()
    (cfg / "secrets.toml").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr(sys, "path", [str(src)])
    found = _discover_repo_root()
    assert found == repo.resolve()


def test_run_o1_duration_ms_times_1000_kills_1001(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    oracle = tmp_path / "oracle"
    (oracle / "proofs").mkdir(parents=True)
    (oracle / "proofs" / "01.sh").write_text("#!/bin/bash\necho ok\n", encoding="utf-8")
    worktree = tmp_path / "wt"
    worktree.mkdir()
    ticks = iter([10.0, 11.5])
    monkeypatch.setattr(verify_mod.time, "monotonic", lambda: next(ticks))

    class _Proc:
        pid = 4242
        returncode = 0

        def communicate(self, timeout=None):
            return b"ok\n", b""

    monkeypatch.setattr(verify_mod.subprocess, "Popen", lambda *a, **k: _Proc())
    results = verify_mod.run_o1(oracle, worktree)
    assert len(results) == 1
    assert results[0].duration_ms == 1500


def test_run_o2_fail_is_not_none_kills_not_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    wt = tmp_path / "wt"
    (wt / "test").mkdir(parents=True)

    class _Proc:
        pid = 7
        returncode = 1

        def communicate(self, timeout=None):
            return b"", b""

    def fake_popen(argv, **kwargs):
        xml_arg = [a for a in argv if str(a).startswith("--junitxml=")][0]
        jpath = Path(str(xml_arg).split("=", 1)[1])
        jpath.write_text(
            """<?xml version="1.0"?>
<testsuite>
  <testcase classname="test_mod" name="test_fail">
    <failure message="UNIQUE_JUNIT_FAIL">boom</failure>
  </testcase>
</testsuite>
""",
            encoding="utf-8",
        )
        return _Proc()

    monkeypatch.setattr(verify_mod.subprocess, "Popen", fake_popen)
    results = verify_mod.run_o2(wt, repo_test_cmd="python3 -m pytest test -q")
    assert len(results) == 1
    assert results[0].failing_line is not None
    assert "UNIQUE_JUNIT_FAIL" in results[0].failing_line
    assert "test_fail" in results[0].id


def test_git_head_check_true_kills_false_on_nongit(tmp_path: Path) -> None:
    from actl.verify import _git_head

    empty = tmp_path / "not-a-repo"
    empty.mkdir()
    with pytest.raises(subprocess.CalledProcessError):
        _git_head(empty)


def test_git_head_check_true_returns_sha_on_real_repo(tmp_path: Path) -> None:
    from actl.verify import _git_head

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    head = _git_head(repo)
    assert len(head) == 40
    assert all(c in "0123456789abcdef" for c in head.lower())


def test_get_unique_session_files_not_empty_skip_kills_not_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    home = tmp_path / "cursor_home"
    uid = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    tpath = home / "projects" / "p1" / "agent-transcripts" / uid / "transcript.jsonl"
    _write_jsonl_user(tpath, "hello from home glob")
    fallback_root = tmp_path / "fallback"
    monkeypatch.setenv("ATOOLS_CURSOR_HOME", str(home))
    monkeypatch.setattr(
        storage,
        "TRANSCRIPTS_GLOB",
        str(fallback_root / "projects" / "*" / "agent-transcripts" / "*" / "*.jsonl"),
    )
    files = storage.get_unique_session_files()
    assert files
    assert uid in files[0]


def test_prompt_from_run_script_group_1_kills_group_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    meta = tmp_path / "session-meta"
    meta.mkdir()
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(meta))
    (meta / "demo.run.sh").write_text(
        "cursor-agent.sh demo-session 'hello captured prompt'\n",
        encoding="utf-8",
    )
    got = storage._prompt_from_run_script("demo")
    assert got == "hello captured prompt"


def test_resolve_session_by_name_or_empty_kills_and(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    uid = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    tpath = tmp_path / "projects" / "p" / "agent-transcripts" / uid / "transcript.jsonl"
    _write_jsonl_user(tpath, "unique prompt alpha")
    monkeypatch.setattr(
        storage,
        "get_unique_session_files",
        lambda: [str(tpath)],
    )
    monkeypatch.setattr(
        "sessions.reader.load_all_session_names",
        lambda: [{"session": "alpha-session", "prompt": "unique prompt alpha", "start_time": None}],
    )
    path, sid = storage.resolve_session_by_name("alpha-session", files=[str(tpath)])
    assert path == str(tpath)
    assert sid == uid


def test_resolve_session_by_name_len_prefix_eq_1_kills_ne(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    uid = "cccccccccccccccccccccccccccccccc"
    tpath = tmp_path / "projects" / "p" / "agent-transcripts" / uid / "transcript.jsonl"
    _write_jsonl_user(tpath, "unique prompt bravo")
    monkeypatch.setattr(
        "sessions.reader.load_all_session_names",
        lambda: [{"session": "bravo-full", "prompt": "unique prompt bravo", "start_time": None}],
    )
    path, sid = storage.resolve_session_by_name("bravo", files=[str(tpath)])
    assert path == str(tpath)
    assert sid == uid


def test_resolve_session_by_name_prefix_index_0_kills_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    uid = "dddddddddddddddddddddddddddddddd"
    tpath = tmp_path / "projects" / "p" / "agent-transcripts" / uid / "transcript.jsonl"
    _write_jsonl_user(tpath, "unique prompt charlie")
    monkeypatch.setattr(
        "sessions.reader.load_all_session_names",
        lambda: [{"session": "charlie-full", "prompt": "unique prompt charlie", "start_time": None}],
    )
    path, sid = storage.resolve_session_by_name("charlie", files=[str(tpath)])
    assert path == str(tpath)
    assert sid == uid


def _two_session_files(tmp_path: Path) -> list[str]:
    uids = [
        "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
        "ffffffffffffffffffffffffffffffff",
    ]
    paths = []
    for i, uid in enumerate(uids):
        p = tmp_path / "projects" / "p" / "agent-transcripts" / uid / "transcript.jsonl"
        _write_jsonl_user(p, f"query {i}")
        os.utime(p, (1_700_000_000 + i, 1_700_000_000 + i))
        paths.append(str(p))
    return sorted(paths, key=os.path.getmtime, reverse=True)


def test_resolve_session_path_idx_ge_1_kills_strict_lt_on_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    files = _two_session_files(tmp_path)
    monkeypatch.setattr(storage, "get_unique_session_files", lambda: files)
    fpath, sid = storage.resolve_session_path("1")
    assert fpath == files[0]
    assert sid == Path(files[0]).parent.name


def test_resolve_session_path_idx_le_len_kills_strict_lt_on_last(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    files = _two_session_files(tmp_path)
    monkeypatch.setattr(storage, "get_unique_session_files", lambda: files)
    fpath, sid = storage.resolve_session_path(str(len(files)))
    assert fpath == files[-1]
    assert sid == Path(files[-1]).parent.name


def test_delete_sessions_idx_ge_1_kills_strict_lt_on_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    files = _two_session_files(tmp_path)
    monkeypatch.setattr(storage, "get_unique_session_files", lambda: files)
    seen: list[str] = []

    def fake_glob(pat, *args, **kwargs):
        seen.append(str(pat))
        return []

    monkeypatch.setattr(storage.glob, "glob", fake_glob)
    storage.delete_sessions(["1"], dry_run=True, force=False)
    first_uid = Path(files[0]).parent.name
    assert any(first_uid[:8] in p for p in seen)


def test_delete_sessions_idx_le_len_kills_strict_lt_on_last(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    files = _two_session_files(tmp_path)
    monkeypatch.setattr(storage, "get_unique_session_files", lambda: files)
    seen: list[str] = []

    def fake_glob(pat, *args, **kwargs):
        seen.append(str(pat))
        return []

    monkeypatch.setattr(storage.glob, "glob", fake_glob)
    storage.delete_sessions([str(len(files))], dry_run=True, force=False)
    last_uid = Path(files[-1]).parent.name
    assert any(last_uid[:8] in p for p in seen)


def test_delete_sessions_confirm_not_in_y_kills_not_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    files = _two_session_files(tmp_path)
    victim = tmp_path / "victim-dir"
    victim.mkdir()
    (victim / "x.txt").write_text("keep-or-delete\n", encoding="utf-8")
    monkeypatch.setattr(storage, "get_unique_session_files", lambda: files)
    monkeypatch.setattr(
        storage.glob,
        "glob",
        lambda pat, *a, **k: [str(victim)] if str(pat).startswith("/root/.cursor/") else [],
    )
    monkeypatch.setattr("builtins.input", lambda *a, **k: "y")
    monkeypatch.setattr(storage, "_arouter_names_for_uuids", lambda ids: set())
    monkeypatch.setattr(storage, "_delete_arouter_metadata_names", lambda names: 0)
    deleted = storage.delete_sessions(["1"], dry_run=False, force=False)
    assert deleted >= 1
    assert not victim.exists()
