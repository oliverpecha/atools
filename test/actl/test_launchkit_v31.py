"""Hermetic checks for launchkit v3.1 gates, failure tails, and qctl refs."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KIT = ROOT / "src" / "qctl" / "launchkit"

AROUTER_SRC = r'''#!/usr/bin/env python3
import json, os, pathlib, re, subprocess, sys

def log(msg):
    path = os.environ.get("AROUTER_MOCK_LOG")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(msg + "\n")

args = sys.argv[1:]
if args[:1] == ["logs"]:
    label = args[1] if len(args) > 1 else ""
    vdir = pathlib.Path(os.environ.get("AROUTER_MOCK_VERDICTS", "."))
    target = vdir / f"{label}.txt"
    sys.stdout.write(target.read_text(encoding="utf-8") if target.is_file() else "")
    raise SystemExit(0)
if args[:1] == ["kill"]:
    raise SystemExit(0)

label = instructions = ""
single = False
i = 0
while i < len(args):
    a = args[i]
    if a == "--label" and i + 1 < len(args):
        label = args[i + 1]
        i += 2
        continue
    if a == "--instructions" and i + 1 < len(args):
        instructions = args[i + 1]
        i += 2
        continue
    if a == "--single-shot":
        single = True
    i += 1

shot = os.environ.get("ATOOLS_SINGLE_SHOT", "<unset>")
log(f"SPAWN single={int(single)} shot={shot} label={label}")
if not label:
    log("SPAWN missing label")
    raise SystemExit(2)

root = pathlib.Path(os.environ["ATOOLS_SESSIONS_ROOT"])
if os.environ.get("AROUTER_MOCK_SID") and not single:
    sid = os.environ["AROUTER_MOCK_SID"]
else:
    sid = f"sid-{label}"
sdir = root / sid
sdir.mkdir(parents=True, exist_ok=True)
(sdir / "meta.json").write_text(json.dumps({"id": sid, "label": label}), encoding="utf-8")

code = 0 if single else int(os.environ.get("AROUTER_MOCK_EXIT", "0"))
if os.environ.get("AROUTER_MOCK_CONSOLE") == "long" and not single:
    lines = []
    for n in range(1, 41):
        if n == 20:
            lines.append("\x1b[31mANSI-MARKER\x1b[0m")
        else:
            lines.append(f"line-{n:02d}")
    (sdir / "console.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
else:
    (sdir / "console.log").write_text("console-ok\n", encoding="utf-8")

if single:
    text = pathlib.Path(instructions).read_text(encoding="utf-8") if instructions else ""
    match = re.search(r"VERDICT_([0-9a-f]+):", text)
    if not match:
        log("verifier brief has no nonce")
        (sdir / "exit.code").write_text("2", encoding="utf-8")
        raise SystemExit(0)
    vdir = pathlib.Path(os.environ["AROUTER_MOCK_VERDICTS"])
    vdir.mkdir(parents=True, exist_ok=True)
    (vdir / f"{label}.txt").write_text(f"VERDICT_{match.group(1)}: APPROVE\n", encoding="utf-8")
elif code == 0 and os.environ.get("AROUTER_MOCK_COMMIT") == "1":
    brief = pathlib.Path(instructions).read_text(encoding="utf-8")
    item = re.search(r"^# Runner Brief — (\S+)", brief, re.M).group(1)
    scope = re.search(r"^Allowed Scope: (\S+)", brief, re.M).group(1)
    nlines = int(os.environ.get("AROUTER_MOCK_LINES", "1"))
    target = pathlib.Path.cwd() / scope
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as fh:
        for n in range(nlines):
            fh.write(f"delta-{n}\n")
    subprocess.check_call(["git", "add", "--", scope])
    kind = os.environ.get("AROUTER_MOCK_TYPE", "test")
    msg = (
        f"{kind}(actl): lane probe ({item})\n\n"
        "Why: 1222cae\n\n"
        "What changed:\n"
        f"- {scope}: probe\n\n"
        "Result: pass\n"
    )
    subprocess.run(["git", "commit", "-q", "-F", "-"], input=msg, text=True, check=True)

(sdir / "exit.code").write_text(str(code), encoding="utf-8")
'''

CARGO_SRC = "#!/bin/sh\nprintf '%s\\n' \"$*\" >> \"${CARGO_MOCK_LOG:?}\"\nexit 0\n"


def _run(cmd, *, env, cwd=None, check=False):
    return subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=check,
    )


def _git(repo, *args, env=None):
    subprocess.check_call(["git", "-C", str(repo), *args], env=env)


def _init_repo(tmp: Path) -> tuple[Path, str, dict]:
    repo = tmp / "repo"
    hooks = tmp / "hooks"
    home = tmp / "home"
    repo.mkdir()
    hooks.mkdir()
    home.mkdir()
    pre = hooks / "pre-push"
    pre.write_text("#!/bin/sh\n# ATOOLS_ALLOW_PUSH guard\nexit 1\n", encoding="utf-8")
    pre.chmod(0o755)
    env = os.environ.copy()
    env.pop("ATOOLS_SINGLE_SHOT", None)
    env.pop("PYTHONPATH", None)
    env["HOME"] = str(home)
    env["GIT_CONFIG_GLOBAL"] = str(home / "empty.gitconfig")
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    (home / "empty.gitconfig").write_text("", encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main", env=env)
    _git(repo, "config", "user.email", "t@local", env=env)
    _git(repo, "config", "user.name", "t", env=env)
    _git(repo, "config", "commit.gpgsign", "false", env=env)
    _git(repo, "config", "core.hooksPath", str(hooks), env=env)
    (repo / "src").mkdir()
    (repo / "src" / "a.txt").write_text("base\n", encoding="utf-8")
    (repo / "src" / "b.txt").write_text("base\n", encoding="utf-8")
    (repo / "test" / "actl").mkdir(parents=True)
    (repo / "test" / "actl" / "test_tiny.py").write_text(
        "def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8"
    )
    (repo / "proof").mkdir()
    (repo / "proof" / "ok.sh").write_text("#!/bin/sh\necho OK\n", encoding="utf-8")
    _git(repo, "add", ".", env=env)
    _git(repo, "commit", "-qm", "init", env=env)
    sha = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True, env=env).strip()
    return repo, sha, env


def _install_mocks(tmp: Path, env: dict) -> Path:
    bindir = tmp / "bin"
    bindir.mkdir()
    arouter = bindir / "arouter"
    arouter.write_text(AROUTER_SRC, encoding="utf-8")
    arouter.chmod(0o755)
    cargo = bindir / "cargo"
    cargo.write_text(CARGO_SRC, encoding="utf-8")
    cargo.chmod(0o755)
    env["LAUNCHKIT_PATH_PREFIX"] = str(bindir)
    env["AROUTER_MOCK_LOG"] = str(tmp / "arouter.log")
    env["AROUTER_MOCK_VERDICTS"] = str(tmp / "verdicts")
    env["CARGO_MOCK_LOG"] = str(tmp / "cargo.log")
    env["ATOOLS_SESSIONS_ROOT"] = str(tmp / "sessions")
    Path(env["AROUTER_MOCK_VERDICTS"]).mkdir()
    Path(env["ATOOLS_SESSIONS_ROOT"]).mkdir()
    Path(env["CARGO_MOCK_LOG"]).write_text("", encoding="utf-8")
    return bindir


def _fanout_env(tmp: Path, repo: Path, sha: str, env: dict, run: Path) -> dict:
    merged = env.copy()
    merged.update(
        {
            "REPO": str(repo),
            "R": str(repo),
            "BASE_REF": "main",
            "BASE_SHA": sha,
            "BASE": sha,
            "RUN": str(run),
            "FANOUT_OUT": str(run / "fanout.stdout.log"),
            "WT_ROOT": str(tmp / "wtroot"),
            "CAMPAIGN_LOCK": str(tmp / "campaign.lock"),
            "HEAVY_LOCK": str(tmp / "heavy.lock"),
            "SCRATCH_ROOT": str(tmp / "scratch"),
            "S3_HOME": str(tmp / "home"),
            "MAXRERUN": "0",
            "MAXPAR": "1",
            "RED_ON_BASE": "0",
            "RUNNER_WAIT": "12",
            "VERIFY_WAIT": "12",
            "TEST_WAIT": "30",
            "REG_WAIT": "4",
            "MIN_MEM_MB": "1",
            "DIFF_MAX_BYTES": "250000",
            "PROFILE": "python-actl",
        }
    )
    run.mkdir(parents=True, exist_ok=True)
    return merged


def _write_manifest(camp: Path, rows: list[tuple[str, str, str, str]], *, absolute: bool) -> None:
    prompts = camp / "prompts"
    prompts.mkdir(parents=True, exist_ok=True)
    lines = []
    for item_id, slug, scope, verify in rows:
        prompt = prompts / f"{item_id}.md"
        prompt.write_text(f"Implement {{{{TAG}}}} for {item_id}.\n", encoding="utf-8")
        prompt_field = str(prompt) if absolute else f"prompts/{item_id}.md"
        lines.append("\t".join([item_id, slug, scope, prompt_field, verify, "default"]))
    (camp / "manifest.tsv").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _run_fanout(tmp, repo, sha, base_env, run, rows, **extra):
    camp = tmp / "camp"
    camp.mkdir(exist_ok=True)
    _write_manifest(camp, rows, absolute=True)
    env = _fanout_env(tmp, repo, sha, base_env, run)
    env["MANIFEST"] = str(camp / "manifest.tsv")
    env.update(extra)
    proc = _run(["bash", str(KIT / "fanout.sh")], env=env)
    log = Path(env["AROUTER_MOCK_LOG"]).read_text(encoding="utf-8") if Path(env["AROUTER_MOCK_LOG"]).is_file() else ""
    return proc, log, env


def test_snap_refs_ignore_qctl_scratch_and_scope_rejects_dot_segments(tmp_path):
    repo, _sha, env = _init_repo(tmp_path)
    _git(repo, "branch", "wip/qctl-hide", env=env)
    _git(repo, "branch", "wip/s3-hide", env=env)
    _git(repo, "branch", "wip/keep-me", env=env)
    _git(repo, "update-ref", "refs/qctl-archive/hide", "HEAD", env=env)
    _git(repo, "update-ref", "refs/s3-archive/hide", "HEAD", env=env)
    _git(repo, "update-ref", "refs/archive/qctl/hide", "HEAD", env=env)
    _git(repo, "update-ref", "refs/archive/s3/hide", "HEAD", env=env)
    _git(repo, "update-ref", "refs/heads/other", "HEAD", env=env)
    script = f'''
set -u
source "{KIT / "common.sh"}"
BASE_REF=main
snap_refs "{repo}"
echo "---DEV---"
BASE_REF=dev
snap_refs "{repo}"
echo "---SCOPE---"
for p in hooks/./x hooks/x a//b ./rel foo/. foo/./bar .. src/ok.py; do
  if validate_scope_entry "$p"; then echo "ALLOW $p"; else echo "DENY $p"; fi
done
'''
    proc = _run(["bash", "-c", script], env=env)
    assert proc.returncode == 0, proc.stdout
    main_txt, rest = proc.stdout.split("---DEV---", 1)
    dev_txt, scope = rest.split("---SCOPE---", 1)
    for blob in (main_txt, dev_txt):
        assert "refs/heads/wip/qctl-hide" not in blob
        assert "refs/heads/wip/s3-hide" not in blob
        assert "refs/qctl-archive/hide" not in blob
        assert "refs/s3-archive/hide" not in blob
        assert "refs/archive/qctl/hide" not in blob
        assert "refs/archive/s3/hide" not in blob
        assert "refs/heads/wip/keep-me" not in blob
        assert "refs/heads/other" not in blob
    assert "refs/heads/main " in main_txt
    assert "refs/heads/main" not in dev_txt
    assert "DENY hooks/./x" in scope
    assert "DENY a//b" in scope
    assert "DENY ./rel" in scope
    assert "DENY foo/." in scope
    assert "DENY foo/./bar" in scope
    assert "DENY .." in scope
    assert "ALLOW hooks/x" in scope
    assert "ALLOW src/ok.py" in scope


def test_cargo_build_jobs_are_dynamic():
    text = (KIT / "profiles" / "rust-w7.sh").read_text(encoding="utf-8")
    assert "jobs = 1" not in text
    assert "CARGO_BUILD_JOBS=1" not in text
    assert "CARGO_BUILD_JOBS_OVERRIDE" in text
    assert "suite_${tag}_quick_check.txt" in text
    assert "cargo check --manifest-path rust/Cargo.toml --workspace --all-targets --offline" in text
    assert "cargo test --manifest-path rust/Cargo.toml --workspace --offline" in text
    start = text.index("avail_mb=$(awk")
    end = text.index('export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS_OVERRIDE:-$cjobs}"')
    snippet = text[start:end] + '\nprintf "%s\\n" "$cjobs"\n'
    out = subprocess.check_output(["bash", "-c", snippet], text=True).strip()
    assert out.isdigit() and int(out) >= 1
    for script in [
        "campaign.sh", "fanout.sh", "common.sh", "bundle.sh", "selftest_tamper.sh",
        "profiles/python-actl.sh", "profiles/rust-w7.sh",
    ]:
        subprocess.check_call(["bash", "-n", str(KIT / script)])
    subprocess.check_call(["sha256sum", "-c", "SHA256SUMS"], cwd=KIT)


def test_runner_omits_single_shot_and_express_lane_promotes(tmp_path):
    repo, sha, env = _init_repo(tmp_path)
    _install_mocks(tmp_path, env)
    small_log = tmp_path / "small.log"
    env["AROUTER_MOCK_LOG"] = str(small_log)
    proc, log, _ = _run_fanout(
        tmp_path, repo, sha, env, tmp_path / "run-small",
        [("WI-V31-SMALL", "small", "src/a.txt", "true")],
        WAVE_LANE="express", AROUTER_MOCK_COMMIT="1", AROUTER_MOCK_LINES="1", AROUTER_MOCK_EXIT="0",
    )
    assert proc.returncode == 0, proc.stdout
    assert "SPAWN single=0 shot=<unset>" in log
    assert "single=1" not in log
    assert "--single-shot" not in log
    assert "EXPRESS LANE: skipping LLM verifier" in (tmp_path / "run-small" / "WI-V31-SMALL.log").read_text(encoding="utf-8")
    assert not (tmp_path / "run-small" / "WI-V31-SMALL" / "effective_lane.txt").exists()
    summary = (tmp_path / "run-small" / "SUMMARY.tsv").read_text(encoding="utf-8")
    assert "\tAPPROVE\t" in summary
    assert "wip/qctl-WI-V31-SMALL-small" in summary

    big_log = tmp_path / "big.log"
    env["AROUTER_MOCK_LOG"] = str(big_log)
    proc, log, _ = _run_fanout(
        tmp_path, repo, sha, env, tmp_path / "run-big",
        [("WI-V31-BIG", "big", "src/b.txt", "true")],
        WAVE_LANE="express", AROUTER_MOCK_COMMIT="1", AROUTER_MOCK_LINES="160", AROUTER_MOCK_EXIT="0",
    )
    assert proc.returncode == 0, proc.stdout
    spawns = [ln for ln in log.splitlines() if ln.startswith("SPAWN ")]
    assert spawns[0].startswith("SPAWN single=0 shot=<unset>")
    assert any(ln.startswith("SPAWN single=1 ") for ln in spawns)
    item_log = (tmp_path / "run-big" / "WI-V31-BIG.log").read_text(encoding="utf-8")
    assert "EXPRESS AUTO-PROMOTED -> standard" in item_log
    assert (tmp_path / "run-big" / "WI-V31-BIG" / "effective_lane.txt").read_text(encoding="utf-8").strip() == "promoted_standard"
    assert "wip/qctl-WI-V31-BIG-big" in (tmp_path / "run-big" / "SUMMARY.tsv").read_text(encoding="utf-8")


def test_nonzero_runner_tail_reaches_bundle(tmp_path):
    repo, sha, env = _init_repo(tmp_path)
    _install_mocks(tmp_path, env)
    camp = tmp_path / "camp"
    run = camp / "run" / "r1"
    proc, _log, fenv = _run_fanout(
        tmp_path, repo, sha, env, run,
        [("WI-V31-TAIL", "tail", "src/a.txt", "true")],
        WAVE_LANE="standard",
        AROUTER_MOCK_COMMIT="0",
        AROUTER_MOCK_EXIT="7",
        AROUTER_MOCK_CONSOLE="long",
        AROUTER_MOCK_SID="canon-v31-tail",
    )
    assert proc.returncode != 0
    reason = (run / "WI-V31-TAIL" / "reason.txt").read_text(encoding="utf-8")
    rows = reason.splitlines()
    assert rows[0].startswith("runner exit 7 [session=canon-v31-tail label=")
    assert "ATOOLS_SINGLE_SHOT" not in rows[0]
    assert rows[1] == "--- console.log tail (canon-v31-tail) ---"
    tail = rows[2:]
    assert tail == [f"line-{n:02d}" if n != 20 else "ANSI-MARKER" for n in range(11, 41)]
    assert "\x1b" not in reason
    feedback = (run / "WI-V31-TAIL" / "v1" / "feedback.txt").read_text(encoding="utf-8")
    assert "--- console.log tail (canon-v31-tail) ---" in feedback
    assert "ANSI-MARKER" in feedback
    assert (run / "WI-V31-TAIL" / "v1" / "console.tail.txt").read_text(encoding="utf-8").splitlines() == tail

    out = camp / "output" / "stamp"
    out.mkdir(parents=True)
    (out / "EXIT_CODE").write_text("10\n", encoding="utf-8")
    (out / "REPORT.txt").write_text("tail report\n", encoding="utf-8")
    (out / "RESULT.tsv").write_text(
        "tag\tfanout\tgate\tbranch\tsha\treason\nWI-V31-TAIL\tESCALATE\t-\t-\t-\trunner exit 7\n",
        encoding="utf-8",
    )
    _git(repo, "update-ref", "refs/qctl-archive/demo", "HEAD", env=fenv)
    bundled = _run(["bash", str(KIT / "bundle.sh"), str(camp), str(out)], env=fenv)
    assert bundled.returncode == 0, bundled.stdout
    bundle = next((camp / "bundles").glob("*_BUNDLE.md")).read_text(encoding="utf-8")
    assert "runner exit 7 [session=canon-v31-tail" in bundle
    assert "ANSI-MARKER" in bundle
    assert "line-01" not in bundle
    assert "console.tail.txt" in bundle
    assert "refs/qctl-archive" in bundle


def _snap_pair(repo: Path, gdir: str, env: dict) -> tuple[str, str]:
    script = f'''
set -u
source "{KIT / "common.sh"}"
BASE_REF=wip/rust-w7-stage
printf '%s\\n' '---REFS---'
snap_refs "{repo}"
printf '%s\\n' '---DIRTY---'
snap_dirty "{repo}" "{gdir}"
'''
    proc = _run(["bash", "-c", script], env=env)
    assert proc.returncode == 0, proc.stdout
    refs, dirty = proc.stdout.split("---DIRTY---", 1)
    refs = refs.split("---REFS---", 1)[1].strip()
    return refs, dirty.strip()


def test_snap_refs_ignore_sibling_main_on_stage_worktree(tmp_path):
    repo, sha, env = _init_repo(tmp_path)
    _git(repo, "branch", "wip/rust-w7-stage", env=env)
    _git(repo, "branch", "wip/unrelated", env=env)
    _git(repo, "update-ref", "refs/remotes/origin/main", sha, env=env)
    _git(repo, "tag", "stage-pin", sha, env=env)
    wt = tmp_path / "atools-rust"
    subprocess.check_call(
        ["git", "-C", str(repo), "worktree", "add", "-q", str(wt), "wip/rust-w7-stage"],
        env=env,
    )
    gdir = subprocess.check_output(
        ["git", "-C", str(wt), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        text=True,
        env=env,
    ).strip()
    refs0, dirty0 = _snap_pair(wt, gdir, env)
    assert "refs/heads/wip/rust-w7-stage " in refs0
    assert "refs/tags/stage-pin " in refs0
    assert "refs/remotes/origin/main " in refs0
    assert "refs/heads/main " not in refs0
    assert "refs/heads/wip/unrelated " not in refs0

    (repo / "src" / "a.txt").write_text("main-moved\n", encoding="utf-8")
    _git(repo, "add", "src/a.txt", env=env)
    _git(repo, "commit", "-qm", "advance main", env=env)
    (repo / "src" / "b.txt").write_text("dirty-sibling\n", encoding="utf-8")
    refs1, dirty1 = _snap_pair(wt, gdir, env)
    assert refs1 == refs0
    assert dirty1 == dirty0

    (wt / "src" / "a.txt").write_text("stage-moved\n", encoding="utf-8")
    _git(wt, "add", "src/a.txt", env=env)
    _git(wt, "commit", "-qm", "advance stage", env=env)
    refs2, _dirty2 = _snap_pair(wt, gdir, env)
    assert refs2 != refs0
    assert "refs/heads/wip/rust-w7-stage " in refs2
    assert "refs/heads/main " not in refs2


def test_rust_w7_sccache_and_slot_target_dirs(tmp_path):
    import hashlib

    bindir = tmp_path / "bin"
    bindir.mkdir()
    sccache = bindir / "sccache"
    sccache.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    sccache.chmod(0o755)
    mock_cargo = tmp_path / "mock-cargo"
    mock_cargo.write_text(
        "#!/bin/sh\n"
        "printf 'PWD=%s\\n' \"$PWD\"\n"
        "printf 'RUSTC_WRAPPER=%s\\n' \"${RUSTC_WRAPPER-}\"\n"
        "printf 'SCCACHE_DIR=%s\\n' \"${SCCACHE_DIR-}\"\n"
        "printf 'SCCACHE_CACHE_SIZE=%s\\n' \"${SCCACHE_CACHE_SIZE-}\"\n"
        "printf 'CARGO_TARGET_DIR=%s\\n' \"${CARGO_TARGET_DIR-}\"\n",
        encoding="utf-8",
    )
    mock_cargo.chmod(0o755)
    wt_a = tmp_path / "repo-wt-qctl-a"
    wt_b = tmp_path / "repo-wt-qctl-b"
    clean = tmp_path / "scratch" / "s3-clean-item"
    plain = tmp_path / "plain"
    for path in (wt_a, wt_b, clean, plain):
        path.mkdir(parents=True)
    wrap = tmp_path / "cargo-wrap"
    home = tmp_path / "home"
    home.mkdir()
    profile_text = (KIT / "profiles" / "rust-w7.sh").read_text(encoding="utf-8")
    wrap_src = profile_text.split("cat > \"$wdir/cargo.$$\" << 'WRAP'\n", 1)[1].split("\nWRAP\n", 1)[0]
    wrap_src = wrap_src.replace(
        'REAL_CARGO="/usr/local/rustup/toolchains/stable-x86_64-unknown-linux-gnu/bin/cargo"',
        f'REAL_CARGO="{mock_cargo}"',
    )
    wrap.write_text(wrap_src, encoding="utf-8")
    wrap.chmod(0o755)
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["PATH"] = f"{bindir}:{env.get('PATH', '')}"
    for key in (
        "RUSTC_WRAPPER", "SCCACHE_DIR", "SCCACHE_CACHE_SIZE", "ATOOLS_DISABLE_SCCACHE",
        "CARGO_TARGET_DIR", "CARGO_HOME", "CARGO_TARGET_DIR_LOCKED", "MAXPAR",
        "ATOOLS_CARGO_LOCK_HELD",
    ):
        env.pop(key, None)
    script = f'''
set -euo pipefail
source "{KIT / "profiles" / "rust-w7.sh"}"
# Non-root worktrees cannot rewrite root-owned /var/tmp cargo wrapper files.
profile_ensure_cargo_wrapper() {{ profile_apply_sccache; }}
echo "===RUNENV==="
profile_run_in_env bash -c 'printf "RUSTC_WRAPPER=%s\\nSCCACHE_DIR=%s\\nSCCACHE_CACHE_SIZE=%s\\n" "$RUSTC_WRAPPER" "$SCCACHE_DIR" "$SCCACHE_CACHE_SIZE"'
run_one() {{
  local dir=$1 mp=$2 locked=$3
  echo "===SLOT==="
  if [ "$locked" = 1 ]; then
    ( cd "$dir" && env PATH="$PATH" MAXPAR="$mp" CARGO_TARGET_DIR_LOCKED=1 ATOOLS_CARGO_LOCK_HELD=1 "{wrap}" )
  else
    ( cd "$dir" && env PATH="$PATH" MAXPAR="$mp" ATOOLS_CARGO_LOCK_HELD=1 "{wrap}" )
  fi
}}
run_one "{wt_a}" 2 0
run_one "{wt_b}" 2 0
run_one "{clean}" 2 0
run_one "{wt_a}" 1 0
run_one "{plain}" 2 0
run_one "{wt_a}" 2 1
echo "===OFF==="
ATOOLS_DISABLE_SCCACHE=1 profile_run_in_env bash -c 'if [ -n "${{RUSTC_WRAPPER+x}}" ]; then echo SET; else echo UNSET; fi'
slot="/var/tmp/atools-w7-target-$(printf '%s' "{clean}" | sha256sum | cut -c1-8)"
mkdir -p "$slot"
MAXPAR=2 profile_cleanup_slot_target "{clean}"
if [ -d "$slot" ]; then echo CLEAN_FAIL; else echo CLEAN_OK; fi
mkdir -p "$slot"
MAXPAR=1 profile_cleanup_slot_target "{clean}"
if [ -d "$slot" ]; then echo KEEP_OK; else echo KEEP_FAIL; fi
rm -rf "$slot"
'''
    proc = _run(["flock", "-w", "60", "/tmp/atools-cargo.lock", "bash", "-c", script], env=env)
    assert proc.returncode == 0, proc.stdout
    text = proc.stdout
    runenv = text.split("===RUNENV===", 1)[1].split("===SLOT===", 1)[0]
    assert f"RUSTC_WRAPPER={sccache}" in runenv
    assert "SCCACHE_DIR=/var/tmp/atools-sccache" in runenv
    assert "SCCACHE_CACHE_SIZE=1G" in runenv
    slots = text.split("===SLOT===")[1:]
    parsed = []
    for block in slots:
        body = block.split("===", 1)[0]
        fields = {}
        for line in body.splitlines():
            if "=" in line:
                key, val = line.split("=", 1)
                fields[key] = val
        parsed.append(fields)
    assert len(parsed) == 6
    for fields in parsed:
        assert fields["RUSTC_WRAPPER"] == str(sccache)
        assert fields["SCCACHE_DIR"] == "/var/tmp/atools-sccache"
        assert fields["SCCACHE_CACHE_SIZE"] == "1G"

    def expect_slot(fields):
        digest = hashlib.sha256(fields["PWD"].encode()).hexdigest()[:8]
        return f"/var/tmp/atools-w7-target-{digest}"

    assert parsed[0]["CARGO_TARGET_DIR"] == expect_slot(parsed[0])
    assert parsed[1]["CARGO_TARGET_DIR"] == expect_slot(parsed[1])
    assert parsed[2]["CARGO_TARGET_DIR"] == expect_slot(parsed[2])
    assert parsed[0]["CARGO_TARGET_DIR"] != parsed[1]["CARGO_TARGET_DIR"]
    assert parsed[3]["CARGO_TARGET_DIR"] == "/var/tmp/atools-w7-target"
    assert parsed[4]["CARGO_TARGET_DIR"] == "/var/tmp/atools-w7-target"
    assert parsed[5]["CARGO_TARGET_DIR"] == "/var/tmp/atools-w7-target"
    assert "UNSET" in text.split("===OFF===", 1)[1]
    assert "CLEAN_OK" in text
    assert "KEEP_OK" in text
    for fields in parsed[:3]:
        target = Path(fields["CARGO_TARGET_DIR"])
        if target.is_dir():
            target.rmdir()


def test_exit_137_records_oom_sigkill_reason(tmp_path):
    repo, sha, env = _init_repo(tmp_path)
    _install_mocks(tmp_path, env)
    proc, _log, _fenv = _run_fanout(
        tmp_path, repo, sha, env, tmp_path / "run-runner-137",
        [("WI-V31-OOMR", "oomr", "src/a.txt", "true")],
        WAVE_LANE="standard",
        AROUTER_MOCK_COMMIT="0",
        AROUTER_MOCK_EXIT="137",
    )
    assert proc.returncode != 0
    reason = (tmp_path / "run-runner-137" / "WI-V31-OOMR" / "reason.txt").read_text(encoding="utf-8")
    assert reason.splitlines()[0].startswith("OOM/SIGKILL (exit 137)")

    proc, _log, _fenv = _run_fanout(
        tmp_path, repo, sha, env, tmp_path / "run-tests-137",
        [("WI-V31-OOMT", "oomt", "src/a.txt", "exit 137")],
        WAVE_LANE="standard",
        AROUTER_MOCK_COMMIT="0",
        AROUTER_MOCK_EXIT="0",
    )
    assert proc.returncode != 0
    reason = (tmp_path / "run-tests-137" / "WI-V31-OOMT" / "reason.txt").read_text(encoding="utf-8")
    assert reason.splitlines()[0] == "OOM/SIGKILL (exit 137)"


def _run_campaign(tmp, repo, sha, base_env, rows, **extra):
    camp = tmp / "camp"
    if camp.exists():
        subprocess.check_call(["rm", "-rf", str(camp)])
    camp.mkdir()
    _write_manifest(camp, rows, absolute=False)
    out = tmp / "out"
    out.mkdir(exist_ok=True)
    env = base_env.copy()
    env.update(
        {
            "REPO": str(repo),
            "R": str(repo),
            "BASE_REF": "main",
            "BASE_SHA": sha,
            "BASE": sha,
            "CAMPAIGN": str(camp),
            "OUT_DIR": str(out),
            "S3RUN": str(camp / "run"),
            "WT_ROOT": str(tmp / "wtroot"),
            "CAMPAIGN_LOCK": str(tmp / f"lock-{tmp.name}"),
            "HEAVY_LOCK": str(tmp / "heavy.lock"),
            "SCRATCH_ROOT": str(tmp / "scratch"),
            "S3_HOME": str(tmp / "home"),
            "GO": "1",
            "DETACH": "0",
            "CAMPAIGN_NOTIFY": "off",
            "GATE_RETRIES": "0",
            "MAXRERUN": "0",
            "MAXPAR": "1",
            "RED_ON_BASE": "0",
            "WAVE_LANE": "express",
            "GATE_SUITE": "full",
            "GATE_TEST_DIRS": "test/actl",
            "GATE_PROOFS": "proof/ok.sh",
            "MIN_MEM_MB": "1",
            "MIN_DISK_MB": "1",
            "RUNNER_WAIT": "12",
            "VERIFY_WAIT": "12",
            "TEST_WAIT": "60",
            "REG_WAIT": "4",
            "PROFILE": "python-actl",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "AROUTER_MOCK_COMMIT": "1",
            "AROUTER_MOCK_EXIT": "0",
            "AROUTER_MOCK_LINES": "1",
            "AROUTER_MOCK_CONSOLE": "short",
        }
    )
    env.update(extra)
    env.pop("AROUTER_MOCK_SID", None)
    proc = _run(["bash", str(KIT / "campaign.sh"), str(camp)], env=env)
    report = (out / "REPORT.txt").read_text(encoding="utf-8") if (out / "REPORT.txt").is_file() else proc.stdout
    return proc, out, report


def test_multi_item_quick_gates_and_one_survivor_full_integration(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    def survivor():
        root = tmp_path / "survivor"
        root.mkdir()
        repo, sha, env = _init_repo(root)
        _install_mocks(root, env)
        bad_verify = 'case "$PWD" in *gate-*) exit 1;; *) exit 0;; esac'
        proc, out, report = _run_campaign(
            root, repo, sha, env,
            [
                ("WI-V31-OK", "ok", "src/a.txt", "true"),
                ("WI-V31-BAD", "bad", "src/b.txt", bad_verify),
            ],
        )
        assert proc.returncode == 12, report[-4000:]
        assert "tamper: 0" in report
        assert "ITEM_GATE_SUITE=quick" in report
        assert "WAVE_SIZE=2" in report
        assert "integration: PASS" in report
        result = (out / "RESULT.tsv").read_text(encoding="utf-8")
        assert "WI-V31-OK\tAPPROVE\tPASS\twip/qctl-WI-V31-OK-ok\t" in result
        assert "WI-V31-BAD\tAPPROVE\tFAIL\twip/qctl-WI-V31-BAD-bad\t" in result
        assert "profile_checks suite=quick tag=WI-V31-OK" in (out / "gate_WI-V31-OK.txt").read_text(encoding="utf-8")
        assert "profile_checks suite=full tag=integration" in (out / "gate_integration.txt").read_text(encoding="utf-8")
        suites = sorted(p.name for p in out.glob("suite_*.txt"))
        assert suites == ["suite_integration_default.txt", "suite_integration_reversed.txt"]
        assert "1 passed" in (out / "suite_integration_default.txt").read_text(encoding="utf-8")
        proofs = sorted(p.name for p in out.glob("proof_*.txt"))
        assert proofs == ["proof_integration_ok.sh.txt"]
        ok_logs = list((root / "camp" / "run").glob("*/WI-V31-OK.log"))
        assert ok_logs and "EXPRESS LANE: skipping LLM verifier" in ok_logs[0].read_text(encoding="utf-8")

    def both_pass():
        root = tmp_path / "both"
        root.mkdir()
        repo, sha, env = _init_repo(root)
        _install_mocks(root, env)
        proc, out, report = _run_campaign(
            root, repo, sha, env,
            [
                ("WI-V31-A", "alpha", "src/a.txt", "true"),
                ("WI-V31-B", "beta", "src/b.txt", "true"),
            ],
        )
        assert proc.returncode == 0, report[-4000:]
        assert "integration: PASS" in report
        assert "ITEM_GATE_SUITE=quick" in report
        assert "profile_checks suite=quick tag=WI-V31-A" in (out / "gate_WI-V31-A.txt").read_text(encoding="utf-8")
        assert "profile_checks suite=quick tag=WI-V31-B" in (out / "gate_WI-V31-B.txt").read_text(encoding="utf-8")
        assert "profile_checks suite=full tag=integration" in (out / "gate_integration.txt").read_text(encoding="utf-8")
        suites = sorted(p.name for p in out.glob("suite_*.txt"))
        assert suites == ["suite_integration_default.txt", "suite_integration_reversed.txt"]
        assert Path(env["CARGO_MOCK_LOG"]).read_text(encoding="utf-8") == ""

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(survivor), pool.submit(both_pass)]
        for fut in futs:
            fut.result()


def test_strict_multi_item_quick_gate_force_and_single_item_full(tmp_path):
    root = tmp_path / "strict"
    root.mkdir()
    repo, sha, env = _init_repo(root)
    _install_mocks(root, env)
    proc, out, report = _run_campaign(
        root, repo, sha, env,
        [
            ("WI-V34-A", "alpha", "src/a.txt", "true"),
            ("WI-V34-B", "beta", "src/b.txt", "true"),
        ],
        WAVE_LANE="strict",
    )
    assert proc.returncode == 0, report[-4000:]
    assert "ITEM_GATE_SUITE=quick" in report
    assert "WAVE_LANE=strict" in report
    assert "WAVE_SIZE=2" in report
    assert "integration: PASS" in report
    assert "profile_checks suite=quick tag=WI-V34-A" in (out / "gate_WI-V34-A_a0.txt").read_text(encoding="utf-8")
    assert "profile_checks suite=quick tag=WI-V34-B" in (out / "gate_WI-V34-B_a0.txt").read_text(encoding="utf-8")
    assert "profile_checks suite=full tag=integration" in (out / "gate_integration.txt").read_text(encoding="utf-8")

    forced = tmp_path / "forced"
    forced.mkdir()
    repo, sha, env = _init_repo(forced)
    _install_mocks(forced, env)
    proc, out, report = _run_campaign(
        forced, repo, sha, env,
        [
            ("WI-V34-C", "gamma", "src/a.txt", "true"),
            ("WI-V34-D", "delta", "src/b.txt", "true"),
        ],
        WAVE_LANE="strict",
        FORCE_ITEM_GATE_SUITE="full",
    )
    assert proc.returncode == 0, report[-4000:]
    assert "ITEM_GATE_SUITE=full" in report
    assert "WAVE_SIZE=2" in report
    assert "profile_checks suite=full tag=WI-V34-C" in (out / "gate_WI-V34-C_a0.txt").read_text(encoding="utf-8")
    assert "profile_checks suite=full tag=integration" in (out / "gate_integration.txt").read_text(encoding="utf-8")

    single = tmp_path / "single"
    single.mkdir()
    repo, sha, env = _init_repo(single)
    _install_mocks(single, env)
    proc, out, report = _run_campaign(
        single, repo, sha, env,
        [("WI-V34-ONE", "one", "src/a.txt", "true")],
        WAVE_LANE="strict",
    )
    assert proc.returncode == 0, report[-4000:]
    assert "ITEM_GATE_SUITE=full" in report
    assert "WAVE_SIZE=1" in report
    assert "integration: -" in report
    assert "profile_checks suite=full tag=WI-V34-ONE" in (out / "gate_WI-V34-ONE.txt").read_text(encoding="utf-8")
    assert not (out / "gate_integration.txt").exists()


def test_bisect_keeps_full_passing_survivor_after_integration_fail(tmp_path):
    root = tmp_path / "bisect"
    root.mkdir()
    repo, sha, env = _init_repo(root)
    _install_mocks(root, env)
    proc, out, report = _run_campaign(
        root, repo, sha, env,
        [
            ("WI-V34-KEEP", "keep", "src/a.txt", "true"),
            ("WI-V34-BREAK", "break", "test/actl/test_tiny.py", "true"),
        ],
        WAVE_LANE="strict",
    )
    assert proc.returncode == 12, report[-4000:]
    assert "ITEM_GATE_SUITE=quick" in report
    assert "bisect solo full gate WI-V34-KEEP" in report
    assert "bisect solo full gate WI-V34-BREAK" in report
    assert "integration: PASS" in report
    assert "profile_checks suite=quick tag=WI-V34-KEEP" in (out / "gate_WI-V34-KEEP_a0.txt").read_text(encoding="utf-8")
    assert "profile_checks suite=full tag=WI-V34-KEEP" in (out / "gate_WI-V34-KEEP.txt").read_text(encoding="utf-8")
    result = (out / "RESULT.tsv").read_text(encoding="utf-8")
    assert "WI-V34-KEEP\tAPPROVE\tPASS\twip/qctl-WI-V34-KEEP-keep\t" in result
    assert "WI-V34-BREAK\tAPPROVE\tFAIL\twip/qctl-WI-V34-BREAK-break\t" in result
    plan = (out / "MERGE_PLAN.sh").read_text(encoding="utf-8")
    assert "git merge --no-ff wip/qctl-WI-V34-KEEP-keep " in plan
    assert "WI-V34-BREAK" not in plan
    assert "lone survivor" not in report


def test_lone_survivor_full_integration_fails_closed(tmp_path):
    root = tmp_path / "lone"
    root.mkdir()
    repo, sha, env = _init_repo(root)
    _install_mocks(root, env)
    bad_verify = 'case "$PWD" in *gate-*) exit 1;; *) exit 0;; esac'
    proc, out, report = _run_campaign(
        root, repo, sha, env,
        [
            ("WI-V34-LONE", "lone", "test/actl/test_tiny.py", "true"),
            ("WI-V34-DROP", "drop", "src/b.txt", bad_verify),
        ],
        WAVE_LANE="strict",
    )
    assert proc.returncode == 12, report[-4000:]
    assert "ITEM_GATE_SUITE=quick" in report
    assert "WAVE_SIZE=2" in report
    assert "lone survivor WI-V34-LONE failed full integration" in report
    assert "integration: FAIL" in report
    assert "bisect solo full gate" not in report
    assert "profile_checks suite=quick tag=WI-V34-LONE" in (out / "gate_WI-V34-LONE.txt").read_text(encoding="utf-8")
    assert "profile_checks suite=full tag=integration" in (out / "gate_integration.txt").read_text(encoding="utf-8")
    result = (out / "RESULT.tsv").read_text(encoding="utf-8")
    assert "WI-V34-LONE\tAPPROVE\tFAIL\t" in result
    assert "full integration failed" in result
    assert "WI-V34-DROP\tAPPROVE\tFAIL\t" in result
    plan = (out / "MERGE_PLAN.sh").read_text(encoding="utf-8")
    assert "git merge" not in plan


def test_runner_brief_injects_lessons_file_and_skips_symlink(tmp_path):
    repo, sha, env = _init_repo(tmp_path)
    _install_mocks(tmp_path, env)
    short = tmp_path / "lessons-short.md"
    short.write_text("LESSON_ALPHA\nLESSON_BETA\n", encoding="utf-8")
    proc, _log, _fenv = _run_fanout(
        tmp_path, repo, sha, env, tmp_path / "run-short",
        [("WI-V34-LESSON", "lesson", "src/a.txt", "true")],
        WAVE_LANE="express",
        AROUTER_MOCK_COMMIT="0",
        AROUTER_MOCK_EXIT="7",
        QCTL_LESSONS_FILE=str(short),
    )
    assert proc.returncode != 0
    brief = (tmp_path / "run-short" / "WI-V34-LESSON" / "v1" / "runner_brief_v1.md").read_text(encoding="utf-8")
    header = "## Stigmergic Repo Lessons (Auto-Injected)"
    assert brief.index(header) < brief.index("Implement {{TAG}}")
    injected = brief.split(header, 1)[1].split("Implement {{TAG}}", 1)[0]
    assert "LESSON_ALPHA" in injected
    assert "LESSON_BETA" in injected

    lines = [f"LESSON_{i:02d} " + ("x" * 180) for i in range(45)]
    long_file = tmp_path / "lessons-long.md"
    long_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    capped = ("\n".join(lines[:40]) + "\n").encode()[:4096].decode()
    env["AROUTER_MOCK_LOG"] = str(tmp_path / "arouter-long.log")
    proc, _log, _fenv = _run_fanout(
        tmp_path, repo, sha, env, tmp_path / "run-long",
        [("WI-V34-LONG", "long", "src/b.txt", "true")],
        WAVE_LANE="express",
        AROUTER_MOCK_COMMIT="0",
        AROUTER_MOCK_EXIT="7",
        QCTL_LESSONS_FILE=str(long_file),
    )
    assert proc.returncode != 0
    brief = (tmp_path / "run-long" / "WI-V34-LONG" / "v1" / "runner_brief_v1.md").read_text(encoding="utf-8")
    assert brief.index(header) < brief.index("Implement {{TAG}}")
    injected = brief.split(header, 1)[1].split("Implement {{TAG}}", 1)[0]
    assert injected.startswith("\n" + capped)
    assert injected[len("\n" + capped):].strip("\n") == ""
    assert len(capped.encode()) == 4096
    assert "LESSON_40" not in brief
    assert "LESSON_00" in brief

    link = tmp_path / "lessons-link.md"
    link.symlink_to(short)
    env["AROUTER_MOCK_LOG"] = str(tmp_path / "arouter-link.log")
    proc, _log, _fenv = _run_fanout(
        tmp_path, repo, sha, env, tmp_path / "run-link",
        [("WI-V34-LINK", "link", "src/a.txt", "true")],
        WAVE_LANE="express",
        AROUTER_MOCK_COMMIT="0",
        AROUTER_MOCK_EXIT="7",
        QCTL_LESSONS_FILE=str(link),
    )
    assert proc.returncode != 0
    brief = (tmp_path / "run-link" / "WI-V34-LINK" / "v1" / "runner_brief_v1.md").read_text(encoding="utf-8")
    assert header not in brief
    assert "LESSON_ALPHA" not in brief
    assert "Implement {{TAG}}" in brief


def test_phase_json_transitions_and_merge_target_banners(tmp_path):
    import json

    phase_dir = tmp_path / "phases"
    phase_dir.mkdir()
    script = f'''
set -u
source "{KIT / "common.sh"}"
OUT="{phase_dir}"
unset PHASE_FILE
write_wave_phase "fanout:forge(s3-abc-forge-v1)" "WI-V33-PHASE" "attempt v1"
cp "$OUT/phase.json" "$OUT/step-forge.json"
MAXPAR=3
write_wave_phase "fanout:det_checks" "WI-V33-OTHER" "verify + red-on-base v1" &
write_wave_phase "gate:verify" "WI-V33-PHASE" "running item verify" &
wait
cp "$OUT/phase.json" "$OUT/step-gate.json"
write_wave_phase "bundle" "" "exit=0"
cp "$OUT/phase.json" "$OUT/step-bundle.json"
'''
    proc = _run(["bash", "-c", script], env=os.environ.copy())
    assert proc.returncode == 0, proc.stdout
    forge = json.loads((phase_dir / "step-forge.json").read_text(encoding="utf-8"))
    gate = json.loads((phase_dir / "step-gate.json").read_text(encoding="utf-8"))
    bundle = json.loads((phase_dir / "step-bundle.json").read_text(encoding="utf-8"))
    assert forge["phase"] == "fanout:forge(s3-abc-forge-v1)"
    assert forge["items"]["WI-V33-PHASE"]["phase"] == "fanout:forge(s3-abc-forge-v1)"
    assert forge["items"]["WI-V33-PHASE"]["detail"] == "attempt v1"
    assert isinstance(forge["updated_epoch"], int)
    assert gate["items"]["WI-V33-PHASE"]["phase"] == "gate:verify"
    assert gate["items"]["WI-V33-OTHER"]["phase"] == "fanout:det_checks"
    assert bundle["phase"] == "bundle"
    assert bundle["detail"] == "exit=0"
    assert bundle["items"]["WI-V33-PHASE"]["phase"] == "gate:verify"
    assert bundle["items"]["WI-V33-OTHER"]["phase"] == "fanout:det_checks"

    noop = _run(
        ["bash", "-c", f'set -u; source "{KIT / "common.sh"}"; unset PHASE_FILE OUT; write_wave_phase preflight "" "checking interlocks"'],
        env=os.environ.copy(),
    )
    assert noop.returncode == 0, noop.stdout

    protected = tmp_path / "protected"
    protected.mkdir()
    repo, sha, env = _init_repo(protected)
    _install_mocks(protected, env)
    proc, out, report = _run_campaign(
        protected, repo, sha, env,
        [("WI-V33-PHASE", "phase", "src/a.txt", "true")],
        GATE_SUITE="quick",
    )
    assert proc.returncode == 0, report[-4000:]
    live = json.loads((out / "phase.json").read_text(encoding="utf-8"))
    assert live["phase"] == "bundle"
    assert live["detail"] == "exit=0"
    assert live["items"]["WI-V33-PHASE"]["phase"] == "gate:verify"
    plan = (out / "MERGE_PLAN.sh").read_text(encoding="utf-8")
    assert "TARGET CLASS: PROTECTED BRANCH (main)" in plan
    assert "MANUAL OWNER MERGE ONLY" in plan
    assert f"Flow: base=main ({sha}) <- branch=wip/qctl-WI-V33-PHASE-phase" in plan
    assert 'qctl with-hold --ttl 5m --repo' in plan
    assert 'bash <this_plan.sh>' in plan

    staging = tmp_path / "staging"
    staging.mkdir()
    repo, sha, env = _init_repo(staging)
    _install_mocks(staging, env)
    _git(repo, "branch", "wip/stage-ux", env=env)
    proc, out, report = _run_campaign(
        staging, repo, sha, env,
        [("WI-V33-STAGE", "stage", "src/a.txt", "true")],
        BASE_REF="wip/stage-ux",
        GATE_SUITE="quick",
    )
    assert proc.returncode == 0, report[-4000:]
    plan = (out / "MERGE_PLAN.sh").read_text(encoding="utf-8")
    assert "TARGET CLASS: STAGING BRANCH (wip/stage-ux)" in plan
    assert "auto_merge_staging/auto_merge_refs" in plan
    assert "PROTECTED BRANCH" not in plan
    assert f"Flow: base=wip/stage-ux ({sha}) <- branch=wip/qctl-WI-V33-STAGE-stage" in plan


def test_perf_subject_passes_det_checks_and_campaign_gate(tmp_path):
    fan = tmp_path / "fan"
    fan.mkdir()
    repo, sha, env = _init_repo(fan)
    _install_mocks(fan, env)
    proc, _log, _fenv = _run_fanout(
        fan, repo, sha, env, fan / "run-perf",
        [("WI-V36-PERF", "perf", "src/a.txt", "true")],
        WAVE_LANE="express",
        AROUTER_MOCK_COMMIT="1",
        AROUTER_MOCK_LINES="1",
        AROUTER_MOCK_EXIT="0",
        AROUTER_MOCK_TYPE="perf",
    )
    assert proc.returncode == 0, proc.stdout
    summary = (fan / "run-perf" / "SUMMARY.tsv").read_text(encoding="utf-8")
    assert "WI-V36-PERF\tAPPROVE\t" in summary
    feedback = (fan / "run-perf" / "WI-V36-PERF" / "v1" / "feedback.txt").read_text(encoding="utf-8")
    assert "FAIL subject" not in feedback
    assert "FAIL commit body" not in feedback

    camp_root = tmp_path / "camp"
    camp_root.mkdir()
    repo, sha, env = _init_repo(camp_root)
    _install_mocks(camp_root, env)
    proc, out, report = _run_campaign(
        camp_root, repo, sha, env,
        [("WI-V36-PERF", "perf", "src/a.txt", "true")],
        AROUTER_MOCK_TYPE="perf",
        GATE_SUITE="quick",
    )
    assert proc.returncode == 0, report[-4000:]
    gate = (out / "gate_WI-V36-PERF.txt").read_text(encoding="utf-8")
    assert "FAIL subject" not in gate
    assert "BAD SUBJECT" not in gate
    assert "== GATE WI-V36-PERF => PASS" in gate
    result = (out / "RESULT.tsv").read_text(encoding="utf-8")
    assert "WI-V36-PERF\tAPPROVE\tPASS\twip/qctl-WI-V36-PERF-perf\t" in result


def test_validate_commit_msg_canonical_delegates_to_hook(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env["HOME"] = str(home)
    env["GIT_CONFIG_GLOBAL"] = str(home / "empty.gitconfig")
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["REPO"] = str(repo)
    (home / "empty.gitconfig").write_text("", encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main", env=env)
    _git(repo, "config", "user.email", "t@local", env=env)
    _git(repo, "config", "user.name", "t", env=env)
    _git(repo, "config", "commit.gpgsign", "false", env=env)
    (repo / "src").mkdir()
    (repo / "src" / "a.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".", env=env)
    _git(repo, "commit", "-qm", "init", env=env)

    hook = repo / "hooks" / "commit-msg"
    hook.parent.mkdir()
    hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    hook.chmod(0o755)
    (repo / "src" / "a.txt").write_text("delegated\n", encoding="utf-8")
    _git(repo, "add", "src/a.txt", env=env)
    msg = tmp_path / "ok.msg"
    msg.write_text(
        "notatype(actl): delegated accept (WI-HOOK-OK)\n\n"
        "Why: 3468bbc\n\n"
        "What changed:\n"
        "- src/a.txt: probe\n\n"
        "Result: hook accepts a type the fallback regex rejects\n",
        encoding="utf-8",
    )
    _git(repo, "commit", "-q", "-F", str(msg), env=env)

    def _invoke(item_id: str) -> subprocess.CompletedProcess[str]:
        script = f'''
set -u
source "{KIT / "common.sh"}"
export REPO="{repo}"
if validate_commit_msg_canonical "{repo}" "{item_id}"; then
  printf '%s\\n' 'HELPER_RC:0'
else
  printf '%s\\n' 'HELPER_RC:1'
fi
'''
        return _run(["bash", "-c", script], env=env)

    accepted = _invoke("WI-HOOK-OK")
    assert accepted.returncode == 0, accepted.stdout
    assert "HELPER_RC:0" in accepted.stdout
    assert "FAIL subject format" not in accepted.stdout

    hook.write_text(
        "#!/bin/sh\n"
        "printf '%s\\n' 'COMMIT_REJECTED errors=2' >&2\n"
        "printf '%s\\n' 'INPUT: ignored' >&2\n"
        "printf '%s\\n' 'VIOLATIONS:' >&2\n"
        "printf '%s\\n' '  - E_HEADER: unique-canon-violation' >&2\n"
        "printf '%s\\n' '  - E_SECTION_WHY: Missing or empty Why:' >&2\n"
        "printf '%s\\n' 'TEMPLATE: one-shot-retry' >&2\n"
        "exit 1\n",
        encoding="utf-8",
    )
    rejected = _invoke("WI-HOOK-OK")
    assert rejected.returncode == 0, rejected.stdout
    assert "HELPER_RC:1" in rejected.stdout
    assert "FAIL commit-msg hook:" in rejected.stdout
    assert "COMMIT_REJECTED" not in rejected.stdout
    assert "VIOLATIONS:" in rejected.stdout
    assert "  - E_HEADER: unique-canon-violation" in rejected.stdout
    assert "  - E_SECTION_WHY: Missing or empty Why:" in rejected.stdout
    assert "TEMPLATE: one-shot-retry" in rejected.stdout

    host = tmp_path / "host-hooks"
    host.mkdir()
    host_hook = host / "commit-msg"
    host_hook.write_text(
        "#!/bin/sh\n"
        "printf '%s\\n' 'VIOLATIONS:' >&2\n"
        "printf '%s\\n' '  - E_HEADER: host-hook-violation' >&2\n"
        "exit 1\n",
        encoding="utf-8",
    )
    host_hook.chmod(0o755)
    _git(repo, "config", "core.hooksPath", str(host), env=env)
    hosted = _invoke("WI-HOOK-OK")
    assert "HELPER_RC:1" in hosted.stdout
    assert "  - E_HEADER: host-hook-violation" in hosted.stdout
    assert "unique-canon-violation" not in hosted.stdout

    decoy = tmp_path / "decoy-hook.sh"
    decoy.write_text(
        "#!/bin/sh\n"
        "printf '%s\\n' 'VIOLATIONS:' >&2\n"
        "printf '%s\\n' '  - E_HEADER: symlink-hook-must-not-run' >&2\n"
        "exit 1\n",
        encoding="utf-8",
    )
    decoy.chmod(0o755)
    host_hook.unlink()
    host_hook.symlink_to(decoy)
    skipped = _invoke("WI-HOOK-OK")
    assert "HELPER_RC:1" in skipped.stdout
    assert "symlink-hook-must-not-run" not in skipped.stdout
    assert "FAIL subject format:" in skipped.stdout
    assert "notatype(actl): delegated accept (WI-HOOK-OK)" in skipped.stdout


def test_runner_brief_renders_live_qctl_lessons(tmp_path):
    repo, sha, env = _init_repo(tmp_path)
    _install_mocks(tmp_path, env)
    env.pop("QCTL_LESSONS_FILE", None)
    qctl = repo / "bin" / "qctl"
    qctl.parent.mkdir()
    qctl.write_text(
        "#!/bin/sh\n"
        "printf '%s\\n' \"$*\" >> \"${QCTL_MOCK_LOG:?}\"\n"
        "printf '%s\\n' \"LIVE_LESSON profile=$4\"\n"
        "exit 0\n",
        encoding="utf-8",
    )
    qctl.chmod(0o755)
    qlog = tmp_path / "qctl.log"
    env["QCTL_MOCK_LOG"] = str(qlog)
    env["AROUTER_MOCK_LOG"] = str(tmp_path / "arouter-live.log")
    proc, _log, _fenv = _run_fanout(
        tmp_path, repo, sha, env, tmp_path / "run-live",
        [("WI-V36-LIVE", "live", "src/a.txt", "true")],
        WAVE_LANE="express",
        AROUTER_MOCK_COMMIT="0",
        AROUTER_MOCK_EXIT="7",
    )
    assert proc.returncode != 0
    brief = (tmp_path / "run-live" / "WI-V36-LIVE" / "v1" / "runner_brief_v1.md").read_text(encoding="utf-8")
    header = "## Stigmergic Repo Lessons (Ranked by Recurrence)"
    assert brief.index(header) < brief.index("Implement {{TAG}}")
    assert "LIVE_LESSON profile=python-actl" in brief
    assert "lessons --render --profile python-actl" in qlog.read_text(encoding="utf-8")

    short = tmp_path / "lessons-explicit.md"
    short.write_text("EXPLICIT_LESSON_FILE\n", encoding="utf-8")
    qlog2 = tmp_path / "qctl-explicit.log"
    env["QCTL_MOCK_LOG"] = str(qlog2)
    env["AROUTER_MOCK_LOG"] = str(tmp_path / "arouter-explicit.log")
    proc, _log, _fenv = _run_fanout(
        tmp_path, repo, sha, env, tmp_path / "run-explicit",
        [("WI-V36-FILE", "file", "src/b.txt", "true")],
        WAVE_LANE="express",
        AROUTER_MOCK_COMMIT="0",
        AROUTER_MOCK_EXIT="7",
        QCTL_LESSONS_FILE=str(short),
    )
    assert proc.returncode != 0
    brief = (tmp_path / "run-explicit" / "WI-V36-FILE" / "v1" / "runner_brief_v1.md").read_text(encoding="utf-8")
    file_header = "## Stigmergic Repo Lessons (Auto-Injected)"
    assert file_header in brief
    assert "EXPLICIT_LESSON_FILE" in brief
    assert "LIVE_LESSON" not in brief
    assert header not in brief
    assert not qlog2.exists()


def test_wait_session_flat_exit_fallback(tmp_path):
    """Regression: wait_session() must honor flat $SESS_ROOT/<lbl>.exit without UNREGISTERED."""
    fanout_sh = Path(__file__).resolve().parents[2] / "src/qctl/launchkit/fanout.sh"
    lines = fanout_sh.read_text(encoding="utf-8").splitlines()
    start = next(i for i, l in enumerate(lines) if l.lstrip().startswith("wait_session()"))
    indent = lines[start][: len(lines[start]) - len(lines[start].lstrip())]
    end = next(i for i in range(start + 1, len(lines)) if lines[i] == f"{indent}}}")
    fn_src = "\n".join(lines[start : end + 1])

    sess_root = tmp_path / "sess"
    sess_root.mkdir()
    (sess_root / "runner.exit").write_text("0\n", encoding="utf-8")
    script = (
        f'set -euo pipefail\nRUN="{tmp_path}"\nSESS_ROOT="{sess_root}"\n'
        "REG_WAIT=5\nPOLL=1\nfind_session_dir() { return 1; }\n"
        f"{fn_src}\nwait_session runner 5\n"
    )
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert proc.returncode == 0, f"unexpected rc={proc.returncode} out={proc.stdout!r} err={proc.stderr!r}"
    assert proc.stdout.strip() == "OK:0"


def test_wait_session_flat_exit_nonzero_is_failure(tmp_path):
    """Negative: a non-zero flat $SESS_ROOT/<lbl>.exit must not look like OK:0."""
    fanout_sh = Path(__file__).resolve().parents[2] / "src/qctl/launchkit/fanout.sh"
    lines = fanout_sh.read_text(encoding="utf-8").splitlines()
    start = next(i for i, l in enumerate(lines) if l.lstrip().startswith("wait_session()"))
    indent = lines[start][: len(lines[start]) - len(lines[start].lstrip())]
    end = next(i for i in range(start + 1, len(lines)) if lines[i] == f"{indent}}}")
    fn_src = "\n".join(lines[start : end + 1])

    sess_root = tmp_path / "sess"
    sess_root.mkdir()
    (sess_root / "runner.exit").write_text("7\n", encoding="utf-8")
    script = (
        f'set -euo pipefail\nRUN="{tmp_path}"\nSESS_ROOT="{sess_root}"\n'
        "REG_WAIT=5\nPOLL=1\nfind_session_dir() { return 1; }\n"
        f"{fn_src}\nwait_session runner 5\n"
    )
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert proc.returncode == 0, f"unexpected rc={proc.returncode} out={proc.stdout!r} err={proc.stderr!r}"
    assert proc.stdout.strip() == "OK:7"
    assert proc.stdout.strip() != "OK:0"
    fanout_text = fanout_sh.read_text(encoding="utf-8")
    assert "--role worker" in fanout_text
    assert "--role verifier" in fanout_text
    assert "resolved_engine" in fanout_text
    assert "resolved_model" in fanout_text
    assert "resolved_family" in fanout_text
