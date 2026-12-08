#!/usr/bin/env bash
# Standalone terminal launcher for interactive Live UAT (Journeys 1-12) & release qualification (run OUTSIDE abash).
set -euo pipefail

SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
HARNESS_REPO="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
MAIN_REPO="/root/atools"

CANDIDATE_MERGE=0
WORKTREE_DIR=""
RESUME_DIR=""
ONLY_ARG=""
OUT_ROOT="/home/syncer/Sync/abash/rehearsals"
RUN_SMOKE=0
SKIP_SMOKE=0
ALLOW_PARTIAL=0

usage() {
    echo "Usage: bash $0 [--candidate-merge | --worktree <dir>] [--resume <run_dir>] [--only 1,3,5 | --only core] [--smoke | --skip-smoke] [--allow-partial] [--out-dir <dir>]"
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --candidate-merge) CANDIDATE_MERGE=1; shift ;;
        --worktree) WORKTREE_DIR="$(readlink -f "$2")"; shift 2 ;;
        --resume) RESUME_DIR="$(readlink -f "$2")"; shift 2 ;;
        --only) ONLY_ARG="$2"; shift 2 ;;
        --only=*) ONLY_ARG="${1#*=}"; shift ;;
        --smoke) RUN_SMOKE=1; shift ;;
        --skip-smoke) SKIP_SMOKE=1; shift ;;
        --allow-partial) ALLOW_PARTIAL=1; shift ;;
        --out-dir) OUT_ROOT="$2"; shift 2 ;;
        -h|--help)
            usage
            exit 0
            ;;
        *) echo "Unknown arg: $1" >&2; usage >&2; exit 2 ;;
    esac
done

if [[ -n "$WORKTREE_DIR" && "$CANDIDATE_MERGE" == "1" ]]; then
    echo "ERROR: Pass either --candidate-merge or --worktree, not both." >&2
    exit 2
fi

if [[ "$CANDIDATE_MERGE" == "1" && -n "$ONLY_ARG" && "$ALLOW_PARTIAL" != "1" ]]; then
    echo "ERROR: --candidate-merge requires the full UAT suite (pass --allow-partial to override for ad-hoc debugging)." >&2
    exit 2
fi

# Pre-validate --only grammar before touching worktrees or systemd
if [[ -n "$ONLY_ARG" ]]; then
    python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import attest_playbook as ap; ap.parse_only_selection(sys.argv[2])' \
        "$HARNESS_REPO/test/rehearsals" "$ONLY_ARG"
fi

if [[ "$CANDIDATE_MERGE" == "1" && "$SKIP_SMOKE" != "1" ]]; then
    RUN_SMOKE=1
fi

export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=${XDG_RUNTIME_DIR}/bus}"

CAND_WT=""
DROPIN_DIR="/root/.config/systemd/user/arouter-fleet.service.d"
DROPIN_FILE="${DROPIN_DIR}/99-atools-rehearsal-override.conf"
CREATED_DROPIN_DIR=0
DROPIN_APPLIED=0
FLEET_WAS_ACTIVE=0
AROUTER_CFG="/root/.atools/arouter/config.json"
AROUTER_CFG_SNAP=""

_cleanup() {
    local rc=$?
    set +e
    echo "=== [Cleanup] Restoring production arouter-fleet.service & host state ==="
    if [[ "$DROPIN_APPLIED" == "1" ]]; then
        rm -f "$DROPIN_FILE"
        [[ "$CREATED_DROPIN_DIR" == "1" ]] && rmdir "$DROPIN_DIR" 2>/dev/null || true
        systemctl --user daemon-reload
        if [[ "$FLEET_WAS_ACTIVE" == "1" ]]; then
            systemctl --user restart arouter-fleet.service
            sleep 2
            echo "[Cleanup] Restored arouter-fleet.service -> $(systemctl --user show -p WorkingDirectory --value arouter-fleet.service)"
        fi
    fi
    if [[ -n "$AROUTER_CFG_SNAP" && -f "$AROUTER_CFG_SNAP" ]]; then
        cp -p "$AROUTER_CFG_SNAP" "$AROUTER_CFG"
        rm -f "$AROUTER_CFG_SNAP"
    fi
    if [[ "$CANDIDATE_MERGE" == "1" && -n "$CAND_WT" && -d "$CAND_WT" ]]; then
        git -C "$MAIN_REPO" worktree remove --force "$CAND_WT" 2>/dev/null || rm -rf "$CAND_WT"
        echo "[Cleanup] Removed disposable candidate worktree $CAND_WT"
    fi
    exit "$rc"
}
trap _cleanup EXIT INT TERM

if [[ "$CANDIDATE_MERGE" == "1" ]]; then
    CAND_WT="/tmp/atools-candidate-attest"
    [[ -d "$CAND_WT" ]] && (git -C "$MAIN_REPO" worktree remove --force "$CAND_WT" 2>/dev/null || rm -rf "$CAND_WT")
    git -C "$MAIN_REPO" worktree add --detach "$CAND_WT" main
    for b in wip/decompose-w1-sessions wip/decompose-w2-fleet wip/decompose-w3-router wip/decompose-w4-shell wip/decompose-w5-yellow wip/decompose-w6-orange wip/decompose-loc-hook wip/uat-v1 wip/arouter-universal-instructions wip/flex-thinking-fix; do
        if ! MERGE_OUT="$(git -C "$CAND_WT" merge --no-ff --no-edit "$b" 2>&1)"; then
            echo "ERROR: Merge failed on branch $b against $(git -C "$CAND_WT" rev-parse --short HEAD):" >&2
            echo "$MERGE_OUT" >&2
            exit 1
        fi
    done
    TARGET_WT="$CAND_WT"
    TARGET_REF="10-branch-candidate"
elif [[ -n "$WORKTREE_DIR" ]]; then
    TARGET_WT="$WORKTREE_DIR"
    TARGET_REF="$(git -C "$TARGET_WT" rev-parse --abbrev-ref HEAD 2>/dev/null || echo detached)"
else
    TARGET_WT="$HARNESS_REPO"
    TARGET_REF="$(git -C "$TARGET_WT" rev-parse --abbrev-ref HEAD 2>/dev/null || echo HEAD)"
fi

TARGET_SHA="$(git -C "$TARGET_WT" rev-parse --short HEAD 2>/dev/null || echo unknown)"
if [[ -n "$RESUME_DIR" ]]; then
    RUN_DIR="$RESUME_DIR"
else
    mkdir -p "$OUT_ROOT"
    RUN_DIR="$OUT_ROOT/$(date -u +%Y%m%dT%H%MZ)_playbook_attest_${TARGET_SHA}"
    mkdir -p "$RUN_DIR"
fi

if [[ -f "$AROUTER_CFG" ]]; then
    AROUTER_CFG_SNAP="$(mktemp /tmp/atools-attest-cfg.XXXXXX)"
    cp -p "$AROUTER_CFG" "$AROUTER_CFG_SNAP"
fi

# Layer 2 Automated Live Pre-Flight Smoke (abench)
if [[ "$RUN_SMOKE" == "1" && ! -f "$RUN_DIR/preflight_smoke.json" ]]; then
    echo "=== [Layer 2 Pre-Flight] Running abench live multi-engine smoke ==="
    SMOKE_OUT="$RUN_DIR/smoke"
    mkdir -p "$SMOKE_OUT"
    SMOKE_RC=0
    ATOOLS_LIVE_REHEARSAL=1 bash "$HARNESS_REPO/test/rehearsals/run_r46_abench_rehearsal.sh" \
        --repo-root "$TARGET_WT" \
        --out-dir "$SMOKE_OUT" || SMOKE_RC=$?
    LATEST_SMOKE_DIR="$(find "$SMOKE_OUT" -maxdepth 1 -mindepth 1 -type d | sort | tail -n 1 || true)"
    python3 -c 'import json, sys; from datetime import datetime, timezone; from pathlib import Path; Path(sys.argv[1]).write_text(json.dumps({"ts_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "pass": int(sys.argv[2]) == 0, "returncode": int(sys.argv[2]), "engines": "direct_openai_sse,litellm,arouter_goose,cursor_cli", "smoke_run_dir": sys.argv[3] or "-"}, indent=2) + "\n", encoding="utf-8")' "$RUN_DIR/preflight_smoke.json" "$SMOKE_RC" "$LATEST_SMOKE_DIR"
    if [[ "$SMOKE_RC" != "0" ]]; then
        echo "ERROR: Layer 2 abench pre-flight smoke failed (rc=$SMOKE_RC). Aborting before Human UAT." >&2
        exit "$SMOKE_RC"
    fi
fi

systemctl --user is-active --quiet arouter-fleet.service && FLEET_WAS_ACTIVE=1

FLEET_LOG="/root/.atools/logs/arouter-fleet.log"
FLEET_LOG_OFFSET="$([[ -f "$FLEET_LOG" ]] && wc -c < "$FLEET_LOG" || echo 0)"
WIRE_PATH="$RUN_DIR/tg_wire.jsonl"
touch "$WIRE_PATH"

if [[ ! -d "$DROPIN_DIR" ]]; then
    mkdir -p "$DROPIN_DIR"
    CREATED_DROPIN_DIR=1
fi
printf '%s\n' \
    '[Service]' \
    "WorkingDirectory=${TARGET_WT}" \
    'Environment=PYTHONUNBUFFERED=1' \
    "Environment=PYTHONPATH=${TARGET_WT}/src" \
    "Environment=PATH=${TARGET_WT}/bin:/root/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" \
    "Environment=ATOOLS_TELEGRAM_AUDIT_LOG=${WIRE_PATH}" \
    > "$DROPIN_FILE"
DROPIN_APPLIED=1

systemctl --user daemon-reload
systemctl --user restart arouter-fleet.service
sleep 3
MAIN_PID="$(systemctl --user show -p MainPID --value arouter-fleet.service)"
echo "[OK] Candidate daemon active: PID=$MAIN_PID cwd=$(readlink -f "/proc/${MAIN_PID}/cwd") sha=$TARGET_SHA"
echo "[OK] Run folder: $RUN_DIR"

PY_ARGS=(--run-dir "$RUN_DIR" --repo-root "$TARGET_WT" --candidate-ref "$TARGET_REF" --candidate-sha "$TARGET_SHA" --owner "${USER:-root}")
[[ -n "$ONLY_ARG" ]] && PY_ARGS+=(--only "$ONLY_ARG")

ATTEST_RC=0
python3 "$HARNESS_REPO/test/rehearsals/attest_playbook.py" "${PY_ARGS[@]}" || ATTEST_RC=$?

[[ -f "$FLEET_LOG" ]] && tail -c +"$((FLEET_LOG_OFFSET + 1))" "$FLEET_LOG" > "$RUN_DIR/arouter-fleet.log" || true

RECON_ARGS=(
    "$RUN_DIR"
    --strict-live
    --ledger "$OUT_ROOT/rehearsals_ledger.jsonl"
    --profile "playbook-attest"
    --commit-sha "$TARGET_SHA"
    --candidate-ref "$TARGET_REF"
    --attest-owner "${USER:-root}"
)
if [[ "$CANDIDATE_MERGE" == "1" && "$ALLOW_PARTIAL" != "1" ]]; then
    RECON_ARGS+=(--require-full-suite)
    [[ "$SKIP_SMOKE" != "1" ]] && RECON_ARGS+=(--require-smoke)
fi

RECON_RC=0
python3 "$HARNESS_REPO/test/rehearsals/reconcile_rehearsal.py" "${RECON_ARGS[@]}" || RECON_RC=$?

echo "=== Send this single file back when ready: ==="
echo "  $RUN_DIR/PLAYBOOK_ATTESTATION_REPORT.md"

if [[ "$ATTEST_RC" != "0" ]]; then
    exit "$ATTEST_RC"
fi
exit "$RECON_RC"
