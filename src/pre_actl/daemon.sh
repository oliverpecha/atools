#!/usr/bin/env bash
# abash: detach id=qctl_daemon provider=gemini session=build_queue_v2 symbol=box
# abash-class: kit-write
# pre-actl (qctl) non-blocking polling loop (spawns wave child without blocking intake)
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
unset ATOOLS_ALLOW_PUSH ATOOLS_ALLOW_MAIN
CODE_ROOT="${QCTL_CODE_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
VAR_DIR="${QCTL_VAR_DIR:-/var/lib/pre-actl}"
SYNC_DIR="${QCTL_SYNC_DIR:-/home/syncer/Sync/pre-actl}"
SRC_ROOT="$(cd "$CODE_ROOT/.." && pwd)"
export PYTHONPATH="$SRC_ROOT${PYTHONPATH:+:$PYTHONPATH}" QCTL_CODE_ROOT="$CODE_ROOT" QCTL_VAR_DIR="$VAR_DIR" QCTL_SYNC_DIR="$SYNC_DIR"
mkdir -p "$VAR_DIR/.state" "$SYNC_DIR/inbox" "$SYNC_DIR/outbox/alerts"
DLOCK="$VAR_DIR/.state/daemon.flock"
exec 9>"$DLOCK"
flock -n 9 || { echo "[$(date -u +%FT%TZ)] qctl daemon already active ($DLOCK)"; exit 0; }
echo "$$" > "$VAR_DIR/.state/daemon.pid"
trap 'rm -f "$VAR_DIR/.state/daemon.pid"' EXIT INT TERM HUP
echo "[$(date -u +%FT%TZ)] qctl daemon started (pid=$$ code=$CODE_ROOT var=$VAR_DIR sync=$SYNC_DIR)"
while true; do
  python3 -u "$CODE_ROOT/scheduler.py" tick || echo "[$(date -u +%FT%TZ)] WARN: qctl tick returned non-zero"
  POLL=$(python3 -c 'import json,sys; print(max(5, int(json.load(open(sys.argv[1])).get("poll_interval_sec",15))))' "$VAR_DIR/limits.json" 2>/dev/null || echo 15)
  sleep "$POLL"
done
