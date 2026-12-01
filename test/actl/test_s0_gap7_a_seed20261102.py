# Authored-by: Grok (Cursor Auto), R7/R8, Reviewed-by: GPT-6 (changes below applied)
"""Hermetic tests that pass on the unmutated merged tree and fail under listed mutants."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

_SAVED_PATH = list(sys.path)
_SRC = str(Path(__file__).resolve().parents[2] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from actl import bundle, cmd_bundle, cmd_dispatch_impl, cmd_promote, cmd_unpack  # noqa: E402
from actl.errors import UsageError  # noqa: E402
from actl.layout import Layout  # noqa: E402
import router.process as router_process  # noqa: E402

sys.path[:] = _SAVED_PATH

TAG = "2026-01-02_gap7a"
SHA64 = "0123456789abcdef" * 4
PHRASE = "the following arguments are required"


def _ns(**kw):
    base = dict(
        purpose="architect-intake",
        sprint=TAG,
        out=None,
        osc52=False,
        clip=False,
        include=[],
        max_chars=200000,
        model="gpt-test",
        json=False,
    )
    base.update(kw)
    return argparse.Namespace(**base)


def _bundle_doc(text="hello\n"):
    return {
        "turn_id": "architect-1",
        "role": "architect",
        "purpose": "architect-intake",
        "turn_dir": "/t",
        "bundle_path": "/t/bundle.txt",
        "bundle_sha256": SHA64,
        "sentinel": f'<<<END_RESPONSE bundle="{SHA64[:8]}">>>',
        "chars": len(text),
        "files": [],
        "model_hint": "unknown",
        "bundle_text": text,
    }


def _silence_bundle(monkeypatch, text="hello\n"):
    monkeypatch.setattr(cmd_bundle, "bundle_turn", lambda *a, **k: _bundle_doc(text))
    monkeypatch.setattr(cmd_bundle, "emit_helpers", lambda *a, **k: None)


def _state(**over):
    doc = {
        "run_id": "run-gap7a000001",
        "sprint_tag": TAG,
        "repo": "target-repo",
        "seq": 0,
        "epoch": 1,
        "status": "running",
        "active_stage": "implementer",
        "active_spec": "spec-001.md",
        "active_solution_key": "solution_key-001.patch",
        "active_oracle_draft": None,
        "active_oracle": None,
        "active_contract": "contract-005.json",
        "attempts": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "closures_submitted": 0,
        "hard_caps_tripped": 0,
        "grants": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "tmux_sessions": [],
    }
    doc.update(over)
    return doc


def _write_sprint(layout: Layout, *, exposure="full", state=None):
    layout.ensure_sprint_tree(TAG)
    sdir = layout.sprint_dir(TAG)
    (sdir / "sprint.toml").write_text(
        "repo = \"target-repo\"\n"
        f"base_sha = \"{'a' * 40}\"\n"
        f"solution_key_exposure = \"{exposure}\"\n",
        encoding="utf-8",
    )
    (sdir / "spec-001.md").write_text("# spec\n", encoding="utf-8")
    (sdir / "solution_key-001.patch").write_text("diff --git a/x b/x\n", encoding="utf-8")
    (sdir / "contract-005.json").write_text(
        json.dumps({"base_sha": "a" * 40, "id": "contract-005"}) + "\n",
        encoding="utf-8",
    )
    layout.state_file(TAG).write_text(json.dumps(state or _state()) + "\n", encoding="utf-8")
    return layout


def _git_stub(monkeypatch, unset_rc=0):
    def fake_run(cmd, **kw):
        argv = [str(x) for x in cmd]
        rc = 0
        stdout = b"" if not kw.get("text") else ""
        stderr = b"" if not kw.get("text") else ""
        if "clone" in argv:
            dest = Path(argv[-1])
            dest.mkdir(parents=True, exist_ok=True)
            (dest / ".git" / "hooks").mkdir(parents=True, exist_ok=True)
        elif "--unset-all" in argv:
            rc = unset_rc
            if rc:
                stderr = b"error: key not found" if not kw.get("text") else "error: key not found"
        cp = subprocess.CompletedProcess(argv, rc, stdout=stdout, stderr=stderr)
        if kw.get("check") and rc != 0:
            raise subprocess.CalledProcessError(rc, argv, output=stdout, stderr=stderr)
        return cp

    proxy = types.SimpleNamespace(
        run=fake_run,
        DEVNULL=subprocess.DEVNULL,
        CalledProcessError=subprocess.CalledProcessError,
    )
    monkeypatch.setattr(cmd_dispatch_impl, "subprocess", proxy)


def _patch_tmux(monkeypatch, active=None):
    monkeypatch.setattr(router_process, "list_active_tmux_sessions", lambda: list(active or []))


def _seed_target_repo(layout: Layout) -> str:
    repo = layout.target_repo
    repo.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update(
        {
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_SYSTEM": "/dev/null",
            "GIT_AUTHOR_NAME": "gap7",
            "GIT_AUTHOR_EMAIL": "gap7@test",
            "GIT_COMMITTER_NAME": "gap7",
            "GIT_COMMITTER_EMAIL": "gap7@test",
        }
    )
    git = ["git", "-c", "core.hooksPath=/dev/null"]
    subprocess.run([*git, "init", "-q"], cwd=repo, check=True, env=env, capture_output=True)
    (repo / "README").write_text("x\n", encoding="utf-8")
    subprocess.run([*git, "add", "README"], cwd=repo, check=True, env=env, capture_output=True)
    subprocess.run(
        [*git, "commit", "-q", "--allow-empty", "-m", "init"],
        cwd=repo,
        check=True,
        env=env,
        capture_output=True,
    )
    sha = subprocess.run(
        [*git, "rev-parse", "HEAD"],
        cwd=repo,
        check=True,
        env=env,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return sha


def _dispatch_args(**kw):
    base = dict(
        sprint=TAG,
        mode="detach",
        tier="balanced",
        engine="cursor",
        no_run=True,
        strict_tripwire=False,
        json=False,
    )
    base.update(kw)
    return argparse.Namespace(**base)


def test_gap7_default_max_chars_is_exactly_200000():
    assert bundle.DEFAULT_MAX_CHARS == 200000
    parser = argparse.ArgumentParser()
    sp = parser.add_subparsers(dest="cmd")
    cmd_bundle.register(sp)
    args = parser.parse_args(["bundle", "architect-intake", "--sprint", TAG])
    assert args.max_chars == 200000


def test_gap7_empty_include_raises_invalid_path(tmp_path, monkeypatch):
    lay = Layout(tmp_path / "g")
    lay.ensure_base_tree()
    sha = _seed_target_repo(lay)
    monkeypatch.setattr(
        bundle,
        "_git",
        lambda *_a, **_k: subprocess.CompletedProcess(["git"], 0, stdout="", stderr=""),
    )
    with pytest.raises(UsageError, match=r"Invalid --include path: ''"):
        bundle._resolve_include(lay, sha, "")


def test_gap7_challenger_includes_active_spec_when_bytes_present(tmp_path):
    lay = Layout(tmp_path / "g")
    lay.ensure_sprint_tree(TAG)
    spec = lay.sprint_dir(TAG) / "spec-001.md"
    spec.write_text("spec-body\n", encoding="utf-8")
    text, files = bundle._purpose_context(
        lay, TAG, "challenger", {"active_spec": "spec-001.md"}, {}, []
    )
    assert any(f["path"] == "spec-001.md" for f in files)
    assert "spec-body" in text


def test_gap7_challenger_qualification_selects_last_sorted(tmp_path):
    lay = Layout(tmp_path / "g")
    lay.ensure_sprint_tree(TAG)
    sdir = lay.sprint_dir(TAG)
    (sdir / "qualification-001.json").write_text("{\"n\":1}\n", encoding="utf-8")
    (sdir / "qualification-002.json").write_text("{\"n\":2}\n", encoding="utf-8")
    _text, files = bundle._purpose_context(lay, TAG, "challenger", {}, {}, [])
    paths = [f["path"] for f in files]
    assert "qualification-002.json" in paths
    assert "qualification-001.json" not in paths


def test_gap7_emit_helpers_clip_default_does_not_copy(monkeypatch):
    calls = []
    monkeypatch.setattr(bundle, "_clip_copy", lambda t: calls.append(t))
    monkeypatch.setattr(bundle, "_write_osc52", lambda t: calls.append(("osc", t)))
    bundle.emit_helpers("payload")
    assert calls == []


def test_gap7_omitted_model_prints_unknown_note(tmp_path, monkeypatch, capsys):
    _silence_bundle(monkeypatch)
    lay = Layout(tmp_path / "g")
    rc = cmd_bundle.handler(_ns(model=None), lay)
    _out, err = capsys.readouterr()
    assert rc == 0
    assert "model omitted" in err
    assert "unknown" in err


def test_gap7_out_dash_writes_stdout_not_dash_file(tmp_path, monkeypatch, capsys):
    _silence_bundle(monkeypatch, "bundle-body\n")
    monkeypatch.chdir(tmp_path)
    lay = Layout(tmp_path / "g")
    rc = cmd_bundle.handler(_ns(out="-"), lay)
    out, _err = capsys.readouterr()
    assert rc == 0
    assert not (tmp_path / "-").exists()
    assert out.startswith("bundle-body")


def test_gap7_out_dash_does_not_double_existing_newline(tmp_path, monkeypatch, capsys):
    _silence_bundle(monkeypatch, "bundle-body\n")
    monkeypatch.chdir(tmp_path)
    lay = Layout(tmp_path / "g")
    rc = cmd_bundle.handler(_ns(out="-"), lay)
    out, _err = capsys.readouterr()
    assert rc == 0
    assert out.startswith("bundle-body\n")
    assert not out.startswith("bundle-body\n\n")


def test_gap7_ok_summary_emitted_when_out_is_not_stdout(tmp_path, monkeypatch, capsys):
    _silence_bundle(monkeypatch)
    lay = Layout(tmp_path / "g")
    rc = cmd_bundle.handler(_ns(out=None, json=False), lay)
    out, _err = capsys.readouterr()
    assert rc == 0
    assert "ok turn=architect-1" in out
    assert "chars=" in out


def test_gap7_ok_summary_sha256_prefix_is_twelve_hex(tmp_path, monkeypatch, capsys):
    _silence_bundle(monkeypatch)
    lay = Layout(tmp_path / "g")
    rc = cmd_bundle.handler(_ns(out=None), lay)
    out, _err = capsys.readouterr()
    assert rc == 0
    assert f"sha256={SHA64[:12]}…" in out
    assert f"sha256={SHA64[:13]}…" not in out


def test_gap7_recorded_live_tmux_blocks_dispatch(tmp_path, monkeypatch):
    lay = _write_sprint(
        Layout(tmp_path / "g"),
        state=_state(tmux_sessions=["impl-gap7a-dead-001"]),
    )
    _patch_tmux(monkeypatch, ["impl-gap7a-dead-001"])
    _git_stub(monkeypatch)
    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.delenv("TMUX_PANE", raising=False)
    with pytest.raises(UsageError, match="live tmux session already recorded"):
        cmd_dispatch_impl.handler(_dispatch_args(), lay)


def test_gap7_valid_generated_session_name_is_accepted(tmp_path, monkeypatch):
    lay = _write_sprint(Layout(tmp_path / "g"))
    _patch_tmux(monkeypatch, [])
    _git_stub(monkeypatch)
    monkeypatch.delenv("TMUX", raising=False)
    rc = cmd_dispatch_impl.handler(_dispatch_args(no_run=True), lay)
    assert rc == 0


def test_gap7_unset_hookspath_ignores_git_failure(tmp_path, monkeypatch):
    lay = _write_sprint(Layout(tmp_path / "g"))
    _patch_tmux(monkeypatch, [])
    _git_stub(monkeypatch, unset_rc=5)
    monkeypatch.delenv("TMUX", raising=False)
    rc = cmd_dispatch_impl.handler(_dispatch_args(no_run=True), lay)
    assert rc == 0


def test_gap7_hidden_exposure_does_not_stage_solution_key(tmp_path, monkeypatch):
    lay = _write_sprint(Layout(tmp_path / "g"), exposure="hidden")
    _patch_tmux(monkeypatch, [])
    _git_stub(monkeypatch)
    monkeypatch.delenv("TMUX", raising=False)
    rc = cmd_dispatch_impl.handler(_dispatch_args(no_run=True), lay)
    assert rc == 0
    inbox = lay.inbox(TAG, "implementer")
    assert not (inbox / "solution_key.patch").exists()


def test_gap7_dispatch_removes_own_session_from_state(tmp_path, monkeypatch):
    lay = _write_sprint(Layout(tmp_path / "g"))
    _patch_tmux(monkeypatch, [])
    _git_stub(monkeypatch)
    monkeypatch.setattr(cmd_dispatch_impl, "start_session", lambda *a, **k: 0)
    monkeypatch.setattr(
        cmd_dispatch_impl,
        "wait_session",
        lambda *a, **k: {"name": "x", "exit_code": 0, "hard_cap": False, "lost": False},
    )
    monkeypatch.setattr(cmd_dispatch_impl, "archive_session_log", lambda *a, **k: None)
    monkeypatch.setattr(
        cmd_dispatch_impl,
        "verify_impl",
        lambda *a, **k: {"id": "verification-001", "halt": None, "exit_code": 0},
    )
    monkeypatch.delenv("TMUX", raising=False)
    cmd_dispatch_impl.handler(_dispatch_args(no_run=False, json=False), lay)
    st = json.loads(lay.state_file(TAG).read_text(encoding="utf-8"))
    assert st["tmux_sessions"] == []


def test_gap7_halt_writes_result_exit_code_three(tmp_path, monkeypatch, capsys):
    lay = _write_sprint(Layout(tmp_path / "g"))
    _patch_tmux(monkeypatch, [])
    _git_stub(monkeypatch)
    monkeypatch.setattr(cmd_dispatch_impl, "start_session", lambda *a, **k: 0)
    monkeypatch.setattr(
        cmd_dispatch_impl,
        "wait_session",
        lambda *a, **k: {"name": "x", "exit_code": 0, "hard_cap": False, "lost": False},
    )
    monkeypatch.setattr(cmd_dispatch_impl, "archive_session_log", lambda *a, **k: None)
    monkeypatch.setattr(
        cmd_dispatch_impl,
        "verify_impl",
        lambda *a, **k: {"id": "verification-001", "halt": {"reason": "integrity"}, "exit_code": 3},
    )
    monkeypatch.delenv("TMUX", raising=False)
    rc = cmd_dispatch_impl.handler(_dispatch_args(no_run=False, json=True), lay)
    assert rc == 3
    doc = json.loads(capsys.readouterr().out)
    assert doc["exit_code"] == 3


def test_gap7_green_verify_returns_cli_rc_zero(tmp_path, monkeypatch):
    lay = _write_sprint(Layout(tmp_path / "g"))
    _patch_tmux(monkeypatch, [])
    _git_stub(monkeypatch)
    monkeypatch.setattr(cmd_dispatch_impl, "start_session", lambda *a, **k: 0)
    monkeypatch.setattr(
        cmd_dispatch_impl,
        "wait_session",
        lambda *a, **k: {"name": "x", "exit_code": 0, "hard_cap": False, "lost": False},
    )
    monkeypatch.setattr(cmd_dispatch_impl, "archive_session_log", lambda *a, **k: None)
    monkeypatch.setattr(
        cmd_dispatch_impl,
        "verify_impl",
        lambda *a, **k: {"id": "verification-001", "halt": None, "exit_code": 0},
    )
    monkeypatch.delenv("TMUX", raising=False)
    rc = cmd_dispatch_impl.handler(_dispatch_args(no_run=False), lay)
    assert rc == 0


def test_gap7_red_verify_returns_cli_rc_one(tmp_path, monkeypatch):
    lay = _write_sprint(Layout(tmp_path / "g"))
    _patch_tmux(monkeypatch, [])
    _git_stub(monkeypatch)
    monkeypatch.setattr(cmd_dispatch_impl, "start_session", lambda *a, **k: 0)
    monkeypatch.setattr(
        cmd_dispatch_impl,
        "wait_session",
        lambda *a, **k: {"name": "x", "exit_code": 1, "hard_cap": False, "lost": False},
    )
    monkeypatch.setattr(cmd_dispatch_impl, "archive_session_log", lambda *a, **k: None)
    monkeypatch.setattr(
        cmd_dispatch_impl,
        "verify_impl",
        lambda *a, **k: {"id": "verification-001", "halt": None, "exit_code": 1},
    )
    monkeypatch.delenv("TMUX", raising=False)
    rc = cmd_dispatch_impl.handler(_dispatch_args(no_run=False), lay)
    assert rc == 1


def test_gap7_promote_sprint_flag_is_required(capsys):
    parser = argparse.ArgumentParser()
    sp = parser.add_subparsers(dest="cmd")
    cmd_promote.register(sp)
    with pytest.raises(SystemExit) as ei:
        parser.parse_args(["promote", "architect"])
    assert ei.value.code == 2
    err = capsys.readouterr().err
    assert PHRASE in err
    assert "--sprint" in err


def test_gap7_unpack_sprint_flag_is_required(capsys):
    parser = argparse.ArgumentParser()
    sp = parser.add_subparsers(dest="cmd")
    cmd_unpack.register(sp)
    with pytest.raises(SystemExit) as ei:
        parser.parse_args(["unpack", "architect-intake"])
    assert ei.value.code == 2
    err = capsys.readouterr().err
    assert PHRASE in err
    assert "--sprint" in err


def test_gap7_unpack_fail_prints_first_error_code(tmp_path, monkeypatch, capsys):
    def fake_unpack(*_a, **_k):
        return {
            "ok": False,
            "turn_id": "architect-1",
            "outputs": [],
            "errors": [
                {"code": "E_JSON", "path": "x.json", "message": "bad json", "detail": None},
                {"code": "E_PATH", "path": "y.md", "message": "bad path", "detail": None},
            ],
            "repair_path": "/tmp/repair.txt",
        }

    monkeypatch.setattr(cmd_unpack, "unpack", fake_unpack)
    lay = Layout(tmp_path / "g")
    args = argparse.Namespace(
        purpose="architect-intake",
        sprint=TAG,
        file_path=None,
        paste=False,
        drawer=None,
        turn_id=None,
        amend=False,
        json=False,
    )
    rc = cmd_unpack.handler(args, lay)
    _out, err = capsys.readouterr()
    assert rc == 2
    assert "code=E_JSON" in err
    assert "code=E_PATH" not in err
