#!/usr/bin/env bash
# ==============================================================================
# ABASH - Execution daemon and queue manager for code snippets
# ==============================================================================

# Directory configuration (supports hermetic test overrides).
if [ -n "${ABASH_RUNTIME_DIR:-}" ]; then
  ABASH_DIR="$ABASH_RUNTIME_DIR"
elif [ "${EUID:-$(id -u)}" -eq 0 ]; then
  ABASH_DIR="/var/log/abash"
else
  ABASH_DIR="$HOME/.abash"
fi

SYNC_DIR="${ABASH_SYNC_DIR:-/home/syncer/Sync}"
RUN_DIR="${ABASH_RUN_DIR:-$SYNC_DIR/abash/run}"
FLUSH_DIR="${ABASH_FLUSH_DIR:-$SYNC_DIR/abash/flushed}"
SCRIPT_OUTPUT_DIR="${ABASH_SCRIPT_OUTPUT_DIR:-$SYNC_DIR/abash/output}"
SCRIPT_ARCHIVE_DIR="$SCRIPT_OUTPUT_DIR/archived"

LOG_INDEX="$ABASH_DIR/history.log"
OUTPUT_DIR="$ABASH_DIR/outputs"
DETACHED_DIR="$ABASH_DIR/detached"
TMUX_SOCKET="${ABASH_TMUX_SOCKET:-abash}"
if [ -n "${ABASH_EXTRA_TMUX_SOCKETS+x}" ]; then
  EXTRA_TMUX_SOCKETS="$ABASH_EXTRA_TMUX_SOCKETS"
elif [ -n "${ABASH_RUNTIME_DIR:-}" ]; then
  EXTRA_TMUX_SOCKETS=""
else
  EXTRA_TMUX_SOCKETS="ps52"
fi
STATE_FILE="$ABASH_DIR/state"
PID_FILE="$ABASH_DIR/daemon.pid"
HOLD_FILE="$ABASH_DIR/hold.list"
LIVE_STREAM="$ABASH_DIR/live.stream"
ACTIVE_FILE="$ABASH_DIR/active.job"
ACTIVE_PID_FILE="$ABASH_DIR/active.pid"
EXEC_LOCK_FILE="$ABASH_DIR/exec.lock"

GUIDE_FILE="$ABASH_DIR/guide.md"
README_FILE="$ABASH_DIR/readme.md"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
REPO_GUIDE_FILE="$REPO_ROOT/docs/guide/abash_guide.md"
REPO_README_FILE="$REPO_ROOT/docs/guide/abash_readme.md"
SELF_BIN="${ABASH_SELF_BIN:-$REPO_ROOT/bin/abash}"
PROVIDERS_CONF="${ABASH_PROVIDERS_CONF:-$REPO_ROOT/config/abash_providers.conf}"

if [ -n "${NO_COLOR:-}" ]; then
  BOLD=""
  GREEN=""
  RED=""
  YELLOW=""
  CYAN=""
  BLUE=""
  RESET=""
else
  BOLD="\033[1m"
  GREEN="\033[0;32m"
  RED="\033[0;31m"
  YELLOW="\033[0;33m"
  CYAN="\033[0;36m"
  BLUE="\033[0;34m"
  RESET="\033[0m"
fi

ABASH_SELF="$(readlink -f "${BASH_SOURCE[0]}" 2>/dev/null || printf '%s' "${BASH_SOURCE[0]}")"
ABASH_LIB_DIR="$(cd "$(dirname "$ABASH_SELF")" && pwd)/lib"
for _abash_lib in helpers.sh executor.sh status.sh commands.sh; do
  if [[ ! -r "${ABASH_LIB_DIR}/${_abash_lib}" ]]; then
    echo "FATAL: missing or unreadable ${ABASH_LIB_DIR}/${_abash_lib}" >&2
    exit 1
  fi
  # shellcheck disable=SC1090
  source "${ABASH_LIB_DIR}/${_abash_lib}"
done
unset _abash_lib

abash_main() {
  local subcmd="${1:-}"
  case "$subcmd" in
    __worker)
      cmd_worker
      ;;
    __status_frame)
      render_status_frame "${2:-0}" "${3:-0}" "${4:-}"
      ;;
    "")
      cmd_std -1
      ;;
    -[0-9]*)
      cmd_std "$subcmd"
      ;;
    status)
      cmd_status "${@:2}"
      ;;
    start)
      cmd_start
      ;;
    stop)
      cmd_stop
      ;;
    restart)
      cmd_restart
      ;;
    kill)
      cmd_kill "${2:-}"
      ;;
    retry)
      cmd_retry "${2:-}"
      ;;
    live)
      cmd_live "${2:-}"
      ;;
    replay|run)
      cmd_replay "${@:2}"
      ;;
    flush)
      cmd_flush "${@:2}"
      ;;
    cat)
      cmd_cat "${@:2}"
      ;;
    clear)
      cmd_clear "${2:-}"
      ;;
    std)
      cmd_std "${2:-}"
      ;;
    log|logs)
      cmd_log "${2:-}"
      ;;
    guide)
      case "${2:-}" in
        --help|-h|help)
          cat << 'GUIDE_HELP'
Usage: abash guide [FLAG]

Prints the ABASH Bridge Specification & Agent Prompting Guide, or targeted
drift-correction reminders to paste mid-thread:

  (no flag)   Full operational guide (default for starting a new thread)
  --clean     Repair & re-run prompt for scripts corrupted by web UI formatting
  --output    Reminder to stream/save reports to /home/syncer/Sync/abash/output/
  --md        Reminder on .md policy (no nested fences/heredocs, trailing newline)
  --bundle    Reminder on RAG attachment bundling (tiered split, DOC-NN, JSONL)
  --handoff   Reminder on full thread handoff & selective task forking
  --commit    Commit topology, message style & staging protocol
  --help, -h  Show this flag reference
GUIDE_HELP
          ;;
        --clean)
          cat << 'CLEAN_PREAMBLE'
# TASK: Repair & Execute Broken Scripts (Clean-Run Mode)
A previous agent violated the `.md policy` and the web UI corrupted the script(s) below.
1. **Repair & Run:** Fix the formatting/syntax breakage and produce clean, runnable `abash` script(s) strictly following the ABASH Guide below.
2. **Attempt Numbering:** Name each script `<YYYYMMDDTHHMMZ>_<n>_<filename>.<ext>` (incrementing `n`: 1, 2, 3... on each new run attempt for the same script that failed and is seeking a clean run).
3. **On Completion:** Do NOT troubleshoot or analyze the script's functional results. Instead, write a brief summary assessing the chances of achieving a clean run and what broke.
4. **Subsequent Messages:** If I paste a new message in this thread, assume it is also broken and repeat this exact task with `n` resetting to `1`.

---

CLEAN_PREAMBLE
          cmd_guide
          printf "
---
Below is the first broken message:
"
          ;;
        --output)
          cat << 'OUT_REMINDER'
# REMINDER: Save Script Output to `abash/output/`
You forgot to write your report to `/home/syncer/Sync/abash/output/`. Re-run or save your output following Section 1 & Section 3 of the ABASH Guide:
- Stream combined stdout/stderr to `/home/syncer/Sync/abash/output/<stem>.txt` using `{ ...; } 2>&1 | tee "$OUT"` (match `<stem>` to your `.sh` filename; do NOT append `_OK` or `_FAIL` yourself—`abash` adds that automatically on exit).
- Remember: `output/` auto-archives after 30 minutes; put multi-hour/persistent artifacts in `/home/syncer/Sync/abash/<job_name>/`.
OUT_REMINDER
          ;;
        --md)
          awk '/^## 5\. `\.md policy`/,/^## 6\./{if (!/^## 6\./) print}' /var/log/abash/guide.md
          ;;
        --bundle)
          awk '/^## 6\. Attachment Bundling/,/^## 7\./{if (!/^## 7\./) print}' /var/log/abash/guide.md
          ;;
        --handoff)
          awk '/^## 7\. Thread Handoff/,0' /var/log/abash/guide.md
          ;;
        --commit)
          cat << 'COMMIT_REMINDER'
# COMMIT PROTOCOL & STYLE (Run `abash guide --commit` in your pre-commit probe)

#### Step 0: Diff Triage, Evaluation & Purpose Audit
1. **Diff Scope Triage & Chunk Guard:**
   - If full diff is inspected (<1,000 lines or <15 files): Evaluate completely file-by-file.
   - If massive (>25 files or multi-thousand lines): Do not guess; inspect the 2–4 core logic/service files first.
2. **Purpose Audit:**
   - Determine whether changes serve a **single unified purpose** or **multiple decoupled goals** (e.g., core logic vs. presentation fixes vs. test fixtures).
   - Split into $N$ atomic commits along clean rollback boundaries where every intermediate commit compiles and passes tests.

#### Step 1: Commit Topology, Message Style & Staging
1. **Scope and Types:** Stick strictly to standard types (`feat`, `fix`, `refactor`, `chore`, `perf`). Any non-standard type requires extraordinary justification.
2. **Proportional Message Depth:**
   - **Minor / Mechanical changes:** Keep `Why / What changed / Result` concise and punchy (1–2 bullets max).
   - **High-complexity / Architectural changes:** Provide full depth, citing root causes, regression risks, prior commit hashes, and invariants.
3. **Result Ordering:** Lead `Result:` with observed behavioral/runtime impact, performance deltas, or verified operational outcomes; append routine test/proof suite pass counts afterward.
4. **Specific Staging:** Stage exact file paths per commit block (never use `git add .` or lazy sweeps).

#### Step 2: `abash`-Ready Commit Script Rules
- Declare exact `<YYYYMMDDTHHMMZ>_commit_<purpose>.sh` on first and last stdout lines (`echo "▶ ..."`).
- Use `set -euo pipefail`, sequential per-commit `git add <paths>` + `git commit -m "..."`, and write final `git status` + `git log -n <N> --stat` verification to `/home/syncer/Sync/abash/output/<YYYYMMDDTHHMMZ>_commit_<purpose>.txt`.
COMMIT_REMINDER
          ;;
        "")
          cmd_guide
          ;;
        *)
          echo "Unknown flag for 'abash guide': ${2}" >&2
          echo "Run 'abash guide --help' to see available flags." >&2
          return 1
          ;;
      esac
      ;;
    close)
      /root/atools/bin/abash-registry close "${2:-}"
      ;;
    sessions)
      /root/atools/bin/abash-registry list
      ;;
    readme)
      cmd_readme
      ;;
    --help|-h|help)
      cmd_help
      ;;
    *)
      local is_sha=1
      local arg
      for arg in "$@"; do
        if [[ ! "$arg" =~ ^[0-9a-f]{7}$ ]]; then
          is_sha=0
          break
        fi
      done

      if [ "$is_sha" -eq 1 ]; then
        cmd_show_shas "$@"
      else
        echo -e "${RED}Unknown command or invalid run ID: '$subcmd'${RESET}"
        echo -e "Run '${BOLD}abash --help${RESET}' to see available commands."
        return 1
      fi
      ;;
  esac
}
