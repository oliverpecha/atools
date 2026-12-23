#!/usr/bin/env bash
# Standalone terminal launcher for interactive Live UAT (UAT_decompose_pre_merge_v2 — run OUTSIDE abash).
set -euo pipefail

SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
HARNESS_REPO="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
MAIN_REPO="/root/atools"
CAMPAIGN_NAME="UAT_decompose_pre_merge_v2"

CANDIDATE_MERGE=0
WORKTREE_DIR=""
RESUME_DIR=""
ONLY_ARG=""
CARRY_FORWARD=""
SKIP_PREFLIGHT=0
OUT_ROOT="/home/syncer/Sync/abash/uat_attestations"
RUN_SMOKE=0
SKIP_SMOKE=0
ALLOW_PARTIAL=0

usage() {
    echo "Usage: bash $0 [--candidate-merge | --worktree <dir>] [--resume <run_dir>] [--carry-forward <campaign.yaml>] [--only cli,delivery | --only core] [--skip-preflight] [--smoke | --skip-smoke] [--allow-partial] [--out-dir <dir>]"
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --candidate-merge) CANDIDATE_MERGE=1; shift ;;
        --worktree) WORKTREE_DIR="$(readlink -f "$2")"; shift 2 ;;
        --resume) RESUME_DIR="$(readlink -f "$2")"; shift 2 ;;
        --carry-forward|--campaign-file)
            if [[ $# -lt 2 || -z "${2:-}" || "${2:-}" == -* ]]; then
                echo "ERROR: $1 requires an explicit <campaign.yaml> file path." >&2
                exit 2
            fi
            CARRY_FORWARD="$(readlink -f "$2")"
            if [[ ! -f "$CARRY_FORWARD" ]]; then
                echo "ERROR: $1 file not found: $2" >&2
                exit 2
            fi
            shift 2
            ;;
        --only) ONLY_ARG="$2"; shift 2 ;;
        --only=*) ONLY_ARG="${1#*=}"; shift ;;
        --skip-preflight) SKIP_PREFLIGHT=1; shift ;;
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
    python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import uat_v2_catalogue as cat; cat.parse_only_selection(sys.argv[2])' \
        "$HARNESS_REPO/test/uat_attestations" "$ONLY_ARG"
fi

if [[ "$SKIP_SMOKE" == "1" ]]; then
    RUN_SMOKE=0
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

_CLEANED_UP=0
_cleanup() {
    local rc="${1:-$?}"
    if [[ "$_CLEANED_UP" == "1" ]]; then
        return 0
    fi
    _CLEANED_UP=1
    trap '' INT TERM
    set +e
    echo "=== [Cleanup] Restoring production arouter-fleet.service & host state ==="
    if [[ "$DROPIN_APPLIED" == "1" ]]; then
        rm -f "$DROPIN_FILE"
        [[ -f "$DROPIN_FILE" ]] && echo "[Cleanup][WARN] Failed to remove $DROPIN_FILE" >&2
        [[ "$CREATED_DROPIN_DIR" == "1" ]] && rmdir "$DROPIN_DIR" 2>/dev/null || true
        systemctl --user daemon-reload || echo "[Cleanup][WARN] daemon-reload failed" >&2
        if [[ "$FLEET_WAS_ACTIVE" == "1" ]]; then
            systemctl --user restart arouter-fleet.service || echo "[Cleanup][WARN] restart arouter-fleet.service failed" >&2
            sleep 2
            RESTORED_WD="$(systemctl --user show -p WorkingDirectory --value arouter-fleet.service 2>/dev/null || echo unknown)"
            echo "[Cleanup] Restored arouter-fleet.service -> ${RESTORED_WD}"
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
    return "$rc"
}
trap '_cleanup $?' EXIT

if [[ "$CANDIDATE_MERGE" == "1" ]]; then
    CAND_WT="/tmp/atools-candidate-attest"
    [[ -d "$CAND_WT" ]] && (git -C "$MAIN_REPO" worktree remove --force "$CAND_WT" 2>/dev/null || rm -rf "$CAND_WT")
    git -C "$MAIN_REPO" worktree add --detach "$CAND_WT" main
    for b in \
        wip/decompose-w1-sessions \
        wip/decompose-w2-fleet \
        wip/decompose-w3-router \
        wip/decompose-w4-shell \
        wip/decompose-w5-yellow \
        wip/decompose-w6-orange \
        wip/decompose-loc-hook \
        wip/uat-v1 \
        wip/arouter-universal-instructions \
        wip/flex-thinking-fix \
        wip/grok-cli-migration \
        wip/sessions-latency-cache; do
        if ! MERGE_OUT="$(git -C "$CAND_WT" merge --no-ff --no-edit "$b" 2>&1)"; then
            echo "ERROR: Merge failed on branch $b against $(git -C "$CAND_WT" rev-parse --short HEAD):" >&2
            echo "$MERGE_OUT" >&2
            exit 1
        fi
    done
    TARGET_WT="$CAND_WT"
    TARGET_REF="12-branch-candidate"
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
    RUN_DIR="$OUT_ROOT/$(date -u +%Y%m%dT%H%MZ)_${CAMPAIGN_NAME}_${TARGET_SHA}"
    mkdir -p "$RUN_DIR"
fi

if [[ -f "$AROUTER_CFG" ]]; then
    AROUTER_CFG_SNAP="$(mktemp /tmp/atools-attest-cfg.XXXXXX)"
    cp -p "$AROUTER_CFG" "$AROUTER_CFG_SNAP"
fi

# Opt-in Layer 2 Automated Live Pre-Flight Smoke (abench)
if [[ "$RUN_SMOKE" == "1" && ! -f "$RUN_DIR/preflight_smoke.json" ]]; then
    echo "=== [Layer 2 Pre-Flight] Running abench live multi-engine smoke ==="
    SMOKE_OUT="$RUN_DIR/smoke"
    mkdir -p "$SMOKE_OUT"
    SMOKE_RC=0
    ATOOLS_LIVE_REHEARSAL=1 bash "$HARNESS_REPO/test/uat_attestations/run_r46_abench_rehearsal.sh" \
        --repo-root "$TARGET_WT" \
        --out-dir "$SMOKE_OUT" || SMOKE_RC=$?
    LATEST_SMOKE_DIR="$(find "$SMOKE_OUT" -maxdepth 1 -mindepth 1 -type d | sort | tail -n 1 || true)"
    python3 -c 'import json, sys; from datetime import datetime, timezone; from pathlib import Path; Path(sys.argv[1]).write_text(json.dumps({"ts_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "pass": int(sys.argv[2]) == 0, "returncode": int(sys.argv[2]), "engines": "direct_openai_sse,litellm,arouter_goose,grok_cli", "smoke_run_dir": sys.argv[3] or "-"}, indent=2) + "\n", encoding="utf-8")' "$RUN_DIR/preflight_smoke.json" "$SMOKE_RC" "$LATEST_SMOKE_DIR"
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
echo "[TIP] Run candidate CLI from this shell via: export PATH=\"${TARGET_WT}/bin:\$PATH\""

PY_ARGS=(
    --run-dir "$RUN_DIR"
    --repo-root "$TARGET_WT"
    --campaign "$CAMPAIGN_NAME"
    --candidate-ref "$TARGET_REF"
    --candidate-sha "$TARGET_SHA"
    --owner "${USER:-root}"
)
[[ -n "$ONLY_ARG" ]] && PY_ARGS+=(--only "$ONLY_ARG")
[[ -n "$CARRY_FORWARD" ]] && PY_ARGS+=(--carry-forward "$CARRY_FORWARD")
[[ "$SKIP_PREFLIGHT" == "1" ]] && PY_ARGS+=(--skip-preflight)

RUN_ID="$(basename "$RUN_DIR")"

ATTEST_RC=0
# Let Python handle Ctrl+C cleanly (exiting 130) so log slicing, reconciliation, and cleanup always run
trap '' INT
python3 "$HARNESS_REPO/test/uat_attestations/attest_playbook.py" "${PY_ARGS[@]}" || ATTEST_RC=$?
trap - INT

[[ -f "$FLEET_LOG" ]] && tail -c +"$((FLEET_LOG_OFFSET + 1))" "$FLEET_LOG" > "$RUN_DIR/arouter-fleet.log" || true

RECON_ARGS=(
    "$RUN_DIR"
    --strict-live
    --ledger "$OUT_ROOT/persistent_history/rehearsals_ledger.jsonl"
    --profile "playbook-attest"
    --commit-sha "$TARGET_SHA"
    --candidate-ref "$TARGET_REF"
    --attest-owner "${USER:-root}"
    --compact-campaign "$RUN_ID"
)
if [[ "$CANDIDATE_MERGE" == "1" && "$ALLOW_PARTIAL" != "1" ]]; then
    RECON_ARGS+=(--require-full-suite)
    [[ "$RUN_SMOKE" == "1" ]] && RECON_ARGS+=(--require-smoke)
fi

RECON_RC=0
python3 "$HARNESS_REPO/test/uat_attestations/reconcile_rehearsal.py" "${RECON_ARGS[@]}" || RECON_RC=$?

_cleanup 0

echo ""
echo "=== Campaign outputs (3 files): ==="
echo "  1) $RUN_DIR/${RUN_ID}_REPORT.md"
echo "  2) $RUN_DIR/${RUN_ID}.yaml"
echo "  3) $HARNESS_REPO/docs/architecture/uat_attestations/UAT_SUPERVISOR_RUNBOOK.md"

if [[ "$ATTEST_RC" != "0" ]]; then
    exit "$ATTEST_RC"
fi
exit "$RECON_RC"
