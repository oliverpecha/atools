"""actl doctor — environment baseline report."""
from __future__ import annotations

import getpass
import importlib.util
import json
import os
import re
import shutil
import subprocess
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

from actl.layout import Layout

REPO_ROOT = Path(__file__).resolve().parents[2]

ANCESTORS = ("5cb7f30", "759a0ca", "a9b3a4e", "4da9394")
ENGINE_CLIS = ("agent", "codex", "claude", "agy", "aider", "vibe")
SUITE_SCRIPTS = {
    "engines": "proof/run_suite_engines.sh",
    "session_persistence": "proof/run_suite_session_persistence.sh",
    "exit_code": "proof/run_suite_exit_code.sh",
}
SYNC_TARGETS = {
    "hooks/pre-commit": Path.home() / ".config/git/hooks/pre-commit",
    "rules/git-safety.md": Path.home() / ".cursor/rules/git-safety.md",
    ".cursor/skills/atools-repair/SKILL.md": Path.home() / ".cursor/skills/atools-repair/SKILL.md",
}


def _run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        **kwargs,
    )


def _first_line(s: str) -> str:
    return (s or "").splitlines()[0] if (s or "").strip() else ""


def _tail(text: str, n: int = 20, max_chars: int = 2000) -> str:
    lines = text.splitlines()
    out = "\n".join(lines[-n:])
    if len(out) > max_chars:
        out = out[-max_chars:]
    return out


def _parse_audit_counts(text: str) -> dict[str, int]:
    counts = {"pass": 0, "fail": 0, "skip": 0, "warn": 0}
    for key in counts:
        m = re.search(rf"\b{key}\b\s*[:=]\s*(\d+)", text, re.I)
        if m:
            counts[key] = int(m.group(1))
        else:
            m2 = re.search(rf"(\d+)\s+{key}", text, re.I)
            if m2:
                counts[key] = int(m2.group(1))
    return counts


def _submit_run(
    pool: ThreadPoolExecutor, cmd: list[str], **kwargs: Any
) -> Future[subprocess.CompletedProcess[str]]:
    return pool.submit(_run, cmd, **kwargs)


def _submit_probes(
    pool: ThreadPoolExecutor, effective_user: str
) -> dict[str, Any]:
    audit_script = REPO_ROOT / "audit" / "atools-compliance_audit.sh"
    ancestor_futs = {
        sha: _submit_run(
            pool,
            ["git", "-C", str(REPO_ROOT), "merge-base", "--is-ancestor", sha, "HEAD"],
        )
        for sha in ANCESTORS
    }
    version_futs = {
        "python3": _submit_run(pool, ["python3", "--version"]),
        "git": _submit_run(pool, ["git", "--version"]),
        "bash": _submit_run(pool, ["bash", "--version"]),
    }
    tmux_fut: Future[subprocess.CompletedProcess[str]] | None = None
    if shutil.which("tmux"):
        tmux_fut = _submit_run(pool, ["tmux", "-V"])
    linger_fut: Future[subprocess.CompletedProcess[str]] | None = None
    if shutil.which("loginctl"):
        linger_fut = _submit_run(
            pool, ["loginctl", "show-user", effective_user, "-p", "Linger"]
        )
    suite_futs: dict[str, Future[subprocess.CompletedProcess[str]]] = {}
    for key, rel in SUITE_SCRIPTS.items():
        script = REPO_ROOT / rel
        if script.is_file():
            suite_futs[key] = _submit_run(
                pool, ["bash", str(script)], cwd=str(REPO_ROOT), timeout=600
            )
    audit_cursor_fut: Future[subprocess.CompletedProcess[str]] | None = None
    audit_self_fut: Future[subprocess.CompletedProcess[str]] | None = None
    if audit_script.is_file():
        audit_cursor_fut = _submit_run(
            pool,
            ["bash", str(audit_script), "--cursor"],
            cwd=str(REPO_ROOT),
            timeout=600,
        )
        audit_self_fut = _submit_run(
            pool,
            ["bash", str(audit_script), "--self-test"],
            cwd=str(REPO_ROOT),
            timeout=600,
        )
    diff_futs: dict[str, Future[subprocess.CompletedProcess[str]]] = {}
    for rel, installed in SYNC_TARGETS.items():
        if installed.is_file():
            diff_futs[rel] = _submit_run(
                pool, ["diff", "-u", str(REPO_ROOT / rel), str(installed)]
            )
    return {
        "ancestor_futs": ancestor_futs,
        "version_futs": version_futs,
        "tmux_fut": tmux_fut,
        "linger_fut": linger_fut,
        "suite_futs": suite_futs,
        "audit_cursor_fut": audit_cursor_fut,
        "audit_self_fut": audit_self_fut,
        "diff_futs": diff_futs,
    }


def _assemble_probes(pending: dict[str, Any]) -> dict[str, Any]:
    """Fold futures back in ``ANCESTORS`` / ``SUITE_SCRIPTS`` / ``SYNC_TARGETS`` order."""
    ancestor_futs = pending["ancestor_futs"]
    version_futs = pending["version_futs"]
    ancestors = {
        sha: ancestor_futs[sha].result().returncode == 0 for sha in ANCESTORS
    }
    py = version_futs["python3"].result()
    tool_versions: dict[str, str | None] = {
        "python3": _first_line(py.stdout or py.stderr),
        "git": _first_line(version_futs["git"].result().stdout),
        "bash": _first_line(version_futs["bash"].result().stdout),
        "tmux": None,
    }
    tmux_fut = pending["tmux_fut"]
    if tmux_fut is not None:
        tv = _first_line(tmux_fut.result().stdout)
        tool_versions["tmux"] = tv if tv.startswith("tmux") else tv
    linger_fut = pending["linger_fut"]
    if linger_fut is not None:
        lr = linger_fut.result()
        linger_state = lr.stdout.strip() if lr.returncode == 0 else "unknown"
    else:
        linger_state = "unknown"

    suite_futs = pending["suite_futs"]
    suite_warnings: list[str] = []
    suites: dict[str, dict[str, Any]] = {}
    for key, rel in SUITE_SCRIPTS.items():
        fut = suite_futs.get(key)
        if fut is None:
            suites[key] = {"present": False, "exit_code": None, "tail": ""}
            if key == "exit_code":
                suite_warnings.append(f"suite script missing: {rel}")
        else:
            r = fut.result()
            suites[key] = {
                "present": True,
                "exit_code": r.returncode,
                "tail": _tail((r.stdout or "") + (r.stderr or "")),
            }

    audit_cursor_fut = pending["audit_cursor_fut"]
    audit_self_fut = pending["audit_self_fut"]
    if audit_cursor_fut is None or audit_self_fut is None:
        audit: dict[str, Any] = {
            "present": False,
            "exit_code": None,
            "pass": 0,
            "fail": 0,
            "skip": 0,
            "warn": 0,
            "self_test_exit_code": None,
            "tail": "",
        }
    else:
        r1 = audit_cursor_fut.result()
        r2 = audit_self_fut.result()
        text = (r1.stdout or "") + (r1.stderr or "")
        counts = _parse_audit_counts(text)
        audit = {
            "present": True,
            "exit_code": r1.returncode,
            "pass": counts["pass"],
            "fail": counts["fail"],
            "skip": counts["skip"],
            "warn": counts["warn"],
            "self_test_exit_code": r2.returncode,
            "tail": _tail(text),
        }

    diff_futs = pending["diff_futs"]
    sync_warnings: list[str] = []
    installed_sync_diffs: dict[str, str] = {}
    for rel in SYNC_TARGETS:
        fut = diff_futs.get(rel)
        if fut is None:
            installed_sync_diffs[rel] = "MISSING"
            sync_warnings.append(f"installed sync target missing: {rel}")
        else:
            r = fut.result()
            if r.returncode == 0:
                installed_sync_diffs[rel] = ""
            else:
                installed_sync_diffs[rel] = r.stdout or r.stderr or "DIFF"
                sync_warnings.append(f"installed sync target differs: {rel}")

    return {
        "ancestors": ancestors,
        "tool_versions": tool_versions,
        "linger_state": linger_state,
        "suites": suites,
        "suite_warnings": suite_warnings,
        "audit": audit,
        "installed_sync_diffs": installed_sync_diffs,
        "sync_warnings": sync_warnings,
    }


def _parallel_probes(effective_user: str) -> dict[str, Any]:
    """Run independent doctor subprocesses together and reassemble in stable order."""
    with ThreadPoolExecutor(max_workers=8) as pool:
        return _assemble_probes(_submit_probes(pool, effective_user))


def _router_has_read_exit_code() -> bool:
    process_py = REPO_ROOT / "src" / "router" / "process.py"
    process_pkg = REPO_ROOT / "src" / "router" / "process"
    if process_py.is_file():
        return "def read_exit_code" in process_py.read_text(encoding="utf-8")
    if process_pkg.is_dir():
        return any(
            "def read_exit_code" in p.read_text(encoding="utf-8")
            for p in sorted(process_pkg.glob("*.py"))
        )
    return False


def run_doctor(layout: Layout, refresh: bool = False) -> dict[str, Any]:
    warnings: list[str] = []
    proof_out = REPO_ROOT / "proof" / "out"
    proof_out_existed = proof_out.exists()
    existing_files: set[str] = set()
    snapshots: dict[str, bytes] = {}
    if proof_out_existed:
        existing_files = {p.name for p in proof_out.iterdir()}
        for p in proof_out.iterdir():
            if p.is_file() and not p.name.startswith("P-S0-"):
                try:
                    snapshots[p.name] = p.read_bytes()
                except OSError:
                    pass

    try:
        version = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
        try:
            ver_tuple = tuple(int(x) for x in re.findall(r"\d+", version)[:3])
            if ver_tuple < (0, 1, 4):
                warnings.append(f"VERSION {version} is below v0.1.4")
        except ValueError:
            pass

        head_sha = _run(["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"]).stdout.strip()
        git_status_porcelain = _run(
            ["git", "-C", str(REPO_ROOT), "status", "--porcelain"]
        ).stdout.rstrip("\n")
        git_dirty = bool(git_status_porcelain.strip())

        python_packages = {
            "pytest": importlib.util.find_spec("pytest") is not None,
            "jsonschema": importlib.util.find_spec("jsonschema") is not None,
        }
        engine_clis = {cli: bool(shutil.which(cli)) for cli in ENGINE_CLIS}
        timeout_available = bool(shutil.which("timeout") or Path("/usr/bin/timeout").is_file())
        effective_user = getpass.getuser()
        actl_root = str(layout.root)
        log_dir = os.environ.get("ATOOLS_LOG_DIR") or (
            "/root/.cursor/logs"
            if Path("/root/.cursor").exists()
            else str(Path.home() / ".cursor" / "logs")
        )
        metadata_dir = os.environ.get("ATOOLS_SESSION_DIR") or str(
            Path.home() / ".cursor" / "sessions"
        )

        probes = _parallel_probes(effective_user)
        ancestors = probes["ancestors"]
        tool_versions = probes["tool_versions"]
        linger_state = probes["linger_state"]

        router_has_read_exit_code = _router_has_read_exit_code()
        if not router_has_read_exit_code:
            warnings.append("router.process.read_exit_code is not present")
        warnings.extend(probes["suite_warnings"])

        suites = probes["suites"]
        audit = probes["audit"]
        installed_sync_diffs = probes["installed_sync_diffs"]
        warnings.extend(probes["sync_warnings"])

        report: dict[str, Any] = {
            "version": version,
            "head_sha": head_sha,
            "git_status_porcelain": git_status_porcelain,
            "git_dirty": git_dirty,
            "ancestors": ancestors,
            "tool_versions": tool_versions,
            "python_packages": python_packages,
            "engine_clis": engine_clis,
            "timeout_available": timeout_available,
            "effective_user": effective_user,
            "actl_root": actl_root,
            "log_dir": log_dir,
            "metadata_dir": metadata_dir,
            "linger_state": linger_state,
            "router_has_read_exit_code": router_has_read_exit_code,
            "suites": suites,
            "audit": audit,
            "installed_sync_diffs": installed_sync_diffs,
            "warnings": warnings,
        }

        should_write = (not layout.baseline_file.exists()) or refresh
        if should_write:
            layout.root.mkdir(parents=True, exist_ok=True)
            layout.baseline_file.write_text(
                json.dumps(report, indent=2) + "\n", encoding="utf-8"
            )

        return report
    finally:
        if not proof_out_existed:
            if proof_out.exists():
                shutil.rmtree(proof_out, ignore_errors=True)
        else:
            if proof_out.exists():
                for p in list(proof_out.iterdir()):
                    if p.name not in existing_files:
                        try:
                            if p.is_dir():
                                shutil.rmtree(p, ignore_errors=True)
                            else:
                                p.unlink()
                        except OSError:
                            pass
                for name, data in snapshots.items():
                    target = proof_out / name
                    try:
                        if target.read_bytes() != data:
                            target.write_bytes(data)
                    except OSError:
                        pass
