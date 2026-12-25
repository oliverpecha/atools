"""Tier-2 allowlisted RUNNER_MODEL / RUNNER_THINKING env_overrides."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from qctl import scheduler
from qctl.scheduler import sandbox_exec
from qctl.scheduler.core import (
    ALLOWED_RUNNER_THINKING,
    DEFAULT_ALLOWED_RUNNER_MODELS,
    QueueContext,
)

DEFAULT_MODELS = (
    "grok-4.7",
    "grok-4.7-fast",
    "grok-4.7-xhigh-fast",
    "cheap",
    "balanced",
    "smart",
)
THINKING_LEVELS = ("low", "medium", "high", "xhigh")
FORBIDDEN_KEYS = (
    "VERIFIER_MODEL",
    "VERIFIER_ENGINE",
    "RUNNER_ENGINE",
    "LD_PRELOAD",
    "PYTHONPATH",
    "ATOOLS_ALLOW_MAIN",
    "PATH",
)


def _git_env() -> dict:
    env = dict(os.environ)
    env.update({
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@local",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@local",
    })
    env.pop("ATOOLS_ALLOW_MAIN", None)
    env.pop("ATOOLS_ALLOW_PUSH", None)
    return env


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    env = _git_env()

    def g(*args: str) -> None:
        subprocess.run(
            ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
            check=True, capture_output=True, text=True, env=env,
        )

    g("init", "-b", "main")
    (repo / "a.py").write_text("a = 1\n", encoding="utf-8")
    g("add", ".")
    g("commit", "-m", "init")


@pytest.fixture
def admit_env(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    _init_repo(repo)
    code = tmp_path / "code"
    var = tmp_path / "var"
    sync = tmp_path / "sync"
    (code / "launchkit" / "profiles").mkdir(parents=True)
    (var / "campaigns" / "c1" / "prompts").mkdir(parents=True)
    (code / "launchkit" / "profiles" / "python-actl.sh").write_text("# mock\n", encoding="utf-8")
    monkeypatch.delenv("QCTL_ROOT", raising=False)
    monkeypatch.setenv("QCTL_CODE_ROOT", str(code))
    monkeypatch.setenv("QCTL_VAR_DIR", str(var))
    monkeypatch.setenv("QCTL_SYNC_DIR", str(sync))
    monkeypatch.setenv("QCTL_OWNER_KEY", str(tmp_path / "owner.key"))
    monkeypatch.setenv("CAMPAIGN_LOCK", str(tmp_path / "camp.lock"))
    ctx = QueueContext()
    limits = ctx.load_limits()
    limits["allowed_repos"] = [str(repo.resolve())]
    limits["allowed_profiles"] = ["python-actl"]
    scheduler.atomic_write(ctx.limits_path, json.dumps(limits) + "\n")
    (var / "campaigns" / "c1" / "prompts" / "task.md").write_text("Do {{TAG}}\n", encoding="utf-8")
    return ctx, var / "campaigns" / "c1", repo


def _task(tid: str) -> dict:
    return {
        "id": tid,
        "slug": tid.split("-")[-1].lower(),
        "priority": 2,
        "allowed_paths": "a.py",
        "prompt": "prompts/task.md",
        "verify": "true",
        "est_sec": 100,
    }


def _workload(camp: Path, repo: Path, wid: str, tid: str, env_overrides=None) -> dict:
    wl = {
        "schema_version": 3,
        "action": "submit",
        "workload_id": wid,
        "submitted_by": {"provider": "gemini", "session": "s", "symbol": "t"},
        "source_dir": str(camp),
        "repo": str(repo),
        "base_ref": "main",
        "profile": "python-actl",
        "tasks": [_task(tid)],
    }
    if env_overrides is not None:
        wl["env_overrides"] = env_overrides
    return wl


def _admit(ctx, camp, repo, wid, tid, env_overrides=None, limits=None):
    data = _workload(camp, repo, wid, tid, env_overrides)
    fpath = ctx.inbox_dir / f"{wid}.workload.json"
    fpath.write_text(json.dumps(data), encoding="utf-8")
    pool = ctx.load_pool()
    ok, info = scheduler.validate_and_admit_workload(
        ctx, fpath, data, pool, ctx.load_history(), limits if limits is not None else ctx.load_limits()
    )
    if ok:
        ctx.save_pool(pool)
    return ok, info, pool


def _meta(**extra):
    base = {"base_ref": "main", "base_sha": "abc123", "lane": "standard", "maxpar": 1, "profile": "python-actl"}
    base.update(extra)
    return base


def test_default_allowlists_and_limits_fallback(tmp_path, monkeypatch):
    assert list(DEFAULT_ALLOWED_RUNNER_MODELS) == list(DEFAULT_MODELS)
    assert tuple(ALLOWED_RUNNER_THINKING) == THINKING_LEVELS
    monkeypatch.setenv("QCTL_ROOT", str(tmp_path))
    ctx = QueueContext(root=tmp_path)
    loaded = ctx.load_limits()
    assert loaded["allowed_runner_models"] == list(DEFAULT_ALLOWED_RUNNER_MODELS)
    ctx.limits_path.write_text(json.dumps({"max_slots": 2}), encoding="utf-8")
    stale = ctx.load_limits()
    assert stale["max_slots"] == 2
    assert stale["allowed_runner_models"] == list(DEFAULT_ALLOWED_RUNNER_MODELS)


@pytest.mark.parametrize("model", DEFAULT_MODELS)
def test_admit_accepts_default_runner_models(admit_env, model):
    ctx, camp, repo = admit_env
    slug = model.replace(".", "").replace("-", "")[:12]
    ok, info, pool = _admit(
        ctx, camp, repo, f"wl_model_{slug}", f"WI-T6-M{DEFAULT_MODELS.index(model)}",
        {"RUNNER_MODEL": model, "RUNNER_WAIT": "90", "MAXRERUN": "1"},
    )
    assert ok, info
    assert pool[-1]["env_overrides"]["RUNNER_MODEL"] == model
    assert pool[-1]["env_overrides"]["RUNNER_WAIT"] == "90"
    assert pool[-1]["env_overrides"]["MAXRERUN"] == "1"


@pytest.mark.parametrize("level", THINKING_LEVELS)
def test_admit_accepts_runner_thinking_levels(admit_env, level):
    ctx, camp, repo = admit_env
    ok, info, pool = _admit(
        ctx, camp, repo, f"wl_think_{level}", f"WI-T6-T{THINKING_LEVELS.index(level)}",
        {"RUNNER_THINKING": level, "RUNNER_MODEL": "cheap"},
    )
    assert ok, info
    assert pool[-1]["env_overrides"]["RUNNER_THINKING"] == level
    assert pool[-1]["env_overrides"]["RUNNER_MODEL"] == "cheap"


def test_admit_none_and_empty_env_overrides_remain_valid(admit_env):
    ctx, camp, repo = admit_env
    ok, info, pool = _admit(ctx, camp, repo, "wl_none", "WI-T6-NONE")
    assert ok, info
    assert pool[-1]["env_overrides"] == {}
    ok, info, pool = _admit(ctx, camp, repo, "wl_empty", "WI-T6-EMPTY", {})
    assert ok, info
    assert pool[-1]["env_overrides"] == {}


def test_custom_allowed_runner_models_override(admit_env):
    ctx, camp, repo = admit_env
    limits = ctx.load_limits()
    limits["allowed_runner_models"] = ["custom-lab"]
    scheduler.atomic_write(ctx.limits_path, json.dumps(limits) + "\n")

    ok, info, pool = _admit(
        ctx, camp, repo, "wl_custom_ok", "WI-T6-CUST",
        {"RUNNER_MODEL": "custom-lab"},
    )
    assert ok, info
    assert pool[-1]["env_overrides"]["RUNNER_MODEL"] == "custom-lab"

    ok, info, pool = _admit(
        ctx, camp, repo, "wl_custom_bad", "WI-T6-CUSB",
        {"RUNNER_MODEL": "cheap"},
    )
    assert not ok
    assert "not in allowed_runner_models" in info

    limits["allowed_runner_models"] = []
    scheduler.atomic_write(ctx.limits_path, json.dumps(limits) + "\n")
    ok, info, pool = _admit(
        ctx, camp, repo, "wl_custom_empty", "WI-T6-CUSE",
        {"RUNNER_MODEL": "custom-lab"},
    )
    assert not ok
    assert "not in allowed_runner_models" in info


@pytest.mark.parametrize(
    "value,needle",
    [
        ("not-a-model", "not in allowed_runner_models"),
        (123, "not in allowed_runner_models"),
        ("grok-4.7\nFOO=1", "not in allowed_runner_models"),
        ("", "not in allowed_runner_models"),
        (" cheap", "not in allowed_runner_models"),
    ],
)
def test_admit_rejects_bad_runner_model(admit_env, value, needle):
    ctx, camp, repo = admit_env
    ok, info, _pool = _admit(
        ctx, camp, repo, "wl_bad_model", "WI-T6-BADM",
        {"RUNNER_MODEL": value},
    )
    assert not ok
    assert needle in info


@pytest.mark.parametrize("value", ["ultra", "", None, "LOW", 1])
def test_admit_rejects_bad_runner_thinking(admit_env, value):
    ctx, camp, repo = admit_env
    ok, info, _pool = _admit(
        ctx, camp, repo, "wl_bad_think", "WI-T6-BADT",
        {"RUNNER_THINKING": value},
    )
    assert not ok
    assert "invalid RUNNER_THINKING" in info


@pytest.mark.parametrize("key", FORBIDDEN_KEYS)
def test_admit_rejects_forbidden_override_keys(admit_env, key):
    ctx, camp, repo = admit_env
    ok, info, _pool = _admit(
        ctx, camp, repo, f"wl_forbid_{key.lower()}", "WI-T6-FORB",
        {key: "1"},
    )
    assert not ok
    assert "unsupported env_overrides key" in info
    assert key in info


def test_admit_preserves_legacy_wait_and_rerun_bounds(admit_env):
    ctx, camp, repo = admit_env
    ok, info, pool = _admit(
        ctx, camp, repo, "wl_legacy", "WI-T6-LEGA",
        {"RUNNER_WAIT": 3600, "MAXRERUN": 2},
    )
    assert ok, info
    assert pool[-1]["env_overrides"] == {"RUNNER_WAIT": "3600", "MAXRERUN": "2"}

    ok, info, _pool = _admit(
        ctx, camp, repo, "wl_wait_lo", "WI-T6-WAIT",
        {"RUNNER_WAIT": "10"},
    )
    assert not ok and "RUNNER_WAIT out of bounds" in info

    ok, info, _pool = _admit(
        ctx, camp, repo, "wl_rerun_hi", "WI-T6-RERU",
        {"MAXRERUN": "9"},
    )
    assert not ok and "MAXRERUN out of bounds" in info

    ok, info, _pool = _admit(
        ctx, camp, repo, "wl_not_obj", "WI-T6-NOBJ",
        ["RUNNER_WAIT"],
    )
    assert not ok and "env_overrides must be object" in info


def test_worker_env_forwards_valid_runner_overrides(tmp_path):
    env = sandbox_exec.worker_env(
        "wave-t6",
        tmp_path,
        _meta(env_overrides={
            "RUNNER_WAIT": "90",
            "MAXRERUN": "1",
            "RUNNER_MODEL": "grok-4.7-fast",
            "RUNNER_THINKING": "xhigh",
        }),
        tmp_path / "kit",
    )
    assert env["RUNNER_WAIT"] == "90"
    assert env["MAXRERUN"] == "1"
    assert env["RUNNER_MODEL"] == "grok-4.7-fast"
    assert env["RUNNER_THINKING"] == "xhigh"


@pytest.mark.parametrize(
    "overrides,absent",
    [
        ({"RUNNER_MODEL": "grok-4.7\nFOO=1"}, "RUNNER_MODEL"),
        ({"RUNNER_MODEL": "cheap model"}, "RUNNER_MODEL"),
        ({"RUNNER_MODEL": ""}, "RUNNER_MODEL"),
        ({"RUNNER_MODEL": 123}, "RUNNER_MODEL"),
        ({"RUNNER_THINKING": "ultra"}, "RUNNER_THINKING"),
        ({"RUNNER_THINKING": ""}, "RUNNER_THINKING"),
        ({"RUNNER_THINKING": None}, "RUNNER_THINKING"),
        ({"VERIFIER_MODEL": "smart"}, "VERIFIER_MODEL"),
        ({"VERIFIER_ENGINE": "x"}, "VERIFIER_ENGINE"),
        ({"RUNNER_ENGINE": "x"}, "RUNNER_ENGINE"),
        ({"PATH": "/tmp"}, "PATH"),
        ({"PYTHONPATH": "/tmp"}, "PYTHONPATH"),
        ({"LD_PRELOAD": "/tmp/x.so"}, "LD_PRELOAD"),
        ({"ATOOLS_ALLOW_MAIN": "1"}, "ATOOLS_ALLOW_MAIN"),
    ],
)
def test_worker_env_drops_unvalidated_or_malicious_overrides(tmp_path, overrides, absent):
    env = sandbox_exec.worker_env(
        "wave-t6",
        tmp_path,
        _meta(env_overrides=overrides),
        tmp_path / "kit",
    )
    assert absent not in env
    if absent == "PATH":
        assert env.get("PATH") != "/tmp"


def test_worker_env_keeps_legacy_wait_when_model_is_dropped(tmp_path):
    env = sandbox_exec.worker_env(
        "wave-t6",
        tmp_path,
        _meta(env_overrides={
            "RUNNER_WAIT": "120",
            "RUNNER_MODEL": "bad model\nX=1",
            "RUNNER_THINKING": "high",
            "VERIFIER_MODEL": "smart",
        }),
        tmp_path / "kit",
    )
    assert env["RUNNER_WAIT"] == "120"
    assert env["RUNNER_THINKING"] == "high"
    assert "RUNNER_MODEL" not in env
    assert "VERIFIER_MODEL" not in env
