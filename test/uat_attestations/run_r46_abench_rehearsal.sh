#!/usr/bin/env bash
# Rehearsal R46: Live multi-engine abench verification (4 adapters + auto-404 + auto-resume + archive).
# Gated behind ATOOLS_LIVE_REHEARSAL=1 so offline test discovery never triggers live LLM calls.
set -euo pipefail

SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
REPO_ROOT="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
OUT_DIR=""
LEDGER=""
PROFILE="r46"

usage() {
    echo "Usage: ATOOLS_LIVE_REHEARSAL=1 $0 [--repo-root <dir>] [--out-dir <dir>] [--ledger <path>] [--profile <name>]"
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
        --profile)
            PROFILE="$2"
            shift 2
            ;;
        --profile=*)
            PROFILE="${1#*=}"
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

if [[ "${ATOOLS_LIVE_REHEARSAL:-0}" != "1" ]]; then
    echo "SKIPPED: Live rehearsal R46 is gated behind ATOOLS_LIVE_REHEARSAL=1."
    usage
    exit 0
fi

export PATH="$REPO_ROOT/bin:$PATH"
export PYTHONPATH="$REPO_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
export ATOOLS_NOTIFY_DISABLE="${ATOOLS_NOTIFY_DISABLE:-1}"

CUR_REF="$(git -C "$REPO_ROOT" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "HEAD")"
if [[ -z "$OUT_DIR" ]]; then
    if [[ "$CUR_REF" != "main" || "$REPO_ROOT" != "/root/atools" ]]; then
        OUT_DIR="/tmp/atools-rehearsal-runs"
    else
        OUT_DIR="$REPO_ROOT/docs/architecture/uat_attestations/runs"
    fi
fi

# Host-state safety: snapshot & restore /root/.atools/arouter/config.json on EXIT
AROUTER_CFG="/root/.atools/arouter/config.json"
AROUTER_CFG_SNAP=""
if [[ -f "$AROUTER_CFG" ]]; then
    AROUTER_CFG_SNAP="$(mktemp /tmp/atools-r46-arouter-config.XXXXXX)"
    cp -p "$AROUTER_CFG" "$AROUTER_CFG_SNAP"
fi
_restore_r46_host_state() {
    if [[ -n "$AROUTER_CFG_SNAP" && -f "$AROUTER_CFG_SNAP" ]]; then
        cp -p "$AROUTER_CFG_SNAP" "$AROUTER_CFG"
        rm -f "$AROUTER_CFG_SNAP"
    fi
}
trap _restore_r46_host_state EXIT

REPO_DIR="$REPO_ROOT"
SUITE="$REPO_DIR/suites/rehearsal_r46_smoke.yaml"
STAGE_ROOT="/tmp/abench-rehearsal_r46_abench"
STAMP="$(date -u +%Y%m%dT%H%MZ)"
RUN_DIR="$OUT_DIR/${STAMP}_r46_abench_live"
if [[ -z "$LEDGER" ]]; then
    LEDGER="$OUT_DIR/persistent_history/rehearsals_ledger.jsonl"
fi
echo "=== [R46] REPO_ROOT=$REPO_ROOT abench=$(command -v abench) OUT_DIR=$OUT_DIR ATOOLS_NOTIFY_DISABLE=$ATOOLS_NOTIFY_DISABLE ==="

echo "=== [R46] Starting abench Multi-Engine Live Rehearsal (UTC: $(date -u +%Y-%m-%dT%H:%M:%SZ)) ==="
tmux kill-session -t abench-rehearsal_r46_abench 2>/dev/null || true
rm -rf "$STAGE_ROOT"
mkdir -p "$STAGE_ROOT/out" "$STAGE_ROOT/work" "$RUN_DIR"

echo "--- [R46.1] Validate manifest & artifact SHA-256 ---"
abench validate "$SUITE" | tee "$RUN_DIR/validate.log"

echo "--- [R46.2] Live probe --ping across all 4 engines + auto-404 ---"
abench probe "$SUITE" --ping | tee "$RUN_DIR/probe.log"

echo "--- [R46.3] Detached tmux queue run (zero orchestrator tokens) ---"
abench run "$SUITE" --detach | tee "$RUN_DIR/detach.log"

POLL_DONE=0
for tick in $(seq 1 90); do
    if ! tmux has-session -t abench-rehearsal_r46_abench 2>/dev/null; then
        echo "Detached tmux session finished after $((tick * 3))s."
        POLL_DONE=1
        break
    fi
    sleep 3
done
if [[ "$POLL_DONE" != "1" ]]; then
    echo "ERROR: R46 detached session timed out after 270s; stopping." >&2
    abench stop "$SUITE" || true
    exit 1
fi

echo "--- [R46.4] Post-run status ---"
abench status "$SUITE" | tee "$RUN_DIR/status.log"

echo "--- [R46.5] Verify instant auto-resume SKIP on already-PASS runs ---"
T0=$(date +%s)
abench run "$SUITE" --only r46_sse_lightning,r46_litellm_lightning,r46_goose_lightning,r46_cursor_readonly \
    | tee "$RUN_DIR/resume.log"
T1=$(date +%s)
RESUME_ELAPSED=$((T1 - T0))
echo "Auto-resume elapsed: ${RESUME_ELAPSED}s"

echo "--- [R46.6] Generate Markdown batch index ---"
abench index "$SUITE" --out "$RUN_DIR/r46_index.md" | tee "$RUN_DIR/index_cmd.log"

echo "--- [R46.7] Archive artifacts, verify invariants & write SHA256SUMS.txt ---"
cp -f "$STAGE_ROOT/work/state.txt" "$RUN_DIR/state.txt"
cp -f "$STAGE_ROOT/work/results.jsonl" "$RUN_DIR/results.jsonl"
cp -f "$STAGE_ROOT/work/queue.log" "$RUN_DIR/queue.log"
cp -f "$STAGE_ROOT/work/index_results.jsonl" "$RUN_DIR/index_results.jsonl"
mkdir -p "$RUN_DIR/reports"
cp -f "$STAGE_ROOT/out"/r46_*.md "$RUN_DIR/reports/"

python3 - "$RUN_DIR" "$RESUME_ELAPSED" <<'VERIFYEOF'
import json
import sys
from pathlib import Path

run_dir = Path(sys.argv[1])
resume_elapsed = int(sys.argv[2])

rows = [
    json.loads(ln)
    for ln in (run_dir / "index_results.jsonl").read_text(encoding="utf-8").splitlines()
    if ln.strip()
]
by_slug = {r["slug"]: r for r in rows}
expected_pass = [
    "r46_sse_lightning",
    "r46_litellm_lightning",
    "r46_goose_lightning",
    "r46_cursor_readonly",
]
failures = []
for slug in expected_pass:
    r = by_slug.get(slug)
    if not r or r.get("status") != "PASS":
        failures.append(f"{slug}: expected PASS, got {r.get('status') if r else 'MISSING'} ({r.get('reason') if r else ''})")

r404 = by_slug.get("r46_nim_auto404")
if not r404 or r404.get("status") != "404":
    failures.append(f"r46_nim_auto404: expected 404, got {r404.get('status') if r404 else 'MISSING'}")

resume_txt = (run_dir / "resume.log").read_text(encoding="utf-8")
if resume_txt.count("SKIP (already PASS)") != 4:
    failures.append(f"Expected 4 SKIP (already PASS) lines in resume.log, got {resume_txt.count('SKIP (already PASS)')}")
if resume_elapsed > 5:
    failures.append(f"Auto-resume took {resume_elapsed}s (>5s)")

# Verify token usage captured for direct_openai_sse, litellm, and cursor_cli
for slug in ("r46_sse_lightning", "r46_litellm_lightning", "r46_cursor_readonly"):
    r = by_slug.get(slug, {})
    if not r.get("prompt_tokens"):
        failures.append(f"{slug}: missing prompt_tokens in index summary")

# Secret hygiene check: ensure no nvapi-/AIza/sk- key leaked into archived text
for p in run_dir.rglob("*"):
    if p.is_file() and p.name != "SHA256SUMS.txt":
        blob = p.read_text(encoding="utf-8", errors="replace")
        for prefix in ("nvapi-", "AIzaSy", "sk-ant-", "sk-proj-"):
            if prefix in blob:
                failures.append(f"Potential secret leak ({prefix}) in {p.relative_to(run_dir)}")

report = {
    "rehearsal": "R46",
    "passed": len(failures) == 0,
    "pass": len(failures) == 0,
    "pass_count": sum(1 for s in expected_pass if by_slug.get(s, {}).get("status") == "PASS"),
    "auto_404_verified": bool(r404 and r404.get("status") == "404"),
    "resume_elapsed_sec": resume_elapsed,
    "token_usage": {
        slug: {
            "prompt_tokens": by_slug.get(slug, {}).get("prompt_tokens"),
            "completion_tokens": by_slug.get(slug, {}).get("completion_tokens"),
            "reasoning_tokens": by_slug.get(slug, {}).get("reasoning_tokens"),
        }
        for slug in expected_pass
    },
    "failures": failures,
}
(run_dir / "reconciliation_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
print(json.dumps(report, indent=2))
if failures:
    raise SystemExit(1)
VERIFYEOF

(cd "$RUN_DIR" && find . -maxdepth 3 -type f ! -name SHA256SUMS.txt | sort | sed 's|^\./||' | xargs sha256sum > SHA256SUMS.txt)
COMMIT_SHA="$(git -C "$REPO_ROOT" rev-parse --short HEAD 2>/dev/null || echo "unknown")"
python3 - "$REPO_ROOT/test/uat_attestations" "$LEDGER" "$COMMIT_SHA" "$PROFILE" "$RUN_DIR" <<'LEDGEREOF'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from reconcile_rehearsal import append_ledger
rec = append_ledger(
    Path(sys.argv[2]),
    commit_sha=sys.argv[3],
    profile=sys.argv[4],
    passed=True,
    artifact_dir=Path(sys.argv[5]),
)
print(f"Ledger appended: {rec}")
LEDGEREOF
echo "=== [R46] PASS — Archived & attested at: $RUN_DIR ==="
