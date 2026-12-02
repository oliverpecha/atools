"""Exhaustive dry/offline tests, adapter subprocess coverage, notify plumbing, and real tmux lifecycle."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
import types
from pathlib import Path
from typing import List, Optional

import pytest

from bench.adapters import ADAPTER_REGISTRY, BaseAdapter, HeartbeatFn, register_adapter
from bench.adapters.arouter_goose import ArouterGooseAdapter
from bench.adapters.direct_openai_sse import DirectOpenAISSEAdapter
from bench.cli import main as cli_main
from bench.notify import notify_telegram_best_effort
from bench.probe import run_probe
from bench.runner import BenchmarkRunner
from bench.schema import (
    AdapterResult,
    ArtifactSpec,
    RunSpec,
    SuiteConfig,
    ValidatorConfig,
    load_manifest,
    sha256_file,
)


def _write_demo_manifest(tmp_path: Path) -> tuple[Path, Path, Path]:
    art = tmp_path / "bundle.txt"
    art.write_text("immutable test payload\n", encoding="utf-8")
    out_dir = tmp_path / "out_never_created"
    work_dir = tmp_path / "work_never_created"
    manifest = tmp_path / "suite.json"
    manifest.write_text(
        json.dumps(
            {
                "suite_id": "dry_check",
                "title": "Dry Check Suite",
                "output_dir": str(out_dir),
                "work_dir": str(work_dir),
                "user_prompt": "Verify the payload.",
                "artifact": {
                    "path": str(art),
                    "expected_sha256": sha256_file(art),
                    "attach_mode": "inline",
                },
                "runs": [
                    {
                        "slug": "local_sse",
                        "adapter": "direct_openai_sse",
                        "model": "ollama:qwen2.5",
                        "out_filename": "local_sse.md",
                    },
                    {
                        "slug": "nim_404",
                        "adapter": "arouter_goose",
                        "model": "nvidia:google/gemma-3-12b-it",
                        "out_filename": "nim_404.md",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    return manifest, out_dir, work_dir


def test_all_dry_and_offline_commands_have_zero_filesystem_side_effects(
    tmp_path: Path, capsys
) -> None:
    manifest, out_dir, work_dir = _write_demo_manifest(tmp_path)

    # 1. validate
    assert cli_main(["validate", str(manifest)]) == 0
    val_out = capsys.readouterr().out
    assert "auth=none" in val_out
    assert not out_dir.exists()
    assert not work_dir.exists()

    # 2. offline probe (no --ping)
    assert cli_main(["probe", str(manifest)]) == 0
    probe_out = capsys.readouterr().out
    assert "[OK] artifact SHA verified" in probe_out
    assert "[404] nim_404" in probe_out
    assert not out_dir.exists()
    assert not work_dir.exists()

    # 3. run --dry-run (full & --only filtered)
    assert cli_main(["run", str(manifest), "--dry-run"]) == 0
    dry_all = capsys.readouterr().out
    assert "selected=2/2" in dry_all
    assert "local_sse" in dry_all and "nim_404" in dry_all

    assert cli_main(["run", str(manifest), "--dry-run", "--only", "local_sse"]) == 0
    dry_one = capsys.readouterr().out
    assert "selected=1/2" in dry_one
    assert "local_sse" in dry_one and "nim_404" not in dry_one
    assert not out_dir.exists()
    assert not work_dir.exists()

    # 4. index --dry-run
    assert cli_main(["index", str(manifest), "--dry-run"]) == 0
    idx_out = capsys.readouterr().out
    assert "Dry Check Suite — Batch Index" in idx_out
    assert not out_dir.exists()
    assert not work_dir.exists()

    # 5. --guide and --readme
    assert cli_main(["--guide"]) == 0
    assert "CLI Reference" in capsys.readouterr().out
    assert cli_main(["--readme"]) == 0
    assert "Adapter Invariants" in capsys.readouterr().out


def test_unknown_only_slug_fails_fast_in_run_and_probe(tmp_path: Path, capsys) -> None:
    manifest, _, _ = _write_demo_manifest(tmp_path)

    assert cli_main(["run", str(manifest), "--dry-run", "--only", "typo_slug"]) == 1
    assert "unknown --only slug(s): typo_slug" in capsys.readouterr().err

    assert cli_main(["probe", str(manifest), "--only", "typo_slug"]) == 1
    assert "unknown --only slug(s): typo_slug" in capsys.readouterr().out


def test_runner_force_flag_and_cooldown_semantics(tmp_path: Path, monkeypatch) -> None:
    calls: List[str] = []
    sleeps: List[int] = []

    class _FastAdapter(BaseAdapter):
        name = "fast_dummy"

        def run(self, suite, spec, staged_prompt, work_dir, heartbeat=None):
            calls.append(spec.slug)
            body = "## Verdict\n\n**READY FOR PS5-2**\n" + ("ok " * 60)
            return AdapterResult(True, 0, 1.0, body, body)

    monkeypatch.setitem(ADAPTER_REGISTRY, "fast_dummy", _FastAdapter)
    monkeypatch.setattr("bench.runner.time.sleep", lambda s: sleeps.append(s))

    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True)
    (out_dir / "r1.md").write_text("# Report\n\n## Metadata\n- Status Tag: PASS\n", encoding="utf-8")

    suite = SuiteConfig(
        suite_id="cd_test",
        title="Cooldown Test",
        output_dir=str(out_dir),
        work_dir=str(tmp_path / "work"),
        system_prompt="",
        user_prompt="Prompt",
        cooldown_sec=30,
        validators=ValidatorConfig(min_bytes=50, require_any_patterns=["READY"]),
        runs=[
            RunSpec("r1", "fast_dummy", "m/1", "r1.md"),
            RunSpec("r2", "fast_dummy", "m/2", "r2.md"),
            RunSpec("r3", "fast_dummy", "m/3", "r3.md"),
        ],
    )

    # First run: r1 is skipped (no sleep before r2), then sleeps once between r2 and r3
    assert BenchmarkRunner(suite).run(force=False) == 0
    assert calls == ["r2", "r3"]
    assert sleeps == [30]

    # Force run: executes all 3, sleeping twice (r1->r2, r2->r3)
    calls.clear()
    sleeps.clear()
    assert BenchmarkRunner(suite).run(force=True) == 0
    assert calls == ["r1", "r2", "r3"]
    assert sleeps == [30, 30]


def test_arouter_goose_agentic_workspace_isolation_git_diff_and_timeout(
    tmp_path: Path, monkeypatch
) -> None:
    # Build a tiny source git repo
    repo = tmp_path / "src_repo"
    repo.mkdir()
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "wip/test"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), check=True)
    subprocess.run(["git", "add", "app.py"], cwd=str(repo), check=True)
    commit_msg = (
        "test(bench): init fixture repo (WI-TOOLS-99)\n\n"
        "Why: Baseline commit for isolated agentic git diff test.\n\n"
        "What changed:\n- app.py: Add baseline file.\n\n"
        "Result: 1 file committed.\n"
    )
    subprocess.run(["git", "commit", "-q", "-m", commit_msg], cwd=str(repo), check=True)

    # Fake arouter script that mutates app.py in its cwd and prints output
    fake_bin_dir = tmp_path / "bin"
    fake_bin_dir.mkdir()
    fake_arouter = fake_bin_dir / "arouter"
    fake_arouter.write_text(
        "#!/usr/bin/env bash\n"
        "echo 'x = 2' > app.py\n"
        "echo '## Verdict: READY'\n",
        encoding="utf-8",
    )
    fake_arouter.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_bin_dir}:{shutil.which('git').rsplit('/', 1)[0]}:/usr/bin:/bin")

    suite = SuiteConfig(
        suite_id="ag_test",
        title="Agentic",
        output_dir=str(tmp_path / "out"),
        work_dir=str(tmp_path / "work"),
        system_prompt="",
        user_prompt="Fix app.py",
        artifact=ArtifactSpec(path=str(repo), attach_mode="workspace_copy"),
    )
    spec = RunSpec(
        "goose_ag",
        "arouter_goose",
        "google:gemini-3.8-flash",
        "ag.md",
        mode="agentic-workspace",
        timeout_sec=30,
    )
    res = ArouterGooseAdapter().run(suite, spec, "Fix app.py", tmp_path / "work")
    assert res.ok
    assert "app.py" in res.extra_meta.get("git_diff_stat", "")
    # Original repo must remain completely untouched
    assert (repo / "app.py").read_text(encoding="utf-8") == "x = 1\n"

    # Timeout test: fake arouter sleeps beyond timeout_sec + 60 -> use monkeypatched deadline via tiny sleep
    fake_arouter.write_text("#!/usr/bin/env bash\nsleep 10\n", encoding="utf-8")
    spec_to = RunSpec("goose_to", "arouter_goose", "google:gemini-3.8-flash", "to.md", timeout_sec=1)
    # Patch subprocess.Popen.wait to raise TimeoutExpired quickly
    orig_popen = subprocess.Popen

    class _FastTimeoutPopen(orig_popen):
        def wait(self, timeout=None):
            if timeout and timeout > 5:
                raise subprocess.TimeoutExpired(self.args, timeout)
            return super().wait(timeout=timeout)

    monkeypatch.setattr("bench.adapters.arouter_goose.subprocess.Popen", _FastTimeoutPopen)
    res_to = ArouterGooseAdapter().run(suite, spec_to, "Slow prompt", tmp_path / "work")
    assert not res_to.ok
    assert res_to.exit_code == 124
    assert "timed out" in (res_to.error or "")


def test_probe_live_ping_mocked_and_custom_adapter_registration(
    tmp_path: Path, monkeypatch
) -> None:
    class _PingAdapter(BaseAdapter):
        name = "ping_mock"

        def run(self, suite, spec, staged_prompt, work_dir, heartbeat=None):
            if "good_comma" in spec.slug:
                return AdapterResult(True, 0, 0.5, "1,170", "1,170", reasoning="17*23=391", finish_reason="stop")
            return AdapterResult(True, 0, 0.5, "9999", "9999", finish_reason="stop")

    register_adapter("ping_mock", _PingAdapter)
    try:
        suite = SuiteConfig(
            suite_id="ping_unit",
            title="Ping Unit",
            output_dir=str(tmp_path / "out"),
            work_dir=str(tmp_path / "work"),
            system_prompt="",
            user_prompt="Prompt",
            runs=[
                RunSpec("good_comma", "ping_mock", "m/good", "g.md"),
                RunSpec("bad_ans", "ping_mock", "m/bad", "b.md"),
            ],
        )
        rc_ok, lines_ok = run_probe(suite, only_slugs=["good_comma"], live_ping=True)
        assert rc_ok == 0
        assert any("[PING OK] good_comma" in ln for ln in lines_ok)

        rc_bad, lines_bad = run_probe(suite, only_slugs=["bad_ans"], live_ping=True)
        assert rc_bad == 1
        assert any("[PING FAIL] bad_ans" in ln for ln in lines_bad)
    finally:
        ADAPTER_REGISTRY.pop("ping_mock", None)


def test_notify_telegram_bridges_to_fleet_notify(monkeypatch) -> None:
    sent = []

    fake_fleet_notify = types.ModuleType("fleet.notify")

    def _fake_send(session_name, sha, text, extra=None):
        sent.append((session_name, sha, text, extra))
        return True

    fake_fleet_notify.send_telegram = _fake_send  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fleet.notify", fake_fleet_notify)

    # Disabled via env -> no call
    monkeypatch.setenv("ATOOLS_NOTIFY_DISABLE", "1")
    assert notify_telegram_best_effort("hello", suite_id="s1") is False
    assert sent == []

    # Enabled -> calls send_telegram with mode="system"
    monkeypatch.setenv("ATOOLS_NOTIFY_DISABLE", "0")
    assert notify_telegram_best_effort("alert msg", suite_id="s1") is True
    assert len(sent) == 1
    assert sent[0][0] == "abench-s1"
    assert sent[0][2] == "alert msg"
    assert sent[0][3] == {"mode": "system"}


def test_real_detached_tmux_run_status_and_stop_lifecycle(tmp_path: Path, capsys) -> None:
    if not shutil.which("tmux"):
        pytest.skip("tmux not installed")

    suite_id = f"tmuxlife_{int(time.time())}"
    fake_agent = tmp_path / "slow_agent.sh"
    fake_agent.write_text("#!/usr/bin/env bash\nsleep 30\n", encoding="utf-8")
    fake_agent.chmod(0o755)

    out_dir = tmp_path / "out"
    work_dir = tmp_path / "work"
    manifest = tmp_path / "life.json"
    manifest.write_text(
        json.dumps(
            {
                "suite_id": suite_id,
                "output_dir": str(out_dir),
                "work_dir": str(work_dir),
                "user_prompt": "Sleep test",
                "cooldown_sec": 0,
                "runs": [
                    {
                        "slug": "sleeper",
                        "adapter": "cursor_cli",
                        "model": "dummy",
                        "out_filename": "sleeper.md",
                        "timeout_sec": 60,
                        "params": {"binary": str(fake_agent)},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    try:
        # Launch detached
        assert cli_main(["run", str(manifest), "--detach"]) == 0
        assert f"abench-{suite_id}" in capsys.readouterr().out

        # Wait briefly for tmux to enter RUNNING state
        time.sleep(0.8)

        # Duplicate --detach while alive must fail cleanly
        assert cli_main(["run", str(manifest), "--detach"]) == 1
        assert "already running" in capsys.readouterr().err

        # Status reports ALIVE
        assert cli_main(["status", str(manifest)]) == 0
        st_alive = capsys.readouterr().out
        assert "ALIVE" in st_alive

        # Stop kills tmux session & child process
        assert cli_main(["stop", str(manifest)]) == 0
        assert "Stopped detached benchmark session" in capsys.readouterr().out

        # Status now reports DONE + STOPPED_BY_USER
        assert cli_main(["status", str(manifest)]) == 0
        st_done = capsys.readouterr().out
        assert "DONE" in st_done
        assert "STATE=STOPPED_BY_USER" in st_done
    finally:
        subprocess.run(
            ["tmux", "kill-session", "-t", f"abench-{suite_id}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
