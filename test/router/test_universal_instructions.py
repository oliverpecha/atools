import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest


WORKTREE_ROOT = Path(__file__).resolve().parents[2]
AROUTER_SRC = WORKTREE_ROOT / "bin" / "arouter"


def _make_harness(tmp_path: Path):
    """Create an isolated repo layout with real bin/arouter and stub engine scripts."""
    repo = tmp_path / "repo"
    (repo / "bin").mkdir(parents=True)
    (repo / "engines").mkdir(parents=True)
    (repo / "src").symlink_to(WORKTREE_ROOT / "src")

    arouter_bin = repo / "bin" / "arouter"
    shutil.copy2(AROUTER_SRC, arouter_bin)
    arouter_bin.chmod(arouter_bin.stat().st_mode | stat.S_IXUSR)

    capture_file = tmp_path / "capture.json"
    stub_body = """#!/usr/bin/env bash
python3 - "$0" "$@" <<'STUBPY'
import json, os, sys
with open(os.environ["CAPTURE_FILE"], "w", encoding="utf-8") as fh:
    json.dump(
        {
            "engine_script": os.path.basename(sys.argv[1]),
            "argv": sys.argv[2:],
            "instructions_env": os.environ.get("ATOOLS_INSTRUCTIONS_FILE", ""),
        },
        fh,
    )
STUBPY
"""
    for name in (
        "grok.sh",
        "cursor-agent.sh",
        "openai-codex.sh",
        "claude-code.sh",
        "google-agy.sh",
        "aider.sh",
        "mistral-vibe.sh",
        "goose.sh",
    ):
        script = repo / "engines" / name
        script.write_text(stub_body, encoding="utf-8")
        script.chmod(0o755)

    cfg = tmp_path / "arouter-config.json"
    cfg.write_text(
        json.dumps(
            {
                "default_engine": "cursor",
                "default_tier": "cheap",
                "cheap": "gpt-5-mini",
                "balanced": "gpt-5",
                "smart": "gpt-5",
                "auto": "gpt-5-mini",
            }
        ),
        encoding="utf-8",
    )

    base_env = os.environ.copy()
    base_env.pop("ATOOLS_TELEGRAM_AUDIT_LOG", None)
    base_env.pop("ATOOLS_INSTRUCTIONS_FILE", None)
    base_env.pop("ATOOLS_SINGLE_SHOT", None)
    base_env["ATOOLS_CONFIG"] = str(cfg)
    base_env["ATOOLS_NOTIFY_DISABLE"] = "1"
    base_env["ATOOLS_COST_TABLE"] = "0"
    base_env["ATOOLS_TEST_MODE"] = "1"
    base_env["CAPTURE_FILE"] = str(capture_file)
    return arouter_bin, capture_file, base_env


@pytest.mark.parametrize(
    ("engine", "expected_script"),
    [
        ("grok", "grok.sh"),
        ("cursor", "grok.sh"),
        ("codex", "openai-codex.sh"),
        ("claude", "claude-code.sh"),
        ("aider", "aider.sh"),
    ],
)
def test_non_goose_instructions_relative_path_translates_to_read_prompt(
    tmp_path: Path, engine: str, expected_script: str
):
    arouter_bin, capture_file, env = _make_harness(tmp_path)
    workdir = tmp_path / "work"
    workdir.mkdir()
    instr = workdir / "port_to_rust.md"
    instr.write_text("# Port plan\n", encoding="utf-8")

    proc = subprocess.run(
        [str(arouter_bin), "--engine", engine, "cheap", "--instructions", "port_to_rust.md"],
        cwd=str(workdir),
        env=env,
        input="",
        text=True,
        capture_output=True,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(capture_file.read_text(encoding="utf-8"))
    assert data["engine_script"] == expected_script
    assert data["argv"][1:] == ["Read port_to_rust.md and do exactly as it asks"]
    assert data["instructions_env"] == str(instr.resolve())


def test_non_goose_instructions_outside_cwd_uses_absolute_path(tmp_path: Path):
    arouter_bin, capture_file, env = _make_harness(tmp_path)
    workdir = tmp_path / "work"
    workdir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    instr = outside / "spec.md"
    instr.write_text("# Spec\n", encoding="utf-8")

    proc = subprocess.run(
        [str(arouter_bin), "--engine", "cursor", "cheap", f"--instructions={instr}"],
        cwd=str(workdir),
        env=env,
        input="",
        text=True,
        capture_output=True,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(capture_file.read_text(encoding="utf-8"))
    assert data["argv"][1:] == [f"Read {instr.resolve()} and do exactly as it asks"]


def test_non_goose_instructions_preserves_extra_prompt_and_piped_input(tmp_path: Path):
    arouter_bin, capture_file, env = _make_harness(tmp_path)
    workdir = tmp_path / "work"
    workdir.mkdir()
    instr = workdir / "plan.md"
    instr.write_text("# Plan\n", encoding="utf-8")

    proc = subprocess.run(
        [
            str(arouter_bin),
            "--engine",
            "codex",
            "cheap",
            "--instructions",
            "plan.md",
            "Focus on phase 1",
        ],
        cwd=str(workdir),
        env=env,
        input="extra stdin context\n",
        text=True,
        capture_output=True,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(capture_file.read_text(encoding="utf-8"))
    assert len(data["argv"]) == 2
    prompt = data["argv"][1]
    assert prompt.startswith("Read plan.md and do exactly as it asks\n\nFocus on phase 1")
    assert "Context / Input:\nextra stdin context" in prompt


def test_goose_engine_keeps_native_instructions_without_synthesizing_read_prompt(tmp_path: Path):
    arouter_bin, capture_file, env = _make_harness(tmp_path)
    workdir = tmp_path / "work"
    workdir.mkdir()
    instr = workdir / "port_to_rust.md"
    instr.write_text("# Port plan\n", encoding="utf-8")

    proc = subprocess.run(
        [str(arouter_bin), "--engine", "goose", "cheap", "--instructions", "port_to_rust.md"],
        cwd=str(workdir),
        env=env,
        input="",
        text=True,
        capture_output=True,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(capture_file.read_text(encoding="utf-8"))
    assert data["engine_script"] == "goose.sh"
    assert data["argv"][1:] == []
    assert data["instructions_env"] == str(instr.resolve())


def test_instructions_missing_value_or_unreadable_file_fails_fast(tmp_path: Path):
    arouter_bin, _capture_file, env = _make_harness(tmp_path)

    p_missing_arg = subprocess.run(
        [str(arouter_bin), "--engine", "cursor", "--instructions"],
        cwd=str(tmp_path),
        env=env,
        input="",
        text=True,
        capture_output=True,
    )
    assert p_missing_arg.returncode == 2
    assert "Missing value for --instructions" in p_missing_arg.stderr

    p_missing_file = subprocess.run(
        [str(arouter_bin), "--engine", "cursor", "--instructions", "does_not_exist.md"],
        cwd=str(tmp_path),
        env=env,
        input="",
        text=True,
        capture_output=True,
    )
    assert p_missing_file.returncode == 2
    assert "Instructions file not found or unreadable" in p_missing_file.stderr
