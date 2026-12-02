"""Unit tests for abench schema loading, SHA tamper checks, and validator classification."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from bench.schema import (
    AdapterResult,
    ArtifactSpec,
    RunSpec,
    SuiteConfig,
    ValidatorConfig,
    load_manifest,
    sha256_file,
    validate_suite_schema,
)
from bench.validators import strip_ansi, validate_result


def _good_body(extra: str = "") -> str:
    return "## Verdict\n\n**NOT READY** — 3 release blockers.\n\n" + ("Detail line. " * 60) + extra


def test_load_json_manifest_and_schema_validation(tmp_path: Path) -> None:
    art = tmp_path / "bundle.txt"
    art.write_text("hello benchmark", encoding="utf-8")
    manifest = tmp_path / "suite.json"
    manifest.write_text(
        json.dumps(
            {
                "suite_id": "demo_suite",
                "title": "Demo Suite",
                "output_dir": str(tmp_path / "out"),
                "work_dir": str(tmp_path / "work"),
                "user_prompt": "Audit this.",
                "artifact": {
                    "path": str(art),
                    "expected_sha256": sha256_file(art),
                    "attach_mode": "inline",
                },
                "validators": {
                    "min_bytes": 100,
                    "require_any_regex": ["NOT READY", "VERDICT"],
                    "require_all_regex": ["blocker"],
                },
                "runs": [
                    {
                        "slug": "m1",
                        "adapter": "direct_openai_sse",
                        "model": "nvidia:z-ai/glm-5.3-flash",
                        "out_filename": "m1.md",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    suite = load_manifest(manifest)
    assert suite.suite_id == "demo_suite"
    assert suite.validators.require_any_patterns == ["NOT READY", "VERDICT"]
    assert suite.validators.require_all_patterns == ["blocker"]
    assert validate_suite_schema(suite) == []


def test_schema_rejects_duplicate_slugs_invalid_mode_and_bad_regex() -> None:
    suite = SuiteConfig(
        suite_id="bad id!",
        title="Bad",
        output_dir="/tmp/x",
        work_dir="/tmp/y",
        system_prompt="",
        user_prompt="Prompt",
        validators=ValidatorConfig(require_any_patterns=["[unclosed"]),
        runs=[
            RunSpec(slug="dup", adapter="direct_openai_sse", model="nvidia:x", out_filename="a.md", mode="bogus"),
            RunSpec(slug="dup", adapter="direct_openai_sse", model="nvidia:y", out_filename="b.md"),
        ],
    )
    errs = validate_suite_schema(suite)
    joined = "\n".join(errs)
    assert "Invalid suite_id" in joined
    assert "Duplicate run slug" in joined
    assert "invalid mode" in joined
    assert "Invalid validator regex" in joined


def test_validator_auto_compact_systemic_hard_stop_rc42() -> None:
    res = AdapterResult(
        ok=True,
        exit_code=0,
        elapsed_sec=12.0,
        raw_output="exceeded auto-compact threshold (0.50); compacting the conversation...",
        content="",
    )
    out = validate_result(res, ValidatorConfig())
    assert not out.passed
    assert out.systemic_stop is True
    assert out.code == 42


def test_validator_context_overflow_rc46() -> None:
    res = AdapterResult(
        ok=False,
        exit_code=1,
        elapsed_sec=13.0,
        raw_output="HTTP 400: Context length exceeded (170601 > 131072)",
        content="",
        error="HTTP 400",
    )
    out = validate_result(res, ValidatorConfig())
    assert not out.passed
    assert out.systemic_stop is False
    assert out.code == 46
    assert "CONTEXT_OVERFLOW" in out.reason


def test_validator_token_exhaustion_and_truncation_rc43() -> None:
    res_len = AdapterResult(
        ok=True,
        exit_code=0,
        elapsed_sec=600.0,
        raw_output="",
        content="",
        finish_reason="length",
    )
    out = validate_result(res_len, ValidatorConfig(min_bytes=500))
    assert not out.passed
    assert out.code == 43
    assert "Output-token limit exhausted" in out.reason

    # Even if >= min_bytes, finish_reason=="length" flags truncation rc=43
    res_trunc = AdapterResult(
        ok=True,
        exit_code=0,
        elapsed_sec=400.0,
        raw_output=_good_body(),
        content=_good_body(),
        finish_reason="length",
    )
    out2 = validate_result(res_trunc, ValidatorConfig(min_bytes=100))
    assert not out2.passed
    assert out2.code == 43


def test_validator_load_skill_abort_and_turn2_recovery_rc44() -> None:
    skill_noise = (
        "\x1b[32m\u2139\ufe0f  [arouter] starting\x1b[0m\n"
        "\u25b8 load_skill(name='rate-limits')\n"
        "# Loaded skill: rate-limits\n"
        "Use rg instead of grep.\n\n"
        + _good_body()
    )
    res = AdapterResult(ok=True, exit_code=0, elapsed_sec=120.0, raw_output=skill_noise, content=skill_noise)
    cfg = ValidatorConfig(min_bytes=200, require_any_patterns=["NOT READY", "VERDICT"])

    # Strict mode rejects load_skill
    strict_out = validate_result(res, cfg, allow_turn1_skill_recovery=False)
    assert not strict_out.passed
    assert strict_out.code == 44

    # Recovery mode strips Turn-1 skill block and passes
    rec_out = validate_result(res, cfg, allow_turn1_skill_recovery=True)
    assert rec_out.passed
    assert rec_out.code == 0
    assert "Turn-1 load_skill stripped" in rec_out.recovery_note
    assert "load_skill" not in rec_out.cleaned_body
    assert "NOT READY" in rec_out.cleaned_body

    # Hard max-turns abort always fails with rc=44
    abort_res = AdapterResult(
        ok=True,
        exit_code=0,
        elapsed_sec=15.0,
        raw_output="I've reached the maximum number of actions I can do without user input.",
        content="I've reached the maximum number of actions I can do without user input.",
    )
    abort_out = validate_result(abort_res, cfg, allow_turn1_skill_recovery=True)
    assert not abort_out.passed
    assert abort_out.code == 44


def test_validator_missing_required_marker_rc45() -> None:
    body = "Generic essay without any gatekeeper rubric keywords. " * 25
    res = AdapterResult(ok=True, exit_code=0, elapsed_sec=50.0, raw_output=body, content=body)
    cfg = ValidatorConfig(min_bytes=200, require_any_patterns=["NOT READY", "READY FOR PS5-2"])
    out = validate_result(res, cfg)
    assert not out.passed
    assert out.code == 45


def test_validator_custom_python_hook(tmp_path: Path) -> None:
    hook_file = tmp_path / "my_hook.py"
    hook_file.write_text(
        "def check(res, body, cfg):\n"
        "    if 'SECRET_TOKEN_OK' in body:\n"
        "        return True, 'ok'\n"
        "    return False, 'missing SECRET_TOKEN_OK'\n",
        encoding="utf-8",
    )
    cfg = ValidatorConfig(min_bytes=50, custom_python_hook=f"{hook_file}:check")
    good = _good_body(" SECRET_TOKEN_OK")
    bad = _good_body()
    assert validate_result(AdapterResult(True, 0, 1.0, good, good), cfg).passed is True
    fail_out = validate_result(AdapterResult(True, 0, 1.0, bad, bad), cfg)
    assert not fail_out.passed
    assert fail_out.code == 47
    assert "SECRET_TOKEN_OK" in fail_out.reason


def test_strip_ansi() -> None:
    assert strip_ansi("\x1b[1;31mFAIL\x1b[0m") == "FAIL"
