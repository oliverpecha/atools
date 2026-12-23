#!/usr/bin/env bash
# Pre-merge live Telegram wiretap rehearsal runner for arbitrary branches/worktrees.
# Applies a transient systemd user drop-in override to arouter-fleet.service pointing
# WorkingDirectory, PYTHONPATH, PATH, and ATOOLS_TELEGRAM_AUDIT_LOG at the candidate
# worktree, captures real Telegram interactions, reconciles 4 streams with --strict-live,
# and guarantees restoration of production arouter-fleet.service + config.json on EXIT.
set -euo pipefail

SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
HARNESS_REPO="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"

BRANCH_REF=""
WORKTREE_DIR=""
OUT_DIR=""
LEDGER=""
TOPICS_REGISTRY="/var/log/atools/sessions/arouter-fleet.topics.json"
PROFILE="live-telegram"
ATTEST_OWNER="${USER:-root}"
WINDOW_SEC="${ATOOLS_REHEARSAL_WINDOW_SEC:-}"
STOP_FILE="${ATOOLS_REHEARSAL_STOP_FILE:-}"
CANARIES=()

usage() {
    cat <<'USAGE'
Usage: ATOOLS_LIVE_REHEARSAL=1 run_live_telegram_rehearsal.sh [OPTIONS]
  --branch <ref>           Create ephemeral detached worktree from git ref/branch
  --worktree <dir>         Target an existing candidate worktree directory
  --out-dir <dir>          Artifact root (default: /tmp/atools-rehearsal-runs for non-main)
  --ledger <path>          Path to rehearsals_ledger.jsonl
  --topics-registry <path> Path to arouter-fleet.topics.json
  --profile <name>         Profile name recorded in report/ledger (default: live-telegram)
  --attest-owner <name>    Operator/owner recorded in attestation (default: $USER)
  --window-sec <N>         Capture window seconds in non-interactive mode (default: 180)
  --stop-file <path>       Touch this file to end capture window early
  --canary <secret>        Canary string that must not appear in artifacts (repeatable)
USAGE
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --branch) BRANCH_REF="$2"; shift 2 ;;
        --branch=*) BRANCH_REF="${1#*=}"; shift ;;
        --worktree|--repo-root) WORKTREE_DIR="$(readlink -f "$2")"; shift 2 ;;
        --worktree=*|--repo-root=*) WORKTREE_DIR="$(readlink -f "${1#*=}")"; shift ;;
        --out-dir) OUT_DIR="$2"; shift 2 ;;
        --out-dir=*) OUT_DIR="${1#*=}"; shift ;;
        --ledger) LEDGER="$2"; shift 2 ;;
        --ledger=*) LEDGER="${1#*=}"; shift ;;
        --topics-registry) TOPICS_REGISTRY="$2"; shift 2 ;;
        --topics-registry=*) TOPICS_REGISTRY="${1#*=}"; shift ;;
        --profile) PROFILE="$2"; shift 2 ;;
        --profile=*) PROFILE="${1#*=}"; shift ;;
        --attest-owner) ATTEST_OWNER="$2"; shift 2 ;;
        --attest-owner=*) ATTEST_OWNER="${1#*=}"; shift ;;
        --window-sec) WINDOW_SEC="$2"; shift 2 ;;
        --window-sec=*) WINDOW_SEC="${1#*=}"; shift ;;
        --stop-file) STOP_FILE="$2"; shift 2 ;;
        --stop-file=*) STOP_FILE="${1#*=}"; shift ;;
        --canary) CANARIES+=("$2"); shift 2 ;;
        --canary=*) CANARIES+=("${1#*=}"); shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
    esac
done

if [[ -n "$BRANCH_REF" && -n "$WORKTREE_DIR" ]]; then
    echo "ERROR: Specify either --branch or --worktree, not both." >&2
    exit 2
fi

if [[ "${ATOOLS_LIVE_REHEARSAL:-0}" != "1" ]]; then
    echo "SKIPPED: Live Telegram rehearsal is gated behind ATOOLS_LIVE_REHEARSAL=1."
    usage
    exit 0
fi

export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=${XDG_RUNTIME_DIR}/bus}"

# Cleanup state
EPHEMERAL_WT=""
DROPIN_DIR="/root/.config/systemd/user/arouter-fleet.service.d"
DROPIN_FILE="${DROPIN_DIR}/99-atools-rehearsal-override.conf"
CREATED_DROPIN_DIR=0
DROPIN_APPLIED=0
FLEET_WAS_ACTIVE=0
AROUTER_CFG="/root/.atools/arouter/config.json"
AROUTER_CFG_SNAP=""
ORIG_SYS_AUDIT_ENV=""
HAD_ORIG_SYS_AUDIT_ENV=0

_cleanup_live_telegram() {
    local rc=$?
    set +e
    echo "=== [Cleanup] Restoring production arouter-fleet.service & host state ==="
    if [[ "$DROPIN_APPLIED" == "1" ]]; then
        rm -f "$DROPIN_FILE"
        if [[ "$CREATED_DROPIN_DIR" == "1" ]]; then
            rmdir "$DROPIN_DIR" 2>/dev/null || true
        fi
        if [[ "$HAD_ORIG_SYS_AUDIT_ENV" == "1" ]]; then
            systemctl --user set-environment "ATOOLS_TELEGRAM_AUDIT_LOG=${ORIG_SYS_AUDIT_ENV}" 2>/dev/null || true
        else
            systemctl --user unset-environment ATOOLS_TELEGRAM_AUDIT_LOG 2>/dev/null || true
        fi
        systemctl --user daemon-reload
        if [[ "$FLEET_WAS_ACTIVE" == "1" ]]; then
            systemctl --user restart arouter-fleet.service
            sleep 2
            local restored_state restored_wd
            restored_state="$(systemctl --user is-active arouter-fleet.service || true)"
            restored_wd="$(systemctl --user show -p WorkingDirectory --value arouter-fleet.service || true)"
            echo "[Cleanup] arouter-fleet.service restored: state=${restored_state} WorkingDirectory=${restored_wd}"
        fi
    fi
    if [[ -n "$AROUTER_CFG_SNAP" && -f "$AROUTER_CFG_SNAP" ]]; then
        cp -p "$AROUTER_CFG_SNAP" "$AROUTER_CFG"
        rm -f "$AROUTER_CFG_SNAP"
        echo "[Cleanup] Restored $AROUTER_CFG"
    fi
    if [[ -n "$EPHEMERAL_WT" && -d "$EPHEMERAL_WT" ]]; then
        git -C "$HARNESS_REPO" worktree remove --force "$EPHEMERAL_WT" 2>/dev/null || rm -rf "$EPHEMERAL_WT"
        echo "[Cleanup] Removed ephemeral worktree $EPHEMERAL_WT"
    fi
    exit "$rc"
}
trap _cleanup_live_telegram EXIT INT TERM

# 1. Resolve candidate worktree
CANDIDATE_WT=""
CANDIDATE_REF=""
if [[ -n "$BRANCH_REF" ]]; then
    if ! git -C "$HARNESS_REPO" rev-parse --verify "${BRANCH_REF}^{commit}" >/dev/null 2>&1; then
        echo "ERROR: Git ref '$BRANCH_REF' not found in $HARNESS_REPO" >&2
        exit 1
    fi
    EPHEMERAL_WT="$(mktemp -d /tmp/atools-rehearsal-wt.XXXXXX)"
    rmdir "$EPHEMERAL_WT"
    git -C "$HARNESS_REPO" worktree add --detach "$EPHEMERAL_WT" "$BRANCH_REF"
    CANDIDATE_WT="$(readlink -f "$EPHEMERAL_WT")"
    CANDIDATE_REF="$BRANCH_REF"
elif [[ -n "$WORKTREE_DIR" ]]; then
    if [[ ! -d "$WORKTREE_DIR" || ! -d "$WORKTREE_DIR/src" ]]; then
        echo "ERROR: Invalid candidate worktree: $WORKTREE_DIR (missing src/)" >&2
        exit 1
    fi
    CANDIDATE_WT="$WORKTREE_DIR"
    CANDIDATE_REF="$(git -C "$CANDIDATE_WT" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "detached")"
else
    CANDIDATE_WT="$HARNESS_REPO"
    CANDIDATE_REF="$(git -C "$CANDIDATE_WT" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "HEAD")"
fi

CANDIDATE_SHA="$(git -C "$CANDIDATE_WT" rev-parse --short HEAD 2>/dev/null || echo "unknown")"
CANDIDATE_FULL_SHA="$(git -C "$CANDIDATE_WT" rev-parse HEAD 2>/dev/null || echo "unknown")"

# 2. Prepare artifact folder & ledger
if [[ -z "$OUT_DIR" ]]; then
    if [[ "$CANDIDATE_REF" != "main" || "$CANDIDATE_WT" != "/root/atools" ]]; then
        OUT_DIR="/tmp/atools-rehearsal-runs"
    else
        OUT_DIR="$HARNESS_REPO/docs/architecture/uat_attestations/runs"
    fi
fi
mkdir -p "$OUT_DIR"
STAMP="$(date -u +%Y%m%dT%H%MZ)"
RUN_DIR="$OUT_DIR/${STAMP}_live_telegram_${CANDIDATE_SHA}"
mkdir -p "$RUN_DIR"
if [[ -z "$LEDGER" ]]; then
    LEDGER="$OUT_DIR/persistent_history/rehearsals_ledger.jsonl"
fi

# Snapshot host config.json & current systemd env
if [[ -f "$AROUTER_CFG" ]]; then
    AROUTER_CFG_SNAP="$(mktemp /tmp/atools-tg-arouter-config.XXXXXX)"
    cp -p "$AROUTER_CFG" "$AROUTER_CFG_SNAP"
    cp -p "$AROUTER_CFG" "$RUN_DIR/config_snapshot.json"
fi

if systemctl --user is-active --quiet arouter-fleet.service; then
    FLEET_WAS_ACTIVE=1
fi
if systemctl --user show-environment 2>/dev/null | grep -q '^ATOOLS_TELEGRAM_AUDIT_LOG='; then
    HAD_ORIG_SYS_AUDIT_ENV=1
    ORIG_SYS_AUDIT_ENV="$(systemctl --user show-environment | sed -n 's/^ATOOLS_TELEGRAM_AUDIT_LOG=//p' | head -n 1)"
fi

FLEET_LOG="/root/.atools/logs/arouter-fleet.log"
FLEET_LOG_OFFSET=0
if [[ -f "$FLEET_LOG" ]]; then
    FLEET_LOG_OFFSET="$(wc -c < "$FLEET_LOG")"
fi

WIRE_PATH="$RUN_DIR/tg_wire.jsonl"
: > "$WIRE_PATH"

# 3. Apply transient systemd drop-in override targeting candidate worktree
if [[ ! -d "$DROPIN_DIR" ]]; then
    mkdir -p "$DROPIN_DIR"
    CREATED_DROPIN_DIR=1
fi

printf '%s\n' \
    '[Service]' \
    "WorkingDirectory=${CANDIDATE_WT}" \
    'Environment=PYTHONUNBUFFERED=1' \
    "Environment=PYTHONPATH=${CANDIDATE_WT}/src" \
    "Environment=PATH=${CANDIDATE_WT}/bin:/root/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" \
    "Environment=ATOOLS_TELEGRAM_AUDIT_LOG=${WIRE_PATH}" \
    > "$DROPIN_FILE"
DROPIN_APPLIED=1

systemctl --user unset-environment ATOOLS_TELEGRAM_AUDIT_LOG 2>/dev/null || true
systemctl --user daemon-reload
systemctl --user restart arouter-fleet.service
sleep 3

STATE="$(systemctl --user is-active arouter-fleet.service || true)"
MAIN_PID="$(systemctl --user show -p MainPID --value arouter-fleet.service || true)"
LIVE_WD="$(systemctl --user show -p WorkingDirectory --value arouter-fleet.service || true)"
PROC_CWD="$(readlink -f "/proc/${MAIN_PID}/cwd" 2>/dev/null || echo "unknown")"

echo "=== [Live Telegram Rehearsal] Candidate Daemon Active ==="
echo "  candidate_ref  : $CANDIDATE_REF"
echo "  candidate_sha  : $CANDIDATE_SHA ($CANDIDATE_FULL_SHA)"
echo "  candidate_wt   : $CANDIDATE_WT"
echo "  systemd_state  : $STATE (MainPID=$MAIN_PID)"
echo "  proc_cwd       : $PROC_CWD"
echo "  wiretap_log    : $WIRE_PATH"
echo "  artifact_dir   : $RUN_DIR"

if [[ "$STATE" != "active" || "$PROC_CWD" != "$CANDIDATE_WT" ]]; then
    echo "ERROR: Candidate daemon failed verification (state=$STATE, proc_cwd=$PROC_CWD, expected=$CANDIDATE_WT)" >&2
    exit 1
fi

# 4. Interactive or Timed User-in-the-Loop Capture Window
echo ""
echo "=== Perform Interactive Telegram Taps Now ==="
echo "  1. In #General: send /clear (verify pinned README / General cleanup)"
echo "  2. Tap new session picker (or send /sessions)"
echo "  3. Send a live message/reply inside a session topic"
echo "  4. Tap an inline button (e.g. star, let go, or log:)"
echo ""

if [[ -t 0 && -z "$WINDOW_SEC" && -z "$STOP_FILE" ]]; then
    read -r -p "Press ENTER once all Telegram taps have settled... " _
else
    WAIT_SEC="${WINDOW_SEC:-180}"
    STOP_MARKER="${STOP_FILE:-$RUN_DIR/STOP_CAPTURE}"
    rm -f "$STOP_MARKER"
    echo "[Non-interactive window] Listening for up to ${WAIT_SEC}s."
    echo "[Non-interactive window] Touch '${STOP_MARKER}' to end capture early."
    ELAPSED=0
    while [[ "$ELAPSED" -lt "$WAIT_SEC" ]]; do
        if [[ -f "$STOP_MARKER" ]]; then
            echo "[Window] Stop file detected at ${ELAPSED}s; finalizing capture."
            rm -f "$STOP_MARKER"
            break
        fi
        if (( ELAPSED > 0 && ELAPSED % 15 == 0 )); then
            CUR_LINES="$(wc -l < "$WIRE_PATH" 2>/dev/null || echo 0)"
            echo "[Window] ${ELAPSED}/${WAIT_SEC}s elapsed | wiretap events captured: ${CUR_LINES}"
        fi
        sleep 1
        ELAPSED=$((ELAPSED + 1))
    done
fi

# Brief settle for trailing Telegram callbacks
sleep 2

# 5. Slice daemon log & snapshot topics registry
if [[ -f "$FLEET_LOG" ]]; then
    tail -c +"$((FLEET_LOG_OFFSET + 1))" "$FLEET_LOG" > "$RUN_DIR/arouter-fleet.log" || true
fi
if [[ -f "$TOPICS_REGISTRY" ]]; then
    cp -p "$TOPICS_REGISTRY" "$RUN_DIR/topics.json"
fi

# Record candidate metadata
python3 - "$RUN_DIR/candidate_meta.json" "$CANDIDATE_REF" "$CANDIDATE_SHA" "$CANDIDATE_FULL_SHA" "$CANDIDATE_WT" "$ATTEST_OWNER" "$MAIN_PID" "$PROC_CWD" <<'METAEOF'
import json, sys
from datetime import datetime, timezone
from pathlib import Path

meta = {
    "date_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "candidate_ref": sys.argv[2],
    "candidate_sha": sys.argv[3],
    "candidate_full_sha": sys.argv[4],
    "candidate_worktree": sys.argv[5],
    "attest_owner": sys.argv[6],
    "daemon_pid": int(sys.argv[7]) if sys.argv[7].isdigit() else sys.argv[7],
    "daemon_proc_cwd": sys.argv[8],
}
Path(sys.argv[1]).write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
METAEOF

# 6. Run 4-stream reconciliation with --strict-live
RECON_ARGS=(
    "$RUN_DIR"
    "--strict-live"
    "--topics-registry" "$TOPICS_REGISTRY"
    "--ledger" "$LEDGER"
    "--profile" "$PROFILE"
    "--commit-sha" "$CANDIDATE_SHA"
    "--candidate-ref" "$CANDIDATE_REF"
    "--attest-owner" "$ATTEST_OWNER"
)
for c in "${CANARIES[@]}"; do
    RECON_ARGS+=("--canary" "$c")
done

echo "=== Running reconcile_rehearsal.py --strict-live ==="
python3 "$HARNESS_REPO/test/uat_attestations/reconcile_rehearsal.py" "${RECON_ARGS[@]}"
echo "=== [Live Telegram Rehearsal] PASS — Attested at $RUN_DIR ==="
