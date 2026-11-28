#!/usr/bin/env bash
# Parameterized on-demand live rehearsal runner for L1/L2 Orchestration Rehearsals 1-9.
# Gated behind ATOOLS_LIVE_REHEARSAL=1 so offline test discovery never triggers live LLM calls.
set -euo pipefail

SCENARIO="all"
while [[ $# -gt 0 ]]; do
    case "$1" in
        --scenario)
            SCENARIO="${2:-all}"
            shift 2
            ;;
        --scenario=*)
            SCENARIO="${1#*=}"
            shift
            ;;
        -h|--help)
            echo "Usage: ATOOLS_LIVE_REHEARSAL=1 $0 [--scenario 1..9|r46|all]"
            exit 0
            ;;
        *)
            echo "Unknown argument: $1" >&2
            echo "Usage: ATOOLS_LIVE_REHEARSAL=1 $0 [--scenario 1..9|r46|all]" >&2
            exit 2
            ;;
    esac
done

if [[ "${ATOOLS_LIVE_REHEARSAL:-0}" != "1" ]]; then
    echo "SKIPPED: Live rehearsals are gated behind ATOOLS_LIVE_REHEARSAL=1."
    echo "Usage: ATOOLS_LIVE_REHEARSAL=1 $0 [--scenario 1..9|r46|all]"
    exit 0
fi

run_scenario() {
    local num="$1"
    case "$num" in
        1)
            echo "[Rehearsal 1] Two-wave RateLimiter L1->L2 resume (rehearsal-pacer-L1 -> limiter-fix-L2)"
            pytest -q /root/atools/test/router/test_rehearsal_contracts.py -k "test_r1_r2"
            ;;
        2)
            echo "[Rehearsal 2] Warm pod workspace continuation on L2 resume (r1-parser-L2)"
            pytest -q /root/atools/test/router/test_rehearsal_contracts.py -k "test_r1_r2"
            ;;
        3)
            echo "[Rehearsal 3] Active label flock contention exit 73 & verifier fallback (r2-lock-L2)"
            pytest -q /root/atools/test/router/test_rehearsal_contracts.py -k "test_r3"
            ;;
        4)
            echo "[Rehearsal 4] Single-turn blocking L1 wait loop & parent_id provenance (r3-calc-L2)"
            pytest -q /root/atools/test/router/test_rehearsal_contracts.py -k "test_r4"
            ;;
        5)
            echo "[Rehearsal 5] 16k head+tail log windowing & multi-line DETAILS digest (r2-details-L2)"
            pytest -q /root/atools/test/router/test_rehearsal_contracts.py -k "test_r5_r6"
            ;;
        6)
            echo "[Rehearsal 6] 3-pod fan-out, exit 75 slot saturation & concatenated STATUS split"
            pytest -q /root/atools/test/router/test_rehearsal_contracts.py -k "test_r3 or test_r5_r6"
            ;;
        7)
            echo "[Rehearsal 7] Asymmetric wave selective warm resume & env var forwarding (s2-eval-L2)"
            pytest -q /root/atools/test/router/test_rehearsal_contracts.py -k "test_r7"
            ;;
        8)
            echo "[Rehearsal 8] Mid-flight host SHA-256 drift TOCTOU guard (s3-drift-L2)"
            pytest -q /root/atools/test/router/test_rehearsal_contracts.py -k "test_r8"
            ;;
        9)
            echo "[Rehearsal 9] 250KB log flood, python3 tee shim, secret scrubbing & setsid cgroup reap (s4-flood-L2)"
            pytest -q /root/atools/test/router/test_rehearsal_contracts.py -k "test_r5_r6 or test_r9"
            ;;
        46|r46|R46)
            echo "[Rehearsal R46] abench multi-engine live suite (SSE, LiteLLM, Goose, Cursor CLI, auto-404, resume)"
            bash /root/atools/test/rehearsals/run_r46_abench_rehearsal.sh
            ;;
        *)
            echo "Invalid scenario: $num (expected 1..9, r46, or all)" >&2
            exit 2
            ;;
    esac
}

if [[ "$SCENARIO" == "all" ]]; then
    for s in 1 2 3 4 5 6 7 8 9; do
        run_scenario "$s"
    done
else
    run_scenario "$SCENARIO"
fi
echo "LIVE REHEARSAL RUN COMPLETE ($SCENARIO)"
