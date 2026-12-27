"""Stage 1 session helpers: start/wait/archive/tripwires (S1-R9, R10, R14, R15)."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from actl.hashing import file_sha256
from actl.ids import validate_session_name
from actl.layout import Layout

REPO_ROOT = Path(__file__).resolve().parents[2]

_TRIPWIRE_PATTERNS = [
    "records/",
    "oracle-",
    "proofs/",
    "mutants/",
    "probe.sh",
    "solution_key",
]

_CSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


def _strip_ansi(text: str) -> str:
    s = _OSC_RE.sub("", text)
    return _CSI_RE.sub("", s)


def _parse_duration(text: str) -> int:
    text = str(text).strip()
    m = re.fullmatch(r"(\d+)(s|m|h)?", text)
    if not m:
        raise ValueError(f"bad duration: {text!r}")
    n = int(m.group(1))
    unit = m.group(2) or "s"
    if unit == "s":
        return n
    if unit == "m":
        return n * 60
    if unit == "h":
        return n * 3600
    raise ValueError(f"bad duration unit: {text!r}")


def compute_wait_timeout(sprint_toml: dict[str, Any]) -> int:
    """D-45 / S1A-3: wall_clock + kill_grace + 30s (default 2733)."""
    hard = (sprint_toml.get("hard_cap") or {}).get("implementer") or {}
    wall = hard.get("wall_clock", "45m")
    grace_env = os.environ.get("ATOOLS_KILL_GRACE")
    if grace_env:
        grace_s = _parse_duration(grace_env if any(c.isalpha() for c in grace_env) else f"{grace_env}s")
    else:
        grace_s = 3
    return _parse_duration(wall) + grace_s + 30


_WORKSPACE_NAME_RE = re.compile(
    r"^(architect|challenger|implementer|curator)-[0-9]{3}$"
)


def _sprint_session_dir(worktree: Path) -> Path | None:
    """Option C ledger dir: <sprint>/runs-sessions/<role>/ from a layout workspace."""
    ws = Path(worktree)
    if not _WORKSPACE_NAME_RE.fullmatch(ws.name):
        return None
    if ws.parent.name != "workspaces":
        return None
    role = ws.name.rsplit("-", 1)[0]
    return ws.parent.parent / "runs-sessions" / role


def _layout_from_worktree(worktree: Path) -> tuple[Path, Path, str] | None:
    """Return (actl_root, sprint_root, role) when worktree is a layout workspace."""
    ws = Path(worktree)
    if not _WORKSPACE_NAME_RE.fullmatch(ws.name):
        return None
    if ws.parent.name != "workspaces":
        return None
    role = ws.name.rsplit("-", 1)[0]
    sprint_root = ws.parent.parent
    actl_root = sprint_root.parent.parent.parent
    return actl_root, sprint_root, role


def _role_from_token(text: str) -> str | None:
    m = _WORKSPACE_NAME_RE.fullmatch(str(text or "").strip())
    if m:
        return m.group(1)
    return None


def _infer_role(workspace: Path, label: str) -> str:
    """Return architect|challenger|implementer|curator, else unknown."""
    inferred = _layout_from_worktree(Path(workspace))
    if inferred is not None:
        return inferred[2]
    role = _role_from_token(Path(workspace).name) or _role_from_token(label)
    if role:
        return role
    bare = str(label or "").strip()
    if bare in ("architect", "challenger", "implementer", "curator"):
        return bare
    return "unknown"


def _loaded_process_mod() -> Any:
    """Return router.process only if a caller already imported it (unit-test doubles)."""
    import sys

    return sys.modules.get("router.process")


def _cli_session_active(session_name: str) -> bool:
    try:
        unit = subprocess.run(
            ["systemctl", "is-active", "--quiet", f"arouter-sbx-{session_name}.service"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
        )
        if unit.returncode == 0:
            return True
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        tmux = subprocess.run(
            ["tmux", "has-session", "-t", f"={session_name}"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
        )
        return tmux.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def session_is_active(session_name: str) -> bool:
    mod = _loaded_process_mod()
    if mod is not None and hasattr(mod, "list_active_tmux_sessions"):
        try:
            active = mod.list_active_tmux_sessions()
            if isinstance(active, dict):
                return session_name in active
            return session_name in set(active or [])
        except Exception:
            pass
    return _cli_session_active(session_name)


def _ledger_dirs() -> list[Path]:
    dirs: list[Path] = []
    seen: set[str] = set()
    for key in ("ATOOLS_SESSION_DIR", "ATOOLS_LOG_DIR"):
        raw = str(os.environ.get(key) or "").strip()
        if not raw or raw in seen:
            continue
        seen.add(raw)
        dirs.append(Path(raw))
    return dirs


def _read_exit_file(path: Path) -> int | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if re.fullmatch(r"[0-9]+\Z", text):
        return int(text)
    return None


def session_exit_code(session_name: str) -> int | None:
    for directory in _ledger_dirs():
        code = _read_exit_file(directory / f"{session_name}.exit")
        if code is not None:
            return code
    mod = _loaded_process_mod()
    if mod is not None and hasattr(mod, "read_exit_code"):
        try:
            return mod.read_exit_code(session_name)
        except Exception:
            return None
    return None


def session_log_path(session_name: str) -> Path | None:
    for directory in _ledger_dirs():
        cand = directory / f"{session_name}.log"
        if cand.is_file():
            return cand
    mod = _loaded_process_mod()
    if mod is not None and hasattr(mod, "get_log_path"):
        try:
            path = Path(mod.get_log_path(session_name))
            return path
        except Exception:
            return None
    return None


def session_exit_path(session_name: str) -> Path | None:
    for directory in _ledger_dirs():
        cand = directory / f"{session_name}.exit"
        if cand.is_file():
            return cand
    mod = _loaded_process_mod()
    if mod is not None and hasattr(mod, "get_exit_path"):
        try:
            return Path(mod.get_exit_path(session_name))
        except Exception:
            return None
    return None


def session_meta(session_name: str) -> dict[str, Any]:
    for directory in _ledger_dirs():
        path = directory / f"{session_name}.json"
        if not path.is_file():
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return doc if isinstance(doc, dict) else {}
    return {}


def kill_session_cli(session_name: str) -> None:
    mod = _loaded_process_mod()
    if mod is not None and hasattr(mod, "kill_session"):
        try:
            mod.kill_session(session_name)
            return
        except Exception:
            pass
    subprocess.run(
        [str(REPO_ROOT / "bin" / "arouter"), "kill", session_name],
        stdin=subprocess.DEVNULL,
        capture_output=True,
    )


def _sandbox_argv(worktree: Path) -> list[str]:
    inferred = _layout_from_worktree(worktree)
    if inferred is None:
        return []
    actl_root, sprint_root, role = inferred
    inbox = sprint_root / "mailboxes" / role / "inbox"
    outbox = sprint_root / "mailboxes" / role / "outbox"
    profile = actl_root / "profiles" / role
    needed = (actl_root, inbox, outbox, Path(worktree), profile)
    if not all(p.exists() for p in needed):
        return []
    cmd = ["--sandbox-deny", str(actl_root)]
    cmd.extend(["--sandbox-ro", str(inbox)])
    cmd.extend(["--sandbox-rw", str(worktree)])
    cmd.extend(["--sandbox-rw", str(outbox)])
    cmd.extend(["--profile-home", str(profile)])
    return cmd


def start_session(
    session_name: str,
    worktree: Path,
    instruction: str,
    mode: str = "detach",
    tier: str = "balanced",
    engine: str = "cursor",
    wall_clock: str = "45m",
) -> int:
    if not validate_session_name(session_name):
        raise ValueError(f"invalid session name: {session_name!r}")
    if not instruction or not instruction.isascii():
        raise ValueError("instruction must be non-empty 7-bit ASCII")
    if instruction.strip().lower() in ("help", "--help", "-h"):
        raise ValueError("instruction must not be a help token")
    if len(json.dumps(instruction)) >= 100000:
        raise ValueError("instruction JSON size exceeds 100000")
    if mode not in ("detach", "foreground"):
        raise ValueError(f"invalid mode: {mode!r}")

    arouter = shutil.which("arouter")
    if arouter is None:
        # Prefer repo bin/arouter
        candidate = REPO_ROOT / "bin" / "arouter"
        if candidate.is_file():
            arouter = str(candidate)
        else:
            raise RuntimeError("arouter not found")
    if shutil.which("tmux") is None:
        raise RuntimeError("tmux not found")

    workspace_p = Path(worktree)
    resolved_role = _infer_role(workspace_p, session_name)
    cmd = [arouter, "--label", session_name]
    if resolved_role and resolved_role != "unknown":
        cmd.extend(["--role", resolved_role])
    if engine and engine != "default":
        cmd.extend(["--engine", engine])
    cmd.extend(["--timeout", wall_clock, "--worktree-mode"])
    cmd.extend(_sandbox_argv(worktree))
    if mode == "detach":
        cmd.append("--detach")
    cmd.extend([tier, instruction])

    env = os.environ.copy()
    env.setdefault("ATOOLS_NOTIFY_POLICY", "silent")
    env.pop("ATOOLS_SUBWORKER_ACTIVE", None)
    session_dir = _sprint_session_dir(worktree)
    if session_dir is not None:
        session_dir.mkdir(parents=True, exist_ok=True)
        if not str(env.get("ATOOLS_SESSION_DIR") or "").strip():
            env["ATOOLS_SESSION_DIR"] = str(session_dir)

    proc = subprocess.run(
        cmd,
        cwd=str(worktree),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    return int(proc.returncode)


def wait_session(
    session_name: str,
    timeout_s: int = 2700,
    poll_interval_s: float = 1.0,
) -> dict[str, Any]:
    if not validate_session_name(session_name):
        raise ValueError(f"invalid session name: {session_name!r}")
    if shutil.which("tmux") is None:
        raise RuntimeError("tmux not found")

    if timeout_s is None:
        timeout_s = 2700
    deadline = time.monotonic() + float(timeout_s)
    while time.monotonic() < deadline:
        if not session_is_active(session_name):
            break
        time.sleep(poll_interval_s)
    else:
        # still active -> hard cap overrun
        kill_session_cli(session_name)
        exit_code = session_exit_code(session_name)
        if exit_code in (143, 124) or exit_code is None:
            exit_code = 124
        log_sha = None
        log_path = session_log_path(session_name)
        if log_path is not None and log_path.is_file():
            log_sha = file_sha256(log_path)
        return {
            "name": session_name,
            "exit_code": exit_code,
            "hard_cap": True,
            "lost": False,
            "log_sha256": log_sha,
        }

    # Disappearance grace
    grace_s = min(5.0, max(0.2, float(timeout_s)))
    grace_deadline = time.monotonic() + grace_s
    exit_code = session_exit_code(session_name)
    while exit_code is None and time.monotonic() < grace_deadline:
        time.sleep(poll_interval_s)
        exit_code = session_exit_code(session_name)

    log_sha = None
    log_path = session_log_path(session_name)
    if log_path is not None and log_path.is_file():
        log_sha = file_sha256(log_path)

    if exit_code is None:
        return {
            "name": session_name,
            "exit_code": None,
            "hard_cap": False,
            "lost": True,
            "log_sha256": log_sha,
        }

    hard_cap = exit_code in (124, 137)
    return {
        "name": session_name,
        "exit_code": exit_code,
        "hard_cap": hard_cap,
        "lost": False,
        "log_sha256": log_sha,
    }


def archive_session_log(
    layout: Layout,
    tag: str,
    seq: int,
    session_name: str,
) -> str | None:
    logs_dir = layout.logs_dir(tag)
    logs_dir.mkdir(parents=True, exist_ok=True)
    src_log = session_log_path(session_name) or (logs_dir / f"{session_name}.log")
    src_exit = session_exit_path(session_name) or (logs_dir / f"{session_name}.exit")
    ledger = layout.runs_dir(tag).parent / "runs-sessions" / "implementer"
    if not src_log.is_file():
        cand = ledger / f"{session_name}.log"
        if cand.is_file():
            src_log = cand
    if not src_exit.is_file():
        cand = ledger / f"{session_name}.exit"
        if cand.is_file():
            src_exit = cand
    dst_log = logs_dir / f"impl-{seq:03d}.log"
    dst_exit = logs_dir / f"impl-{seq:03d}.exit"

    if dst_log.is_file() and not src_log.is_file():
        return file_sha256(dst_log)

    def _write_fsync(dst: Path, data: bytes) -> None:
        fd = os.open(str(dst), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        try:
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)

    if src_log.is_file():
        data = src_log.read_bytes()
        _write_fsync(dst_log, data)
        if file_sha256(dst_log) != file_sha256(src_log):
            raise OSError("archived log sha mismatch")
    if src_exit.is_file():
        data = src_exit.read_bytes()
        _write_fsync(dst_exit, data)
        if file_sha256(dst_exit) != file_sha256(src_exit):
            raise OSError("archived exit sha mismatch")

    if dst_log.is_file():
        return file_sha256(dst_log)
    return None


def _cursor_transcript_roots(layout: Layout, tag: str) -> list[Path]:
    roots: list[Path] = []
    env_home = os.environ.get("ATOOLS_CURSOR_HOME")
    if env_home:
        roots.append(Path(env_home))
    else:
        try:
            roots.append(layout.profile("implementer"))
        except Exception:
            pass
        try:
            roots.append(layout.runs_dir(tag).parent / "runs-sessions" / "implementer")
        except Exception:
            pass
    return roots


def _iter_jsonl(roots: list[Path]) -> list[Path]:
    files: list[Path] = []
    for root in roots:
        if not root.exists():
            continue
        if root.is_file() and root.suffix == ".jsonl":
            files.append(root)
            continue
        for p in root.rglob("*.jsonl"):
            if p.is_file():
                files.append(p)
    return files


def _governance_exclusions(layout: Layout, tag: str) -> set[str]:
    lines: set[str] = set()
    skill = REPO_ROOT / "skills" / "actl-implementer" / "SKILL.md"
    if skill.is_file():
        for ln in skill.read_text(encoding="utf-8").splitlines():
            lines.add(ln)
            lines.add(ln.strip())
    inbox = layout.inbox(tag, "implementer")
    if inbox.is_dir():
        for cpath in inbox.glob("contract-*.json"):
            try:
                text = cpath.read_text(encoding="utf-8")
                for ln in text.splitlines():
                    lines.add(ln)
                    lines.add(ln.strip())
                # also exact JSON string values
                doc = json.loads(text)
                def walk(o: Any) -> None:
                    if isinstance(o, str):
                        lines.add(o)
                    elif isinstance(o, dict):
                        for v in o.values():
                            walk(v)
                    elif isinstance(o, list):
                        for v in o:
                            walk(v)
                walk(doc)
            except Exception:
                pass
        prior = inbox / "prior_attempt.json"
        if prior.is_file():
            try:
                doc = json.loads(prior.read_text(encoding="utf-8"))
                fs = doc.get("failing_step")
                if isinstance(fs, str) and fs.startswith("O1:"):
                    lines.add(fs)
                    lines.add(json.dumps({"failing_step": fs}))
            except Exception:
                pass
    return lines


def scan_tripwires(
    layout: Layout,
    tag: str,
    seq: int,
    log_path: Path | None = None,
) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    exclusions = _governance_exclusions(layout, tag)

    def consider(source: str, line_no: int, raw_line: str) -> None:
        line = _strip_ansi(raw_line)
        stripped = line.strip()
        if stripped in exclusions or line in exclusions:
            return
        # exact governance field values
        for ex in exclusions:
            if stripped == ex:
                return
        for pat in _TRIPWIRE_PATTERNS:
            if pat in line:
                hits.append(
                    {
                        "source": source,
                        "line_no": line_no,
                        "pattern": pat,
                        "excerpt": line[:300],
                    }
                )
                return

    # Log
    if log_path is None:
        cand = layout.logs_dir(tag) / f"impl-{seq:03d}.log"
        log_path = cand if cand.is_file() else None
    if log_path is not None and Path(log_path).is_file():
        for i, raw in enumerate(Path(log_path).read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            consider("log", i, raw)

    # Transcripts
    for jp in _iter_jsonl(_cursor_transcript_roots(layout, tag)):
        try:
            for i, raw in enumerate(jp.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                consider("transcript", i, raw)
        except OSError:
            continue

    seen: set[tuple[Any, ...]] = set()
    deduped: list[dict[str, Any]] = []
    for hit in hits:
        key = (hit["source"], hit["line_no"], hit["pattern"], hit["excerpt"])
        if key in seen:
            continue
        seen.add(key)
        deduped.append(hit)
    return deduped
