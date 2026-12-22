#!/usr/bin/env bash
# ==============================================================================
# ABASH - Execution daemon and queue manager for code snippets
# STIGMERGY [doc-coupling: abash-cli / abash-modules]: Keep cmd_help() (--help), docs/guide/abash_guide.md (users), and docs/guide/abash_readme.md (maintainers) in sync (enforced by test/test_doc_coupling.py).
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
if [ -n "${ABASH_SYSTEM_DIR:-}" ]; then
  SYSTEM_DIR="$ABASH_SYSTEM_DIR"
elif [ -d "$SYNC_DIR/abash/_system" ]; then
  SYSTEM_DIR="$SYNC_DIR/abash/_system"
else
  SYSTEM_DIR="$SYNC_DIR/abash"
fi
RUN_DIR="${ABASH_RUN_DIR:-$SYSTEM_DIR/run}"
FLUSH_DIR="${ABASH_FLUSH_DIR:-$SYSTEM_DIR/flushed}"
REGISTRY_DIR="${ABASH_REGISTRY_DIR:-$SYSTEM_DIR/session_registry}"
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
for _abash_lib in helpers.sh executor.sh status.sh commands.sh paste.sh stage.sh merge.sh deploy_drift.sh; do
  if [[ ! -r "${ABASH_LIB_DIR}/${_abash_lib}" ]]; then
    echo "FATAL: missing or unreadable ${ABASH_LIB_DIR}/${_abash_lib}" >&2
    exit 1
  fi
  # shellcheck disable=SC1090
  source "${ABASH_LIB_DIR}/${_abash_lib}"
done
unset _abash_lib

_abash_effective_uid() {
  printf '%s' "${ABASH_TEST_EUID:-${EUID:-$(id -u)}}"
}

_abash_should_drop_to_bot() {
  local run_user="${1:-${ABASH_RUN_USER:-bot}}"
  [ -n "${ABASH_NO_DROP_PRIVS:-}" ] && return 1
  if [ -z "${ABASH_FORCE_DROP_PRIVS:-}" ] && [ "$ABASH_DIR" != "/var/log/abash" ]; then
    return 1
  fi
  command -v runuser >/dev/null 2>&1 && id -u "$run_user" >/dev/null 2>&1
}

_abash_maybe_drop_to_bot() {
  local subcmd="${1:-}"
  case "$subcmd" in
    __worker|start|stop|restart|kill|retry|run|replay|flush|clear) ;;
    *) return 0 ;;
  esac
  local run_user="${ABASH_RUN_USER:-bot}"
  if [ "$(_abash_effective_uid)" -eq 0 ] && _abash_should_drop_to_bot "$run_user"; then
    exec runuser -u "$run_user" -- env       ABASH_RUNTIME_DIR="$ABASH_DIR"       ABASH_SYNC_DIR="$SYNC_DIR"       ABASH_RUN_DIR="$RUN_DIR"       ABASH_FLUSH_DIR="$FLUSH_DIR"       ABASH_SCRIPT_OUTPUT_DIR="$SCRIPT_OUTPUT_DIR"       ABASH_TMUX_SOCKET="$TMUX_SOCKET"       "$SELF_BIN" "$@"
  fi
}

abash_main() {
  local subcmd="${1:-}"
  _abash_maybe_drop_to_bot "$@"
  case "$subcmd" in
    __worker)
      # Keep the bridge daemon off the OOM killer's shortlist.
      printf '%s' '-900' > /proc/$$/oom_score_adj 2>/dev/null || true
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
    paste)
      cmd_paste "${@:2}"
      ;;
    stage)
      cmd_stage "${@:2}"
      ;;
    merge)
      cmd_merge "${@:2}"
      ;;
    drift)
      shift
      cmd_drift "$@"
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
        --new)
          local _reg_out _new_sym _new_glyph _new_sess
          _reg_out=$("$REPO_ROOT/bin/abash-registry" assign --provider "${3:-unknown}" --session "${4:-}" --symbol tbd 2>/dev/null || true)
          if [ -n "$_reg_out" ]; then
            IFS=$'\t' read -r _new_sym _new_glyph _new_sess <<< "$_reg_out"
            printf "[ABASH SYMBOL ASSIGNED] symbol=%s (%s)\n" "$_new_sym" "$_new_glyph"
            printf "Use symbol=%s in the # abash: header, %s in script filenames, and in ▶ echoes. Set your own descriptive session=<name> in your first script.\n\n" "$_new_sym" "$_new_glyph"
          fi
          cmd_guide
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
    list|sessions)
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

# Opt-in OOM retry + child sacrifice. Job spawn lives in lib/executor.sh; this
# wrapper stays inside the allowed abash.sh surface and intercepts `bash`
# invocations (foreground stdbuf/bash and detached tmux runners) via PATH.
_ABASH_REAL_BASH="${ABASH_REAL_BASH:-$(command -v bash || printf '%s' /bin/bash)}"

eval "$(declare -f execute_file | sed '1s/^execute_file/_abash_execute_file_orig/')"

_abash_write_oom_shim() {
  local dest="$1"
  cat > "$dest" << 'EOF'
#!/bin/bash
# abash-oom-shim-v3
printf '%s' '300' > /proc/$$/oom_score_adj 2>/dev/null || { command -v choom >/dev/null 2>&1 && choom -n +300 -p $$ >/dev/null 2>&1 || true; }
_max_procs="${ABASH_JOB_MAX_PROCS:-512}"
case "$_max_procs" in
  0|unlimited|"") ;;
  *[!0-9]*) ;;
  *)
    _cur_hu="$(ulimit -Hu 2>/dev/null || echo unlimited)"
    if [ "$_cur_hu" = "unlimited" ] || [ "$_cur_hu" -gt "$_max_procs" ] 2>/dev/null; then
      ulimit -u "$_max_procs" 2>/dev/null || true
    fi
    ;;
esac
real="${ABASH_REAL_BASH:-/bin/bash}"
if [ "$#" -eq 0 ] || [[ "${1:-}" == -* ]] || [ ! -f "${1:-}" ]; then
  exec "$real" "$@"
fi
oom_retry=0
_ln="" _n=0
while [ "$_n" -lt 5 ] && IFS= read -r _ln; do
  _n=$((_n + 1))
  if [[ "$_ln" =~ oom-retry=([0-9]+) ]]; then
    oom_retry="${BASH_REMATCH[1]}"
    break
  fi
done < "$1"
case "$oom_retry" in
  0|1|2) ;;
  *)
    if [ "$oom_retry" -gt 2 ] 2>/dev/null; then oom_retry=2; else oom_retry=0; fi
    ;;
esac
attempt=0
while :; do
  "$real" "$@"
  rc=$?
  if [ "$rc" -eq 137 ] && [ "$attempt" -lt "$oom_retry" ]; then
    attempt=$((attempt + 1))
    printf '%s\n' "[abash] OOM_KILLED (rc=137) — waiting for MemAvailable >= 800MB before oom-retry ${attempt}/${oom_retry}"
    _elapsed=0
    _sleep="${ABASH_OOM_BACKOFF_SEC:-5}"
    while [ "$_elapsed" -lt 60 ]; do
      _avail=$(awk '/^MemAvailable:/ { print $2; exit }' /proc/meminfo 2>/dev/null || echo 0)
      [ "${_avail:-0}" -ge 819200 ] && break
      sleep "$_sleep"
      case "$_sleep" in 0|0.* ) break ;; esac
      _elapsed=$((_elapsed + ${_sleep%%.*}))
    done
    continue
  fi
  if [ "$rc" -eq 137 ]; then
    printf '%s\n' "[OOM_KILLED rc=137]"
    if [ -n "${ABASH_OOM_MARK_DIR:-}" ]; then
      mkdir -p "$ABASH_OOM_MARK_DIR" 2>/dev/null || true
      printf '%s\n' 137 > "$ABASH_OOM_MARK_DIR/hit" 2>/dev/null || true
    fi
    _pp=$(ps -o args= -p "$PPID" 2>/dev/null || true)
    case "$_pp" in
      *.runner.sh*)
        _bn=$(basename -- "$1")
        _i=0
        while [ "$_i" -lt 50 ]; do
          if [ -n "${LOG_INDEX:-}" ] && [ -f "$LOG_INDEX" ] && grep -F "$_bn" "$LOG_INDEX" >/dev/null 2>&1; then
            if ! grep -F "$_bn" "$LOG_INDEX" | grep -q '\[OOM_KILLED rc=137\]'; then
              awk -v bn="$_bn" '
                index($0, bn) && index($0, "[OOM_KILLED rc=137]") == 0 { print $0 "\t[OOM_KILLED rc=137]"; next }
                { print }
              ' "$LOG_INDEX" > "$LOG_INDEX.oom.$$" && mv -f "$LOG_INDEX.oom.$$" "$LOG_INDEX"
            fi
            break
          fi
          sleep 0.05
          _i=$((_i + 1))
        done
        ;;
    esac
  fi
  exit "$rc"
done
EOF
  chmod +x "$dest"
}

_abash_annotate_oom() {
  local sha="$1"
  [ -n "$sha" ] || return 0
  local log="$OUTPUT_DIR/$sha.log"
  if [ -f "$log" ]; then
    if ! grep -q '\[OOM_KILLED rc=137\]' "$log"; then
      printf '%s\n' "[OOM_KILLED rc=137]" >> "$log"
    fi
  fi
  if [ -f "$LOG_INDEX" ]; then
    if ! grep -F "$sha" "$LOG_INDEX" | grep -q '\[OOM_KILLED rc=137\]'; then
      awk -v id="$sha" '
        $1 == id && index($0, "[OOM_KILLED rc=137]") == 0 { print $0 "\t[OOM_KILLED rc=137]"; next }
        { print }
      ' "$LOG_INDEX" > "$LOG_INDEX.oom.$$" && mv -f "$LOG_INDEX.oom.$$" "$LOG_INDEX"
    fi
  fi
  if [ -f "$LIVE_STREAM" ]; then
    if ! grep -q '\[OOM_KILLED rc=137\]' "$LIVE_STREAM"; then
      printf '%s\n' "[OOM_KILLED rc=137]" >> "$LIVE_STREAM"
    fi
  fi
}

execute_file() {
  local shim out rc sha markdir old_path
  mkdir -p "$ABASH_DIR/oom-shim" "$ABASH_DIR/oom-marks"
  shim="$ABASH_DIR/oom-shim"
  markdir=$(mktemp -d "$ABASH_DIR/oom-marks/m.XXXXXX")
  if [ ! -x "$shim/bash" ] || ! grep -q 'abash-oom-shim-v3' "$shim/bash" 2>/dev/null; then
    _abash_write_oom_shim "$shim/bash"
  fi
  old_path="$PATH"
  export PATH="$shim:$PATH"
  export ABASH_REAL_BASH="$_ABASH_REAL_BASH"
  export ABASH_OOM_MARK_DIR="$markdir"
  export LOG_INDEX
  set +e
  out=$(_abash_execute_file_orig "$@")
  rc=$?
  set -e
  export PATH="$old_path"
  unset ABASH_OOM_MARK_DIR
  if [ -s "$markdir/hit" ]; then
    sha=$(printf '%s\n' "$out" | tail -n 1 | tr -d '[:space:]')
    _abash_annotate_oom "$sha"
  fi
  rm -rf "$markdir"
  printf '%s\n' "$out"
  return "$rc"
}
