"""Membership matrix for proof/stage0/P-S0-02.sh (P-S0-02 deflake).

Original: test/actl/fixtures/P-S0-02.original.sh, a frozen copy of the proof before the deflake.
Fixed:    proof/stage0/P-S0-02.sh in the working tree, the proof under test.

The fixed script replaces ``printf | grep -qx`` with a literal ``has_line``
helper. ``grep -qx`` treats ``.`` as any character, so a near-miss path can
satisfy a gate. Each row runs both scripts in a scratch repository and checks the FAIL lines and the exit status.

Table (rows 1-9 set ACTL_WORKSTREAM; row 10 leaves it unset):
1. integration, bin/actl + src/actl/cli.py + src/router/process/__init__.py
   added: no S0-R2.5, no S0-R2.2. Both versions.
2. integration, bin/actl + src/actl/cli.py added and src/router/process.py
   modified: no S0-R2.5, no S0-R2.2. Both versions.
3. integration, both process alternatives present: no S0-R2.5, no S0-R2.2.
   Both versions.
4. integration, bin/actl + src/actl/cli.py added, no process change: exactly
   one S0-R2.2. Both versions.
5. integration, bin/actl missing (cli.py and __init__.py added): the bin/actl
   S0-R2.5 line. Both versions.
6. integration, src/actl/cli.py missing (bin/actl and __init__.py added): the
   cli.py S0-R2.5 line. Both versions.
7. integration near miss: src/actl/cliXpy added instead of src/actl/cli.py
   (bin/actl and __init__.py added). Original: no cli.py failure (``.`` is a
   wildcard). Fixed: the cli.py S0-R2.5 line. The two versions differ.
8. integration near miss for the process path: src/router/processXpy modified
   and src/router/process/__initXpy added, with bin/actl and cli.py added.
   Observed: ``__initXpy`` does not match ``__init__.py`` (the underscore
   before the dot is literal), but modified ``processXpy`` does match
   ``process.py`` because ``.`` matches ``X``. Original therefore emits no
   S0-R2.2. Fixed matches neither path and emits the S0-R2.2 line. The two
   versions differ.
9. ACTL_WORKSTREAM=0A: both bin/actl and cli.py added: no S0-R2.5 and no
   S0-R2.2; each missing in turn: its S0-R2.5 line. Both versions.
10. auto-detect (ACTL_WORKSTREAM unset). The third detection alternative is
    bin/actl added AND src/router/process.py modified (no merge parent and
    6811e0d is not an ancestor in the scratch repo). Mode is read from the
    S0-R2.1 line that only that mode prints:
    - integration: ``S0-R2.1: unauthorized file change: marker.txt``
    - 0A: ``S0-R2.1: 0A modified marker.txt (only install.sh and README.md may be patched)``
    One repo satisfies the third alternative (also adds cli.py and modifies
    marker.txt). One does not (only marker.txt changes). Both versions agree.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXED_SCRIPT = REPO_ROOT / "proof" / "stage0" / "P-S0-02.sh"
ORIGINAL_SCRIPT = Path(__file__).resolve().parent / "fixtures" / "P-S0-02.original.sh"

BIN = "bin/actl"
CLI = "src/actl/cli.py"
CLI_NEAR = "src/actl/cliXpy"
PROC = "src/router/process.py"
PROC_NEAR = "src/router/processXpy"
INIT = "src/router/process/__init__.py"
INIT_NEAR = "src/router/process/__initXpy"
MARKER = "marker.txt"

FAIL_BIN = "FAIL: S0-R2.5: no workstream-0A work found (bin/actl not added)"
FAIL_CLI = "FAIL: S0-R2.5: no workstream-0A work found (src/actl/cli.py not added)"
FAIL_PROC = "FAIL: S0-R2.2: no workstream-0B work found (src/router/process.py not modified)"
R21_INTEGRATION = "FAIL: S0-R2.1: unauthorized file change: marker.txt"
R21_0A = (
    "FAIL: S0-R2.1: 0A modified marker.txt "
    "(only install.sh and README.md may be patched)"
)

# base: paths tracked at the fork. added: new paths after the fork.
# modified: paths tracked at the fork whose contents change after it.
# workstream None means leave ACTL_WORKSTREAM unset.
# gate is "membership" (S0-R2.5 / S0-R2.2 only) or "auto" (those plus S0-R2.1).
CASES = [
    ("r01-integration-ok", "integration", "membership", {}, {BIN: "b", CLI: "c", INIT: "i"}, {}, []),
    ("r02-integration-proc-modified", "integration", "membership", {PROC: "p0"}, {BIN: "b", CLI: "c"}, {PROC: "p1"}, []),
    ("r03-integration-both-process", "integration", "membership", {PROC: "p0"}, {BIN: "b", CLI: "c", INIT: "i"}, {PROC: "p1"}, []),
    ("r04-integration-no-process", "integration", "membership", {}, {BIN: "b", CLI: "c"}, {}, [FAIL_PROC]),
    ("r05-integration-miss-bin", "integration", "membership", {}, {CLI: "c", INIT: "i"}, {}, [FAIL_BIN]),
    ("r06-integration-miss-cli", "integration", "membership", {}, {BIN: "b", INIT: "i"}, {}, [FAIL_CLI]),
    ("r07-integration-near-cli", "integration", "membership", {}, {BIN: "b", CLI_NEAR: "x", INIT: "i"}, {}, None),
    (
        "r08-integration-near-process",
        "integration",
        "membership",
        {PROC_NEAR: "n0"},
        {BIN: "b", CLI: "c", INIT_NEAR: "ix"},
        {PROC_NEAR: "n1"},
        None,
    ),
    ("r09-0a-both", "0A", "membership", {}, {BIN: "b", CLI: "c"}, {}, []),
    ("r09-0a-miss-bin", "0A", "membership", {}, {CLI: "c"}, {}, [FAIL_BIN]),
    ("r09-0a-miss-cli", "0A", "membership", {}, {BIN: "b"}, {}, [FAIL_CLI]),
    (
        "r10-autodetect-third-holds",
        None,
        "auto",
        {PROC: "p0", MARKER: "m0"},
        {BIN: "b", CLI: "c"},
        {PROC: "p1", MARKER: "m1"},
        [R21_INTEGRATION],
    ),
    (
        "r10-autodetect-third-absent",
        None,
        "auto",
        {MARKER: "m0"},
        {},
        {MARKER: "m1"},
        [R21_0A, FAIL_BIN, FAIL_CLI],
    ),
]

# Row 7: original accepts cliXpy; fixed rejects it.
# Row 8: original accepts modified processXpy; fixed rejects both near-misses.
DIFFERENT = {
    "r07-integration-near-cli": {"original": [], "fixed": [FAIL_CLI]},
    "r08-integration-near-process": {"original": [], "fixed": [FAIL_PROC]},
}


def _git(repo: Path, env: dict, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "-c",
            "core.hooksPath=/dev/null",
            *args,
        ],
        check=check,
        env=env,
        capture_output=True,
        text=True,
    )


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _script(version: str, dest: Path) -> None:
    src = ORIGINAL_SCRIPT if version == "original" else FIXED_SCRIPT
    dest.write_text(src.read_text(encoding="utf-8"))
    dest.chmod(0o755)


def _build(tmp: Path, env: dict, base: dict, added: dict, modified: dict) -> str:
    repo = tmp / "repo"
    repo.mkdir()
    _git(repo, env, "init", "-b", "main")
    for rel, text in base.items():
        _write(repo, rel, text)
    if base:
        _git(repo, env, "add", "--", *base.keys())
    _git(repo, env, "commit", "--allow-empty", "-m", "base")
    fork = _git(repo, env, "rev-parse", "HEAD").stdout.strip()
    for rel, text in added.items():
        _write(repo, rel, text)
    for rel, text in modified.items():
        _write(repo, rel, text)
    if added or modified:
        paths = list(added) + list(modified)
        _git(repo, env, "add", "--", *paths)
        _git(repo, env, "commit", "-m", "case")
    return fork


def _interesting(stdout: str, gate: str) -> list[str]:
    lines = []
    for line in stdout.splitlines():
        if "S0-R2.5" in line or "S0-R2.2" in line:
            lines.append(line)
        elif gate == "auto" and "S0-R2.1" in line:
            lines.append(line)
    return lines


def _params():
    params = []
    for case_id, workstream, gate, base, added, modified, expect in CASES:
        for version in ("original", "fixed"):
            if case_id in DIFFERENT:
                version_expect = DIFFERENT[case_id][version]
            else:
                version_expect = expect
            params.append(
                pytest.param(
                    case_id,
                    version,
                    workstream,
                    gate,
                    base,
                    added,
                    modified,
                    version_expect,
                    id=f"{case_id}-{version}",
                )
            )
    return params


@pytest.mark.parametrize(
    "case_id,version,workstream,gate,base,added,modified,expect",
    _params(),
)
def test_membership_matrix(tmp_path, case_id, version, workstream, gate, base, added, modified, expect):
    if case_id in DIFFERENT:
        assert DIFFERENT[case_id]["original"] != DIFFERENT[case_id]["fixed"]

    home = tmp_path / "home"
    home.mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    fork = _build(tmp_path, env, base, added, modified)
    script = tmp_path / f"P-S0-02-{version}.sh"
    _script(version, script)
    run_env = {
        **env,
        "ACTL_REPO": str(tmp_path / "repo"),
        "ACTL_FORK_POINT": fork,
        "ACTL_P02_SELFTEST": "1",
    }
    if workstream is not None:
        run_env["ACTL_WORKSTREAM"] = workstream
    try:
        proc = subprocess.run(
            ["bash", str(script)],
            env=run_env,
            capture_output=True,
            text=True,
            timeout=60,
            cwd=tmp_path,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"{case_id}-{version} still running after 60s")
    got = _interesting(proc.stdout, gate)
    detail = f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert got == expect, detail
    failed = any(line.startswith("FAIL") for line in proc.stdout.splitlines())
    assert (proc.returncode != 0) == failed, f"exit status {proc.returncode} disagrees with the FAIL lines\n{detail}"


def test_fixed_script_has_no_pipe_to_grep_membership():
    text = FIXED_SCRIPT.read_text(encoding="utf-8")
    assert re.search(r"^\s*has_line\(\)", text, re.M), "has_line helper missing"
    bad = [ln for ln in text.splitlines() if re.search(r"printf\s+'%s\\n'.*\|\s*grep\s+-qx", ln)]
    assert bad == [], bad


def test_original_fixture_is_the_defective_version():
    text = ORIGINAL_SCRIPT.read_text(encoding="utf-8")
    assert not re.search(r"^\s*has_line\(\)", text, re.M)
    assert re.search(r"printf\s+'%s\\n'.*\|\s*grep\s+-qx", text)
