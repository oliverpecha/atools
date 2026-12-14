#!/usr/bin/env bash
# Parameterized on-demand live rehearsal runner for L1/L2 Orchestration Rehearsals 1-9.
# Gated behind ATOOLS_LIVE_REHEARSAL=1 so offline test discovery never triggers live LLM calls.
set -euo pipefail

SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
REPO_ROOT="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
SCENARIO=""
PROFILE=""
OUT_DIR=""
LEDGER=""
TOPICS_REGISTRY=""
ALLOW_MANUAL_GATE="${ATOOLS_ALLOW_MANUAL_GATE:-0}"
BRANCH_REF=""
WORKTREE_DIR=""
LIVE_TELEGRAM=0
WINDOW_SEC=""
STOP_FILE=""
ATTEST_OWNER="${USER:-root}"

usage() {
    echo "Usage: ATOOLS_LIVE_REHEARSAL=1 $0 [--repo-root <dir> | --worktree <dir> | --branch <ref>] [--live-telegram] [--window-sec <N>] [--stop-file <path>] [--attest-owner <name>] [--profile smoke|full] [--out-dir <dir>] [--ledger <path>] [--topics-registry <path>] [--scenario 1..9|r46|all]"
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --repo-root)
            REPO_ROOT="$(readlink -f "$2")"
            shift 2
            ;;
        --repo-root=*)
            REPO_ROOT="$(readlink -f "${1#*=}")"
            shift
            ;;
        --profile)
            PROFILE="${2:-smoke}"
            shift 2
            ;;
        --profile=*)
            PROFILE="${1#*=}"
            shift
            ;;
        --out-dir)
            OUT_DIR="$2"
            shift 2
            ;;
        --out-dir=*)
            OUT_DIR="${1#*=}"
            shift
            ;;
        --ledger)
            LEDGER="$2"
            shift 2
            ;;
        --ledger=*)
            LEDGER="${1#*=}"
            shift
            ;;
        --topics-registry)
            TOPICS_REGISTRY="$2"
            shift 2
            ;;
        --topics-registry=*)
            TOPICS_REGISTRY="${1#*=}"
            shift
            ;;
        --scenario)
            SCENARIO="${2:-all}"
            shift 2
            ;;
        --scenario=*)
            SCENARIO="${1#*=}"
            shift
            ;;
        --branch)
            BRANCH_REF="$2"
            shift 2
            ;;
        --branch=*)
            BRANCH_REF="${1#*=}"
            shift
            ;;
        --worktree)
            WORKTREE_DIR="$(readlink -f "$2")"
            REPO_ROOT="$WORKTREE_DIR"
            shift 2
            ;;
        --worktree=*)
            WORKTREE_DIR="$(readlink -f "${1#*=}")"
            REPO_ROOT="$WORKTREE_DIR"
            shift
            ;;
        --live-telegram)
            LIVE_TELEGRAM=1
            shift
            ;;
        --window-sec)
            WINDOW_SEC="$2"
            shift 2
            ;;
        --window-sec=*)
            WINDOW_SEC="${1#*=}"
            shift
            ;;
        --stop-file)
            STOP_FILE="$2"
            shift 2
            ;;
        --stop-file=*)
            STOP_FILE="${1#*=}"
            shift
            ;;
        --attest-owner)
            ATTEST_OWNER="$2"
            shift 2
            ;;
        --attest-owner=*)
            ATTEST_OWNER="${1#*=}"
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Unknown argument: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

if [[ -z "$SCENARIO" && -z "$PROFILE" ]]; then
    SCENARIO="all"
fi

if [[ -n "$BRANCH_REF" && -n "$WORKTREE_DIR" ]]; then
    echo "ERROR: Specify either --branch or --worktree, not both." >&2
    exit 2
fi

if [[ "${ATOOLS_LIVE_REHEARSAL:-0}" != "1" ]]; then
    echo "SKIPPED: Live rehearsals are gated behind ATOOLS_LIVE_REHEARSAL=1."
    usage
    exit 0
fi

if [[ "$LIVE_TELEGRAM" == "1" ]]; then
    TG_RUNNER="$(dirname "$SCRIPT_PATH")/run_live_telegram_rehearsal.sh"
    TG_ARGS=(--attest-owner "$ATTEST_OWNER")
    [[ -n "$BRANCH_REF" ]] && TG_ARGS+=(--branch "$BRANCH_REF")
    [[ -n "$WORKTREE_DIR" ]] && TG_ARGS+=(--worktree "$WORKTREE_DIR")
    [[ -z "$BRANCH_REF" && -z "$WORKTREE_DIR" ]] && TG_ARGS+=(--worktree "$REPO_ROOT")
    [[ -n "$OUT_DIR" ]] && TG_ARGS+=(--out-dir "$OUT_DIR")
    [[ -n "$LEDGER" ]] && TG_ARGS+=(--ledger "$LEDGER")
    [[ -n "$TOPICS_REGISTRY" ]] && TG_ARGS+=(--topics-registry "$TOPICS_REGISTRY")
    [[ -n "$PROFILE" ]] && TG_ARGS+=(--profile "$PROFILE")
    [[ -n "$WINDOW_SEC" ]] && TG_ARGS+=(--window-sec "$WINDOW_SEC")
    [[ -n "$STOP_FILE" ]] && TG_ARGS+=(--stop-file "$STOP_FILE")
    exec bash "$TG_RUNNER" "${TG_ARGS[@]}"
fi

EPHEMERAL_BRANCH_WT=""
if [[ -n "$BRANCH_REF" ]]; then
    EPHEMERAL_BRANCH_WT="$(mktemp -d /tmp/atools-branch-wt.XXXXXX)"
    rmdir "$EPHEMERAL_BRANCH_WT"
    git -C "$REPO_ROOT" worktree add --detach "$EPHEMERAL_BRANCH_WT" "$BRANCH_REF"
    REPO_ROOT="$(readlink -f "$EPHEMERAL_BRANCH_WT")"
fi

# Isolate PATH and PYTHONPATH to the target repo/sandbox
export PATH="$REPO_ROOT/bin:$PATH"
export PYTHONPATH="$REPO_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

# Never leak host Telegram wiretap env into pytest runs
unset ATOOLS_TELEGRAM_AUDIT_LOG || true

# Default --out-dir to /tmp when targeting a non-main worktree
CUR_REF="$(git -C "$REPO_ROOT" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "HEAD")"
if [[ -z "$OUT_DIR" ]]; then
    if [[ "$CUR_REF" != "main" || "$REPO_ROOT" != "/root/atools" ]]; then
        OUT_DIR="/tmp/atools-rehearsal-runs"
    else
        OUT_DIR="$REPO_ROOT/docs/architecture/uat_attestations/runs"
    fi
fi
mkdir -p "$OUT_DIR"
if [[ -z "$LEDGER" ]]; then
    LEDGER="$OUT_DIR/persistent_history/rehearsals_ledger.jsonl"
fi

# Host-state safety: snapshot & restore /root/.atools/arouter/config.json on EXIT
AROUTER_CFG="/root/.atools/arouter/config.json"
AROUTER_CFG_SNAP=""
if [[ -f "$AROUTER_CFG" ]]; then
    AROUTER_CFG_SNAP="$(mktemp /tmp/atools-arouter-config.XXXXXX)"
    cp -p "$AROUTER_CFG" "$AROUTER_CFG_SNAP"
fi
_restore_host_state() {
    if [[ -n "$AROUTER_CFG_SNAP" && -f "$AROUTER_CFG_SNAP" ]]; then
        cp -p "$AROUTER_CFG_SNAP" "$AROUTER_CFG"
        rm -f "$AROUTER_CFG_SNAP"
    fi
    if [[ -n "${EPHEMERAL_BRANCH_WT:-}" && -d "$EPHEMERAL_BRANCH_WT" ]]; then
        git -C "$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)" worktree remove --force "$EPHEMERAL_BRANCH_WT" 2>/dev/null || rm -rf "$EPHEMERAL_BRANCH_WT"
    fi
}
trap _restore_host_state EXIT

run_scenario() {
    local num="$1"
    case "$num" in
        1)
            echo "[Rehearsal 1] Two-wave RateLimiter L1->L2 resume (rehearsal-pacer-L1 -> limiter-fix-L2)"
            env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q "$REPO_ROOT/test/router/test_rehearsal_contracts.py" -k "test_r1_r2"
            ;;
        2)
            echo "[Rehearsal 2] Warm pod workspace continuation on L2 resume (r1-parser-L2)"
            env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q "$REPO_ROOT/test/router/test_rehearsal_contracts.py" -k "test_r1_r2"
            ;;
        3)
            echo "[Rehearsal 3] Active label flock contention exit 73 & verifier fallback (r2-lock-L2)"
            env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q "$REPO_ROOT/test/router/test_rehearsal_contracts.py" -k "test_r3"
            ;;
        4)
            echo "[Rehearsal 4] Single-turn blocking L1 wait loop & parent_id provenance (r3-calc-L2)"
            env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q "$REPO_ROOT/test/router/test_rehearsal_contracts.py" -k "test_r4"
            ;;
        5)
            echo "[Rehearsal 5] 16k head+tail log windowing & multi-line DETAILS digest (r2-details-L2)"
            env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q "$REPO_ROOT/test/router/test_rehearsal_contracts.py" -k "test_r5_r6"
            ;;
        6)
            echo "[Rehearsal 6] 3-pod fan-out, exit 75 slot saturation & concatenated STATUS split"
            env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q "$REPO_ROOT/test/router/test_rehearsal_contracts.py" -k "test_r3 or test_r5_r6"
            ;;
        7)
            echo "[Rehearsal 7] Asymmetric wave selective warm resume & env var forwarding (s2-eval-L2)"
            env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q "$REPO_ROOT/test/router/test_rehearsal_contracts.py" -k "test_r7"
            ;;
        8)
            echo "[Rehearsal 8] Mid-flight host SHA-256 drift TOCTOU guard (s3-drift-L2)"
            env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q "$REPO_ROOT/test/router/test_rehearsal_contracts.py" -k "test_r8"
            ;;
        9)
            echo "[Rehearsal 9] 250KB log flood, python3 tee shim, secret scrubbing & setsid cgroup reap (s4-flood-L2)"
            env -u ATOOLS_TELEGRAM_AUDIT_LOG pytest -q "$REPO_ROOT/test/router/test_rehearsal_contracts.py" -k "test_r5_r6 or test_r9"
            ;;
        19|r19|R19)
            if [[ "$ALLOW_MANUAL_GATE" != "1" ]]; then
                echo "[Rehearsal R19] SKIPPED: tagged manual-gate; excluded from unattended runs (set ATOOLS_ALLOW_MANUAL_GATE=1 to opt in)."
                return 0
            fi
            echo "[Rehearsal R19] Manual-gate opt-in enabled; run interactively per E2E_REHEARSAL_PLAYBOOK.md."
            ;;
        46|r46|R46)
            echo "[Rehearsal R46] abench multi-engine live suite (SSE, LiteLLM, Goose, Cursor CLI, auto-404, resume)"
            ATOOLS_NOTIFY_DISABLE="${ATOOLS_NOTIFY_DISABLE:-1}" bash "$REPO_ROOT/test/uat_attestations/run_r46_abench_rehearsal.sh" \
                --repo-root "$REPO_ROOT" \
                --out-dir "$OUT_DIR" \
                --ledger "$LEDGER" \
                --profile "${PROFILE:-r46}"
            ;;
        *)
            echo "Invalid scenario: $num (expected 1..9, r19, r46, or all)" >&2
            exit 2
            ;;
    esac
}

if [[ -n "$PROFILE" ]]; then
    case "$PROFILE" in
        smoke)
            for s in 1 2 3 4 5 6 7 8 9 r46; do
                run_scenario "$s"
            done
            ;;
        full)
            for s in 1 2 3 4 5 6 7 8 9 r19 r46; do
                run_scenario "$s"
            done
            ;;
        *)
            echo "Invalid profile: $PROFILE (expected smoke or full)" >&2
            exit 2
            ;;
    esac
    echo "LIVE REHEARSAL RUN COMPLETE (profile=$PROFILE)"
elif [[ "$SCENARIO" == "all" ]]; then
    for s in 1 2 3 4 5 6 7 8 9; do
        run_scenario "$s"
    done
    echo "LIVE REHEARSAL RUN COMPLETE ($SCENARIO)"
else
    run_scenario "$SCENARIO"
    echo "LIVE REHEARSAL RUN COMPLETE ($SCENARIO)"
fi
