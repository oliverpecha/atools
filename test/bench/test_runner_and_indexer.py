"""Unit tests for BenchmarkRunner queue transitions, tamper guard, and indexer."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, Dict, Optional

from bench.adapters import ADAPTER_REGISTRY, BaseAdapter, HeartbeatFn
from bench.indexer import build_suite_index
from bench.runner import BenchmarkRunner
from bench.schema import (
    AdapterResult,
    ArtifactSpec,
    RunSpec,
    SuiteConfig,
    ValidatorConfig,
    sha256_file,
)


def _valid_body() -> str:
    return "## Verdict\n\n**NOT READY** — 2 blockers found.\n\n" + ("Evidence check. " * 50)


class _ScriptedAdapter(BaseAdapter):
    name = "scripted_test"
    outcomes: Dict[str, Callable[[RunSpec], AdapterResult]] = {}
    calls: list[str] = []

    def run(
        self,
        suite: SuiteConfig,
        spec: RunSpec,
        staged_prompt: str,
        work_dir: Path,
        heartbeat: Optional[HeartbeatFn] = None,
    ) -> AdapterResult:
        self.calls.append(spec.slug)
        if heartbeat:
            heartbeat(spec.slug, 30, 100, 200)
        return self.outcomes[spec.slug](spec)


def _make_suite(tmp_path: Path, runs: list[RunSpec], max_consec_fails: int = 3) -> tuple[SuiteConfig, Path]:
    art = tmp_path / "bundle.txt"
    art.write_text("immutable bundle payload", encoding="utf-8")
    suite = SuiteConfig(
        suite_id="test_suite",
        title="Test Suite",
        output_dir=str(tmp_path / "out"),
        work_dir=str(tmp_path / "work"),
        system_prompt="Zero tools.",
        user_prompt="Audit the bundle.",
        artifact=ArtifactSpec(path=str(art), expected_sha256=sha256_file(art), attach_mode="inline"),
        cooldown_sec=0,
        max_consec_fails=max_consec_fails,
        validators=ValidatorConfig(min_bytes=100, require_any_patterns=["NOT READY", "VERDICT"]),
        runs=runs,
    )
    return suite, art


def test_runner_auto_resume_skip_pass_and_continue_on_model_fail(tmp_path: Path, monkeypatch) -> None:
    _ScriptedAdapter.calls = []
    _ScriptedAdapter.outcomes = {
        "m1": lambda s: AdapterResult(True, 0, 5.0, _valid_body(), _valid_body()),
        "m2": lambda s: AdapterResult(False, 1, 8.0, "HTTP 504 Gateway Timeout", "", error="HTTP 504"),
        "m3": lambda s: AdapterResult(
            True,
            0,
            12.0,
            _valid_body(),
            _valid_body(),
            reasoning="deep thinking",
            finish_reason="stop",
            usage={
                "prompt_tokens": 100000,
                "completion_tokens": 5000,
                "completion_tokens_details": {"reasoning_tokens": 3000},
            },
        ),
    }
    monkeypatch.setitem(ADAPTER_REGISTRY, "scripted_test", _ScriptedAdapter)

    runs = [
        RunSpec("m1", "scripted_test", "nvidia:a/m1", "m1.md"),
        RunSpec("m2", "scripted_test", "nvidia:a/m2", "m2.md"),
        RunSpec("m3", "scripted_test", "nvidia:a/m3", "m3.md", input_cost_per_1m=1.0, output_cost_per_1m=2.0),
        RunSpec("m4", "scripted_test", "nvidia:google/gemma-3-12b-it", "m4.md", pre_filtered_status="404", pre_filtered_reason="NIM 404"),
    ]
    suite, _ = _make_suite(tmp_path, runs)

    # Pre-seed m1 as PASS so auto-resume skips it
    out_dir = Path(suite.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "m1.md").write_text("# Report\n\n## Metadata\n- Status Tag: PASS\n", encoding="utf-8")

    rc = BenchmarkRunner(suite).run()
    assert rc == 0
    assert _ScriptedAdapter.calls == ["m2", "m3"]
    assert "- Status Tag: FAIL" in (out_dir / "m2.md").read_text(encoding="utf-8")
    assert "- Status Tag: PASS" in (out_dir / "m3.md").read_text(encoding="utf-8")
    assert "- Status Tag: 404" in (out_dir / "m4.md").read_text(encoding="utf-8")
    assert not (out_dir / "BENCH_STOPPED.md").exists()

    # Verify indexer parses reports + token/cost summary
    md, rows, written = build_suite_index(suite, out_md_path=out_dir / "index.md")
    assert written is not None and written.is_file()
    assert len(rows) == 4
    m3_row = next(r for r in rows if r["slug"] == "m3")
    assert m3_row["prompt_tokens"] == 100000
    assert m3_row["reasoning_tokens"] == 3000
    assert m3_row["cost_usd"] == 0.11
    assert "Token & Cost Summary" in md


def test_runner_systemic_hard_stop_max_consec_fails(tmp_path: Path, monkeypatch) -> None:
    _ScriptedAdapter.calls = []
    _ScriptedAdapter.outcomes = {
        "f1": lambda s: AdapterResult(False, 1, 2.0, "err1", "", error="err1"),
        "f2": lambda s: AdapterResult(False, 1, 2.0, "err2", "", error="err2"),
        "f3": lambda s: AdapterResult(True, 0, 2.0, _valid_body(), _valid_body()),
    }
    monkeypatch.setitem(ADAPTER_REGISTRY, "scripted_test", _ScriptedAdapter)

    runs = [
        RunSpec("f1", "scripted_test", "nvidia:a/f1", "f1.md"),
        RunSpec("f2", "scripted_test", "nvidia:a/f2", "f2.md"),
        RunSpec("f3", "scripted_test", "nvidia:a/f3", "f3.md"),
    ]
    suite, _ = _make_suite(tmp_path, runs, max_consec_fails=2)
    rc = BenchmarkRunner(suite).run()
    assert rc == 1
    assert _ScriptedAdapter.calls == ["f1", "f2"]
    stop_md = Path(suite.output_dir) / "BENCH_STOPPED.md"
    assert stop_md.is_file()
    assert "consecutive model failures" in stop_md.read_text(encoding="utf-8")
    assert "STATE=STOPPED_SYSTEMIC" in (Path(suite.work_dir) / "state.txt").read_text(encoding="utf-8")


def test_runner_artifact_sha_tamper_mid_run_hard_stops(tmp_path: Path, monkeypatch) -> None:
    _ScriptedAdapter.calls = []
    runs = [
        RunSpec("tamper1", "scripted_test", "nvidia:a/t1", "t1.md"),
        RunSpec("tamper2", "scripted_test", "nvidia:a/t2", "t2.md"),
    ]
    suite, art = _make_suite(tmp_path, runs)

    def _tamper_during_run(spec: RunSpec) -> AdapterResult:
        art.write_text("CORRUPTED BY AGENT", encoding="utf-8")
        return AdapterResult(True, 0, 1.0, _valid_body(), _valid_body())

    _ScriptedAdapter.outcomes = {
        "tamper1": _tamper_during_run,
        "tamper2": lambda s: AdapterResult(True, 0, 1.0, _valid_body(), _valid_body()),
    }
    monkeypatch.setitem(ADAPTER_REGISTRY, "scripted_test", _ScriptedAdapter)

    rc = BenchmarkRunner(suite).run()
    assert rc == 1
    assert _ScriptedAdapter.calls == ["tamper1"]
    stop_txt = (Path(suite.output_dir) / "BENCH_STOPPED.md").read_text(encoding="utf-8")
    assert "SHA-256 mismatch" in stop_txt
    assert "STATE=STOPPED_SYSTEMIC" in (Path(suite.work_dir) / "state.txt").read_text(encoding="utf-8")
