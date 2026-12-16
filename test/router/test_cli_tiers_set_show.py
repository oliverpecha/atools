"""Regression tests for arouter --show / --set with default and --engine overrides."""

from __future__ import annotations

import json
from pathlib import Path

from router import cli


def test_show_and_set_default_and_engine_tiers(tmp_path: Path, monkeypatch, capsys) -> None:
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "default_engine": "goose",
                "cheap": "gemini:gemini-3.8-flash",
                "balanced": "gemini:gemini-4-hydrogen",
                "smart": "gemini:gemini-4-neon",
                "engines": {
                    "goose": {
                        "cheap": "gemini:gemini-3.8-flash",
                        "balanced": "gemini:gemini-4-hydrogen",
                        "smart": "gemini:gemini-4-neon",
                    },
                    "cursor": {
                        "cheap": "auto",
                        "balanced": "cursor-grok-4.6-medium",
                        "smart": "grok-4.7-xhigh-fast",
                    },
                    "grok": {
                        "cheap": "grok-4.7",
                        "balanced": "grok-4.7",
                        "smart": "grok-4.7-xhigh-fast",
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.delenv("ATOOLS_CONFIG", raising=False)
    monkeypatch.setenv("ATOOLS_ROUTER_CONFIG", str(cfg_path))

    cli.print_active_tiers()
    out_goose = capsys.readouterr().out
    assert "CURRENT ACTIVE GOOSE TIERS" in out_goose
    assert "gemini:gemini-3.8-flash" in out_goose

    cli.print_active_tiers(engine="cursor")
    out_cursor = capsys.readouterr().out
    assert "CURRENT ACTIVE CURSOR TIERS" in out_cursor
    assert "cursor-grok-4.6-medium" in out_cursor

    cli.print_active_tiers(engine="grok")
    out_grok = capsys.readouterr().out
    assert "CURRENT ACTIVE GROK TIERS" in out_grok
    assert "grok-4.7" in out_grok

    cli.set_active_tier("acheap", "nvidia:nvidia/nemotron-3.5-lightning-30b-a3b")
    capsys.readouterr()
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert data["engines"]["goose"]["cheap"] == "nvidia:nvidia/nemotron-3.5-lightning-30b-a3b"
    assert data["cheap"] == "nvidia:nvidia/nemotron-3.5-lightning-30b-a3b"
    assert data["engines"]["cursor"]["cheap"] == "auto"

    cli.set_active_tier("balanced", "grok-4.7-high", engine="grok")
    capsys.readouterr()
    data_grok = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert data_grok["engines"]["grok"]["balanced"] == "grok-4.7-high"
    assert data_grok["engines"]["cursor"]["cheap"] == "auto"
    assert data_grok["engines"]["goose"]["cheap"] == "nvidia:nvidia/nemotron-3.5-lightning-30b-a3b"

    cli.set_active_tier("cheap", "grok-4.7-low", engine="cursor")
    capsys.readouterr()
    data2 = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert data2["engines"]["cursor"]["cheap"] == "grok-4.7-low"
    assert data2["engines"]["goose"]["cheap"] == "nvidia:nvidia/nemotron-3.5-lightning-30b-a3b"
