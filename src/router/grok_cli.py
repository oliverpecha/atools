"""Grok CLI 2.0+ binary resolution, fast auth preflight, and model normalization.

Never falls back to legacy bare `agent` or `cursor-agent` binaries on PATH.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Dict, Mapping, Optional, Tuple

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

LEGACY_MODEL_MAP: Dict[str, str] = {
    "auto": "default",
    "cursor-grok-4.6-medium": "grok-4.7",
}

VALID_GROK_REASONING_EFFORTS: Tuple[str, ...] = (
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
)

_UNAUTH_MARKERS: Tuple[str, ...] = (
    "not logged in",
    "not authenticated",
    "not signed in",
    "please log in",
    "please sign in",
)


def grok_telegram_rules_path() -> Path:
    """Session rule appended via `grok --rules` (not the user prompt)."""
    return Path(__file__).resolve().parents[2] / "engines" / "grok.telegram.rules"


def load_grok_telegram_rules() -> str:
    """Text for `--rules`. Stays in the system prompt, out of session.sqlite user rows."""
    path = grok_telegram_rules_path()
    text = path.read_text(encoding="utf-8").strip()
    if ".tg_attach" not in text:
        raise RuntimeError(f"grok telegram rules missing .tg_attach contract: {path}")
    return text


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text or "")


def normalize_grok_model(model: str) -> str:
    raw = str(model or "").strip()
    if not raw:
        return "default"
    return LEGACY_MODEL_MAP.get(raw.lower(), raw)


def normalize_grok_reasoning_effort(effort: Optional[str]) -> Optional[str]:
    if not effort:
        return None
    val = str(effort).strip().lower()
    if val in VALID_GROK_REASONING_EFFORTS:
        return val
    return None


GROK_47_THINKING_LEVELS: Tuple[str, ...] = ("low", "medium", "high", "xhigh")
_GROK_47_MODEL_RE = re.compile(r"^grok-4\.7(?:-(?:low|medium|high|xhigh))?(-fast)?$", re.IGNORECASE)


def expand_grok_discovered_models(models: list[str]) -> list[str]:
    """Expand base grok-4.7 discovery entry with first-class backend suffixed handles."""
    expanded = set(models or [])
    if "grok-4.7" in expanded:
        for lvl in GROK_47_THINKING_LEVELS:
            expanded.add(f"grok-4.7-{lvl}")
            expanded.add(f"grok-4.7-{lvl}-fast")
    return sorted(expanded)


def rewrite_grok_model_for_thinking(model: str, effort: Optional[str]) -> str:
    """Rewrite grok-4.7* handles to grok-4.7-<effort>[-fast] when effort is supported."""
    raw = str(model or "").strip()
    eff = str(effort or "").strip().lower()
    if not raw or eff not in GROK_47_THINKING_LEVELS:
        return raw
    m = _GROK_47_MODEL_RE.match(raw)
    if not m:
        return raw
    is_fast = bool(m.group(1))
    return f"grok-4.7-{eff}{'-fast' if is_fast else ''}"


def load_effective_grok_env(
    env_file: Optional[Path] = None,
    base_env: Optional[Mapping[str, str]] = None,
) -> Dict[str, str]:
    """Return effective env merging /root/.env (ATOOLS_ENV_FILE) under os.environ."""
    src_env = dict(os.environ if base_env is None else base_env)
    ef = env_file or Path(src_env.get("ATOOLS_ENV_FILE", "/root/.env"))
    merged: Dict[str, str] = {}
    if ef.is_file():
        try:
            for raw_line in ef.read_text(encoding="utf-8", errors="replace").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[len("export "):].strip()
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and v:
                    merged[k] = v
        except OSError:
            pass
    merged.update(src_env)
    return merged


def _is_executable_file(path: Path) -> bool:
    try:
        return path.is_file() and os.access(str(path), os.X_OK)
    except OSError:
        return False


def resolve_grok_binary(
    preferred: Optional[str] = None,
    *,
    env: Optional[Mapping[str, str]] = None,
    which_fn: Callable[[str], Optional[str]] = shutil.which,
    home_dir: Optional[Path] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Resolve Grok CLI binary deterministically without legacy agent/cursor-agent fallbacks.

    Returns (binary_path, error_message). If an explicit override (preferred or
    ATOOLS_GROK_BIN) is set but missing/non-executable, fails immediately without
    falling through to ~/.grok/bin/agent-host or PATH.
    """
    env_map = os.environ if env is None else env
    explicit = str(preferred or env_map.get("ATOOLS_GROK_BIN") or "").strip()
    if explicit:
        exp_path = Path(explicit).expanduser()
        if os.sep in explicit or explicit.startswith("."):
            if _is_executable_file(exp_path):
                return str(exp_path), None
            return None, f"Explicit Grok CLI binary not found or not executable: {explicit}"
        found = which_fn(explicit)
        if found:
            return found, None
        return None, f"Explicit Grok CLI binary not found on PATH: {explicit}"

    grok_home_env = str(env_map.get("GROK_HOME") or "").strip()
    if grok_home_env:
        host_bin = Path(grok_home_env).expanduser() / "bin" / "agent-host"
    else:
        base_home = home_dir if home_dir is not None else Path(env_map.get("HOME", str(Path.home())))
        host_bin = base_home / ".grok" / "bin" / "agent-host"

    if _is_executable_file(host_bin):
        return str(host_bin), None

    found_grok = which_fn("grok")
    if found_grok:
        return found_grok, None

    return (
        None,
        "Grok CLI not found (checked ATOOLS_GROK_BIN, ~/.grok/bin/agent-host, and `grok` on PATH).",
    )


def check_grok_auth(
    binary: str,
    *,
    timeout: float = 2.0,
    env: Optional[Mapping[str, str]] = None,
    env_file: Optional[Path] = None,
    run_fn: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> Tuple[bool, str]:
    """Fast auth preflight handling Grok CLI's deceptive rc=0 on `Not logged in`."""
    eff_env = load_effective_grok_env(env_file=env_file, base_env=env)
    if eff_env.get("ATOOLS_SKIP_GROK_AUTH_PREFLIGHT") == "1":
        return True, "preflight skipped (ATOOLS_SKIP_GROK_AUTH_PREFLIGHT=1)"
    if eff_env.get("XAI_API_KEY"):
        return True, "authenticated via XAI_API_KEY"

    try:
        res = run_fn(
            [binary, "whoami"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=eff_env,
        )
    except subprocess.TimeoutExpired:
        return False, f"Grok CLI auth preflight timed out after {timeout:.1f}s (`{binary} whoami`)."
    except OSError as exc:
        return False, f"Failed to execute Grok CLI (`{binary}`): {exc}"

    combined = strip_ansi(f"{res.stdout or ''}\n{res.stderr or ''}").strip()
    low = combined.lower()
    if res.returncode != 0:
        detail = combined.splitlines()[0] if combined else f"rc={res.returncode}"
        return False, f"Grok CLI auth preflight failed ({detail}). Run `grok login --device-code` or set XAI_API_KEY."
    if not combined or any(marker in low for marker in _UNAUTH_MARKERS):
        detail = combined.splitlines()[0] if combined else "empty whoami output"
        return False, f"Grok CLI not authenticated ({detail}). Run `grok login --device-code` or set XAI_API_KEY."

    return True, combined.splitlines()[0]


def parse_grok_models_output(raw_stdout: str, raw_stderr: str = "") -> list[str]:
    """Parse `grok models` output; returns [] immediately if unauthenticated."""
    combined = strip_ansi(f"{raw_stdout or ''}\n{raw_stderr or ''}")
    low = combined.lower()
    if any(marker in low for marker in _UNAUTH_MARKERS):
        return []

    models: set[str] = set()
    for raw_line in strip_ansi(raw_stdout or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        line_low = line.lower()
        if line_low.startswith((
            "available",
            "default model:",
            "models",
            "tip:",
            "usage:",
            "you are ",
            "logged in",
            "signed in",
            "warning:",
            "note:",
        )):
            continue
        has_bullet = False
        if line[0] in ("*", "-", "•"):
            has_bullet = True
            line = line[1:].strip()
        if not line:
            continue
        parts = line.split()
        # Skip prose sentences when not bulleted (e.g. login banners ending in a period)
        if not has_bullet and len(parts) > 2 and line.endswith("."):
            continue
        token = parts[0].strip(",:")
        if re.match(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$", token):
            models.add(token)
    return sorted(models)
