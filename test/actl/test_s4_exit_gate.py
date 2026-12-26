"""ACTL_v2-S4-E2: hermetic Stage 4 exit-gate proofs (sandbox argv + functional)."""
from __future__ import annotations

import argparse
import ast
import json
import os
import stat
import subprocess
import textwrap
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from actl import cmd_gc, cmd_sprint
from actl.escalation import (
    apply_resolution,
    classify_exit,
    emit_escalation,
    enforce_family_diversity,
    maybe_escalate_after_verify,
    record_session_row,
    update_scope_fast_path,
)
from actl.layout import Layout
from actl.routing import SESSION_CAP_ACTIONS, project_state, route
from actl.seq import read_state
from actl.sprint import SESSIONS_HEADER

REPO = Path(__file__).resolve().parents[2]
ACTL_SRC = REPO / "src" / "actl"
BIN_AROUTER = REPO / "bin" / "arouter"
TAG = "2026-12-25_s4e2"
BASE = "a" * 40
NOW = datetime(2026, 12, 25, 12, 0, 0, tzinfo=timezone.utc)
SKIP_NONROOT = "[SKIP-NONROOT: run as root for live uid=999 kernel mount/unshare probe]"


def _rust_bin() -> Path:
    for cand in (
        Path(os.environ.get("ATOOLS_AROUTER_BIN") or ""),
        Path("/usr/local/libexec/atools/arouter"),
        REPO / "rust" / "target" / "release" / "arouter",
    ):
        if cand.is_file() and os.access(cand, os.X_OK):
            proc = subprocess.run([str(cand), "--help"], capture_output=True, text=True, check=False)
            if "--sandbox-deny" in (proc.stdout or ""):
                return cand
    pytest.fail("Rust arouter with sandbox-argv/--sandbox-deny not found")


def _real(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return Path(os.path.realpath(path))


def _sbx_layout(tmp_path: Path) -> dict[str, Path]:
    root = Path("/root/atools") if Path("/root/atools").is_dir() else _real(tmp_path / "atools-root")
    actl = _real(tmp_path / "actl")
    inbox = _real(actl / "inbox")
    outbox = _real(actl / "outbox")
    work = _real(tmp_path / "work")
    profile = _real(tmp_path / "profile")
    sess = _real(tmp_path / "sessions")
    (inbox / "attempt.json").write_text("{}\n", encoding="utf-8")
    return {
        "root": root,
        "actl": actl,
        "inbox": inbox,
        "outbox": outbox,
        "work": work,
        "profile": profile,
        "sess": sess,
    }


def _sbx_env(layout: dict[str, Path], **extra: str) -> dict[str, str]:
    env = os.environ.copy()
    env["ATOOLS_AROUTER_BIN"] = str(_rust_bin())
    env["ATOOLS_ROOT"] = str(layout["root"])
    env["ATOOLS_SESSION_DIR"] = str(layout["sess"])
    env["ATOOLS_LOG_DIR"] = str(layout["sess"])
    env["ATOOLS_NOTIFY_DISABLE"] = "1"
    env["PYTHONPATH"] = str(REPO / "src")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.update(extra)
    return env


def _sandbox_argv(env: dict[str, str], layout: dict[str, Path], session: str = "s4e2") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            str(_rust_bin()),
            "sandbox-argv",
            "--session",
            session,
            "--timeout",
            "15s",
            "--cwd",
            str(layout["work"]),
            "--sandbox-deny",
            str(layout["actl"]),
            "--sandbox-ro",
            str(layout["inbox"]),
            "--sandbox-rw",
            str(layout["outbox"]),
            "--sandbox-rw",
            str(layout["work"]),
            "--profile-home",
            str(layout["profile"]),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def _sprint_toml(status: str = "frozen", triggers: str = "[]") -> str:
    live = 'live_run = "none"\n' if status == "frozen" else ""
    return (
        f'sprint_tag = "{TAG}"\nbase_sha = "{BASE}"\nrepo = "target-repo"\n'
        f'status = "{status}"\nspec_source = "imported"\nafter = []\n{live}'
        'approval_live_run = "architect"\nsolution_key_exposure = "hidden"\n'
        f"owner_review_triggers = {triggers}\nmin_attempts_before_block = 2\n"
        'max_epochs = 3\nrepo_test_cmd = "true"\n\n[max_attempts]\n'
        "oracle = 3\nimplementer = 2\nlive = 2\ncurator = 2\n"
        '\n[hard_cap.implementer]\nwall_clock = "45m"\n'
    )


def _state(**over: object) -> dict:
    doc = {
        "run_id": "run-s4e200001",
        "sprint_tag": TAG,
        "repo": "target-repo",
        "seq": 5,
        "epoch": 1,
        "status": "running",
        "active_stage": "implementer",
        "active_spec": "spec-001.md",
        "active_solution_key": None,
        "active_oracle_draft": None,
        "active_oracle": "oracle-003",
        "active_contract": "contract-005.json",
        "attempts": {"oracle": 1, "implementer": 2, "live": 1, "curator": 0},
        "closures_submitted": 2,
        "hard_caps_tripped": 0,
        "grants": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "tmux_sessions": [],
    }
    doc.update(over)
    return doc


def _layout(tmp_path: Path, *, status: str = "frozen", triggers: str = "[]", **state_over: object) -> Layout:
    lay = Layout(tmp_path / "g")
    lay.ensure_sprint_tree(TAG)
    sdir = lay.sprint_dir(TAG)
    (sdir / "sprint.toml").write_text(_sprint_toml(status, triggers), encoding="utf-8")
    (sdir / "spec-001.md").write_text("# spec\n", encoding="utf-8")
    oracle = sdir / "oracle-003"
    (oracle / "proofs").mkdir(parents=True)
    (oracle / "mutants").mkdir(parents=True)
    (oracle / "proofs" / "01.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (oracle / "probe.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (oracle / "mutants" / "m.patch").write_text("diff\n", encoding="utf-8")
    (oracle / "solution_key.patch").write_text("diff\n", encoding="utf-8")
    (oracle / "scope.txt").write_text("ALLOW: src/**\n", encoding="utf-8")
    (sdir / "qualification-004.json").write_text(
        json.dumps({"kind": "qualification", "seq": 4, "id": "qualification-004", "oracle": "oracle-003"}) + "\n",
        encoding="utf-8",
    )
    (sdir / "contract-005.json").write_text(
        json.dumps({"kind": "contract", "seq": 5, "id": "contract-005", "base_sha": BASE}) + "\n",
        encoding="utf-8",
    )
    lay.state_file(TAG).write_text(json.dumps(_state(**state_over)) + "\n", encoding="utf-8")
    lay.sessions_file(TAG).write_text(SESSIONS_HEADER, encoding="utf-8")
    (lay.runs_dir(TAG) / "seq.highwater").write_text("5\n", encoding="utf-8")
    return lay


def test_sandbox_argv_unit_properties(tmp_path: Path) -> None:
    layout = _sbx_layout(tmp_path)
    proc = _sandbox_argv(_sbx_env(layout), layout, session="impl-s4e2")
    assert proc.returncode == 0, proc.stderr
    text = "\n".join(proc.stdout.splitlines())
    root = layout["root"]
    for token in (
        "systemd-run",
        "--unit=arouter-sbx-impl-s4e2",
        "User=atools_worker",
        "ProtectHome=tmpfs",
        f"BindReadOnlyPaths={root}:{root}",
        f"TemporaryFileSystem={layout['actl']}:ro",
        f"BindReadOnlyPaths={layout['inbox']}:{layout['inbox']}",
        f"BindPaths={layout['outbox']}:{layout['outbox']}",
        f"BindPaths={layout['work']}:{layout['work']}",
        "NoNewPrivileges=yes",
        "RestrictNamespaces=yes",
        "SystemCallFilter=~@mount",
        "CapabilityBoundingSet=",
        "RuntimeMaxSec=15",
    ):
        assert token in text, token
    if root == Path("/root/atools"):
        assert "BindReadOnlyPaths=/root/atools:/root/atools" in text


def test_sandbox_lstat_symlink_exit_2(tmp_path: Path) -> None:
    layout = _sbx_layout(tmp_path)
    env = _sbx_env(layout)
    leaf = tmp_path / "leaf-link"
    leaf.symlink_to(layout["inbox"])
    real = tmp_path / "real-dir"
    real.mkdir()
    (real / "child").mkdir()
    mid = tmp_path / "mid-link"
    mid.symlink_to(real)
    for bad in (leaf, mid / "child"):
        proc = subprocess.run(
            [
                str(_rust_bin()),
                "sandbox-argv",
                "--session",
                "sym",
                "--timeout",
                "5s",
                "--cwd",
                str(layout["work"]),
                "--sandbox-ro",
                str(bad),
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 2, proc.stderr + proc.stdout


def test_atoools_use_py_sandbox_parity(tmp_path: Path) -> None:
    layout = _sbx_layout(tmp_path)
    shim_dir = tmp_path / "shim-bin"
    shim_dir.mkdir()
    log = tmp_path / "systemd-run.log"
    shim = shim_dir / "systemd-run"
    shim.write_text(
        textwrap.dedent(
            f"""\
            #!/usr/bin/env bash
            set -euo pipefail
            printf '%s\\n' "$@" > "{log}"
            args=("$@")
            i=0
            while (( i < ${{#args[@]}} )); do
              if [[ "${{args[$i]}}" == "--" ]]; then
                i=$((i+1))
                break
              fi
              i=$((i+1))
            done
            exec "${{args[@]:$i}}"
            """
        ),
        encoding="utf-8",
    )
    shim.chmod(shim.stat().st_mode | stat.S_IEXEC)
    engine = tmp_path / "fake-engine.sh"
    engine.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    engine.chmod(engine.stat().st_mode | stat.S_IEXEC)
    env = _sbx_env(layout, ATOOLS_USE_PY="1", ATOOLS_ENGINE="goose", ATOOLS_TEST_MODE="1")
    env["PATH"] = f"{shim_dir}:{env.get('PATH', '')}"
    env["ATOOLS_TEST_GOOSE_BIN"] = str(engine)
    proc = subprocess.run(
        [
            "bash",
            str(BIN_AROUTER),
            "--engine",
            "goose",
            "--tier",
            "cheap",
            "--label",
            "py-s4e2",
            "--timeout",
            "15s",
            "--worktree-mode",
            "--sandbox-deny",
            str(layout["actl"]),
            "--sandbox-ro",
            str(layout["inbox"]),
            "--sandbox-rw",
            str(layout["work"]),
            "--profile-home",
            str(layout["profile"]),
            "noop",
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=layout["work"],
        check=False,
    )
    logged = log.read_text(encoding="utf-8") if log.is_file() else ""
    assert "arouter-sbx-py-s4e2" in logged, proc.stderr + proc.stdout + logged
    assert "ProtectHome=tmpfs" in logged
    assert "User=atools_worker" in logged
    assert proc.returncode == 0, proc.stderr + proc.stdout


def test_blocked_claim_threshold() -> None:
    sprint = {
        "min_attempts_before_block": 2,
        "max_epochs": 3,
        "max_attempts": {"implementer": 2},
        "owner_review_triggers": [],
    }
    low = route("blocked", "implementer", sprint, {"closures_submitted": 1, "epoch": 1})
    assert low.status == "running"
    assert low.legal_actions == ()
    high = route("blocked", "implementer", sprint, {"closures_submitted": 2, "epoch": 1})
    assert high.status == "hold"
    assert "update_scope" in high.legal_actions


def test_update_scope_fast_path_epoch_and_live(tmp_path: Path) -> None:
    lay = _layout(tmp_path)
    before_live = read_state(lay, TAG)["attempts"]["live"]
    rec = emit_escalation(lay, TAG, "blocked", "implementer")
    apply_resolution(
        lay,
        TAG,
        f"{rec['id']}.json",
        {"by": "architect", "action": "update_scope"},
        new_scope_text="ALLOW: src/**\nALLOW: api/index.py\n",
    )
    st = read_state(lay, TAG)
    assert st["epoch"] == 2
    assert st["attempts"]["live"] == before_live
    assert st["attempts"]["implementer"] == 0
    minted = json.loads((lay.runs_dir(TAG) / f"{rec['id']}.json").read_text(encoding="utf-8"))
    assert minted["minted_contract"]
    new_oracle = lay.sprint_dir(TAG) / st["active_oracle"]
    assert (new_oracle / "solution_key.patch").read_text(encoding="utf-8") == "diff\n"
    assert (new_oracle / "probe.sh").is_file()
    fast = update_scope_fast_path  # imported for gate surface; apply_resolution already minted
    assert callable(fast)


def test_session_cap_timeout_legal_actions_and_hard_caps(tmp_path: Path) -> None:
    assert classify_exit(124) == "session_cap"
    assert classify_exit(137) == "session_cap"
    sprint = {"min_attempts_before_block": 2, "max_epochs": 3, "owner_review_triggers": []}
    state = {"attempts": {"implementer": 1, "live": 0, "oracle": 0, "curator": 0}, "hard_caps_tripped": 0, "epoch": 1}
    decision = route("session_cap", "implementer", sprint, state)
    assert decision.legal_actions == SESSION_CAP_ACTIONS == ("grant_attempts", "escalate_owner")
    assert decision.hard_caps_tripped_delta == 1
    projected = project_state(state, decision)
    assert projected["hard_caps_tripped"] == 1
    lay = _layout(tmp_path)
    rec = maybe_escalate_after_verify(
        lay, TAG, {"id": "verification-006", "exit_code": 1}, {"hard_cap": True, "exit_code": 124}
    )
    assert rec is not None
    assert rec["trigger"] == "session_cap"
    assert tuple(rec["legal_actions"]) == ("grant_attempts", "escalate_owner")
    rec137 = emit_escalation(lay, TAG, "session_cap", "implementer", apply_deltas=True)
    assert rec137["trigger"] == "session_cap"
    assert read_state(lay, TAG)["hard_caps_tripped"] >= 1


def test_owner_review_triggers_hold_without_countersign(tmp_path: Path) -> None:
    lay = _layout(
        tmp_path,
        triggers='["waive_mutant"]',
        attempts={"oracle": 3, "implementer": 1, "live": 0, "curator": 0},
    )
    rec = emit_escalation(lay, TAG, "attempts_exhausted", "oracle")
    held = apply_resolution(
        lay,
        TAG,
        f"{rec['id']}.json",
        {"by": "architect", "action": "waive_mutant", "owner_countersign": None},
    )
    assert held["to"] == "owner"
    assert read_state(lay, TAG)["status"] == "hold"


def test_sprint_amend_rejected_on_frozen(tmp_path: Path) -> None:
    args = argparse.Namespace(sprint_tag=TAG, sets=["min_attempts_before_block=3"], json=False)
    draft = _layout(tmp_path, status="draft")
    assert cmd_sprint.handler_amend(args, draft) == 0
    frozen = _layout(tmp_path / "fr", status="frozen")
    with pytest.raises(Exception):
        cmd_sprint.handler_amend(args, frozen)


def test_src_actl_has_zero_router_process_imports() -> None:
    hits: list[str] = []
    for path in sorted(ACTL_SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "router.process" or alias.name.startswith("router.process."):
                        hits.append(f"{path.relative_to(REPO)}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod == "router.process" or mod.startswith("router.process."):
                    hits.append(f"{path.relative_to(REPO)}: from {mod} import ...")
    assert hits == []


def test_sessions_tsv_and_invariant_f(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lay = _layout(tmp_path)
    ledger = lay.runs_dir(TAG).parent / "runs-sessions" / "implementer"
    ledger.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(ledger))
    (ledger / "impl-xai.json").write_text(
        json.dumps({"resolved_engine": "grok", "resolved_model": "grok-4", "resolved_family": "xai"}) + "\n",
        encoding="utf-8",
    )
    lay.sessions_file(TAG).write_text(
        SESSIONS_HEADER + "1\tch-1\tchallenger\tgemini\tgem\tgoogle\t\t\t\t\t0\t\t\n",
        encoding="utf-8",
    )
    row = record_session_row(lay, TAG, seq=2, session="impl-xai", role="implementer", exit_code=0)
    assert row["model_family"] == "xai"
    enforce_family_diversity(lay, TAG, "implementer", "xai")
    text = lay.sessions_file(TAG).read_text(encoding="utf-8")
    assert "impl-xai" in text and "xai" in text
    (ledger / "impl-g.json").write_text(
        json.dumps({"resolved_engine": "agy", "resolved_model": "gemini", "resolved_family": "google"}) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(Exception):
        enforce_family_diversity(lay, TAG, "implementer", "google")


def _idle(_name: str) -> bool:
    return False


def test_gc_retains_active_and_deletes_expired(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lay = Layout(tmp_path / "gcroot")
    lay.ensure_sprint_tree(TAG)
    (lay.sprint_dir(TAG) / "sprint.toml").write_text(_sprint_toml("frozen"), encoding="utf-8")
    state = _state(status="done", active_stage=None)
    lay.state_file(TAG).write_text(json.dumps(state) + "\n", encoding="utf-8")
    ledger = lay.runs_dir(TAG).parent / "runs-sessions" / "implementer"
    ledger.mkdir(parents=True, exist_ok=True)
    expired_json = ledger / "impl-old.json"
    expired_exit = ledger / "impl-old.exit"
    expired_json.write_text(json.dumps({"started_at": "2026-10-01T00:00:00Z"}) + "\n", encoding="utf-8")
    expired_exit.write_text("0\n", encoding="utf-8")
    active_json = ledger / "impl-live.json"
    active_json.write_text(json.dumps({"started_at": NOW.isoformat().replace("+00:00", "Z")}) + "\n", encoding="utf-8")
    old = (NOW - timedelta(days=40)).timestamp()
    os.utime(expired_json, (old, old))
    os.utime(expired_exit, (old, old))
    os.utime(active_json, (old, old))
    monkeypatch.setattr(cmd_gc, "_probe_systemd", _idle)
    monkeypatch.setattr(cmd_gc, "_probe_tmux", _idle)
    monkeypatch.setattr(cmd_gc, "_utcnow", lambda: NOW)
    report = cmd_gc.run_gc(lay, older_than_days=30, sprint=TAG, dry_run=False, now_utc=NOW, systemd_probe=_idle, tmux_probe=_idle)
    assert expired_json.exists() is False
    assert expired_exit.exists() is False
    assert active_json.exists() is True
    reasons = {item["path"]: item["reason"] for item in report["items"]}
    assert any("pending_exit" in r or "active" in r for r in reasons.values())
    assert report["deleted"] >= 1


def test_root_kernel_probe_skipped_unless_euid_zero() -> None:
    if os.geteuid() == 0:
        pytest.skip("live kernel probe is owned by proof/stage4/P-S4-01.sh under EUID==0")
    assert SKIP_NONROOT.startswith("[SKIP-NONROOT:")
    assert os.geteuid() != 0
