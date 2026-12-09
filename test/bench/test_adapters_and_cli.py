"""Unit tests for all 4 adapters, secrets hygiene, and CLI subcommands."""
from __future__ import annotations

import builtins
import io
import json
import subprocess
import sys
import types
from pathlib import Path

from bench.adapters.arouter_goose import ArouterGooseAdapter
from bench.adapters.base import load_secret_from_env_or_dotenv
from bench.adapters.cursor_cli import (
    CursorCliAdapter,
    parse_cursor_json,
    parse_cursor_stream_json,
)
from bench.adapters.direct_openai_sse import DirectOpenAISSEAdapter
from bench.adapters.litellm_adapter import LiteLLMAdapter, normalize_litellm_model
from bench.cli import main as cli_main
from bench.schema import ArtifactSpec, RunSpec, SuiteConfig, sha256_file


def _dummy_suite(tmp_path: Path) -> SuiteConfig:
    return SuiteConfig(
        suite_id="unit",
        title="Unit",
        output_dir=str(tmp_path / "out"),
        work_dir=str(tmp_path / "work"),
        system_prompt="System.",
        user_prompt="Prompt.",
        cooldown_sec=0,
    )


def test_arouter_goose_404_prefilter_and_cmd_builder(tmp_path: Path) -> None:
    adapter = ArouterGooseAdapter()
    suite = _dummy_suite(tmp_path)

    spec_404 = RunSpec("gemma", "arouter_goose", "nvidia:google/gemma-3-12b-it", "g.md")
    res_404 = adapter.run(suite, spec_404, "hello", tmp_path)
    assert not res_404.ok
    assert res_404.exit_code == 404
    assert res_404.extra_meta.get("pre_filtered_404") is True

    spec_ss = RunSpec(
        "kimi",
        "arouter_goose",
        "nvidia:moonshotai/kimi-k3.1-pro",
        "k.md",
        mode="single-shot",
        timeout_sec=1200,
        params={"thinking": "medium"},
    )
    cmd = adapter.build_command(spec_ss, tmp_path / "instr.txt", "abench-kimi")
    assert "--single-shot" in cmd
    assert "--thinking" in cmd and "medium" in cmd
    assert "--instructions" in cmd

    spec_ag = RunSpec(
        "ag",
        "arouter_goose",
        "google:gemini-3.8-flash",
        "ag.md",
        mode="agentic-workspace",
        params={"max_turns": 8},
    )
    cmd_ag = adapter.build_command(spec_ag, tmp_path / "instr.txt", "abench-ag")
    assert "--single-shot" not in cmd_ag
    assert "--turns" in cmd_ag and "8" in cmd_ag


def test_direct_openai_sse_stream_parsing_and_404_prefilter(tmp_path: Path, monkeypatch) -> None:
    adapter = DirectOpenAISSEAdapter()
    suite = _dummy_suite(tmp_path)

    # Pre-filter 404 skips network
    spec_404 = RunSpec("g4b", "direct_openai_sse", "nvidia:google/gemma-3-4b-it", "g4b.md")
    res_404 = adapter.run(suite, spec_404, "hello", tmp_path)
    assert not res_404.ok and res_404.exit_code == 404

    # Mock SSE response
    sse_lines = [
        b'data: {"choices":[{"delta":{"reasoning_content":"step 1 "}}]}\n',
        b'data: {"choices":[{"delta":{"content":"## Verdict\\nNOT READY"}}]}\n',
        b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":1234,"completion_tokens":56,"completion_tokens_details":{"reasoning_tokens":30}}}\n',
        b"data: [DONE]\n",
    ]

    class _FakeResp:
        def __enter__(self):
            return iter(sse_lines)

        def __exit__(self, *a):
            return False

    captured = {}

    def _fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        captured["payload"] = json.loads(req.data.decode("utf-8"))
        return _FakeResp()

    monkeypatch.setenv("NVIDIA_API_KEY", "test-secret-never-log")
    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)

    spec = RunSpec(
        "glm",
        "direct_openai_sse",
        "nvidia:z-ai/glm-5.3-flash",
        "glm.md",
        params={"reasoning_effort": "low", "chat_template_kwargs": {"enable_thinking": True}},
    )
    res = adapter.run(suite, spec, "hello", tmp_path)
    assert res.ok
    assert res.content == "## Verdict\nNOT READY"
    assert res.reasoning == "step 1 "
    assert res.finish_reason == "stop"
    assert res.usage["completion_tokens_details"]["reasoning_tokens"] == 30
    assert (tmp_path / "runs" / "glm" / "reasoning.txt").read_text(encoding="utf-8") == "step 1 "
    assert captured["payload"]["reasoning_effort"] == "low"
    assert captured["payload"]["chat_template_kwargs"] == {"enable_thinking": True}
    assert "test-secret-never-log" not in json.dumps(res.extra_meta)


def test_litellm_normalization_streaming_and_optional_import(tmp_path: Path, monkeypatch) -> None:
    assert normalize_litellm_model("nvidia:z-ai/glm-5.3-flash") == "nvidia_nim/z-ai/glm-5.3-flash"
    assert normalize_litellm_model("google:gemini-2.5-pro") == "gemini/gemini-2.5-pro"
    assert normalize_litellm_model("openrouter:anthropic/claude-4") == "openrouter/anthropic/claude-4"

    # Mock litellm module
    fake_mod = types.ModuleType("litellm")
    called = {}

    class _Obj:
        def __init__(self, **kw):
            self.__dict__.update(kw)

        def model_dump(self):
            return dict(self.__dict__)

    def _fake_completion(**kwargs):
        called.update(kwargs)
        yield _Obj(choices=[_Obj(delta=_Obj(reasoning_content="think "), finish_reason=None)], usage=None)
        yield _Obj(choices=[_Obj(delta=_Obj(content="Answer 1170"), finish_reason="stop")], usage=_Obj(prompt_tokens=50, completion_tokens=10))

    fake_mod.completion = _fake_completion  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "litellm", fake_mod)
    monkeypatch.setenv("NVIDIA_API_KEY", "nv-secret-in-mem")

    adapter = LiteLLMAdapter()
    spec = RunSpec("mm", "litellm", "nvidia:minimaxai/minimax-m3.1-flash", "mm.md", params={"reasoning_effort": "low"})
    res = adapter.run(_dummy_suite(tmp_path), spec, "hello", tmp_path)
    assert res.ok
    assert res.content == "Answer 1170"
    assert res.reasoning == "think "
    assert res.usage == {"prompt_tokens": 50, "completion_tokens": 10}
    assert called["model"] == "nvidia_nim/minimaxai/minimax-m3.1-flash"
    assert called["reasoning_effort"] == "low"
    assert called["allowed_openai_params"] == ["reasoning_effort"]
    assert called["api_key"] == "nv-secret-in-mem"

    # Graceful ImportError handling
    monkeypatch.delitem(sys.modules, "litellm", raising=False)
    real_import = builtins.__import__

    def _block_litellm(name, *a, **kw):
        if name == "litellm":
            raise ImportError("No module named 'litellm'")
        return real_import(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", _block_litellm)
    ok_pf, msg_pf = adapter.preflight(spec)
    assert not ok_pf
    assert "direct_openai_sse" in msg_pf


def test_cursor_cli_parsing_cmd_and_timeout(tmp_path: Path, monkeypatch) -> None:
    content, meta = parse_cursor_json(
        json.dumps({
            "result": "Audit passed",
            "duration_ms": 1500,
            "duration_api_ms": 1200,
            "session_id": "s1",
            "is_error": False,
            "usage": {"inputTokens": 5850, "outputTokens": 57, "reasoningTokens": 55, "cacheReadTokens": 4224},
        })
    )
    assert content == "Audit passed"
    assert meta["duration_ms"] == 1500
    assert meta["session_id"] == "s1"
    assert meta["usage"]["prompt_tokens"] == 5850
    assert meta["usage"]["completion_tokens"] == 57
    assert meta["usage"]["completion_tokens_details"]["reasoning_tokens"] == 55

    ndjson = "\n".join([
        json.dumps({"type": "system", "subtype": "init", "model": "Grok 4.7 256K Medium", "session_id": "s2"}),
        json.dumps({"type": "tool_call", "subtype": "started", "name": "read_file"}),
        json.dumps({"type": "tool_call", "subtype": "started", "name": "grep"}),
        json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "Part 1 "}]}}),
        json.dumps({"type": "result", "result": "Final Verdict", "duration_ms": 2200, "session_id": "s2"}),
    ])
    s_content, s_meta = parse_cursor_stream_json(ndjson)
    assert s_content == "Final Verdict"
    assert s_meta["tool_calls"] == 2
    assert s_meta["session_id"] == "s2"
    assert s_meta["model"] == "Grok 4.7 256K Medium"

    adapter = CursorCliAdapter()
    spec = RunSpec(
        "cur",
        "cursor_cli",
        "grok-4.7-medium",
        "cur.md",
        mode="agentic-readonly",
        params={"output_format": "stream-json", "trust": True},
    )
    cmd = adapter.build_command("/root/.grok/bin/agent-host", spec, prompt_file=tmp_path / "prompt.txt")
    assert "--permission-mode" in cmd and "plan" in cmd
    assert "--sandbox" in cmd and "enabled" in cmd
    assert "--always-approve" not in cmd
    assert "--prompt-file" in cmd

    # Watchdog timeout test using a tiny sleeping fake binary
    fake_bin = tmp_path / "fake_agent.sh"
    fake_bin.write_text("#!/usr/bin/env bash\nsleep 5\n", encoding="utf-8")
    fake_bin.chmod(0o755)
    t_spec = RunSpec("cur_to", "cursor_cli", "sonnet-4.5", "cur_to.md", timeout_sec=1, params={"binary": str(fake_bin)})
    res = adapter.run(_dummy_suite(tmp_path), t_spec, "hello", tmp_path)
    assert not res.ok
    assert res.exit_code == 124
    assert "timed out" in (res.error or "")


def test_secrets_loader_and_cli_smoke(tmp_path: Path, capsys, monkeypatch) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text('export CUSTOM_TEST_KEY="super-secret-value"\n', encoding="utf-8")
    monkeypatch.delenv("CUSTOM_TEST_KEY", raising=False)
    assert load_secret_from_env_or_dotenv(("CUSTOM_TEST_KEY",), dotenv_path=dotenv) == "super-secret-value"

    art = tmp_path / "art.txt"
    art.write_text("bundle text", encoding="utf-8")
    manifest = tmp_path / "s.json"
    out_dir = tmp_path / "out"
    work_dir = tmp_path / "work"
    manifest.write_text(
        json.dumps(
            {
                "suite_id": "cli_smoke",
                "output_dir": str(out_dir),
                "work_dir": str(work_dir),
                "user_prompt": "Check this.",
                "artifact": {"path": str(art), "expected_sha256": sha256_file(art)},
                "runs": [
                    {
                        "slug": "g1",
                        "adapter": "direct_openai_sse",
                        "model": "nvidia:z-ai/glm-5.3-flash",
                        "out_filename": "g1.md",
                        "params": {"api_key_envs": ["CUSTOM_TEST_KEY"]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ATOOLS_ENV_FILE", str(dotenv))

    assert cli_main(["validate", str(manifest)]) == 0
    val_out = capsys.readouterr().out
    assert "super-secret-value" not in val_out

    assert cli_main(["probe", str(manifest)]) == 0
    assert cli_main(["run", str(manifest), "--dry-run"]) == 0
    dry_out = capsys.readouterr().out
    assert "DRY-RUN suite=cli_smoke" in dry_out

    # Test status detects BENCH_STOPPED.md banner
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "BENCH_STOPPED.md").write_text("# Hard Stop\nReason: test\n", encoding="utf-8")
    (work_dir / "state.txt").write_text("STATE=STOPPED_SYSTEMIC\n", encoding="utf-8")
    assert cli_main(["status", str(manifest)]) == 0
    st_out = capsys.readouterr().out
    assert "SYSTEMIC HARD STOP DETECTED" in st_out
