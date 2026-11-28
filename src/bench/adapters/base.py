"""Abstract base adapter, safe in-memory credential loader, and shared helpers."""
from __future__ import annotations

import os
import signal
import subprocess
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Callable, FrozenSet, Iterable, Optional

from ..schema import AdapterResult, RunSpec, SuiteConfig

HeartbeatFn = Callable[[str, int, int, int], None]

_FALLBACK_NVIDIA_404: FrozenSet[str] = frozenset({
    "google/gemma-3-12b-it",
    "google/gemma-3-4b-it",
})


def get_nvidia_404_models() -> FrozenSet[str]:
    """Return known NVIDIA NIM catalog-drift models from router.model_resolver."""
    try:
        from router.model_resolver import _NVIDIA_ENDPOINT_404_MODELS  # type: ignore

        return frozenset(str(m).strip().lower() for m in _NVIDIA_ENDPOINT_404_MODELS)
    except Exception:
        return _FALLBACK_NVIDIA_404


def is_known_nvidia_404(model: str) -> bool:
    """Return True if model is a known NVIDIA NIM 404 endpoint."""
    m = (model or "").strip()
    if m.startswith("nvidia:"):
        bare = m.split(":", 1)[1].strip().lower()
    elif m.startswith("nvidia_nim/"):
        bare = m.split("/", 1)[1].strip().lower()
    else:
        return False
    return bare in get_nvidia_404_models()


def load_secret_from_env_or_dotenv(
    env_names: Iterable[str],
    dotenv_path: Optional[Path] = None,
) -> Optional[str]:
    """Load an API key in-memory without ever printing or logging its value."""
    names = list(env_names)
    for name in names:
        val = os.environ.get(name, "").strip()
        if val:
            return val
    dp = dotenv_path or Path(os.environ.get("ATOOLS_ENV_FILE", "/root/.env"))
    if dp.is_file():
        try:
            for raw in dp.read_text(encoding="utf-8", errors="replace").splitlines():
                s = raw.strip()
                if s.startswith("export "):
                    s = s[7:].lstrip()
                if "=" not in s or s.startswith("#"):
                    continue
                k, v = s.split("=", 1)
                if k.strip() in names:
                    v = v.strip()
                    if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                        v = v[1:-1]
                    if v:
                        return v
        except OSError:
            return None
    return None


def kill_process_group(proc: subprocess.Popen[Any]) -> None:
    """Best-effort termination of a subprocess and its entire process group."""
    if proc.poll() is not None:
        return
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
        try:
            proc.wait(timeout=3)
            return
        except subprocess.TimeoutExpired:
            os.killpg(pgid, signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=2)
    except Exception:
        pass


def capture_git_diff_stat(ws_dir: Path) -> str:
    """Return `git diff --stat` inside ws_dir if it is a git repo, else empty string."""
    if not (ws_dir / ".git").exists():
        return ""
    try:
        res = subprocess.run(
            ["git", "diff", "--stat"],
            cwd=str(ws_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            errors="replace",
            timeout=10,
            check=False,
        )
        return (res.stdout or "").strip()
    except Exception:
        return ""


class BaseAdapter(ABC):
    name: str = "base"

    @abstractmethod
    def run(
        self,
        suite: SuiteConfig,
        spec: RunSpec,
        staged_prompt: str,
        work_dir: Path,
        heartbeat: Optional[HeartbeatFn] = None,
    ) -> AdapterResult:
        """Execute a single benchmark run and return structured output + telemetry."""

    def preflight(self, spec: RunSpec) -> tuple[bool, str]:
        return True, "ok"
