"""Unit tests for unified 5-axis thinking resolution, clamping, fail-fast wire checks, and Goose env propagation."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from router import model_resolver as mr
from router.model_resolver import get_model_thinking_spec, resolve_thinking
from router.process import create_runner_script

REPO_ROOT = Path(__file__).resolve().parents[2]
BIN_AROUTER = REPO_ROOT / "bin" / "arouter"


@pytest.mark.parametrize("level", ["low", "medium", "high"])
def test_gemini_38_flash_levels_and_unified_env(level):
    res = resolve_thinking("google", "gemini-3.8-flash", tier="balanced", requested=level, engine="goose")
    assert res["engine"] == "goose"
    assert res["provider"] == "google"
    assert res["vendor"] == "google"
    assert res["supported"] is True
    assert res["wire_supported"] is True
    assert res["fail_fast"] is False
    assert res["thinking"] == level
    assert res["clamped"] is False
    assert res["env"] == {"ATOOLS_THINKING": level, "GOOSE_THINKING_EFFORT": level}


def test_gemini_38_flash_clamps_none_to_low():
    res = resolve_thinking("google", "gemini-3.8-flash", tier="cheap", requested="none", engine="goose")
    assert res["thinking"] == "low"
    assert res["clamped"] is True
    assert res["wire_supported"] is True
    assert res["fail_fast"] is False
    assert res["env"] == {"ATOOLS_THINKING": "low", "GOOSE_THINKING_EFFORT": "low"}


@pytest.mark.parametrize("model", ["gemini-4-neon", "gemini-4-hydrogen", "gemini-4-carbon"])
@pytest.mark.parametrize("level", ["low", "medium", "high"])
def test_gemini_4_family_advertises_levels_and_forwards_wire_on_goose_1611(model, level):
    res = resolve_thinking("google", model, tier="smart", requested=level, engine="goose")
    assert res["supported"] is True
    assert res["thinking"] == level
    assert res["clamped"] is False
    assert res["wire_supported"] is True
    assert res["fail_fast"] is False
    assert res["error"] == ""
    assert res["env"] == {"ATOOLS_THINKING": level, "GOOSE_THINKING_EFFORT": level}


@pytest.mark.parametrize("model", ["gemini-4-neon", "gemini-4-hydrogen", "gemini-4-carbon"])
def test_gemini_4_family_clamps_none_to_low_and_allows_unrequested_default(model):
    req_none = resolve_thinking("google", model, tier="smart", requested="none", engine="goose")
    assert req_none["thinking"] == "low"
    assert req_none["clamped"] is True
    assert req_none["wire_supported"] is True
    assert req_none["fail_fast"] is False
    assert req_none["env"] == {"ATOOLS_THINKING": "low", "GOOSE_THINKING_EFFORT": "low"}

    no_req = resolve_thinking("google", model, tier="smart", requested=None, engine="goose")
    assert no_req["supported"] is True
    assert no_req["wire_supported"] is True
    assert no_req["fail_fast"] is False
    assert no_req["env"] == {"ATOOLS_THINKING": "high", "GOOSE_THINKING_EFFORT": "high"}


@pytest.mark.parametrize(
    ("prov", "model", "req", "expect_level", "expect_goose_env", "expect_clamped"),
    [
        ("anthropic", "claude-opus-5", "medium", "medium", "medium", False),
        ("anthropic", "claude-fable-5", "high", "high", "high", False),
        ("anthropic", "claude-sonnet-5", "none", "none", "off", False),
        ("anthropic", "claude-opus-4-6", "low", "low", "low", False),
        ("openai", "gpt-5", "medium", "medium", "medium", False),
        ("openai", "o4-mini", "low", "low", "low", False),
        ("openai", "o3", "none", "low", "low", True),
        ("openrouter", "anthropic/claude-sonnet-5.5", "medium", "medium", "medium", False),
    ],
)
def test_anthropic_openai_and_openrouter_verified_wire_forwarding(
    prov, model, req, expect_level, expect_goose_env, expect_clamped
):
    res = resolve_thinking(prov, model, tier="balanced", requested=req, engine="goose")
    assert res["supported"] is True
    assert res["wire_supported"] is True
    assert res["fail_fast"] is False
    assert res["thinking"] == expect_level
    assert res["clamped"] is expect_clamped
    assert res["env"] == {
        "ATOOLS_THINKING": expect_level,
        "GOOSE_THINKING_EFFORT": expect_goose_env,
    }


def test_nvidia_nim_capabilities_clamping_and_goose_fail_fast():
    cap = get_model_thinking_spec("nvidia", "mistralai/mistral-large-4-1t-a52b")
    assert cap["can_disable"] is False
    assert cap["floor"] == "low"

    res = resolve_thinking("nvidia", "mistralai/mistral-large-4-1t-a52b", tier="cheap", requested="off", engine="goose")
    assert res["thinking"] == "low"
    assert res["clamped"] is True
    assert res["wire_supported"] is False
    assert res["fail_fast"] is True
    assert "OpenAiCompatibleProvider" in res["error"]

    default_run = resolve_thinking("nvidia", "mistralai/mistral-large-4-1t-a52b", tier="cheap", engine="goose")
    assert default_run["thinking"] == "low"
    assert default_run["fail_fast"] is False

    laguna = resolve_thinking("nvidia", "poolside/laguna-xs-2.1", tier="smart", engine="goose")
    assert laguna["mode"] == "opt_in"
    assert laguna["thinking"] == "none"
    assert laguna["fail_fast"] is False

    for always_on_mod in (
        "stepfun-ai/step-5-preview",
        "nvidia/nemotron-3-ultra-550b-a55b",
        "nvidia/nemotron-3.5-super-vl-120b-a12b",
        "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
        "nvidia/nemotron-3.5-lightning-30b-a3b",
    ):
        ao = resolve_thinking("nvidia", always_on_mod, tier="balanced", requested="low", engine="goose")
        assert ao["mode"] == "always_on"
        assert ao["fail_fast"] is True

    bolt = resolve_thinking("nvidia", "nvidia/nemotron-3.5-bolt-e4b", tier="cheap", requested="high", engine="goose")
    assert bolt["supported"] is False
    assert bolt["fail_fast"] is True


def test_role_defaults_l1_plans_higher_l2_executes_low():
    l2 = resolve_thinking("google", "gemini-3.8-flash", tier="smart", role="L2", engine="goose")
    assert l2["thinking"] == "low"
    assert l2["env"]["GOOSE_THINKING_EFFORT"] == "low"

    l1_cheap = resolve_thinking("google", "gemini-3.8-flash", tier="cheap", role="L1", engine="goose")
    assert l1_cheap["thinking"] == "medium"

    l1_smart = resolve_thinking("google", "gemini-3.8-flash", tier="smart", role="L1", engine="goose")
    assert l1_smart["thinking"] == "high"

    l2_hi = resolve_thinking("google", "gemini-3.8-flash", tier="cheap", requested="high", role="L2", engine="goose")
    assert l2_hi["thinking"] == "high"


def test_nvidia_discovery_filters_known_404_endpoints(monkeypatch):
    monkeypatch.setattr(
        mr,
        "_http_get_json",
        lambda *_a, **_k: {
            "data": [
                {"id": "google/gemma-3-12b-it"},
                {"id": "google/gemma-3-4b-it"},
                {"id": "mistralai/mistral-large-4-1t-a52b"},
                {"id": "poolside/laguna-xs-2.1"},
            ]
        },
    )
    models = mr._discover_nvidia_models("dummy-key")
    assert models == ["mistralai/mistral-large-4-1t-a52b", "poolside/laguna-xs-2.1"]


def test_unknown_model_fails_fast_when_explicit_and_omits_when_implicit():
    req = resolve_thinking("openai", "gpt-4o-mini", tier="smart", requested="high", role="L1", engine="goose")
    assert req["supported"] is False
    assert req["thinking"] is None
    assert req["env"] == {}
    assert req["fail_fast"] is True

    implicit = resolve_thinking("openai", "gpt-4o-mini", tier="smart", requested=None, role="L1", engine="goose")
    assert implicit["supported"] is False
    assert implicit["fail_fast"] is False
    assert implicit["env"] == {}


def test_runner_script_exports_only_unified_thinking_env(tmp_path, monkeypatch):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path))
    monkeypatch.setenv("ATOOLS_THINKING", "medium")
    monkeypatch.setenv("GOOSE_THINKING_EFFORT", "medium")

    create_runner_script(
        session_name="think-test",
        engine_script=str(REPO_ROOT / "engines" / "goose.sh"),
        dispatch_args=["google:gemini-3.8-flash", "hello"],
        watchdog_timeout="5m",
        kill_grace="3s",
        tier="direct",
        model="google:gemini-3.8-flash",
        engine="goose",
        log_file=tmp_path / "think-test.log",
    )
    runner = (tmp_path / "think-test.run.sh").read_text(encoding="utf-8")
    assert "export ATOOLS_THINKING=medium" in runner
    assert "export GOOSE_THINKING_EFFORT=medium" in runner
    assert "ATOOLS_REASONING_EFFORT" not in runner
    assert "GOOSE_REASONING_EFFORT" not in runner
    assert "GEMINI3_THINKING_LEVEL" not in runner
    assert "export GOOSE_PROVIDER=google" in runner
    assert "export GOOSE_MODEL=gemini-3.8-flash" in runner


def test_cli_arouter_fails_fast_for_nvidia_thinking_medium(tmp_path):
    cat = tmp_path / "catalog.json"
    cat.write_text(
        '{"fetched_at": 9999999999, "ttl_seconds": 3600, "routes": {"goose/nvidia": ["mistralai/mistral-large-4-1t-a52b"]}}',
        encoding="utf-8",
    )
    cfg = tmp_path / "config.json"
    cfg.write_text('{"route_priority": ["goose/nvidia"]}', encoding="utf-8")
    env = {
        **os.environ,
        "ATOOLS_CONFIG": str(cfg),
        "ATOOLS_MODEL_CATALOG": str(cat),
        "ATOOLS_NOTIFY_DISABLE": "1",
    }
    res = subprocess.run(
        ["bash", str(BIN_AROUTER), "--engine", "goose", "--model", "mistralai/mistral-large-4-1t-a52b", "--thinking", "medium", "hello"],
        input="",
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert res.returncode == 2
    assert "omitting provider param" not in res.stderr
    assert "OpenAiCompatibleProvider" in res.stderr


def test_gemini_flex_requires_proxy_for_thinking_wire(monkeypatch):
    from src.router.model_resolver import check_engine_thinking_wire, resolve_thinking

    spec = resolve_thinking("gemini_flex", "gemini-4-hydrogen-flex", requested="medium")
    monkeypatch.setenv("ATOOLS_LLM_PROXY_ACTIVE", "0")
    ok_off, msg_off = check_engine_thinking_wire("goose", "gemini_flex", "google", "gemini-4-hydrogen-flex", spec)
    assert not ok_off
    assert "atools-llm-proxy" in msg_off

    monkeypatch.setenv("ATOOLS_LLM_PROXY_ACTIVE", "1")
    ok_on, msg_on = check_engine_thinking_wire("goose", "gemini_flex", "google", "gemini-4-hydrogen-flex", spec)
    assert ok_on, msg_on
