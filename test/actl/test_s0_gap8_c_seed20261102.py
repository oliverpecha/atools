# Authored-by: Grok (Cursor Auto), T1 R10, Reviewed-by: pending (R10 delta review)
"""Killing tests for T1 shard c survivors (seed 20261102010000)."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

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


def test_check_shell_missing_pipefail_warns_when_shebang_present(
    tmp_path: Path,
) -> None:
    from actl.unpack import _check_shell

    script = tmp_path / "probe.sh"
    script.write_text("#!/bin/bash\necho ok\n", encoding="utf-8")
    err, warnings = _check_shell(script)
    assert err is None
    assert any("pipefail" in w for w in warnings)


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


def test_read_input_bytes_drawer_no_bundle_one_file_raises_usage(
    tmp_path: Path,
) -> None:
    from actl.errors import UsageError
    from actl.unpack import read_input_bytes

    drawer = tmp_path / "drawer"
    drawer.mkdir()
    (drawer / "payload.bin").write_bytes(b"ONLY-ONE")
    with pytest.raises(UsageError, match="No response"):
        read_input_bytes(file_path=None, paste=False, drawer=str(drawer))


def test_read_input_bytes_drawer_others_and_excludes_bundle_txt(
    tmp_path: Path,
) -> None:
    from actl.unpack import read_input_bytes

    drawer = tmp_path / "drawer"
    drawer.mkdir()
    (drawer / "bundle.txt").write_bytes(b"BUNDLE")
    (drawer / "payload.bin").write_bytes(b"PAYLOAD")
    raw, got = read_input_bytes(file_path=None, paste=False, drawer=str(drawer))
    assert raw == b"PAYLOAD"
    assert got == drawer


def test_required_error_nonimported_missing_spec_draft_kills_not_deleted(
    tmp_path: Path,
) -> None:
    from actl.seq import update_state
    from actl.unpack import _required_error

    layout, tag = _sprint(tmp_path)
    staging = tmp_path / "staging-nonimp"
    staging.mkdir()
    (staging / "sprint.toml").write_text('live_run = "none"\n', encoding="utf-8")
    (staging / "solution_key.patch").write_text("diff --git a/x b/x\n", encoding="utf-8")
    err = _required_error("architect-intake", staging, layout, tag)
    assert err is not None
    assert err.code == "E_MISSING_REQUIRED"

    (layout.sprint_toml(tag)).write_text('spec_source = "imported"\n', encoding="utf-8")
    update_state(layout, tag, {"active_spec": "spec-001.md"})
    (layout.sprint_dir(tag) / "spec-001.md").write_text("# imported\n", encoding="utf-8")
    err_imp = _required_error("architect-intake", staging, layout, tag)
    assert err_imp is None


def test_cli_oserror_wrapper_argv_slice_1_kills_2(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import actl.cli as cli_mod
    import actl.unpack as unpack_mod  # noqa: F401 — install argv wrapper

    captured: dict[str, str] = {}

    def fake_discover(subparsers):
        p = subparsers.add_parser("unpack")
        p.add_argument("--sprint", default="")

        def func(args, layout):
            captured["command"] = args.command
            captured["sprint"] = args.sprint
            return 0

        p.set_defaults(func=func)
        return ["cmd_unpack"]

    monkeypatch.setattr(cli_mod, "discover_commands", fake_discover)
    monkeypatch.setattr(cli_mod, "Layout", lambda *a, **k: object())
    monkeypatch.setattr(sys, "argv", ["actl", "unpack", "--sprint", "2026-11-02_gap8c"])
    rc = cli_mod.main(None)
    assert rc == 0
    assert captured.get("command") == "unpack"
    assert captured.get("sprint") == "2026-11-02_gap8c"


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
    monkeypatch.setattr(verify_mod, "time", SimpleNamespace(monotonic=lambda: next(ticks)))

    class _Proc:
        pid = 4242
        returncode = 0

        def communicate(self, timeout=None):
            return b"ok\n", b""

    monkeypatch.setattr(
        verify_mod,
        "subprocess",
        SimpleNamespace(
            Popen=lambda *a, **k: _Proc(),
            DEVNULL=subprocess.DEVNULL,
            PIPE=subprocess.PIPE,
            STDOUT=subprocess.STDOUT,
            TimeoutExpired=subprocess.TimeoutExpired,
        ),
    )
    results = verify_mod.run_o1(oracle, worktree)
    assert len(results) == 1
    assert results[0].duration_ms == 1500


def test_run_o1_output_sha256_or_empty_kills_and(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    oracle = tmp_path / "oracle"
    (oracle / "proofs").mkdir(parents=True)
    (oracle / "proofs" / "01.sh").write_text("#!/bin/bash\necho ok\n", encoding="utf-8")
    worktree = tmp_path / "wt"
    worktree.mkdir()
    raw = b"non-empty-o1-bytes\n"

    class _Proc:
        pid = 4242
        returncode = 0

        def communicate(self, timeout=None):
            return raw, b""

    monkeypatch.setattr(verify_mod, "time", SimpleNamespace(monotonic=lambda: 1.0))
    monkeypatch.setattr(
        verify_mod,
        "subprocess",
        SimpleNamespace(
            Popen=lambda *a, **k: _Proc(),
            DEVNULL=subprocess.DEVNULL,
            PIPE=subprocess.PIPE,
            STDOUT=subprocess.STDOUT,
            TimeoutExpired=subprocess.TimeoutExpired,
        ),
    )
    results = verify_mod.run_o1(oracle, worktree)
    assert len(results) == 1
    assert results[0].output_sha256 == hashlib.sha256(raw).hexdigest()
    assert results[0].output_sha256 != hashlib.sha256(b"").hexdigest()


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

    monkeypatch.setattr(
        verify_mod,
        "subprocess",
        SimpleNamespace(
            Popen=fake_popen,
            DEVNULL=subprocess.DEVNULL,
            PIPE=subprocess.PIPE,
            STDOUT=subprocess.STDOUT,
            TimeoutExpired=subprocess.TimeoutExpired,
        ),
    )
    results = verify_mod.run_o2(wt, repo_test_cmd="python3 -m pytest test -q")
    assert len(results) == 1
    assert results[0].failing_line is not None
    assert "UNIQUE_JUNIT_FAIL" in results[0].failing_line
    assert "test_fail" in results[0].id


def test_git_head_check_true_kills_false_on_nongit(tmp_path: Path) -> None:
    from actl.verify import _git_head

    empty = tmp_path / "not-a-repo"
    empty.mkdir()
    (empty / ".git").mkdir()
    with pytest.raises(subprocess.CalledProcessError):
        _git_head(empty)


def test_git_head_check_true_returns_sha_on_real_repo(tmp_path: Path) -> None:
    from actl.verify import _git_head

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    head = _git_head(repo)
    assert len(head) == 40
    assert all(c in "0123456789abcdef" for c in head.lower())


def test_prior_attempt_diff_base_to_head_when_worktree_present(
    tmp_path: Path,
) -> None:
    import importlib.util

    from actl.layout import Layout
    from actl.verify import _git_diff, _scrub_secrets, verify_impl

    helper = Path(__file__).resolve().parent / "test_verify_s1.py"
    spec = importlib.util.spec_from_file_location("_gap8c_verify_s1", helper)
    vs1 = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(vs1)
    sdir, wt = vs1._setup_golden_sandbox(tmp_path, "good.patch")
    layout = Layout(sdir)
    res = verify_impl(layout, vs1.TAG, closure_path=None, worktree=wt)
    assert res.get("exit_code") == 1
    prior_path = layout.inbox(vs1.TAG, "implementer") / "prior_attempt.json"
    prior = json.loads(prior_path.read_text(encoding="utf-8"))
    contract = json.loads(
        (layout.sprint_dir(vs1.TAG) / "contract-005.json").read_text(encoding="utf-8")
    )
    want = _scrub_secrets(_git_diff(wt, contract["base_sha"]))
    assert want
    assert prior["diff"] == want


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


def test_get_unique_session_files_keeps_non_transcript_jsonl_basename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    home = tmp_path / "cursor_home"
    uid = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    tpath = home / "projects" / "p1" / "agent-transcripts" / uid / "other.jsonl"
    _write_jsonl_user(tpath, "hello from other basename")
    monkeypatch.setenv("ATOOLS_CURSOR_HOME", str(home))
    files = storage.get_unique_session_files()
    assert files
    assert Path(files[0]).name == "other.jsonl"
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
        lambda: [
            {"session": "bravo-one", "prompt": "unique prompt bravo", "start_time": None},
            {"session": "bravo-two", "prompt": "unique prompt bravo-b", "start_time": None},
        ],
    )
    with pytest.raises(storage.AmbiguousSessionError):
        storage.resolve_session_by_name("bravo", files=[str(tpath)])
    path, sid = storage.resolve_session_by_name("nomatch", files=[str(tpath)])
    assert path is None
    assert sid is None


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


def test_match_start_time_uid_prefix_8_kills_9(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    uid = "abcdefgh" + ("0" * 24)
    tpath = tmp_path / "projects" / "p" / "agent-transcripts" / uid / "transcript.jsonl"
    _write_jsonl_user(tpath, "no prompt overlap zzzzzz")
    seen: list[str] = []

    def spy_meta(uuid_str: str):
        seen.append(uuid_str)
        return {"created_ms": 1_700_000_000_000}

    monkeypatch.setattr("sessions.reader.get_session_meta", spy_meta)
    monkeypatch.setattr(
        "sessions.reader.enrich_meta_from_transcript",
        lambda meta, p: meta,
    )
    monkeypatch.setattr(
        "sessions.reader.load_all_session_names",
        lambda: [{"session": "timed", "prompt": "", "start_time": 1_700_000_000.0}],
    )
    path, sid = storage.resolve_session_by_name("timed", files=[str(tpath)])
    assert path == str(tpath)
    assert sid == uid
    assert seen
    assert seen[0] == uid[:8]
    assert len(seen[0]) == 8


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


def test_resolve_session_path_latest_files_0_kills_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    files = _two_session_files(tmp_path)
    monkeypatch.setattr(storage, "get_unique_session_files", lambda: files)
    fpath, sid = storage.resolve_session_path("latest")
    assert fpath == files[0]
    assert sid == Path(files[0]).parent.name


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

    monkeypatch.setattr(storage, "glob", SimpleNamespace(glob=fake_glob))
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

    monkeypatch.setattr(storage, "glob", SimpleNamespace(glob=fake_glob))
    storage.delete_sessions([str(len(files))], dry_run=True, force=False)
    last_uid = Path(files[-1]).parent.name
    assert any(last_uid[:8] in p for p in seen)


def test_delete_sessions_confirm_y_deletes_proxy_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    files = _two_session_files(tmp_path)
    victim = tmp_path / "victim-dir"
    victim.mkdir()
    (victim / "x.txt").write_text("keep-or-delete\n", encoding="utf-8")
    monkeypatch.setattr(storage, "get_unique_session_files", lambda: files)

    def fake_glob(pat, *args, **kwargs):
        if str(pat).startswith("/root/.cursor/"):
            return [str(victim)]
        return []

    deleted_targets: set[Path] = set()

    def fake_rmtree(d, ignore_errors=True):
        deleted_targets.add(Path(d).resolve())

    monkeypatch.setattr(storage, "glob", SimpleNamespace(glob=fake_glob))
    monkeypatch.setattr(storage, "shutil", SimpleNamespace(rmtree=fake_rmtree))
    monkeypatch.setattr(storage, "input", lambda *a, **k: "y", raising=False)
    monkeypatch.setattr(storage, "_arouter_names_for_uuids", lambda ids: set())
    monkeypatch.setattr(storage, "_delete_arouter_metadata_names", lambda names: 0)
    deleted = storage.delete_sessions(["1"], dry_run=False, force=False)
    assert deleted >= 1
    assert deleted_targets == {victim.resolve()}


def test_delete_sessions_reclaimable_1024_based_mb_kills_1025(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from sessions import storage

    files = _two_session_files(tmp_path)
    victim = tmp_path / "victim-dir"
    victim.mkdir()
    (victim / "blob.bin").write_bytes(b"x" * 1_054_000)
    monkeypatch.setattr(storage, "get_unique_session_files", lambda: files)
    monkeypatch.setattr(
        storage,
        "glob",
        SimpleNamespace(glob=lambda pat, *a, **k: [str(victim)] if str(pat).startswith("/root/.cursor/") else []),
    )
    storage.delete_sessions(["1"], dry_run=True, force=False)
    out = capsys.readouterr().out
    assert "1.01 MB" in out


def test_delete_sessions_confirm_n_returns_0_victim_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sessions import storage

    files = _two_session_files(tmp_path)
    victim = tmp_path / "victim-dir"
    victim.mkdir()
    (victim / "x.txt").write_text("must-remain\n", encoding="utf-8")
    monkeypatch.setattr(storage, "get_unique_session_files", lambda: files)
    monkeypatch.setattr(
        storage,
        "glob",
        SimpleNamespace(glob=lambda pat, *a, **k: [str(victim)] if str(pat).startswith("/root/.cursor/") else []),
    )
    monkeypatch.setattr(storage, "input", lambda *a, **k: "n", raising=False)
    monkeypatch.setattr(storage, "_arouter_names_for_uuids", lambda ids: set())
    monkeypatch.setattr(storage, "_delete_arouter_metadata_names", lambda names: 0)
    deleted = storage.delete_sessions(["1"], dry_run=False, force=False)
    assert deleted == 0
    assert victim.exists()
    assert (victim / "x.txt").is_file()
