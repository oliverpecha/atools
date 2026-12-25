"""S3CBG UX: smart repo_test_cmd, 4-backtick unwrap, sprint close."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from actl import cli
from actl.envelope import normalize_response, parse_response
from actl.layout import Layout
from actl.repair import build_repair_prompt
from actl.sprint import close_sprint, create_sprint, init_target

GIT_ENV = {
    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_AUTHOR_NAME": "ux",
    "GIT_AUTHOR_EMAIL": "ux@example.test",
    "GIT_COMMITTER_NAME": "ux",
    "GIT_COMMITTER_EMAIL": "ux@example.test",
    "LC_ALL": "C",
}
DEFAULT_CMD = "python3 -m pytest test -q -rf"
TESTS_SRC_CMD = "python3 -m pytest -o pythonpath=src tests -q -rf"
TESTS_CMD = "python3 -m pytest tests -q -rf"
GOOD_INTAKE = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "golden"
    / "responses"
    / "good_architect_intake.txt"
)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), "-c", "core.hooksPath=/dev/null", *args],
        env=GIT_ENV,
        check=True,
        capture_output=True,
        text=True,
    )


def _repo_with(path: Path, names: list[str]) -> Path:
    path.mkdir(parents=True)
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "init", "-q", "-b", "main", str(path)],
        env=GIT_ENV,
        check=True,
        capture_output=True,
    )
    _git(path, "config", "user.name", "ux")
    _git(path, "config", "user.email", "ux@example.test")
    (path / "README").write_text("base\n", encoding="utf-8")
    for name in names:
        target = path / name
        if name.endswith("/"):
            target.mkdir(parents=True, exist_ok=True)
            (target / "keep.txt").write_text("x\n", encoding="utf-8")
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("x\n", encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "init")
    return path


def _layout_for(tmp_path: Path, names: list[str], slug: str = "ux-demo") -> tuple[Layout, str]:
    src = _repo_with(tmp_path / "src-repo", names)
    layout = Layout(tmp_path / "actl-root")
    init_target(layout, str(src))
    info = create_sprint(layout, slug)
    return layout, info["sprint_tag"]


def _toml_cmd(layout: Layout, tag: str) -> str:
    text = layout.sprint_toml(tag).read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.startswith("repo_test_cmd"):
            return line.split("=", 1)[1].strip().strip('"')
    raise AssertionError("repo_test_cmd missing")


@pytest.fixture(autouse=True)
def _today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ACTL_TODAY", "2026-12-25")


@pytest.mark.parametrize(
    "names,expected",
    [
        (["tests/", "src/"], TESTS_SRC_CMD),
        (["tests/"], TESTS_CMD),
        (["test/"], DEFAULT_CMD),
        (["test/", "tests/", "src/"], DEFAULT_CMD),
        ([], DEFAULT_CMD),
        (["src/"], DEFAULT_CMD),
    ],
)
def test_create_sprint_repo_test_cmd_detects_tests_layout(
    tmp_path: Path, names: list[str], expected: str
) -> None:
    layout, tag = _layout_for(tmp_path, names)
    assert _toml_cmd(layout, tag) == expected


def test_outer_four_backtick_text_unwrap_parses_good_envelope() -> None:
    inner = GOOD_INTAKE.read_text(encoding="utf-8")
    wrapped = "````text\n" + inner.rstrip("\n") + "\n````\n"
    text = normalize_response(wrapped.encode("utf-8"))
    assert not text.strip().startswith("````")
    result = parse_response(
        text, purpose="architect-intake", expected_bundle_prefix="1f13e141"
    )
    assert result.ok, result.errors
    assert any(getattr(b, "path", "") == "sprint.toml" for b in result.blocks)


def test_outer_five_backtick_unwrap_and_no_unwrap_without_delimiters() -> None:
    inner = GOOD_INTAKE.read_text(encoding="utf-8")
    wrapped = "`````\n" + inner.rstrip("\n") + "\n`````\n"
    text = normalize_response(wrapped.encode("utf-8"))
    result = parse_response(
        text, purpose="architect-intake", expected_bundle_prefix="1f13e141"
    )
    assert result.ok, result.errors

    bare = "````text\nno envelope here\n````\n"
    kept = normalize_response(bare.encode("utf-8"))
    assert "````text" in kept


def test_three_backtick_fence_still_normalizes() -> None:
    inner = GOOD_INTAKE.read_text(encoding="utf-8")
    wrapped = "```\n" + inner.rstrip("\n") + "\n```\n"
    text = normalize_response(wrapped.encode("utf-8"))
    result = parse_response(
        text, purpose="architect-intake", expected_bundle_prefix="1f13e141"
    )
    assert result.ok, result.errors


def test_repair_prompt_includes_grammar_and_fence_reminders() -> None:
    text = build_repair_prompt(
        "challenger-1",
        "challenger",
        "2026-12-25_ux-demo",
        "ab" * 32,
        [{"code": "E_SCOPE", "path": "oracle-draft/scope.txt", "message": "bad"}],
    )
    assert "scope.txt" in text
    assert "coverage.md" in text
    assert "````text" in text
    assert '<<<END_RESPONSE bundle="abababab">>>' in text


def _write_state(layout: Layout, tag: str, **updates: object) -> dict:
    path = layout.state_file(tag)
    state = json.loads(path.read_text(encoding="utf-8"))
    state.update(updates)
    path.write_text(json.dumps(state) + "\n", encoding="utf-8")
    return state


def test_close_sprint_requires_force_or_green_verification(tmp_path: Path) -> None:
    layout, tag = _layout_for(tmp_path, ["test/"])
    with pytest.raises(ValueError):
        close_sprint(layout, tag)
    (layout.runs_dir(tag) / "verification-001.json").write_text(
        json.dumps({"exit_code": 0}) + "\n", encoding="utf-8"
    )
    state = close_sprint(layout, tag)
    assert state["status"] == "done"
    assert state["active_stage"] == "closeout"
    assert state["tmux_sessions"] == []


def test_close_sprint_force_and_prune_workspaces(tmp_path: Path) -> None:
    layout, tag = _layout_for(tmp_path, ["test/"])
    ws = layout.runs_dir(tag).parent / "workspaces"
    impl = ws / "implementer-001"
    other = ws / "oracle-keep"
    impl.mkdir(parents=True)
    (impl / "scratch.txt").write_text("x\n", encoding="utf-8")
    other.mkdir(parents=True)
    (other / "keep.txt").write_text("y\n", encoding="utf-8")
    state = close_sprint(layout, tag, force=True, prune_workspaces=True)
    assert state["status"] == "done"
    assert not impl.exists()
    assert other.is_dir()


def test_close_sprint_refuses_live_tmux_even_with_force(tmp_path: Path) -> None:
    assert shutil.which("tmux") is not None
    layout, tag = _layout_for(tmp_path, ["test/"])
    sess = f"actl-ux-close-{os.getpid()}"
    subprocess.run(
        ["tmux", "new-session", "-d", "-s", sess, "sleep", "30"],
        check=True,
        capture_output=True,
    )
    try:
        _write_state(layout, tag, tmux_sessions=[sess], status="running")
        with pytest.raises(ValueError, match="tmux"):
            close_sprint(layout, tag, force=True)
        live = json.loads(layout.state_file(tag).read_text(encoding="utf-8"))
        assert live["status"] == "running"
    finally:
        subprocess.run(
            ["tmux", "kill-session", "-t", sess],
            check=False,
            capture_output=True,
        )


def test_cli_sprint_close_force_prune_and_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    layout, tag = _layout_for(tmp_path, ["tests/", "src/"])
    monkeypatch.setenv("ACTL_ROOT", str(layout.root))
    ws = layout.runs_dir(tag).parent / "workspaces"
    impl = ws / "implementer-002"
    impl.mkdir(parents=True)
    (impl / "f.txt").write_text("z\n", encoding="utf-8")

    rc_denied = cli.main(["sprint", "close", tag, "--json"])
    assert rc_denied == 2

    rc = cli.main(
        ["sprint", "close", tag, "--force", "--prune-workspaces", "--json"]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out["status"] == "done"
    assert out["active_stage"] == "closeout"
    assert not impl.exists()

    rc_missing = cli.main(["sprint", "close", "2026-12-25_missing", "--force"])
    assert rc_missing == 2
