from __future__ import annotations

import json
from pathlib import Path

from router import model_resolver


def _write_catalog(tmp_path: Path) -> Path:
    cpath = tmp_path / "model_catalog.json"
    cpath.write_text(
        json.dumps(
            {
                "fetched_at": 9999999999.0,
                "ttl_seconds": 3600,
                "routes": {
                    "goose/openrouter": [
                        "amazon/ergo-1.0",
                        "amazon/nova-2-lite-v1",
                        "amazon/nova-premier-v1",
                    ]
                },
                "metadata": {
                    "goose/openrouter": {
                        "amazon/ergo-1.0": {
                            "context_length": 1048576,
                            "supported_parameters": ["max_tokens", "reasoning", "tools"],
                            "reasoning": {"mandatory": True, "default_enabled": True},
                        },
                        "amazon/nova-2-lite-v1": {
                            "context_length": 1000000,
                            "supported_parameters": ["max_tokens", "reasoning", "tools"],
                            "reasoning": {"mandatory": False},
                        },
                        "amazon/nova-premier-v1": {
                            "context_length": 1000000,
                            "supported_parameters": ["max_tokens", "tools"],
                            "reasoning": None,
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return cpath


def test_dynamic_openrouter_thinking_specs_from_catalog(tmp_path, monkeypatch):
    cpath = _write_catalog(tmp_path)
    monkeypatch.setenv("ATOOLS_MODEL_CATALOG", str(cpath))

    ergo = model_resolver.get_model_thinking_spec("openrouter", "amazon/ergo-1.0")
    assert ergo["supported"] is True
    assert ergo["can_disable"] is False
    assert ergo["floor"] == "low"
    assert ergo["source"] == "openrouter_catalog"

    nova_lite = model_resolver.get_model_thinking_spec("openrouter", "amazon/nova-2-lite-v1")
    assert nova_lite["supported"] is True
    assert nova_lite["can_disable"] is True
    assert "none" in nova_lite["levels"]

    nova_prem = model_resolver.get_model_thinking_spec("openrouter", "amazon/nova-premier-v1")
    assert nova_prem["supported"] is False
    assert nova_prem["mode"] == "none"


def test_proxy_unlocks_wire_forwarding_and_clamps_mandatory(tmp_path, monkeypatch):
    cpath = _write_catalog(tmp_path)
    monkeypatch.setenv("ATOOLS_MODEL_CATALOG", str(cpath))

    # Without proxy active: openrouter:amazon/ergo-1.0 fails fast on explicit --thinking
    monkeypatch.delenv("ATOOLS_LLM_PROXY_ACTIVE", raising=False)
    blocked = model_resolver.resolve_thinking(
        "openrouter", "amazon/ergo-1.0", requested="high", engine="goose"
    )
    assert blocked["wire_supported"] is False
    assert blocked["fail_fast"] is True

    # With proxy active: succeeds and clamps "none" -> "low" due to mandatory=True
    monkeypatch.setenv("ATOOLS_LLM_PROXY_ACTIVE", "1")
    ok_high = model_resolver.resolve_thinking(
        "openrouter", "amazon/ergo-1.0", requested="high", engine="goose"
    )
    assert ok_high["wire_supported"] is True
    assert ok_high["fail_fast"] is False
    assert ok_high["thinking"] == "high"
    assert ok_high["env"]["GOOSE_THINKING_EFFORT"] == "high"

    clamped = model_resolver.resolve_thinking(
        "openrouter", "amazon/ergo-1.0", requested="none", engine="goose"
    )
    assert clamped["wire_supported"] is True
    assert clamped["clamped"] is True
    assert clamped["thinking"] == "low"

    # Non-reasoning model still fails fast even with proxy active
    non_r = model_resolver.resolve_thinking(
        "openrouter", "amazon/nova-premier-v1", requested="high", engine="goose"
    )
    assert non_r["supported"] is False
    assert non_r["fail_fast"] is True


def test_google_flex_native_thinking_resolution(monkeypatch):
    from src.router import model_resolver
    monkeypatch.setenv("ATOOLS_LLM_PROXY_ACTIVE", "1")
    res = model_resolver.resolve_thinking("google_flex", "gemini-4-hydrogen", requested="medium")
    assert res["supported"] is True
    assert res["wire_supported"] is True
    assert res["fail_fast"] is False
    assert res["env"]["GOOSE_THINKING_EFFORT"] == "medium"
    monkeypatch.setenv("ATOOLS_LLM_PROXY_ACTIVE", "0")
    res_off = model_resolver.resolve_thinking("google_flex", "gemini-4-hydrogen", requested="medium")
    assert res_off["wire_supported"] is False
    assert res_off["fail_fast"] is True
