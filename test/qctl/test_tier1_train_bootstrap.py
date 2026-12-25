"""Tier-1 atomic CAS wip/train-* bootstrap and root-verified bare-repo mirror."""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
from typing import Any, Dict, List, Optional

from qctl import scheduler, trains


def _git_env() -> Dict[str, str]:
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


def _git(repo: pathlib.Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
        check=check, capture_output=True, text=True, env=_git_env(),
    )
    return (proc.stdout or "").strip()


def _init_repo(repo: pathlib.Path, files: Dict[str, str], branch: str = "main") -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", "init", "-b", branch],
        check=True, capture_output=True, text=True, env=_git_env(),
    )
    _git(repo, "config", "user.email", "test@local")
    _git(repo, "config", "user.name", "test")
    for name, body in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")


def _init_bare(bare: pathlib.Path) -> None:
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "init", "--bare", str(bare)],
        check=True, capture_output=True, text=True, env=_git_env(),
    )


class _Ctx:
    def __init__(self) -> None:
        self.events: List[tuple] = []

    def git_ro(self, repo: str, args: List[str], check: bool = False) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-C", repo] + args, capture_output=True, text=True, check=check, env=_git_env(),
        )

    def emit_event(self, event: str, payload: Dict[str, Any], callback_path: Optional[str] = None) -> None:
        self.events.append((event, payload, callback_path))


def _bind_canonical_mirror(monkeypatch, repo: pathlib.Path, bare: pathlib.Path) -> None:
    real = trains.mirror_train_ref

    def wrapped(repo_arg, base_ref, bare_repo=str(bare), ctx=None, _canonical_repo=str(repo.resolve()), _require_uid=os.getuid()):
        return real(
            repo_arg,
            base_ref,
            bare_repo=str(bare),
            ctx=ctx,
            _canonical_repo=str(repo.resolve()),
            _require_uid=os.getuid(),
        )

    monkeypatch.setattr(trains, "mirror_train_ref", wrapped)


def _bare_sha(bare: pathlib.Path, ref: str) -> str:
    proc = subprocess.run(
        ["git", "--git-dir", str(bare), "rev-parse", "--verify", "--quiet", f"refs/heads/{ref}"],
        capture_output=True, text=True, env=_git_env(),
    )
    return (proc.stdout or "").strip() if proc.returncode == 0 else ""


def _canonical_bare_snapshot() -> Optional[str]:
    proc = subprocess.run(
        ["git", "--git-dir", "/srv/git/atools.git", "for-each-ref", "--format=%(refname) %(objectname)"],
        capture_output=True, text=True, env=_git_env(),
    )
    if proc.returncode != 0:
        return None
    return proc.stdout


def test_bootstrap_creates_train_from_main_via_cas(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n"})
    ctx = _Ctx()
    main_sha = _git(repo, "rev-parse", "HEAD")
    calls: List[List[str]] = []
    real_git = trains._git

    def spy(repo_arg, args):
        calls.append(list(args))
        return real_git(repo_arg, args)

    monkeypatch.setattr(trains, "_git", spy)
    before = _canonical_bare_snapshot()
    ok, msg = trains.ensure_wip_base_ref(ctx, str(repo.resolve()), "wip/train-qctl")
    assert ok, msg
    assert msg == ""
    assert _git(repo, "rev-parse", "refs/heads/wip/train-qctl") == main_sha
    assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert ["update-ref", "refs/heads/wip/train-qctl", main_sha, "0" * 40] in calls
    assert not any(args and args[0] == "push" for args in calls)
    after = _canonical_bare_snapshot()
    if before is not None:
        assert after == before


def test_bootstrap_falls_back_to_head_when_main_missing(tmp_path):
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "side\n"}, branch="other")
    ctx = _Ctx()
    head = _git(repo, "rev-parse", "HEAD")
    ok, msg = trains.ensure_wip_base_ref(ctx, str(repo.resolve()), "wip/train-head")
    assert ok, msg
    assert _git(repo, "rev-parse", "refs/heads/wip/train-head") == head
    assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "other"


def test_rejects_missing_non_train_uppercase_newline_and_source(tmp_path):
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n"})
    ctx = _Ctx()
    ok, msg = trains.ensure_wip_base_ref(ctx, str(repo.resolve()), "wip/foo")
    assert not ok
    assert "auto-bootstrap restricted to wip/train-[a-z0-9-]+" in msg
    assert _git(repo, "rev-parse", "--verify", "--quiet", "refs/heads/wip/foo", check=False) == ""

    ok, msg = trains.ensure_wip_base_ref(ctx, str(repo.resolve()), "wip/train-FOO")
    assert not ok
    assert "auto-bootstrap restricted" in msg

    ok, msg = trains.ensure_wip_base_ref(ctx, str(repo.resolve()), "wip/train-foo\n")
    assert not ok
    assert msg == "invalid base_ref whitespace"

    ok, msg = trains.ensure_wip_base_ref(ctx, str(repo.resolve()), "wip/train-foo", source_ref="HEAD")
    assert not ok
    assert msg == "bootstrap_from must be main"
    missing = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", "refs/heads/wip/train-foo"],
        capture_output=True, text=True, env=_git_env(),
    )
    assert missing.returncode != 0


def test_active_train_cap_and_existing_owner_branch(tmp_path):
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n"})
    ctx = _Ctx()
    _git(repo, "branch", "wip/custom-owner-branch")
    ok, msg = trains.ensure_wip_base_ref(ctx, str(repo.resolve()), "wip/custom-owner-branch")
    assert ok and msg == ""
    owner_sha = _git(repo, "rev-parse", "refs/heads/wip/custom-owner-branch")

    for idx in range(trains.MAX_ACTIVE_TRAINS):
        _git(repo, "branch", f"wip/train-cap{idx}")
    ok, msg = trains.ensure_wip_base_ref(ctx, str(repo.resolve()), "wip/train-overflow")
    assert not ok
    assert f"active wip/train-* cap ({trains.MAX_ACTIVE_TRAINS}) reached" in msg
    missing = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", "refs/heads/wip/train-overflow"],
        capture_output=True, text=True, env=_git_env(),
    )
    assert missing.returncode != 0
    assert _git(repo, "rev-parse", "refs/heads/wip/custom-owner-branch") == owner_sha

    ok, msg = trains.ensure_wip_base_ref(ctx, str(repo.resolve()), "wip/train-cap0")
    assert ok and msg == ""


def test_cas_race_preserves_existing_commit(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n"})
    commit_a = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-b", "side")
    (repo / "a.py").write_text("a = 2\n", encoding="utf-8")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-m", "commit-b")
    commit_b = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "main")
    _git(repo, "branch", "wip/train-race", commit_b)
    assert commit_a != commit_b

    real_exists = trains._ref_exists

    def hide_race(ctx, repo_arg, ref):
        if ref == "refs/heads/wip/train-race":
            return False
        return real_exists(ctx, repo_arg, ref)

    monkeypatch.setattr(trains, "_ref_exists", hide_race)
    ctx = _Ctx()
    ok, msg = trains.ensure_wip_base_ref(ctx, str(repo.resolve()), "wip/train-race")
    assert ok, msg
    assert _git(repo, "rev-parse", "refs/heads/wip/train-race") == commit_b


def test_hermetic_tmp_repo_skips_canonical_bare(tmp_path):
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n"})
    _git(repo, "branch", "wip/train-qctl")
    ctx = _Ctx()
    before = _canonical_bare_snapshot()
    ok, reason = trains.mirror_train_ref(str(repo.resolve()), "wip/train-qctl", ctx=ctx)
    assert ok and reason == "mirror_skipped_non_canonical"
    skipped, skip_reason = trains.mirror_train_ref(
        str(repo.resolve()),
        "wip/train-qctl",
        bare_repo=str(tmp_path / "missing.git"),
        ctx=ctx,
        _canonical_repo=str(repo.resolve()),
        _require_uid=os.getuid(),
    )
    assert skipped and skip_reason == "mirror_skipped_non_canonical"
    after = _canonical_bare_snapshot()
    if before is not None:
        assert after == before
    assert ctx.events == []


def test_canonical_mirror_push_bootstrap_automerge_and_divergence(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    bare = tmp_path / "mirror.git"
    _init_repo(repo, {"a.py": "a = 1\n"})
    _init_bare(bare)
    _bind_canonical_mirror(monkeypatch, repo, bare)
    ctx = scheduler.QueueContext(root=tmp_path / "qctl-root")
    repo_s = str(repo.resolve())

    ok, msg = trains.ensure_wip_base_ref(ctx, repo_s, "wip/train-qctl")
    assert ok, msg
    train_sha = _git(repo, "rev-parse", "refs/heads/wip/train-qctl")
    assert _bare_sha(bare, "wip/train-qctl") == train_sha

    _git(repo, "checkout", "-b", "wip/qctl-WI-MIR-ONE-one", "wip/train-qctl")
    (repo / "a.py").write_text("a = mirrored\n", encoding="utf-8")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-m", "feat(actl): scratch (WI-MIR-ONE)")
    _git(repo, "checkout", "main")
    trains.auto_merge_staging_wave(
        ctx,
        [{
            "id": "WI-MIR-ONE",
            "repo": repo_s,
            "base_ref": "wip/train-qctl",
            "auto_merge_staging": True,
        }],
        ["WI-MIR-ONE"],
        {"WI-MIR-ONE": {"branch": "wip/qctl-WI-MIR-ONE-one"}},
        0,
        "wave-mir",
    )
    merged_sha = _git(repo, "rev-parse", "refs/heads/wip/train-qctl")
    assert merged_sha != train_sha
    assert _bare_sha(bare, "wip/train-qctl") == merged_sha
    assert any(r.get("event") == "AUTO_MERGED_STAGING" for r in ctx.load_history())

    other = tmp_path / "other"
    subprocess.run(
        ["git", "clone", str(bare), str(other)],
        check=True, capture_output=True, text=True, env=_git_env(),
    )
    _git(other, "checkout", "wip/train-qctl")
    (other / "a.py").write_text("a = diverged\n", encoding="utf-8")
    _git(other, "add", "a.py")
    _git(other, "commit", "-m", "diverge")
    _git(other, "push", str(bare), "refs/heads/wip/train-qctl:refs/heads/wip/train-qctl")
    diverged_bare = _bare_sha(bare, "wip/train-qctl")
    warn_ctx = _Ctx()
    pushed, detail = trains.mirror_train_ref(
        repo_s,
        "wip/train-qctl",
        bare_repo=str(bare),
        ctx=warn_ctx,
        _canonical_repo=repo_s,
        _require_uid=os.getuid(),
    )
    assert not pushed
    assert detail
    assert _bare_sha(bare, "wip/train-qctl") == diverged_bare
    assert any(event == "TRAIN_MIRROR_WARN" for event, _payload, _cb in warn_ctx.events)
    warn_payload = next(payload for event, payload, _cb in warn_ctx.events if event == "TRAIN_MIRROR_WARN")
    assert warn_payload["base_ref"] == "wip/train-qctl"
    assert warn_payload["reason"]


def test_mirror_rejects_symlink_and_wrong_uid(tmp_path):
    repo = tmp_path / "repo"
    bare = tmp_path / "mirror.git"
    _init_repo(repo, {"a.py": "a = 1\n"})
    _init_bare(bare)
    _git(repo, "branch", "wip/train-qctl")
    repo_s = str(repo.resolve())
    ctx = _Ctx()

    denied, reason = trains.mirror_train_ref(
        repo_s, "wip/train-qctl", bare_repo=str(bare), ctx=ctx,
        _canonical_repo=repo_s, _require_uid=0,
    )
    assert not denied
    assert reason == "bare_repo_not_root_owned"
    assert any(event == "TRAIN_MIRROR_WARN" for event, _payload, _cb in ctx.events)
    assert _bare_sha(bare, "wip/train-qctl") == ""

    link = tmp_path / "bare-link.git"
    os.symlink(bare, link)
    ctx_link = _Ctx()
    denied, reason = trains.mirror_train_ref(
        repo_s, "wip/train-qctl", bare_repo=str(link), ctx=ctx_link,
        _canonical_repo=repo_s, _require_uid=os.getuid(),
    )
    assert not denied
    assert reason == "bare_repo_not_root_owned"

    hook = pathlib.Path(bare) / "hooks" / "pre-receive"
    target = tmp_path / "hook-target"
    target.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    if hook.exists() or hook.is_symlink():
        hook.unlink()
    os.symlink(target, hook)
    ctx_hook = _Ctx()
    denied, reason = trains.mirror_train_ref(
        repo_s, "wip/train-qctl", bare_repo=str(bare), ctx=ctx_hook,
        _canonical_repo=repo_s, _require_uid=os.getuid(),
    )
    assert not denied
    assert reason == "bare_repo_not_root_owned"

    hooks_dir = pathlib.Path(bare) / "hooks"
    real_hooks = tmp_path / "hooks-real"
    if hook.is_symlink() or hook.exists():
        hook.unlink()
    os.rename(hooks_dir, real_hooks)
    os.symlink(real_hooks, hooks_dir)
    ctx_hooks = _Ctx()
    denied, reason = trains.mirror_train_ref(
        repo_s, "wip/train-qctl", bare_repo=str(bare), ctx=ctx_hooks,
        _canonical_repo=repo_s, _require_uid=os.getuid(),
    )
    assert not denied
    assert reason == "bare_repo_not_root_owned"


def test_mirror_never_pushes_protected_or_non_train_refs(tmp_path):
    repo = tmp_path / "repo"
    bare = tmp_path / "mirror.git"
    _init_repo(repo, {"a.py": "a = 1\n"})
    _init_bare(bare)
    _git(repo, "branch", "wip/custom-owner-branch")
    repo_s = str(repo.resolve())
    for ref in ("main", "master", "release/1", "wip/custom-owner-branch", "wip/train-FOO"):
        ok, reason = trains.mirror_train_ref(
            repo_s, ref, bare_repo=str(bare),
            _canonical_repo=repo_s, _require_uid=os.getuid(),
        )
        assert not ok
        assert reason == "invalid train ref"
        assert _bare_sha(bare, ref) == ""


def _bind_admit(tmp_path, monkeypatch, repo: pathlib.Path):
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
    monkeypatch.setenv("ATOOLS_NOTIFY_DISABLE", "1")
    ctx = scheduler.QueueContext()
    limits = ctx.load_limits()
    limits["allowed_repos"] = [str(repo.resolve())]
    limits["allowed_profiles"] = ["python-actl"]
    scheduler.atomic_write(ctx.limits_path, json.dumps(limits) + "\n")
    (var / "campaigns" / "c1" / "prompts" / "task.md").write_text("Do {{TAG}}\n", encoding="utf-8")
    return ctx, var / "campaigns" / "c1"


def _admit(ctx, camp, repo, wid, base_ref, **extra):
    data = {
        "schema_version": 3,
        "action": "submit",
        "workload_id": wid,
        "submitted_by": {"provider": "gemini", "session": "s", "symbol": "t"},
        "source_dir": str(camp),
        "repo": str(repo),
        "base_ref": base_ref,
        "profile": "python-actl",
        "tasks": [{
            "id": "WI-BOOT-ONE",
            "slug": "one",
            "priority": 2,
            "allowed_paths": "a.py",
            "prompt": "prompts/task.md",
            "verify": "true",
            "est_sec": 100,
        }],
    }
    data.update(extra)
    fpath = ctx.inbox_dir / f"{wid}.workload.json"
    fpath.write_text(json.dumps(data), encoding="utf-8")
    pool = ctx.load_pool()
    ok, info = scheduler.validate_and_admit_workload(
        ctx, fpath, data, pool, ctx.load_history(), ctx.load_limits(),
    )
    return ok, info


def test_admit_bootstrap_from_and_existing_owner_wip(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n"})
    ctx, camp = _bind_admit(tmp_path, monkeypatch, repo)
    ok, info = _admit(ctx, camp, repo, "wl_boot_bad", "wip/train-qctl", bootstrap_from="HEAD")
    assert not ok
    assert info == "bootstrap_from must be main"
    missing = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", "refs/heads/wip/train-qctl"],
        capture_output=True, text=True, env=_git_env(),
    )
    assert missing.returncode != 0

    ok, info = _admit(ctx, camp, repo, "wl_boot_ok", "wip/train-qctl", bootstrap_from="main")
    assert ok, info
    assert _git(repo, "rev-parse", "refs/heads/wip/train-qctl") == _git(repo, "rev-parse", "main")

    _git(repo, "branch", "wip/custom-owner-branch")
    ok, info = _admit(ctx, camp, repo, "wl_owner", "wip/custom-owner-branch")
    assert ok, info

    ok, info = _admit(ctx, camp, repo, "wl_missing", "wip/foo")
    assert not ok
    assert "auto-bootstrap restricted" in info
