"""WI-ACTL_S3-BLACKBOX: Q6 10-point arouter black-box ratchet (checks 1-9)."""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import stat
import subprocess
import time
from pathlib import Path

import pytest

from actl import cmd_dispatch_impl
from actl.session import start_session

_REAL_RUN = subprocess.run
REPO = Path(__file__).resolve().parents[2]
ACTL = REPO / "src" / "actl"
QCTL = REPO / "src" / "qctl"
BIN_AROUTER = REPO / "bin" / "arouter"
D61 = ("resolved_engine", "resolved_model", "resolved_family", "execution_class")
ENGINE_BANS = ("engines/goose.sh", "engines/grok.sh", "goose_systemd.sh", "goose_env.sh", "pod_fs.py")
PROVIDER_CLIS = ("goose", "grok", "claude", "codex", "aider", "vibe", "agent-host", "cursor-agent")
LIBEXEC_RE = re.compile(r"/usr/local/libexec/atools/|(?:arouter|asessions|afleet|abench|atools-tmux)-rs")
CONFIG_RE = re.compile(r"arouter/config\.json|arouter-config\.json")
INTERNAL_ROOTS = {"router", "fleet", "sessions", "bench"}
ENV_KEY_RE = re.compile(r"^(?:ATOOLS_GROK_[A-Z0-9_]*|GOOSE_[A-Z0-9_]*|CURSOR_[A-Z0-9_]*|ATOOLS_THINKING)$")
ENV_WRITE_RE = re.compile(
    r"(?:^|[\s;])(?:export\s+)?(?:ATOOLS_GROK_[A-Z0-9_]*|GOOSE_[A-Z0-9_]*|CURSOR_[A-Z0-9_]*|ATOOLS_THINKING)\s*="
)
PY_ENV_WRITE_RE = re.compile(
    r"""(?:os\.environ|env)\s*\[\s*['"](?:ATOOLS_GROK_[A-Z0-9_]*|GOOSE_[A-Z0-9_]*|CURSOR_[A-Z0-9_]*|ATOOLS_THINKING)['"]\s*\]\s*="""
    r"""|(?:os\.environ|env)\.setdefault\(\s*['"](?:ATOOLS_GROK_[A-Z0-9_]*|GOOSE_[A-Z0-9_]*|CURSOR_[A-Z0-9_]*|ATOOLS_THINKING)['"]"""
    r"""|(?:os\.environ|env)\.update\(\s*\{[^}]*['"](?:ATOOLS_GROK_[A-Z0-9_]*|GOOSE_[A-Z0-9_]*|CURSOR_[A-Z0-9_]*|ATOOLS_THINKING)['"]"""
)
SH_IMPORT_RE = re.compile(r"^\s*(?:from|import)\s+(router|fleet|sessions|bench)(?:\.|\s|$)")
ALLOWED_ACTL: set[tuple[str, tuple[str, ...]]] = set()
ALLOWED_QCTL = {
    ("src/qctl/scheduler/status.py", "from fleet.notify import send_telegram"),
    ("src/qctl/scheduler/import_gate.py", "from fleet.notify import send_telegram"),
    ("src/qctl/launchkit/common.sh", "from fleet.notify import send_telegram"),
}
SESSION_FLAGS = (
    "--label",
    "--role",
    "--timeout",
    "--detach",
    "--worktree-mode",
    "--sandbox-deny",
    "--sandbox-ro",
    "--sandbox-rw",
    "--profile-home",
)
SANDBOX_CONFIG_LINE = '"ATOOLS_CONFIG": "/var/lib/qctl-worker/.atools/arouter/config.json",'
FANOUT_FROZEN = (
    '    if [ "$RUNNER_ENGINE" = "grok" ]; then\n'
    "      env_vars+=(\n"
    '        "ATOOLS_THINKING=${RUNNER_THINKING:-medium}"\n'
    '        "ATOOLS_GROK_PERMISSION_MODE=$GROK_PERM_MODE"\n'
    "      )\n"
    "    fi"
)
SUBPROCESS_FUNCS = {"run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput"}
EXEC_FUNCS = {"execl", "execle", "execlp", "execlpe", "execv", "execve", "execvp", "execvpe", "popen"}


def _iter_src(*roots: Path):
    for root in roots:
        for path in sorted(root.rglob("*")):
            if path.is_file() and path.suffix in {".py", ".sh"}:
                yield path


def _rel(path: Path) -> str:
    return str(path.relative_to(REPO))


def _const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _argv0(node: ast.AST | None) -> str | None:
    text = _const_str(node)
    if text:
        return Path(text).name
    if isinstance(node, (ast.List, ast.Tuple)) and node.elts:
        text = _const_str(node.elts[0])
        if text:
            return Path(text).name
    return None


def _call_func_name(node: ast.Call) -> tuple[str | None, str | None]:
    func = node.func
    if isinstance(func, ast.Name):
        return None, func.id
    if isinstance(func, ast.Attribute):
        owner = func.value.id if isinstance(func.value, ast.Name) else None
        return owner, func.attr
    return None, None


def _py_internal_sites(path: Path) -> list[tuple[str, tuple[str, ...] | str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    rel = _rel(path)
    sites: list[tuple[str, tuple[str, ...] | str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in INTERNAL_ROOTS:
                    sites.append((rel, f"import {alias.name}"))
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            root = mod.split(".", 1)[0]
            if root in INTERNAL_ROOTS:
                names = tuple(alias.name for alias in node.names)
                sites.append((rel, names if mod == "router.process" else f"from {mod} import {', '.join(names)}"))
        elif isinstance(node, ast.Call):
            owner, name = _call_func_name(node)
            if name == "__import__" and node.args:
                arg = _const_str(node.args[0])
                if arg and arg.split(".", 1)[0] in INTERNAL_ROOTS:
                    sites.append((rel, f"__import__({arg!r})"))
            if owner is None and name == "__import__":
                pass
    return sites


def test_q6_1_shrinking_internal_import_allowlist() -> None:
    found_actl: set[tuple[str, tuple[str, ...]]] = set()
    found_qctl: set[tuple[str, str]] = set()
    extras: list[str] = []
    for path in _iter_src(ACTL, QCTL):
        rel = _rel(path)
        if path.suffix == ".py":
            for site_rel, payload in _py_internal_sites(path):
                if rel.startswith("src/actl/"):
                    if isinstance(payload, tuple) and (site_rel, payload) in ALLOWED_ACTL:
                        found_actl.add((site_rel, payload))
                    else:
                        extras.append(f"{site_rel}: {payload}")
                elif rel.startswith("src/qctl/"):
                    key = (site_rel, payload if isinstance(payload, str) else f"from router.process import {', '.join(payload)}")
                    if key in ALLOWED_QCTL:
                        found_qctl.add(key)
                    else:
                        extras.append(f"{site_rel}: {payload}")
        else:
            for raw in path.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not SH_IMPORT_RE.search(line) and "from fleet.notify import" not in line and "from router." not in line:
                    continue
                key = (rel, line)
                if rel.startswith("src/qctl/") and key in ALLOWED_QCTL:
                    found_qctl.add(key)
                else:
                    extras.append(f"{rel}: {line}")
    assert not extras, extras
    assert found_actl == ALLOWED_ACTL
    assert len(ALLOWED_ACTL) == 0
    assert found_qctl == ALLOWED_QCTL


def test_q6_2_hard_ban_engines_adapter_paths() -> None:
    hits = []
    for path in _iter_src(ACTL, QCTL):
        text = path.read_text(encoding="utf-8")
        for ban in ENGINE_BANS:
            if ban in text:
                hits.append(f"{_rel(path)}: {ban}")
    assert hits == []


def _py_provider_hits(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    hits: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        owner, name = _call_func_name(node)
        interesting = False
        if owner == "subprocess" and name in SUBPROCESS_FUNCS:
            interesting = True
        elif owner == "os" and name in EXEC_FUNCS:
            interesting = True
        elif owner == "shutil" and name == "which":
            interesting = True
        if not interesting or not node.args:
            continue
        argv0 = _argv0(node.args[0])
        if argv0 in PROVIDER_CLIS:
            hits.append(f"{name}:{argv0}")
    return hits


def _sh_provider_hits(text: str) -> list[str]:
    hits: list[str] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        first = stripped.split()[0]
        if first in {"export", "local", "readonly"} or "=" in first:
            continue
        for cli in PROVIDER_CLIS:
            if re.search(rf"""(?:^|[\s;|&/`]){re.escape(cli)}(?:\s|$|['"`])""", stripped):
                hits.append(f"{cli}:{stripped}")
    return hits


def test_q6_3_hard_ban_direct_provider_cli() -> None:
    hits = []
    for path in _iter_src(ACTL, QCTL):
        rel = _rel(path)
        if path.name.startswith("doctor"):
            continue
        if path.suffix == ".py":
            found = _py_provider_hits(path)
        else:
            found = _sh_provider_hits(path.read_text(encoding="utf-8"))
        if found:
            hits.append(f"{rel}: {found}")
    assert hits == []


def test_q6_4_hard_ban_libexec_and_rs_bypasses() -> None:
    hits = []
    for path in _iter_src(ACTL, QCTL):
        if LIBEXEC_RE.search(path.read_text(encoding="utf-8")):
            hits.append(_rel(path))
    assert hits == []


def test_q6_5_hard_ban_direct_arouter_config_reads() -> None:
    hits = []
    for path in _iter_src(ACTL, QCTL):
        rel = _rel(path)
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not CONFIG_RE.search(line):
                continue
            if rel == "src/qctl/scheduler/sandbox_exec.py" and line.strip() == SANDBOX_CONFIG_LINE:
                continue
            hits.append(f"{rel}:{i}:{line.strip()}")
    assert hits == []


def _ast_env_writes(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Subscript):
                    key = _const_str(target.slice)
                    if key and ENV_KEY_RE.fullmatch(key):
                        hits.append(f"{path.name}:{node.lineno}:{key}")
        elif isinstance(node, ast.Call):
            owner, name = _call_func_name(node)
            if name in {"setdefault", "update"} and node.args:
                key = _const_str(node.args[0])
                if key and ENV_KEY_RE.fullmatch(key):
                    hits.append(f"{path.name}:{node.lineno}:{key}")
                if name == "update" and isinstance(node.args[0], ast.Dict):
                    for k in node.args[0].keys:
                        key = _const_str(k)
                        if key and ENV_KEY_RE.fullmatch(key):
                            hits.append(f"{path.name}:{node.lineno}:{key}")
            if owner in {"os", "environ"}:
                pass
    return hits


def test_q6_6_hard_ban_engine_private_env_writes() -> None:
    actl_hits = []
    qctl_hits = []
    for path in _iter_src(ACTL):
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".py":
            actl_hits.extend(f"{_rel(path)}:{h}" for h in _ast_env_writes(path))
        for i, line in enumerate(text.splitlines(), 1):
            if ENV_WRITE_RE.search(line) or PY_ENV_WRITE_RE.search(line):
                actl_hits.append(f"{_rel(path)}:{i}:{line.strip()}")
    fanout = (QCTL / "launchkit" / "fanout.sh").read_text(encoding="utf-8")
    assert FANOUT_FROZEN in fanout
    for path in _iter_src(QCTL):
        rel = _rel(path)
        text = path.read_text(encoding="utf-8")
        frozen_lines = set()
        if rel == "src/qctl/launchkit/fanout.sh":
            frozen_lines = {ln.strip() for ln in FANOUT_FROZEN.splitlines()}
        for i, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if stripped in frozen_lines:
                continue
            if "ATOOLS_GROK_PERMISSION_MODE" in line and re.search(r"ATOOLS_GROK_PERMISSION_MODE:-", line):
                continue
            if ENV_WRITE_RE.search(line) or PY_ENV_WRITE_RE.search(line) or re.search(
                r'"(?:ATOOLS_GROK_|GOOSE_|CURSOR_|ATOOLS_THINKING)', line
            ):
                qctl_hits.append(f"{rel}:{i}:{stripped}")
    assert actl_hits == []
    assert qctl_hits == []


def _write_dummy(path: Path) -> None:
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def test_q6_7_default_omission_and_config_flip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    parser = argparse.ArgumentParser(prog="actl")
    sub = parser.add_subparsers(dest="cmd")
    cmd_dispatch_impl.register(sub)
    assert parser.parse_args(["dispatch-impl", "--sprint", "T"]).engine == ""

    seen: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        seen.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("shutil.which", lambda name: f"/fake/bin/{name}")
    monkeypatch.setattr("actl.session.subprocess.run", fake_run)
    start_session("impl-bb-001", tmp_path, "implement the feature", engine="")
    start_session("impl-bb-001", tmp_path, "implement the feature", engine="grok")
    assert "--engine" not in seen[0]
    assert "--engine" in seen[1] and seen[1][seen[1].index("--engine") + 1] == "grok"

    shim = tmp_path / "shim"
    shim.mkdir()
    dummy_grok = shim / "grok"
    dummy_goose = shim / "goose"
    _write_dummy(dummy_grok)
    _write_dummy(dummy_goose)
    empty_grok_home = tmp_path / "grok-home"
    empty_grok_home.mkdir()

    def resolved_engine(default_engine: str) -> str:
        cfg = tmp_path / f"{default_engine}.json"
        cfg.write_text(json.dumps({"default_engine": default_engine, "default_tier": "cheap"}), encoding="utf-8")
        sess = tmp_path / f"sess-{default_engine}"
        sess.mkdir()
        env = os.environ.copy()
        env["ATOOLS_CONFIG"] = str(cfg)
        env["ATOOLS_SESSION_DIR"] = str(sess)
        env["ATOOLS_LOG_DIR"] = str(sess)
        env["ATOOLS_NOTIFY_DISABLE"] = "1"
        env["ATOOLS_TEST_MODE"] = "1"
        env["ATOOLS_TEST_GOOSE_BIN"] = str(dummy_goose)
        env["ATOOLS_IN_SANDBOX_UNIT"] = "1"
        env["ATOOLS_WORKTREE_NO_SYSTEMD"] = "1"
        env["ATOOLS_GROK_BIN"] = str(dummy_grok)
        env["ATOOLS_SKIP_GROK_AUTH_PREFLIGHT"] = "1"
        env["GROK_HOME"] = str(empty_grok_home)
        env["PATH"] = f"{shim}:{env.get('PATH', '')}"
        env["PYTHONPATH"] = str(REPO / "src")
        env.pop("ATOOLS_USE_PY", None)
        label = f"bb-flip-{default_engine}"
        proc = _REAL_RUN(
            ["bash", str(BIN_AROUTER), "--tier", "cheap", "--label", label, "--timeout", "15s", "--worktree-mode", "noop"],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert (sess / f"{label}.exit").read_text(encoding="utf-8").strip() == "0"
        meta_path = sess / f"{label}.json"
        assert meta_path.is_file(), proc.stdout + proc.stderr
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        return str(meta.get("resolved_engine") or "")

    assert resolved_engine("goose") == "goose"
    assert resolved_engine("grok") == "grok"


def _help(use_py: bool) -> str:
    env = os.environ.copy()
    if use_py:
        env["ATOOLS_USE_PY"] = "1"
    else:
        env.pop("ATOOLS_USE_PY", None)
    proc = _REAL_RUN(["bash", str(BIN_AROUTER), "--help"], capture_output=True, text=True, env=env)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def test_q6_8_dual_mode_help_flag_parity() -> None:
    rust_help = _help(False)
    py_help = _help(True)
    for flag in SESSION_FLAGS:
        assert flag in rust_help, flag
        assert flag in py_help, flag


def test_start_session_passes_role_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        seen.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("shutil.which", lambda name: f"/fake/bin/{name}")
    monkeypatch.setattr("actl.session.subprocess.run", fake_run)

    impl = tmp_path / "implementer-001"
    impl.mkdir()
    start_session("impl-role-001", impl, "implement the feature", engine="")
    assert seen[0][seen[0].index("--label") + 1] == "impl-role-001"
    assert seen[0][seen[0].index("--label") + 2] == "--role"
    assert seen[0][seen[0].index("--role") + 1] == "implementer"

    cur = tmp_path / "curator-001"
    cur.mkdir()
    start_session("cur-role-001", cur, "curate the feature", engine="")
    assert seen[1][seen[1].index("--role") + 1] == "curator"

    start_session("impl-bb-unknown", tmp_path, "implement the feature", engine="")
    assert "--role" not in seen[2]

    help_proc = _REAL_RUN(["bash", str(BIN_AROUTER), "--help"], capture_output=True, text=True)
    assert help_proc.returncode == 0, help_proc.stderr
    assert "--role" in help_proc.stdout


def _clean_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = os.environ.copy()
    env["ATOOLS_SESSION_DIR"] = str(tmp_path)
    env["ATOOLS_LOG_DIR"] = str(tmp_path)
    env["ATOOLS_NOTIFY_DISABLE"] = "1"
    env["ATOOLS_TEST_MODE"] = "1"
    env["ATOOLS_TEST_GOOSE_BIN"] = "/bin/true"
    env["ATOOLS_IN_SANDBOX_UNIT"] = "1"
    env["ATOOLS_WORKTREE_NO_SYSTEMD"] = "1"
    env["PYTHONPATH"] = str(REPO / "src")
    env.update(extra)
    return env


def _assert_d61(path: Path) -> dict:
    meta = json.loads(path.read_text(encoding="utf-8"))
    for key in D61:
        assert meta.get(key), key
    assert ":" not in str(meta["resolved_family"])
    return meta


def _wait_exit(path: Path, timeout_s: float = 20.0) -> str:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
        time.sleep(0.1)
    raise AssertionError(f"missing exit file: {path}")


@pytest.mark.parametrize("use_py,detach", [(False, False), (False, True), (True, False), (True, True)])
def test_q6_9_dual_mode_dual_topology_d61(tmp_path: Path, use_py: bool, detach: bool) -> None:
    label = f"bb-{'py' if use_py else 'rs'}-{'d' if detach else 'fg'}-L1"
    extra = {"ATOOLS_USE_PY": "1"} if use_py else {}
    env = _clean_env(tmp_path, **extra)
    if not use_py:
        env.pop("ATOOLS_USE_PY", None)
    cmd = ["bash", str(BIN_AROUTER), "--engine", "goose", "--tier", "cheap", "--label", label, "--timeout", "30s", "--worktree-mode"]
    if detach:
        cmd.append("--detach")
    cmd.append("noop")
    proc = _REAL_RUN(cmd, cwd=str(tmp_path), env=env, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    meta_path = tmp_path / f"{label}.json"
    assert meta_path.is_file(), proc.stdout + proc.stderr
    _assert_d61(meta_path)
    run_sh = tmp_path / f"{label}.run.sh"
    saw_wt = False
    if detach:
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if run_sh.is_file() and "ATOOLS_WORKTREE_MODE=1" in run_sh.read_text(encoding="utf-8"):
                saw_wt = True
                break
            if (tmp_path / f"{label}.exit").is_file():
                break
            time.sleep(0.05)
        if run_sh.is_file():
            assert "ATOOLS_WORKTREE_MODE=1" in run_sh.read_text(encoding="utf-8")
        else:
            assert saw_wt or (tmp_path / f"{label}.exit").is_file()
    assert _wait_exit(tmp_path / f"{label}.exit") == "0"
    if detach:
        _REAL_RUN(["bash", str(BIN_AROUTER), "kill", label], env=env, capture_output=True, text=True)
