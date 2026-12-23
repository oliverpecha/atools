#!/usr/bin/env bash
# ==============================================================================
# ABASH - Host deployment drift checker & recovery (docs/guide/deploy_coupling.json)
# ==============================================================================

_abash_deploy_drift_lines() {
  local repo="${1:-${REPO_ROOT:-/root/atools}}"
  local manifest="${2:-$repo/docs/guide/deploy_coupling.json}"
  [ -f "$manifest" ] || return 0
  command -v python3 >/dev/null 2>&1 || return 0
  python3 - "$repo" "$manifest" << 'DRIFT_PY' 2>/dev/null || true
import hashlib, json, sys
from pathlib import Path

repo = Path(sys.argv[1])
manifest = Path(sys.argv[2])
try:
    data = json.loads(manifest.read_text(encoding="utf-8"))
except Exception:
    sys.exit(0)

def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()

for item in data.get("deployments", []):
    src = repo / str(item.get("source", ""))
    dst = Path(str(item.get("target", "")))
    cid = item.get("id", src.name)
    cmd = item.get("sync_cmd", f"cp {src} {dst}")
    if not src.is_file():
        continue
    if not dst.exists():
        print(f"[DRIFT] {cid}: {dst} missing -> {cmd}")
        continue
    try:
        if sha256(src) != sha256(dst):
            print(f"[DRIFT] {cid}: {item.get('source')} != {dst} -> {cmd}")
    except OSError:
        pass
DRIFT_PY
}

_abash_deploy_drift_banner() {
  local repo="${1:-${REPO_ROOT:-/root/atools}}"
  local lines
  lines="$(_abash_deploy_drift_lines "$repo")"
  if [ -n "$lines" ]; then
    printf '%s
' "" "=== Host Deploy Drift (docs/guide/deploy_coupling.json) ===" "$lines"
  fi
}

cmd_drift() {
  local repo="${REPO_ROOT:-/root/atools}"
  local manifest="$repo/docs/guide/deploy_coupling.json"
  local do_fix=0
  if [ "${1:-}" = "--fix" ]; then
    do_fix=1
  fi
  local lines
  lines="$(_abash_deploy_drift_lines "$repo" "$manifest")"
  if [ -z "$lines" ]; then
    echo "[OK] No host deployment drift detected."
    return 0
  fi
  printf '%s
' "$lines"
  if [ "$do_fix" -eq 0 ]; then
    echo "Run 'abash drift --fix' as root to sync drifted targets."
    return 1
  fi
  if [ "$(id -u)" -ne 0 ]; then
    echo "ERROR: 'abash drift --fix' must be run as root." >&2
    return 1
  fi
  while IFS= read -r line; do
    local cmd="${line#* -> }"
    [ -n "$cmd" ] || continue
    echo "+ $cmd"
    bash -c "$cmd"
  done <<< "$lines"
  echo "[OK] Host deployment drift synced."
}
