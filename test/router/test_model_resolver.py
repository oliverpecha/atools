import json
import os
import subprocess
import time
from pathlib import Path
import pytest

from router import model_resolver as mr

REPO_ROOT = Path(__file__).resolve().parents[2]
BIN_AROUTER = REPO_ROOT / "bin" / "arouter"


def _write_json(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


def test_eligibility_gating_keys_and_binaries(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("NVIDIA_API_KEY=nv-test\n", encoding="utf-8")
    for k in ("NVIDIA_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("GROK_HOME", raising=False)
    monkeypatch.delenv("ATOOLS_GROK_BIN", raising=False)
    monkeypatch.setattr(mr.shutil, "which", lambda b: f"/usr/bin/{b}" if b in ("goose", "grok") else None)
    called = []
    monkeypatch.setattr(mr, "_discover_nvidia_models", lambda k: (called.append("nvidia") or ["nvidia/nemotron-test"]))
    monkeypatch.setattr(mr, "_discover_google_models", lambda k: (called.append("google") or ["gemini-2.5-flash"]))
    monkeypatch.setattr(mr, "_discover_grok_cli_models", lambda b, env_map=None: (called.append("grok") or ["default", "grok-4.7-medium"]))

    cat_path = tmp_path / "model_catalog.json"
    cat = mr.load_or_refresh_catalog(
        routes=mr.DEFAULT_ROUTE_PRIORITY,
        force_refresh=True,
        catalog_path=cat_path,
        env_file=env_file,
    )
    assert set(cat["routes"].keys()) == {"goose/nvidia", "grok/native"}
    assert "google" not in called
    assert "nvidia" in called and "grok" in called


def test_route_priority_disambiguation_and_reordering(tmp_path):
    cfg_path = _write_json(tmp_path / "arouter-config.json", {
        "route_priority": ["goose/google", "cursor/native", "goose/openrouter"],
    })
    cat_path = _write_json(tmp_path / "model_catalog.json", {
        "fetched_at": time.time(),
        "ttl_seconds": 3600,
        "routes": {
            "goose/google": ["gemini-2.5-flash"],
            "cursor/native": ["gemini-2.5-flash", "gpt-5"],
            "goose/openrouter": ["gemini-2.5-flash"],
        },
    })

    res1 = mr.resolve_model("gemini-2.5-flash", config_path=cfg_path, catalog_path=cat_path)
    assert res1["route"] == "goose/google"
    assert res1["engine"] == "goose"
    assert res1["dispatch_model"] == "google:gemini-2.5-flash"

    _write_json(cfg_path, {"route_priority": ["cursor/native", "goose/google"]})
    res2 = mr.resolve_model("gemini-2.5-flash", config_path=cfg_path, catalog_path=cat_path)
    assert res2["route"] == "cursor/native"
    assert res2["engine"] == "cursor"
    assert res2["dispatch_model"] == "gemini-2.5-flash"


def test_explicit_engine_and_provider_prefix(tmp_path):
    cfg_path = _write_json(tmp_path / "arouter-config.json", {
        "route_priority": ["goose/nvidia", "goose/google", "cursor/native"],
    })
    cat_path = _write_json(tmp_path / "model_catalog.json", {
        "fetched_at": time.time(),
        "ttl_seconds": 3600,
        "routes": {
            "goose/nvidia": ["meta/llama-3.3-70b-instruct"],
            "goose/google": ["gemini-2.5-flash"],
            "cursor/native": ["gemini-2.5-flash", "gpt-5"],
        },
    })

    res_eng = mr.resolve_model("gemini-2.5-flash", explicit_engine="cursor", config_path=cfg_path, catalog_path=cat_path)
    assert res_eng["route"] == "cursor/native"
    assert res_eng["engine"] == "cursor"

    res_prov = mr.resolve_model("nvidia:meta/llama-3.3-70b-instruct", config_path=cfg_path, catalog_path=cat_path)
    assert res_prov["route"] == "goose/nvidia"
    assert res_prov["dispatch_model"] == "nvidia:meta/llama-3.3-70b-instruct"

    with pytest.raises(ValueError) as exc:
        mr.resolve_model("nvidia:meta/llama-3.3-70b-instruct", explicit_engine="cursor", config_path=cfg_path, catalog_path=cat_path)
    assert "not found in eligible routes" in str(exc.value)


def test_fail_fast_with_closest_candidates(tmp_path):
    cfg_path = _write_json(tmp_path / "arouter-config.json", {
        "route_priority": ["goose/google", "cursor/native"],
    })
    cat_path = _write_json(tmp_path / "model_catalog.json", {
        "fetched_at": time.time(),
        "ttl_seconds": 3600,
        "routes": {
            "goose/google": ["gemini-2.5-flash", "gemini-2.5-pro"],
            "cursor/native": ["gpt-5"],
        },
    })

    with pytest.raises(ValueError) as exc:
        mr.resolve_model("gemini-2.5-flsh", config_path=cfg_path, catalog_path=cat_path)
    msg = str(exc.value)
    assert "Closest valid candidates" in msg
    assert "google:gemini-2.5-flash" in msg


def test_catalog_cache_ttl_and_corrupt_recovery(tmp_path, monkeypatch):
    cat_path = _write_json(tmp_path / "model_catalog.json", {
        "fetched_at": time.time(),
        "ttl_seconds": 3600,
        "routes": {"goose/nvidia": ["cached-model"]},
    })
    calls = []
    monkeypatch.setattr(mr, "discover_route_models", lambda r, e: (calls.append(r) or ["fresh-model"]))

    c1 = mr.load_or_refresh_catalog(routes=["goose/nvidia"], catalog_path=cat_path)
    assert c1["routes"]["goose/nvidia"] == ["cached-model"]
    assert calls == []

    _write_json(cat_path, {"fetched_at": time.time() - 7200, "ttl_seconds": 3600, "routes": {"goose/nvidia": ["old"]}})
    c2 = mr.load_or_refresh_catalog(routes=["goose/nvidia"], catalog_path=cat_path)
    assert c2["routes"]["goose/nvidia"] == ["fresh-model"]
    assert calls == ["goose/nvidia"]

    cat_path.write_text("{corrupt json", encoding="utf-8")
    calls.clear()
    c3 = mr.load_or_refresh_catalog(routes=["goose/nvidia"], catalog_path=cat_path)
    assert c3["routes"]["goose/nvidia"] == ["fresh-model"]
    assert calls == ["goose/nvidia"]


def test_bin_arouter_rejects_short_m_and_fails_fast_on_unknown_model(tmp_path):
    cfg_path = _write_json(tmp_path / "arouter-config.json", {
        "engines": {"goose": {"cheap": "gemini-2.5-flash"}},
        "route_priority": ["goose/google"],
        "default_engine": "goose",
        "default_tier": "cheap",
    })
    cat_path = _write_json(tmp_path / "model_catalog.json", {
        "fetched_at": time.time(),
        "ttl_seconds": 3600,
        "routes": {"goose/google": ["gemini-2.5-flash"]},
    })
    env = {
        **os.environ,
        "ATOOLS_CONFIG": str(cfg_path),
        "ATOOLS_MODEL_CATALOG": str(cat_path),
    }

    r_short = subprocess.run(["bash", str(BIN_AROUTER), "-m", "gemini-2.5-flash", "hi"], capture_output=True, text=True, env=env)
    assert r_short.returncode == 2
    assert "--model" in r_short.stderr

    before_cfg = cfg_path.read_text(encoding="utf-8")
    r_bad = subprocess.run(["bash", str(BIN_AROUTER), "--model", "nonexistent-xyz", "hi"], capture_output=True, text=True, env=env)
    assert r_bad.returncode == 2
    assert "Closest valid candidates" in r_bad.stderr
    assert cfg_path.read_text(encoding="utf-8") == before_cfg
