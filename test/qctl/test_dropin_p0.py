"""Tests for non-root qctl submit <dir> and blocked_dependency unblock -> auto-approve."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from qctl import autopilot, cli
from qctl.scheduler import QueueContext
from qctl.scheduler.admit import ingest_inbox_locked, propagate_blocked_deps
from qctl.scheduler.dispatch import run_tick



def _seed_sandbox(ctx: QueueContext) -> None:
    real_kit = Path(__file__).resolve().parents[2] / "src/qctl/launchkit"
    shutil.copytree(real_kit, ctx.kit_dir, dirs_exist_ok=True)
    if not ctx.owner_key_path.exists():
        ctx.owner_key_path.parent.mkdir(parents=True, exist_ok=True)
        ctx.owner_key_path.write_bytes(b"test-owner-hmac-key-dropin-p0\n")


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "wip/train-demo"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@local"], check=True)
    (repo / "src").mkdir()
    (repo / "src/a.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)


def test_qctl_submit_bundle_dir_inbox_only_validates_and_stages(tmp_path: Path, monkeypatch, capsys):
    qroot = tmp_path / "qroot"
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    monkeypatch.setenv("QCTL_ROOT", str(qroot))
    monkeypatch.setenv("QCTL_OWNER_KEY", str(qroot / "owner.key"))
    ctx = QueueContext(root=qroot)
    ctx.ensure_dirs()
    _seed_sandbox(ctx)
    limits = ctx.load_limits()
    limits["allowed_repos"] = [str(repo)]
    limits["allow_bot_bundles"] = True
    ctx.limits_path.write_text(json.dumps(limits), encoding="utf-8")

    bdir = tmp_path / "my_drop"
    (bdir / "prompts").mkdir(parents=True)
    (bdir / "checks").mkdir(parents=True)
    (bdir / "prompts/WI-DEMO-ONE.md").write_text("Task {{TAG}}\n", encoding="utf-8")
    # Missing read-only header first -> must fail without touching inbox
    (bdir / "checks/WI-DEMO-ONE.sh").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    wl = {
        "schema_version": 3,
        "action": "submit",
        "workload_id": "wl_demo_drop_1",
        "submitted_by": {"provider": "google", "session": "s1", "symbol": "phone"},
        "repo": str(repo),
        "base_ref": "wip/train-demo",
        "profile": "python-actl",
        "auto_merge_staging": True,
        "tasks": [
            {
                "id": "WI-DEMO-ONE",
                "slug": "demo-one",
                "priority": 2,
                "est_sec": 600,
                "allowed_paths": ["src/a.py"],
                "verify": "true",
                "prompt": "prompts/WI-DEMO-ONE.md",
                "check": "checks/WI-DEMO-ONE.sh",
            }
        ],
    }
    (bdir / "workload.json").write_text(json.dumps(wl, indent=2) + "\n", encoding="utf-8")

    rc_bad = cli.main(["submit", str(bdir), "--inbox-only"])
    out_bad = capsys.readouterr().out
    assert rc_bad == 1
    assert "INVALID:" in out_bad and "# abash-class: read-only" in out_bad
    assert list(ctx.inbox_dir.iterdir()) == []

    # Fix check header -> submits cleanly, writes MANIFEST.sha256, stages to inbox/<wid>.bundle
    (bdir / "checks/WI-DEMO-ONE.sh").write_text(
        "#!/usr/bin/env bash\n# abash-class: read-only\nexit 0\n", encoding="utf-8"
    )
    rc_ok = cli.main(["submit", str(bdir), "--inbox-only"])
    out_ok = capsys.readouterr().out
    assert rc_ok == 0, out_ok
    assert "SUBMITTED" in out_ok
    staged = ctx.inbox_dir / "wl_demo_drop_1.bundle"
    assert staged.is_dir()
    assert (staged / "MANIFEST.sha256").is_file()


def test_unblocked_train_dep_auto_approves_same_tick(tmp_path: Path, monkeypatch):
    qroot = tmp_path / "qroot"
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    monkeypatch.setenv("QCTL_ROOT", str(qroot))
    monkeypatch.setenv("QCTL_OWNER_KEY", str(qroot / "owner.key"))
    ctx = QueueContext(root=qroot)
    ctx.ensure_dirs()
    _seed_sandbox(ctx)
    limits = ctx.load_limits()
    limits["allowed_repos"] = [str(repo)]
    limits["auto_approve"]["enabled"] = True
    limits["auto_merge_refs"] = ["wip/*"]
    ctx.limits_path.write_text(json.dumps(limits), encoding="utf-8")

    # Seed a blocked P3 child whose parent WI-DEMO-PARENT failed earlier
    child = {
        "id": "WI-DEMO-CHILD",
        "slug": "demo-child",
        "workload_id": "wl_old",
        "repo": str(repo),
        "base_ref": "wip/train-demo",
        "profile": "python-actl",
        "priority": 3,
        "lane": "standard",
        "slots": 1,
        "est_sec": 600,
        "mode": "default",
        "allowed_paths": "src/a.py",
        "verify": "true",
        "depends_on": ["WI-DEMO-PARENT"],
        "env_overrides": {},
        "auto_merge_staging": True,
        "state": "queued",
        "task_sha256": "a" * 64,
    }
    pool = [child]
    propagate_blocked_deps(ctx, pool, {"WI-DEMO-PARENT"}, "failed")
    assert pool[0]["state"] == "blocked_dependency"

    # Now re-admit parent via inbox -> unblock + auto-approve must happen in same ingest pass
    parent_wl = {
        "schema_version": 3,
        "action": "submit",
        "workload_id": "wl_parent_resub",
        "submitted_by": {"provider": "google", "session": "s1", "symbol": "phone"},
        "source_dir": str(ctx.campaigns_dir / "c1"),
        "repo": str(repo),
        "base_ref": "wip/train-demo",
        "profile": "python-actl",
        "auto_merge_staging": True,
        "tasks": [
            {
                "id": "WI-DEMO-PARENT",
                "slug": "demo-parent",
                "priority": 2,
                "est_sec": 600,
                "allowed_paths": "src/a.py",
                "verify": "true",
                "prompt": "p.md",
            }
        ],
    }
    c1 = ctx.campaigns_dir / "c1"
    c1.mkdir(parents=True, exist_ok=True)
    (c1 / "p.md").write_text("Parent {{TAG}}\n", encoding="utf-8")
    (ctx.inbox_dir / "wl_parent_resub.workload.json").write_text(json.dumps(parent_wl), encoding="utf-8")

    msgs = ingest_inbox_locked(ctx, pool, ctx.load_history(), limits)
    assert any(m.startswith("ADMIT ") for m in msgs), msgs
    by_id = {t["id"]: t for t in pool}
    assert by_id["WI-DEMO-PARENT"]["state"] == "queued"
    assert by_id["WI-DEMO-CHILD"]["state"] == "queued", f"expected queued, got {by_id['WI-DEMO-CHILD']}"
