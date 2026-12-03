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
      cmd_guide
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
