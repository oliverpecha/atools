"""Role -> arouter engine:tier routing (`qctl config`) and single-estate config projection."""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
from typing import Any, Dict, Tuple

from qctl.scheduler.core import QueueContext, atomic_write

DEFAULT_ROLES: Dict[str, str] = {
    "runner": "grok:smart",
    "verifier": "goose:balanced",
}
VALID_TIERS = ("cheap", "balanced", "smart", "auto")
ENGINE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


def parse_role_spec(spec: str) -> Tuple[str, str]:
    raw = str(spec or "").strip().lower()
    if ":" not in raw:
        raise ValueError(f"invalid role spec {spec!r} (expected <engine>:<tier>, e.g. grok:balanced or goose:smart)")
    eng, tier = raw.split(":", 1)
    if not ENGINE_RE.match(eng):
        raise ValueError(f"invalid engine {eng!r} in {spec!r}")
    if tier not in VALID_TIERS:
        raise ValueError(f"invalid tier {tier!r} in {spec!r} (expected one of: {', '.join(VALID_TIERS)})")
    return eng, tier


def effective_roles(limits: Dict[str, Any]) -> Dict[str, str]:
    raw = limits.get("roles") if isinstance(limits.get("roles"), dict) else {}
    out: Dict[str, str] = {}
    for role, default_spec in DEFAULT_ROLES.items():
        cand = str(raw.get(role) or default_spec).strip().lower()
        try:
            eng, tier = parse_role_spec(cand)
            out[role] = f"{eng}:{tier}"
        except ValueError:
            out[role] = default_spec
    return out


def role_env_defaults(limits: Dict[str, Any]) -> Dict[str, str]:
    raw = limits.get("roles") if isinstance(limits.get("roles"), dict) else None
    if not raw:
        return {}
    roles = effective_roles(limits)
    r_eng, r_tier = parse_role_spec(roles["runner"])
    v_eng, v_tier = parse_role_spec(roles["verifier"])
    return {
        "RUNNER_ENGINE": r_eng,
        "RUNNER_MODEL": r_tier,
        "VERIFIER_ENGINE": v_eng,
        "VERIFIER_MODEL": v_tier,
    }


SYNC_ENGINES = ("grok", "goose")
SYNC_TIERS = ("cheap", "balanced", "smart")
ROLES_CACHE_TTL_SEC = 300.0


def _arouter_bin_for(ctx: QueueContext) -> pathlib.Path:
    return ctx.code_root.parents[1] / "bin" / "arouter"


def _worker_cfg_target() -> pathlib.Path:
    from qctl.scheduler.sandbox_exec import _WORKER_ENV_STATIC
    return pathlib.Path(_WORKER_ENV_STATIC["ATOOLS_CONFIG"])


def _query_arouter_tier(arouter_bin: pathlib.Path, engine: str, tier: str, env_override: Dict[str, str] | None = None) -> str:
    if not arouter_bin.is_file():
        return ""
    env = dict(os.environ)
    env.pop("ATOOLS_CONFIG", None)
    env.pop("ATOOLS_ROUTER_CONFIG", None)
    if env_override:
        env.update(env_override)
    try:
        res = subprocess.run(
            [str(arouter_bin), "--engine", engine, "--show", tier, "--raw"],
            capture_output=True,
            text=True,
            timeout=5,
            env=env,
        )
        if res.returncode == 0:
            val = res.stdout.strip()
            if val and val != "auto":
                return val
    except Exception:
        pass
    return ""


def sync_arouter_tier_config(
    arouter_bin: pathlib.Path | None = None,
    dst_path: pathlib.Path | None = None,
    gid: int = 0,
    src_env: Dict[str, str] | None = None,
) -> bool:
    """Propagate active tier mappings via black-box arouter CLI (--show -> --set) into worker profile."""
    abin = arouter_bin or (pathlib.Path(__file__).resolve().parents[2] / "bin" / "arouter")
    if not abin.is_file():
        return False
    target = dst_path or _worker_cfg_target()
    target.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(target.parent, 0o755)
    wrote = False
    dst_env = {k: v for k, v in os.environ.items() if k not in ("ATOOLS_ROUTER_CONFIG",)}
    dst_env["ATOOLS_CONFIG"] = str(target)
    for eng in SYNC_ENGINES:
        for tier in SYNC_TIERS:
            model = _query_arouter_tier(abin, eng, tier, env_override=src_env)
            if not model:
                continue
            res = subprocess.run(
                [str(abin), "--engine", eng, "--set", tier, model],
                capture_output=True,
                text=True,
                timeout=5,
                env=dst_env,
            )
            if res.returncode == 0:
                wrote = True
    if target.is_file():
        os.chmod(target, 0o644)
        try:
            if os.geteuid() == 0:
                os.chown(target, 0, gid)
        except OSError:
            pass
    return wrote


def config_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="qctl config",
        description="Show or update qctl role -> arouter <engine>:<tier> routing (runner, verifier).",
    )
    p.add_argument("role", nargs="?", choices=("runner", "verifier"), help="Role to update (runner or verifier)")
    p.add_argument("spec", nargs="?", help="Target <engine>:<tier>, e.g. grok:balanced or goose:smart")
    p.add_argument("--show", action="store_true", help="Display current role bindings and resolved arouter models")
    return p


def resolve_roles_map(
    ctx: QueueContext,
    limits: Dict[str, Any],
    env_override: Dict[str, str] | None = None,
) -> Dict[str, str]:
    """Resolve active runner/verifier role specs via black-box arouter CLI."""
    abin = _arouter_bin_for(ctx)
    roles = effective_roles(limits)
    resolved: Dict[str, str] = {}
    for role in ("runner", "verifier"):
        eng, tier = parse_role_spec(roles[role])
        resolved[role] = _query_arouter_tier(abin, eng, tier, env_override=env_override) or "(auto)"
    return resolved


def cached_resolved_roles(
    ctx: QueueContext,
    limits: Dict[str, Any],
    *,   
    refresh: bool = False,
    ttl_sec: float = ROLES_CACHE_TTL_SEC,
) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Cross-process cached (roles, resolved_roles) stored under .state/ (zero idle outbox churn)."""
    import time
    roles = effective_roles(limits)
    cache_path = ctx.state_dir / "resolved_roles_cache.json"
    now = time.time()
    if not refresh and cache_path.is_file() and not cache_path.is_symlink():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if (
                isinstance(cached, dict)
                and cached.get("roles") == roles
                and isinstance(cached.get("resolved_roles"), dict)
                and (now - float(cached.get("checked_at") or 0.0)) < ttl_sec
            ):
                return roles, {k: str(v) for k, v in cached["resolved_roles"].items()}
        except Exception:
            pass
    resolved = resolve_roles_map(ctx, limits)
    try:
        ctx.state_dir.mkdir(parents=True, exist_ok=True)
        atomic_write(
            cache_path,
            json.dumps({"roles": roles, "resolved_roles": resolved, "checked_at": now}, sort_keys=True) + "\n",
            0o600,
        )
    except OSError:
        pass
    return roles, resolved


def cmd_config(ctx: QueueContext, ns: argparse.Namespace) -> int:
    abin = _arouter_bin_for(ctx)
    wtarget = _worker_cfg_target()
    if ns.role or ns.spec:
        if not ns.role or not ns.spec:
            print("Usage: qctl config [<runner|verifier> <engine>:<tier>]", file=sys.stderr)
            return 2
        if os.geteuid() != 0 and not os.environ.get("QCTL_ROOT"):
            print("ERROR: updating qctl role routing requires Owner (root): sudo qctl config "
                  f"{ns.role} {ns.spec}", file=sys.stderr)
            return 1
        try:
            eng, tier = parse_role_spec(ns.spec)
        except ValueError as exc:
            print(f"INVALID: {exc}", file=sys.stderr)
            return 2
        canonical = f"{eng}:{tier}"
        raw_limits: Dict[str, Any] = {}
        if ctx.limits_path.is_file():
            raw_limits = json.loads(ctx.limits_path.read_text(encoding="utf-8"))
        roles = effective_roles(raw_limits)
        roles[ns.role] = canonical
        raw_limits["roles"] = roles
        atomic_write(ctx.limits_path, json.dumps(raw_limits, indent=2, sort_keys=True) + "\n", 0o600)
        if not os.environ.get("QCTL_ROOT"):
            sync_arouter_tier_config(abin, wtarget)
        try:
            from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
            maybe_publish_status_snapshot(ctx, refresh_roles=True)
        except Exception:
            pass
        print(f"Updated qctl {ns.role} -> {canonical}")

    limits = ctx.load_limits()
    snap: Dict[str, Any] = {}
    if os.geteuid() != 0:
        try:
            from qctl.scheduler.outbox_telemetry import load_status_snapshot
            snap = load_status_snapshot(ctx) or {}
        except Exception:
            snap = {}
    if isinstance(snap.get("roles"), dict) and not isinstance(limits.get("roles"), dict):
        limits = dict(limits)
        limits["roles"] = dict(snap["roles"])
    roles = effective_roles(limits)
    snap_roles = snap.get("roles") if isinstance(snap.get("roles"), dict) else {}
    snap_resolved = snap.get("resolved_roles") if isinstance(snap.get("resolved_roles"), dict) else {}
    can_read_worker_cfg = os.access(wtarget, os.R_OK)
    use_worker_env = {"ATOOLS_CONFIG": str(wtarget)} if (os.geteuid() != 0 and can_read_worker_cfg) else None
    print("======================================================================")
    print("  QCTL ROLE -> AROUTER TIER ROUTING")
    print("======================================================================")
    for role in ("runner", "verifier"):
        spec = roles[role]
        eng, tier = parse_role_spec(spec)
        resolved = ""
        if os.geteuid() != 0 and not os.environ.get("QCTL_ROOT") and not can_read_worker_cfg:
            if snap_roles.get(role) == spec and snap_resolved.get(role):
                resolved = str(snap_resolved[role])
        if not resolved:
            resolved = _query_arouter_tier(abin, eng, tier, env_override=use_worker_env)
        if not resolved and snap_roles.get(role) == spec and snap_resolved.get(role):
            resolved = str(snap_resolved[role])
        resolved = resolved or "(auto)"
        print(f"  {role:<10} : {spec:<16} -> {resolved}")
    print("----------------------------------------------------------------------")
    print("  Change role tier : qctl config <runner|verifier> <engine>:<tier>")
    print("  Change tier model: arouter config  |  arouter [--engine <e>] --set <tier> <model>")
    print("======================================================================")
    return 0
