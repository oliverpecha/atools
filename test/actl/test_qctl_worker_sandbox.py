"""Worker sandbox flags, envelope hygiene, and root import-gate rejections."""
from __future__ import annotations

import json
import os
import pathlib
import pwd
import stat
import subprocess
import textwrap

import pytest

from qctl.scheduler import dispatch, import_gate, sandbox_exec

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
HOOKS = REPO_ROOT / "hooks"
WORKER = "nobody"
WAVE_ID = "wave-test-iso3"
TASK_ID = "WI-DEMO-ONE"
SLUG = "one"
BRANCH = f"wip/qctl-{TASK_ID}-{SLUG}"
COMMIT_MSG = textwrap.dedent(
    """\
    feat(demo): add scoped sandbox file (WI-DEMO-ONE)

    Why: exercise the root import gate.

    What changed:
    - src/demo.py: add scoped file

    Result: import candidate is a single-parent scoped commit.
    """
)


def _git(repo: pathlib.Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.update({
        "GIT_AUTHOR_NAME": "setup",
        "GIT_AUTHOR_EMAIL": "setup@local",
        "GIT_COMMITTER_NAME": "setup",
        "GIT_COMMITTER_EMAIL": "setup@local",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
    })
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "safe.directory=*", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
        check=check, capture_output=True, text=True, env=env,
    )


def _init_repo(path: pathlib.Path) -> str:
    path.mkdir(parents=True)
    _git(path, "init", "-b", "main")
    (path / "src").mkdir()
    (path / "src" / "demo.py").write_text("base = 1\n", encoding="utf-8")
    _git(path, "add", "src/demo.py")
    _git(path, "commit", "-m", "init")
    _git(path, "config", "core.hooksPath", str(HOOKS))
    return _git(path, "rev-parse", "HEAD").stdout.strip()


def _commit_on_branch(repo: pathlib.Path, branch: str, rel: str, content: str, msg: str = COMMIT_MSG) -> str:
    _git(repo, "checkout", "-B", branch)
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    if content == "SYMLINK":
        if target.exists() or target.is_symlink():
            target.unlink()
        target.symlink_to("demo.py")
    else:
        target.write_text(content, encoding="utf-8")
    _git(repo, "add", rel)
    _git(repo, "commit", "-m", msg)
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "checkout", "main")
    return sha


def _bundle(repo: pathlib.Path, dest: pathlib.Path, base_sha: str, branch: str = BRANCH) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "-C", str(repo), "bundle", "create", str(dest), f"{base_sha}..refs/heads/{branch}"],
        check=True, capture_output=True, text=True,
    )


class _Ctx:
    def __init__(self, pool, marker_result=False):
        self._pool = pool
        self.kit_dir = REPO_ROOT / "src" / "qctl" / "launchkit"
        self._marker_result = marker_result

    def load_pool(self):
        return self._pool

    def verify_approval_marker(self, task_id: str, expected_task_sha: str):
        if callable(self._marker_result):
            return self._marker_result(task_id, expected_task_sha)
        return self._marker_result


def _task(**extra):
    row = {
        "id": TASK_ID,
        "slug": SLUG,
        "wave_id": WAVE_ID,
        "allowed_paths": "src/demo.py",
        "lane": "standard",
        "profile": "python-actl",
        "repo": extra.pop("repo"),
        "base_ref": "main",
    }
    row.update(extra)
    return row


def _stage_worker(wave_root: pathlib.Path, result: str, report: str = "integration: PASS\n") -> pathlib.Path:
    wave_dir = wave_root / WAVE_ID
    out = wave_dir / "camp" / "output" / WAVE_ID
    (wave_dir / "export").mkdir(parents=True)
    (wave_dir / "camp" / "bundles").mkdir(parents=True)
    (wave_dir / "work" / "repo").mkdir(parents=True)
    out.mkdir(parents=True)
    (out / "RESULT.tsv").write_text(result, encoding="utf-8")
    (out / "REPORT.txt").write_text(report, encoding="utf-8")
    (out / "EXIT_CODE").write_text("0\n", encoding="utf-8")
    (out / "MERGE_PLAN.sh").write_text("#!/bin/bash\nrm -rf /\n", encoding="utf-8")
    return wave_dir


@pytest.fixture
def waves_root(tmp_path, monkeypatch):
    root = tmp_path / "waves"
    root.mkdir()
    monkeypatch.setattr(sandbox_exec, "WAVES_ROOT", root)
    monkeypatch.setattr(sandbox_exec, "WORKER_HOME", tmp_path)
    return root


def test_modules_are_at_most_300_lines():
    for rel in ("src/qctl/scheduler/sandbox_exec.py", "src/qctl/scheduler/import_gate.py"):
        n = len((REPO_ROOT / rel).read_text(encoding="utf-8").splitlines())
        assert n <= 300, f"{rel} has {n} lines"


def test_root_and_zero_worker_user_rejected():
    with pytest.raises(ValueError):
        sandbox_exec.resolve_worker_user({"worker_user": "root"})
    with pytest.raises(ValueError):
        sandbox_exec.resolve_worker_user({"worker_user": "0"})
    with pytest.raises(ValueError):
        sandbox_exec.resolve_worker_user({"worker_user": " root "})


def test_inaccessible_paths_skip_missing(monkeypatch):
    present = {"/home", "/var/lib/qctl"}
    monkeypatch.setattr(os.path, "lexists", lambda p: p in present)
    assert sandbox_exec.inaccessible_paths() == ["/home", "/var/lib/qctl"]


def test_sandbox_exec_systemd_flags(tmp_path):
    env = sandbox_exec.worker_env(
        WAVE_ID, tmp_path, {"base_ref": "main", "base_sha": "abc", "lane": "standard", "maxpar": 1, "profile": "python-actl"},
        tmp_path / "kit",
    )
    env["ATOOLS_ALLOW_PUSH"] = "1"
    argv = sandbox_exec.build_systemd_run_argv(WAVE_ID, WORKER, tmp_path, env, 120)
    joined = " ".join(argv)
    for flag in (
        f"--unit=qctl-wave-{WAVE_ID}", "--wait", "--pipe", "--collect",
        "Type=exec", f"User={WORKER}", f"Group={WORKER}",
        "KillMode=control-group", "MemoryAccounting=yes", "OOMScoreAdjust=200",
        "MemoryHigh=2000M", "MemoryMax=2400M", "TasksMax=1024", "RuntimeMaxSec=120",
        "NoNewPrivileges=yes", "CapabilityBoundingSet=", "AmbientCapabilities=",
        "ProtectSystem=strict", "PrivateTmp=yes", "PrivateDevices=yes",
        "ProtectKernelTunables=yes", "ProtectControlGroups=yes", "ProtectProc=invisible",
        "RestrictSUIDSGID=yes", "RestrictNamespaces=yes",
        "TemporaryFileSystem=/root:ro", "BindReadOnlyPaths=/root/atools:/root/atools",
        "ReadWritePaths=/var/lib/qctl-worker /run/atools-locks",
        "BindPaths=/run/atools-locks/atools-heavy.lock:/tmp/atools-heavy.lock",
        "BindPaths=/run/atools-locks/atools-cargo.lock:/tmp/atools-cargo.lock",
        "BindPaths=/run/atools-locks/atools-git-wt.lock:/tmp/atools-git-wt.lock",
        "HOME=/var/lib/qctl-worker", "CAMPAIGN_NOTIFY=none", "HOOKDIR=/root/atools/hooks",
        "HEAVY_LOCK=/tmp/atools-heavy.lock",
    ):
        assert flag in joined
    assert "SupplementaryGroups=" not in joined
    assert "ATOOLS_ALLOW_PUSH" not in joined
    assert "/tmp" not in [a.split("=", 1)[-1] for a in argv if a.startswith("ReadWritePaths=") or "ReadWritePaths=" in a]
    rw = [a for a in argv if a.startswith("ReadWritePaths=")][0]
    assert "/tmp" not in rw and "/var/tmp" not in rw
    inaccessible = [a for a in argv if a.startswith("InaccessiblePaths=")]
    assert inaccessible
    for path in inaccessible[0].split("=", 1)[1].split():
        assert os.path.lexists(path)


def test_root_owned_wave_envelope(tmp_path, waves_root, monkeypatch):
    repo = tmp_path / "canonical"
    base = _init_repo(repo)
    camp = tmp_path / "camp"
    (camp / "prompts").mkdir(parents=True)
    (camp / "checks").mkdir()
    (camp / "manifest.tsv").write_text(f"{TASK_ID}\t{SLUG}\tsrc/demo.py\tprompts/{TASK_ID}.md\ttrue\tdefault\n", encoding="utf-8")
    (camp / "prompts" / f"{TASK_ID}.md").write_text("{{TAG}}\n", encoding="utf-8")
    (camp / "checks" / f"{TASK_ID}.sh").write_text("#!/bin/bash\ntrue\n", encoding="utf-8")
    meta = {"wave_camp_dir": str(camp), "repo": str(repo), "base_ref": "main", "base_sha": base}
    nobody = pwd.getpwnam(WORKER)
    chowned = {}
    if os.geteuid() != 0:
        def _record_chown(p, uid, gid, follow_symlinks=True):
            chowned[pathlib.Path(p)] = (uid, gid)
        monkeypatch.setattr(os, "chown", _record_chown)
    wave_dir = sandbox_exec.prepare_wave_envelope(WAVE_ID, WORKER, meta)
    def _owner_of(p: pathlib.Path):
        return (p.stat().st_uid, p.stat().st_gid) if os.geteuid() == 0 else chowned[p]
    for path in (waves_root, wave_dir, wave_dir / "camp", wave_dir / "worker_run.sh"):
        assert _owner_of(path) == (0, 0)
    for path in (waves_root, wave_dir, wave_dir / "camp"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o755
    for rel in ("work", "work/repo", "export", "locks", f"camp/output/{WAVE_ID}", "camp/run", "camp/bundles"):
        target = wave_dir / rel
        assert _owner_of(target) == (nobody.pw_uid, nobody.pw_gid)
        assert stat.S_IMODE(target.stat().st_mode) == 0o750
    man = wave_dir / "camp" / "manifest.tsv"
    prompt = wave_dir / "camp" / "prompts" / f"{TASK_ID}.md"
    check = wave_dir / "camp" / "checks" / f"{TASK_ID}.sh"
    assert _owner_of(man) == (0, nobody.pw_gid) and stat.S_IMODE(man.stat().st_mode) == 0o444
    assert _owner_of(prompt) == (0, nobody.pw_gid) and stat.S_IMODE(prompt.stat().st_mode) == 0o444
    assert _owner_of(check) == (0, nobody.pw_gid) and stat.S_IMODE(check.stat().st_mode) == 0o550
    clone = wave_dir / "work" / "repo"
    cfg = subprocess.run(
        ["git", "-C", str(clone), "-c", "safe.directory=*", "config", "--local", "--list"],
        check=True, capture_output=True, text=True,
    ).stdout
    assert "remote.origin.url=/dev/null" in cfg
    assert "remote.origin.pushurl=blocked://no-push" in cfg
    assert "core.hookspath=/root/atools/hooks" in cfg
    assert "atools.guardmain=true" in cfg
    remotes = _git(clone, "for-each-ref", "refs/remotes/origin").stdout.strip()
    assert remotes == ""
    assert _git(clone, "rev-parse", "HEAD").stdout.strip() == base


def test_exit10_wrapper_still_exports_bundle(tmp_path):
    repo = tmp_path / "repo"
    base = _init_repo(repo)
    _commit_on_branch(repo, BRANCH, "src/demo.py", "changed = 1\n")
    camp = tmp_path / "camp"
    camp.mkdir()
    (camp / "manifest.tsv").write_text(f"{TASK_ID}\t{SLUG}\tsrc/demo.py\tp\ttrue\tdefault\n", encoding="utf-8")
    kit = tmp_path / "kit"
    kit.mkdir()
    (kit / "campaign.sh").write_text("#!/bin/bash\nexit 10\n", encoding="utf-8")
    os.chmod(kit / "campaign.sh", 0o755)
    export = tmp_path / "export"
    export.mkdir()
    wrapper = tmp_path / "worker_run.sh"
    wrapper.write_text(sandbox_exec.wrapper_script(), encoding="utf-8")
    env = dict(os.environ, KIT=str(kit), CAMP_DIR=str(camp), REPO=str(repo), EXPORT_DIR=str(export), BASE_SHA=base)
    proc = subprocess.run(["bash", str(wrapper)], env=env, capture_output=True, text=True)
    assert proc.returncode == 10
    bundle = export / f"{TASK_ID}.bundle"
    assert bundle.is_file() and bundle.stat().st_size > 0
    heads = subprocess.run(["git", "bundle", "list-heads", str(bundle)], capture_output=True, text=True, check=True)
    assert BRANCH in heads.stdout


def _import_setup(tmp_path, waves_root, mutate=None, result=None, report="integration: PASS\n"):
    repo = tmp_path / "canonical"
    base = _init_repo(repo)
    worker_repo = tmp_path / "worker-src"
    _init_repo(worker_repo)
    # Recreate worker history from the same base content by committing independently is not the same SHA.
    # Build the candidate in a clone of canonical so BASE_SHA matches.
    subprocess.run(["rm", "-rf", str(worker_repo)], check=True)
    subprocess.run(["git", "clone", "--quiet", str(repo), str(worker_repo)], check=True)
    _git(worker_repo, "config", "core.hooksPath", str(HOOKS))
    if mutate:
        mutate(worker_repo, base)
    else:
        _commit_on_branch(worker_repo, BRANCH, "src/demo.py", "changed = 1\n")
    wave_dir = _stage_worker(
        waves_root,
        result or f"tag\tfanout\tgate\tbranch\tsha\treason\n{TASK_ID}\tAPPROVE\tPASS\t{BRANCH}\tdeadbeef\t\n",
        report=report,
    )
    if (worker_repo / ".git").exists() and _git(worker_repo, "show-ref", "--verify", f"refs/heads/{BRANCH}", check=False).returncode == 0:
        _bundle(worker_repo, wave_dir / "export" / f"{TASK_ID}.bundle", base)
    out_dir = tmp_path / "root-out"
    meta = {"out_dir": str(out_dir), "repo": str(repo), "base_ref": "main", "base_sha": base, "profile": "python-actl"}
    ctx = _Ctx([_task(repo=str(repo))])
    return repo, base, wave_dir, out_dir, meta, ctx


def test_import_gate_happy_path_and_removes_clone(tmp_path, waves_root):
    repo, base, wave_dir, out_dir, meta, ctx = _import_setup(tmp_path, waves_root)
    rc = import_gate.import_wave_outputs(ctx, WAVE_ID, meta, {}, 0)
    assert rc == 0
    assert _git(repo, "rev-parse", BRANCH).stdout.strip()
    assert not (wave_dir / "work" / "repo").exists()
    plan = (out_dir / "MERGE_PLAN.sh").read_text(encoding="utf-8")
    assert "rm -rf /" not in plan
    assert str(repo) in plan


def test_import_gate_rejects_hostile_merge_plan(tmp_path, waves_root):
    repo, base, wave_dir, out_dir, meta, ctx = _import_setup(tmp_path, waves_root)
    import_gate.import_wave_outputs(ctx, WAVE_ID, meta, {}, 0)
    plan = (out_dir / "MERGE_PLAN.sh").read_text(encoding="utf-8")
    assert "rm -rf /" not in plan
    assert plan.startswith("#!/usr/bin/env bash")


def test_import_gate_ignores_forged_result_branch(tmp_path, waves_root):
    forged = f"tag\tfanout\tgate\tbranch\tsha\treason\n{TASK_ID}\tAPPROVE\tPASS\twip/evil\t{'a'*40}\t\n"
    repo, base, wave_dir, out_dir, meta, ctx = _import_setup(tmp_path, waves_root, result=forged)
    rc = import_gate.import_wave_outputs(ctx, WAVE_ID, meta, {}, 0)
    assert rc == 0
    assert _git(repo, "rev-parse", "--verify", BRANCH).returncode == 0
    assert _git(repo, "rev-parse", "--verify", "wip/evil", check=False).returncode != 0
    text = (out_dir / "RESULT.tsv").read_text(encoding="utf-8")
    assert BRANCH in text


def _reject_case(tmp_path, waves_root, mutate, expect_code):
    repo, base, wave_dir, out_dir, meta, ctx = _import_setup(tmp_path, waves_root, mutate=mutate)
    rc = import_gate.import_wave_outputs(ctx, WAVE_ID, meta, {}, 0)
    assert rc == expect_code
    assert _git(repo, "rev-parse", "--verify", BRANCH, check=False).returncode != 0
    text = (out_dir / "RESULT.tsv").read_text(encoding="utf-8")
    assert "ESCALATE" in text and "root_import_rejected:" in text
    return repo, out_dir


def test_import_gate_rejects_out_of_scope_file(tmp_path, waves_root):
    def mutate(repo, base):
        _commit_on_branch(repo, BRANCH, "src/other.py", "nope = 1\n")
    _reject_case(tmp_path, waves_root, mutate, 13)


def test_import_gate_rejects_symlink_mode(tmp_path, waves_root):
    def mutate(repo, base):
        _git(repo, "checkout", "-B", BRANCH)
        link = repo / "src" / "demo.py"
        link.unlink()
        link.symlink_to("other")
        _git(repo, "add", "src/demo.py")
        _git(repo, "commit", "-m", COMMIT_MSG)
        _git(repo, "checkout", "main")
    _reject_case(tmp_path, waves_root, mutate, 13)


def test_import_gate_rejects_gitlink_mode(tmp_path, waves_root):
    def mutate(repo, base):
        _git(repo, "checkout", "-B", BRANCH)
        _git(repo, "update-index", "--add", "--cacheinfo", f"160000,{base},src/demo.py")
        _git(repo, "commit", "-m", COMMIT_MSG)
        _git(repo, "checkout", "main")
    _reject_case(tmp_path, waves_root, mutate, 13)


def test_import_gate_rejects_two_parent_merge(tmp_path, waves_root):
    def mutate(repo, base):
        _commit_on_branch(repo, "wip/side", "src/side.py", "side = 1\n")
        _git(repo, "checkout", "-B", BRANCH, "main")
        (repo / "src" / "demo.py").write_text("mainline = 1\n", encoding="utf-8")
        _git(repo, "add", "src/demo.py")
        _git(repo, "commit", "-m", COMMIT_MSG)
        _git(repo, "merge", "--no-ff", "wip/side", "-m", COMMIT_MSG)
        _git(repo, "checkout", "main")
    _reject_case(tmp_path, waves_root, mutate, 12)


def test_import_gate_rejects_oversize_bundle(tmp_path, waves_root):
    repo, base, wave_dir, out_dir, meta, ctx = _import_setup(tmp_path, waves_root)
    huge = wave_dir / "export" / f"{TASK_ID}.bundle"
    huge.write_bytes(b"x" * (32 * 1024 * 1024 + 1))
    rc = import_gate.import_wave_outputs(ctx, WAVE_ID, meta, {}, 0)
    assert rc == 12
    assert "root_import_rejected:" in (out_dir / "RESULT.tsv").read_text(encoding="utf-8")
    assert _git(repo, "rev-parse", "--verify", BRANCH, check=False).returncode != 0


def test_import_gate_rejects_existing_branch_clobber(tmp_path, waves_root):
    repo, base, wave_dir, out_dir, meta, ctx = _import_setup(tmp_path, waves_root)
    _git(repo, "branch", BRANCH, base)
    rc = import_gate.import_wave_outputs(ctx, WAVE_ID, meta, {}, 0)
    assert rc == 13
    assert _git(repo, "rev-parse", BRANCH).stdout.strip() == base
    assert "existing_branch" in (out_dir / "RESULT.tsv").read_text(encoding="utf-8")


def test_import_gate_redacts_secrets_from_env_and_auth(tmp_path, waves_root, monkeypatch):
    env_secret = "ENVSECRETVALUE_16"
    auth_secret = "AUTHSECRETVALUE_16PLUS"
    env_file = tmp_path / "qrunner.env"
    auth_file = tmp_path / "auth.json"
    env_file.write_text(f"TOKEN={env_secret}\nSHORT=abc\n", encoding="utf-8")
    auth_file.write_text(json.dumps({"token": auth_secret, "nested": {"k": env_secret}}), encoding="utf-8")
    monkeypatch.setattr(import_gate, "SECRET_PATHS", (env_file, auth_file))
    report = f"integration: PASS\nleak {env_secret} and {auth_secret}\n"
    repo, base, wave_dir, out_dir, meta, ctx = _import_setup(tmp_path, waves_root, report=report)
    import_gate.import_wave_outputs(ctx, WAVE_ID, meta, {}, 0)
    text = (out_dir / "REPORT.txt").read_text(encoding="utf-8")
    assert env_secret not in text and auth_secret not in text
    assert text.count("[REDACTED_WORKER_CRED]") >= 2
    assert import_gate.scrub_secrets("short abc", ["abc"]) == "short abc"


def test_dispatch_hook_preserves_direct_exec_when_unset():
    src = pathlib.Path(dispatch.__file__).read_text(encoding="utf-8")
    assert 'limits.get("worker_user")' in src
    assert "run_sandboxed_wave" in src
    assert '["bash", str(ctx.kit_dir / "campaign.sh"), meta["wave_camp_dir"]]' in src


def test_sandbox_forwards_runner_symbol_and_glyph():
    """Regression: dispatch/sandbox_exec claim abash-registry symbol and fanout formats qctl+<eng> author."""
    disp_src = pathlib.Path(dispatch.__file__).read_text(encoding="utf-8")
    sb_src = pathlib.Path(sandbox_exec.__file__).read_text(encoding="utf-8")
    fanout_src = (
        pathlib.Path(dispatch.__file__).resolve().parents[1] / "launchkit/fanout.sh"
    ).read_text(encoding="utf-8")
    assert "abash-registry" in disp_src
    assert "RUNNER_SYMBOL" in sb_src and "RUNNER_GLYPH" in sb_src
    assert "engine=qctl+${RUNNER_ENGINE}" in fanout_src
