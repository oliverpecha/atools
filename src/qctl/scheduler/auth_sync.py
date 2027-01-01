"""Pre-wave Grok auth.json sync helper for isolated qctl workers."""
from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from typing import Dict, Optional

DEFAULT_WORKER_HOME = Path("/var/lib/qctl-worker")
GROK_AUTH_SRC = Path("/root/.grok/auth.json")
SYNC_AGENT_AUTH_BIN = Path("/root/atools/bin/atools-sync-agent-auth")


def sync_worker_grok_auth(
    worker_user: str = "qrunner",
    src: Path = GROK_AUTH_SRC,
    dst_home: Optional[Path] = None,
    sync_bin: Path = SYNC_AGENT_AUTH_BIN,
    extra_env: Optional[Dict[str, str]] = None,
) -> bool:
    """Sync /root/.grok/auth.json into the worker home when missing or changed.

    Never syncs to bot. Returns True if a sync ran, False if skipped/up-to-date.
    """
    if worker_user == "bot":
        raise ValueError("refusing to sync grok auth to bot user")
    if src.is_symlink() or not src.is_file() or not os.access(src, os.R_OK):
        return False
    target_home = dst_home if dst_home is not None else DEFAULT_WORKER_HOME
    dst = target_home / ".grok" / "auth.json"
    src_bytes = src.read_bytes()
    if not dst.is_symlink() and dst.is_file():
        try:
            if dst.stat().st_size == len(src_bytes):
                if hashlib.sha256(dst.read_bytes()).digest() == hashlib.sha256(src_bytes).digest():
                    return False
        except OSError:
            pass
    cmd = [
        str(sync_bin),
        "--user",
        worker_user,
        "--source",
        str(src),
        "--target-home",
        f"{worker_user}={target_home}",
    ]
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    res = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()
        raise RuntimeError(f"atools-sync-agent-auth failed ({res.returncode}): {detail}")
    return True
