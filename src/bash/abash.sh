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

LOG_INDEX="$ABASH_DIR/history.log"
OUTPUT_DIR="$ABASH_DIR/outputs"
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

# Ensure runtime directories and files exist ONLY for mutating commands.
# Read-only commands never create directories or touch files.
ensure_runtime_dirs() {
  mkdir -p "$ABASH_DIR" "$OUTPUT_DIR" "$SYNC_DIR" "$RUN_DIR" "$FLUSH_DIR"
  [ ! -f "$STATE_FILE" ] && echo "STOPPED" > "$STATE_FILE"
  [ ! -f "$LOG_INDEX" ] && touch "$LOG_INDEX"
  [ ! -f "$HOLD_FILE" ] && touch "$HOLD_FILE"
  [ ! -f "$LIVE_STREAM" ] && touch "$LIVE_STREAM"
  return 0
}

page_output() {
  if [ -t 1 ] && command -v less >/dev/null 2>&1; then
    LESS="-FRX" LESSCHARSET="utf-8" less -FRX
  else
    cat
  fi
}

get_state() {
  if [ -f "$STATE_FILE" ]; then
    tr -d '[:space:]' < "$STATE_FILE" 2>/dev/null || echo "STOPPED"
  else
    echo "STOPPED"
  fi
}

# Verify that a PID is alive AND belongs to an abash worker process
is_worker_pid() {
  local pid="$1"
  [[ -n "$pid" && "$pid" =~ ^[0-9]+$ ]] || return 1
  kill -0 "$pid" 2>/dev/null || return 1
  if [ -r "/proc/$pid/cmdline" ]; then
    local cmdline
    cmdline=$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)
    if [[ "$cmdline" == *"__worker"* ]] && [[ "$cmdline" == *"abash"* ]]; then
      return 0
    fi
    return 1
  fi
  local ps_cmd
  ps_cmd=$(ps -p "$pid" -o args= 2>/dev/null || true)
  [[ "$ps_cmd" == *"__worker"* ]] && return 0
  return 1
}

is_daemon_running() {
  if [ -f "$PID_FILE" ]; then
    local pid
    pid=$(tr -d '[:space:]' < "$PID_FILE" 2>/dev/null || true)
    if is_worker_pid "$pid"; then
      return 0
    fi
  fi
  return 1
}

kill_all_daemons() {
  if [ -f "$PID_FILE" ]; then
    local pid
    pid=$(tr -d '[:space:]' < "$PID_FILE" 2>/dev/null || true)
    if [ -n "$pid" ] && [ "$pid" != "$$" ] && [ "$pid" != "${PPID:-0}" ] && is_worker_pid "$pid"; then
      kill "$pid" 2>/dev/null || true
    fi
    rm -f "$PID_FILE"
  fi
}

# Remove an exact entry from hold.list safely, including when removing the final entry.
remove_from_hold_list() {
  local target="$1"
  [ -f "$HOLD_FILE" ] || return 0
  awk -v t="$target" '$0 != t { print $0 }' "$HOLD_FILE" > "$HOLD_FILE.tmp" 2>/dev/null && mv -f "$HOLD_FILE.tmp" "$HOLD_FILE"
}

get_file_epoch() {
  local fname="$1"
  local fpath="${2:-}"
  [ -z "$fpath" ] && fpath="$SYNC_DIR/$fname"
  [ ! -f "$fpath" ] && fpath="$RUN_DIR/$fname"

  if [[ "$fname" =~ gemini-code-([0-9]{10}) ]]; then
    echo "${BASH_REMATCH[1]}"
    return
  fi

  if [ -f "$fpath" ]; then
    stat -c %Y "$fpath" 2>/dev/null && return
  fi

  if [[ "$fname" =~ ^([0-9]{4})([0-9]{2})([0-9]{2})T([0-9]{2})([0-9]{2})Z ]]; then
    local dt="${BASH_REMATCH[1]}-${BASH_REMATCH[2]}-${BASH_REMATCH[3]} ${BASH_REMATCH[4]}:${BASH_REMATCH[5]}:00"
    date -u -d "$dt" +%s 2>/dev/null && return
  fi

  echo 0
}

format_aligned_date() {
  local raw_ts="$1"
  local d_part t_part
  d_part=$(echo "$raw_ts" | cut -d' ' -f1)
  t_part=$(echo "$raw_ts" | cut -d' ' -f2)

  local today_utc yesterday_utc now_epoch target_epoch diff
  today_utc=$(date -u '+%Y-%m-%d')
  yesterday_utc=$(date -u -d 'yesterday' '+%Y-%m-%d' 2>/dev/null || date -u -v-1d '+%Y-%m-%d' 2>/dev/null || echo "")
  now_epoch=$(date -u '+%s')
  target_epoch=$(date -u -d "$raw_ts" '+%s' 2>/dev/null || echo "")

  local date_label="$d_part"
  if [ -n "$target_epoch" ]; then
    diff=$((now_epoch - target_epoch))
    if [ "$diff" -ge -60 ] && [ "$diff" -lt 300 ]; then
      date_label="<5m"
    elif [ "$diff" -ge 300 ] && [ "$diff" -lt 900 ]; then
      date_label="<15m"
    elif [ "$diff" -ge 900 ] && [ "$diff" -lt 1800 ]; then
      date_label="<30m"
    elif [ "$diff" -ge 1800 ] && [ "$diff" -lt 3600 ]; then
      date_label="<1h"
    elif [ "$diff" -ge 3600 ] && [ "$diff" -lt 10800 ]; then
      date_label="<3h"
    elif [ "$diff" -ge 10800 ] && [ "$diff" -lt 21600 ]; then
      date_label="<6h"
    elif [ "$d_part" = "$today_utc" ]; then
      date_label="Today"
    elif [ "$d_part" = "$yesterday_utc" ]; then
      date_label="Yesterday"
    else
      date_label="$d_part"
    fi
  else
    if [ "$d_part" = "$today_utc" ]; then
      date_label="Today"
    elif [ "$d_part" = "$yesterday_utc" ]; then
      date_label="Yesterday"
    else
      date_label="$d_part"
    fi
  fi

  printf "%-10s  %-8s" "$date_label" "$t_part"
}

parse_landed_time() {
  local fname="$1"
  local ep
  ep=$(get_file_epoch "$fname")

  if [ -n "$ep" ] && [ "$ep" -gt 0 ] 2>/dev/null; then
    local f_dt
    f_dt=$(date -u -d "@$ep" '+%Y-%m-%d %H:%M:%S' 2>/dev/null || date -u -r "$ep" '+%Y-%m-%d %H:%M:%S' 2>/dev/null)
    format_aligned_date "$f_dt"
    return
  fi

  printf "%-10s  %-8s" "-" "-"
}

truncate_str() {
  local str="$1"
  local max_len="$2"
  if [ "${#str}" -gt "$max_len" ]; then
    local cut_len=$((max_len - 3))
    echo "${str:0:$cut_len}..."
  else
    echo "$str"
  fi
}

# Wait briefly for file size stability and non-empty content; reject symlinks.
wait_file_ready() {
  local filepath="$1"
  [ ! -L "$filepath" ] || return 1
  [ -f "$filepath" ] || return 1

  local tries=0
  while [ ! -s "$filepath" ] && [ "$tries" -lt 4 ]; do
    sleep 0.05
    tries=$((tries + 1))
  done
  [ -f "$filepath" ] || return 1

  local s1 s2
  s1=$(stat -c %s "$filepath" 2>/dev/null || echo 0)
  sleep 0.05
  [ -f "$filepath" ] || return 1
  s2=$(stat -c %s "$filepath" 2>/dev/null || echo 0)
  if [ "$s1" != "$s2" ]; then
    sleep 0.1
  fi
  [ -f "$filepath" ] && [ ! -L "$filepath" ]
}

# Resolve collision-safe archive destination path
resolve_archive_dest() {
  local target_dir="$1"
  local orig_name="$2"
  local run_id="$3"
  local candidate="$target_dir/$orig_name"

  if [ ! -e "$candidate" ]; then
    echo "$candidate"
    return 0
  fi

  local stem="${orig_name%.sh}"
  local alt="$target_dir/${stem}.${run_id}.sh"
  if [ ! -e "$alt" ]; then
    echo "$alt"
    return 0
  fi

  local n=1
  while [ -e "$target_dir/${stem}.${run_id}.${n}.sh" ]; do
    n=$((n + 1))
  done
  echo "$target_dir/${stem}.${run_id}.${n}.sh"
}

# Terminate a process and all of its descendants cleanly
terminate_process_tree() {
  local root_pid="$1"
  local sig="${2:-TERM}"
  [ -n "$root_pid" ] || return 0

  local children
  children=$(pgrep -P "$root_pid" 2>/dev/null || true)
  local c
  for c in $children; do
    terminate_process_tree "$c" "$sig"
  done
  kill "-$sig" "$root_pid" 2>/dev/null || true
}

execute_file() {
  local filepath="$1"
  ensure_runtime_dirs

  # Reject symlinks or missing files
  if [ -L "$filepath" ] || [ ! -f "$filepath" ]; then
    return 1
  fi

  # Acquire exclusive non-blocking execution lock
  local lock_fd
  exec {lock_fd}>"$EXEC_LOCK_FILE"
  if ! flock -n "$lock_fd"; then
    echo "LOCKED" >&2
    eval "exec ${lock_fd}>&-"
    return 75
  fi

  if ! wait_file_ready "$filepath"; then
    flock -u "$lock_fd" 2>/dev/null || true
    eval "exec ${lock_fd}>&-"
    return 1
  fi

  : > "$LIVE_STREAM" 2>/dev/null || true

  local orig_fname archived_fname ts_utc sha status code destpath start_s end_s dur status_badge
  orig_fname=$(basename "$filepath")
  ts_utc=$(date -u '+%Y-%m-%d %H:%M:%S')
  # Run ID is a 7-char execution tracking identifier generated from filename and timestamp
  sha=$(printf '%s-%s' "$orig_fname" "$(date +%s%N)" | sha1sum | cut -c1-7)

  local src_dir
  src_dir=$(cd "$(dirname "$filepath")" && pwd)
  local run_dir_real
  run_dir_real=$(cd "$RUN_DIR" && pwd)

  if [ "$src_dir" = "$run_dir_real" ]; then
    destpath="$filepath"
    archived_fname="$orig_fname"
  else
    destpath=$(resolve_archive_dest "$RUN_DIR" "$orig_fname" "$sha")
    archived_fname=$(basename "$destpath")
    if ! mv "$filepath" "$destpath" 2>/dev/null; then
      if cp "$filepath" "$destpath" 2>/dev/null; then
        rm -f "$filepath" 2>/dev/null || true
      else
        flock -u "$lock_fd" 2>/dev/null || true
        eval "exec ${lock_fd}>&-"
        return 1
      fi
    fi
  fi

  chmod +x "$destpath" 2>/dev/null || true
  remove_from_hold_list "$orig_fname"

  # Trim live.stream if over 10,000 lines
  if [ -f "$LIVE_STREAM" ] && [ "$(wc -l < "$LIVE_STREAM" 2>/dev/null || echo 0)" -gt 10000 ]; then
    tail -n 2000 "$LIVE_STREAM" > "$LIVE_STREAM.tmp" 2>/dev/null && mv -f "$LIVE_STREAM.tmp" "$LIVE_STREAM"
  fi

  echo "$archived_fname (ID: $sha | Started: $ts_utc UTC)" > "$ACTIVE_FILE"
  start_s=$(date +%s)

  printf "\n${BOLD}${CYAN}==== RUNTIME LOG START: %s | %s UTC ====${RESET}\n" "$archived_fname" "$ts_utc" >> "$LIVE_STREAM"
  : > "$OUTPUT_DIR/$sha.log"

  # Use a dedicated FIFO rather than anonymous process substitution > >(tee ...)
  # so the logger process never leaks as an orphan if the script spawns background
  # children or gets killed via `abash kill`.
  local fifo="$ABASH_DIR/.stream.$sha.$$.fifo"
  rm -f "$fifo"
  mkfifo "$fifo"

  tee -a "$OUTPUT_DIR/$sha.log" >> "$LIVE_STREAM" < "$fifo" &
  local tee_pid=$!

  if command -v stdbuf >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive stdbuf -oL -eL bash "$destpath" < /dev/null > "$fifo" 2>&1 &
  else
    DEBIAN_FRONTEND=noninteractive bash "$destpath" < /dev/null > "$fifo" 2>&1 &
  fi
  local child_pid=$!
  echo "$child_pid" > "$ACTIVE_PID_FILE"

  set +e
  wait "$child_pid" 2>/dev/null
  code=$?
  set -e

  # Ensure any lingering grand-children holding the FIFO open are terminated
  # and wait briefly for tee to flush and exit cleanly.
  rm -f "$fifo"
  local wait_ticks=0
  while kill -0 "$tee_pid" 2>/dev/null && [ "$wait_ticks" -lt 10 ]; do
    sleep 0.02
    wait_ticks=$((wait_ticks + 1))
  done
  if kill -0 "$tee_pid" 2>/dev/null; then
    kill -TERM "$tee_pid" 2>/dev/null || true
  fi
  wait "$tee_pid" 2>/dev/null || true

  end_s=$(date +%s)
  dur=$((end_s - start_s))
  rm -f "$ACTIVE_FILE" "$ACTIVE_PID_FILE"

  if [ "$code" -eq 0 ]; then
    status="OK"
    status_badge="${GREEN}[OK]${RESET}"
  else
    status="FAIL"
    status_badge="${RED}[FAIL]${RESET}"
  fi

  printf "%s\t%s\t%s\t%s\n" "$sha" "$ts_utc" "$status" "$archived_fname" >> "$LOG_INDEX"
    printf "${BOLD}${CYAN}==== RUNTIME LOG END: %s | %b ${BOLD}${CYAN}(%ds) | %s UTC ====${RESET}\n" "$archived_fname" "$status_badge" "$dur" "$(date -u '+%Y-%m-%d %H:%M:%S')" >> "$LIVE_STREAM"

  flock -u "$lock_fd" 2>/dev/null || true
  eval "exec ${lock_fd}>&-"

  echo "$sha"
  return 0
}

get_unexecuted() {
  [ -d "$SYNC_DIR" ] || return 0
  while IFS= read -r file; do
    [ -f "$file" ] && [ ! -L "$file" ] || continue
    # Any matching regular script physically present in SYNC_DIR is pending execution.
    # When executed, abash moves it into RUN_DIR with collision-safe naming.
    echo "$file"
  done < <(find "$SYNC_DIR" -maxdepth 1 \( -name "gemini-code-*.sh" -o -name "[0-9]*T*Z_*.sh" \) 2>/dev/null)
}

get_sorted_pending() {
  local items_with_epoch=()
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    local fname ep
    fname=$(basename "$f")
    ep=$(get_file_epoch "$fname" "$f")
    items_with_epoch+=("$ep $fname")
  done < <(get_unexecuted)

  if [ ${#items_with_epoch[@]} -gt 0 ]; then
    printf '%s\n' "${items_with_epoch[@]}" | sort -k1,1n -k2,2 | cut -d' ' -f2-
  fi
}

cmd_worker() {
  ensure_runtime_dirs
  local WORKER_STOP=0
  trap 'WORKER_STOP=1' TERM INT

  while [ "$WORKER_STOP" -eq 0 ]; do
    local state
    state=$(get_state)
    if [ "$state" = "LIVE" ]; then
      while IFS= read -r fname; do
        [ -n "$fname" ] || continue
        [ "$WORKER_STOP" -eq 1 ] && break
        local filepath="$SYNC_DIR/$fname"
        [ -f "$filepath" ] && [ ! -L "$filepath" ] || continue

        if [ -f "$HOLD_FILE" ] && grep -Fxq "$fname" "$HOLD_FILE" 2>/dev/null; then
          continue
        fi

        execute_file "$filepath" >/dev/null 2>&1 || true
      done < <(get_sorted_pending)
    fi

    [ "$WORKER_STOP" -eq 1 ] && break

    if command -v inotifywait >/dev/null 2>&1; then
      inotifywait -q -t 1 -e close_write -e moved_to "$SYNC_DIR" >/dev/null 2>&1 || true
    else
      sleep 0.25
    fi
  done
}

render_status() {
  local state daemon_stat total_runs active_job
  state=$(get_state)

  if is_daemon_running; then
    daemon_stat="${GREEN}Running (PID $(tr -d '[:space:]' < "$PID_FILE" 2>/dev/null))${RESET}"
  else
    daemon_stat="${RED}Stopped${RESET}"
  fi

  local pending_oldest_first=()
  while IFS= read -r fn; do
    [ -n "$fn" ] && pending_oldest_first+=("$fn")
  done < <(get_sorted_pending)

  if [ -f "$LOG_INDEX" ]; then
    total_runs=$(wc -l < "$LOG_INDEX" 2>/dev/null | tr -d ' ')
  else
    total_runs=0
  fi
  active_job=$(cat "$ACTIVE_FILE" 2>/dev/null || true)

  echo -e "= 🛠️  ${BOLD}ABASH STATUS${RESET} =============================================================="
  echo -e " State:           $([ "$state" = "LIVE" ] && echo -e "${GREEN}🟢 LIVE${RESET}" || echo -e "${YELLOW}⏸️  STOPPED${RESET}")"
  echo -e " Background:      $daemon_stat"
  [ -n "$active_job" ] && echo -e " Active Job:      ${YELLOW}⚙️  Running $active_job${RESET}"
  echo -e " Sync Directory:  ${CYAN}$SYNC_DIR${RESET}"
  echo -e " Completed (run): ${CYAN}$RUN_DIR${RESET}"
  echo -e " Flushed:         ${CYAN}$FLUSH_DIR${RESET}"
  echo -e " Runtime Dir:     ${CYAN}$ABASH_DIR${RESET}"
  echo -e " Logged Runs:     $total_runs"
  echo -e " Queue Pending:   ${#pending_oldest_first[@]}"
  echo ""
  echo " Last 5 processed:"
  echo "--------------------------------------------------------------------------------------------------"
  printf " %-7s  %-20s  %-36s  %-20s  %s\n" "ID" "LANDED (UTC)" "FILENAME" "RUN (UTC)" "EXIT"
  echo "--------------------------------------------------------------------------------------------------"

  if [ -s "$LOG_INDEX" ]; then
    local recent_lines
    recent_lines=$(tail -n 5 "$LOG_INDEX" | tac)
    while IFS=$'\t' read -r sha ts status fname; do
      [ -z "$sha" ] && continue
      ts="${ts// UTC/}"
      ts="${ts//UTC/}"
      ts=$(echo "$ts" | xargs)

      local run_aligned
      run_aligned=$(format_aligned_date "$ts")

      local landed_aligned
      landed_aligned=$(parse_landed_time "$fname")

      local fn_trunc
      fn_trunc=$(truncate_str "$fname" 36)

      local status_display
      if [ "$status" = "OK" ]; then
        status_display="${GREEN}[OK]${RESET}"
      else
        status_display="${RED}[FAIL]${RESET}"
      fi

      printf " %-7s  %s  %-36s  %s  %b\n" "$sha" "$landed_aligned" "$fn_trunc" "$run_aligned" "$status_display"
    done <<< "$recent_lines"
  else
    echo " (No processed runs yet)"
  fi

  echo ""
  echo " All Pending:"
  echo "--------------------------------------------------------------------------------------------------"
  printf " %-8s %-20s  %s\n" "ID" "LANDED (UTC)" "FILENAME (NEWEST FIRST)"
  echo "--------------------------------------------------------------------------------------------------"

  local count=${#pending_oldest_first[@]}
  if [ "$count" -gt 0 ]; then
    local idx
    for ((idx = count - 1; idx >= 0; idx--)); do
      local item="${pending_oldest_first[$idx]}"
      local cur_num=$((idx + 1))
      local landed_aligned
      landed_aligned=$(parse_landed_time "$item")
      local fn_trunc
      fn_trunc=$(truncate_str "$item" 36)
      local state_label="⏳ Queued"
      if [ -f "$HOLD_FILE" ] && grep -Fxq "$item" "$HOLD_FILE" 2>/dev/null; then
        state_label="⏳ On hold"
      fi
      printf " #%-7d %s  %-36s  %s\n" "$cur_num" "$landed_aligned" "$fn_trunc" "$state_label"
    done
  else
    echo -e " ${GREEN}✨ All snippets executed. Queue is clean.${RESET}"
  fi
  echo "=================================================================================================="
}

_cmd_status_render() {
  render_status | page_output
}

cmd_status() {
  local _mode=""
  local _arg
  for _arg in "$@"; do
    case "$_arg" in
      -a|--attach|attach) _mode="attach" ;;
      -k|--kill|kill)     _mode="kill" ;;
    esac
  done

  if [[ "$_mode" == "attach" ]]; then
    cmd_live
    return $?
  elif [[ "$_mode" == "kill" ]]; then
    cmd_kill
    return $?
  fi

  _cmd_status_render "$@"

  # Always use resolved runtime files ($ACTIVE_PID_FILE, $ACTIVE_FILE, $LIVE_STREAM)
  if [[ -f "$ACTIVE_PID_FILE" && -s "$ACTIVE_PID_FILE" ]]; then
    local _apid
    _apid="$(tr -d '[:space:]' < "$ACTIVE_PID_FILE" 2>/dev/null || true)"
    if [[ -n "$_apid" ]] && kill -0 "$_apid" 2>/dev/null; then
      local _jdesc=""
      [[ -f "$ACTIVE_FILE" ]] && _jdesc="$(tr '\t' ' ' < "$ACTIVE_FILE" 2>/dev/null || true)"
      local _elapsed=""
      if [[ -d "/proc/$_apid" ]]; then
        local _pstart _now _diff
        _pstart="$(stat -c %Y "/proc/$_apid" 2>/dev/null || date +%s)"
        _now="$(date +%s)"
        _diff=$(( _now - _pstart ))
        _elapsed="$(printf "%02dm:%02ds" $(( _diff / 60 )) $(( _diff % 60 )))"
      fi

      echo ""
      echo "=================================================================================================="
      echo -e " ${BOLD}${YELLOW}⚡ ACTIVE SCRIPT EXECUTING${RESET} | PID: ${BOLD}${_apid}${RESET} | Elapsed: ${BOLD}${GREEN}${_elapsed:-running}${RESET}"
      [[ -n "$_jdesc" ]] && echo "    Job Info: $_jdesc"
      echo "--------------------------------------------------------------------------------------------------"
      echo " Recent Live Output (last 5 lines):"
      if [[ -f "$LIVE_STREAM" && -s "$LIVE_STREAM" ]]; then
        tail -n 5 "$LIVE_STREAM" 2>/dev/null | sed 's/^/   │ /'
      else
        echo "   │ (waiting for output...)"
      fi
      echo "=================================================================================================="

      if [[ -t 0 && -t 1 ]] && [[ -e /dev/tty ]] && [[ -z "${ABASH_NONINTERACTIVE:-}" ]]; then
        while kill -0 "$_apid" 2>/dev/null; do
          printf "\n \033[1;36mAction:\033[0m [\033[1;32ma\033[0m] Attach live stream (from start)  [\033[1;31mk\033[0m] Kill running job  [\033[1;37mq/Enter\033[0m] Exit: " > /dev/tty
          local _choice=""
          IFS= read -r -n 1 _choice < /dev/tty || break
          echo "" > /dev/tty
          case "$_choice" in
            a|A)
              cmd_live
              if kill -0 "$_apid" 2>/dev/null; then
                echo -e "\033[1;33mJob (PID $_apid) is still running in the background.\033[0m" > /dev/tty
              else
                echo -e "\033[1;32mJob (PID $_apid) has finished executing.\033[0m" > /dev/tty
                break
              fi
              ;;
            k|K)
              echo -e "\033[1;31mTerminating active job (PID $_apid)...\033[0m" > /dev/tty
              cmd_kill
              break
              ;;
            ""|q|Q|n|N)
              break
              ;;
            *)
              echo "Invalid option '$_choice'. Press 'a' to attach, 'k' to kill, or Enter/q to exit." > /dev/tty
              ;;
          esac
        done
      fi
    fi
  fi
}

cmd_start() {
  ensure_runtime_dirs
  local prev_state="${1:-}"
  [ -z "$prev_state" ] && prev_state=$(get_state)

  if [ "$prev_state" != "KEEP_HOLD" ]; then
    while IFS= read -r fn; do
      [ -n "$fn" ] || continue
      if ! grep -Fxq "$fn" "$HOLD_FILE" 2>/dev/null; then
        echo "$fn" >> "$HOLD_FILE"
      fi
    done < <(get_sorted_pending)
  fi

  echo "LIVE" > "$STATE_FILE"
  kill_all_daemons

  nohup "$SELF_BIN" __worker >/dev/null 2>&1 &
  echo $! > "$PID_FILE"

  echo -e "${GREEN}🟢 Engine STARTED.${RESET} Watching $SYNC_DIR (PID: $(cat "$PID_FILE"))."
}

cmd_stop() {
  ensure_runtime_dirs
  echo "STOPPED" > "$STATE_FILE"
  kill_all_daemons
  echo -e "${YELLOW}⏸️  Engine STOPPED.${RESET} Automatic background execution halted."
}

cmd_restart() {
  ensure_runtime_dirs
  echo -e "${BLUE}🔄 Restarting ABASH daemon...${RESET}"
  kill_all_daemons
  sleep 0.2
  cmd_start "KEEP_HOLD"
}

cmd_kill() {
  if [ -f "$ACTIVE_PID_FILE" ]; then
    local apid
    apid=$(tr -d '[:space:]' < "$ACTIVE_PID_FILE" 2>/dev/null || true)
    local ajob
    ajob=$(cat "$ACTIVE_FILE" 2>/dev/null || true)
    if [ -n "$apid" ] && kill -0 "$apid" 2>/dev/null; then
      terminate_process_tree "$apid" TERM
      sleep 0.1
      terminate_process_tree "$apid" KILL
      echo -e "${RED}🛑 Aborted active job:${RESET} $ajob (PID $apid)"
      return 0
    fi
    rm -f "$ACTIVE_FILE" "$ACTIVE_PID_FILE" 2>/dev/null || true
  fi
  echo -e "${GREEN}✨ No active running script to kill.${RESET}"
}

cmd_retry() {
  local target_sha="${1:-}"
  if [ ! -s "$LOG_INDEX" ]; then
    echo -e "${YELLOW}No logged runs found to retry.${RESET}"
    return 1
  fi

  local entry
  if [ -n "$target_sha" ]; then
    entry=$(awk -F'\t' -v s="$target_sha" '$1 == s { line=$0 } END { if (line) print line }' "$LOG_INDEX")
  else
    entry=$(tail -n 1 "$LOG_INDEX")
  fi

  if [ -z "$entry" ]; then
    echo -e "${RED}❌ Run not found for retry.${RESET}"
    return 1
  fi

  local fname
  fname=$(echo "$entry" | cut -f4)
  local rpath="$RUN_DIR/$fname"
  if [ ! -f "$rpath" ]; then
    echo -e "${RED}❌ Archived file not found in $RUN_DIR/$fname${RESET}"
    return 1
  fi

  echo -e "${BLUE}🔄 Retrying: ${CYAN}$fname${RESET}"
  local new_sha status rc=0
  set +e
  new_sha=$(execute_file "$rpath")
  rc=$?
  set -e
  if [ "$rc" -eq 75 ]; then
    echo -e "${YELLOW}⚠️  Another job is currently executing. Retry aborted.${RESET}" >&2
    return 75
  elif [ "$rc" -ne 0 ] || [ -z "$new_sha" ]; then
    echo -e "${RED}❌ Failed to execute retry for $fname.${RESET}" >&2
    return 1
  fi

  status=$(awk -F'\t' -v s="$new_sha" '$1 == s { print $3; exit }' "$LOG_INDEX")
  if [ "$status" = "OK" ]; then
    echo -e "   Result: ${GREEN}[OK]${RESET} (New ID: $new_sha)"
    cmd_std_single "$new_sha"
    return 0
  else
    echo -e "   Result: ${RED}[FAIL]${RESET} (New ID: $new_sha)"
    cmd_std_single "$new_sha"
    return 1
  fi
}

cmd_live() {
  ensure_runtime_dirs
  local stream_file="$LIVE_STREAM"
  echo -e "\033[1;36m--- Attached to live execution stream waiting for incoming (Press Ctrl+C to detach) ---\033[0m"
  (
    trap 'exit 0' INT TERM
    tail -n 0 -f "$stream_file"
  ) || true
  echo ""
  echo -e "\033[1;36m--- Detached from live stream ---\033[0m"
}

# Supports complex multi-selectors like: "3-9, 15", "#4 #8-10", "1,3,5-7"
expand_id_selection() {
  local raw="$*"
  raw="${raw//,/ }"

  local token
  for token in $raw; do
    token="${token//#/}"
    [ -z "$token" ] && continue
    if [[ "$token" =~ ^([0-9]+)-([0-9]+)$ ]]; then
      local s="${BASH_REMATCH[1]}"
      local e="${BASH_REMATCH[2]}"
      if [ "$s" -le "$e" ]; then
        seq "$s" "$e"
      else
        seq "$e" "$s"
      fi
    elif [[ "$token" =~ ^[0-9]+$ ]]; then
      echo "$token"
    else
      echo "INVALID:$token"
    fi
  done | awk '!seen[$0]++'
}

cmd_replay() {
  ensure_runtime_dirs
  local selector="$*"
  local pending=()
  while IFS= read -r fn; do
    [ -n "$fn" ] && pending+=("$fn")
  done < <(get_sorted_pending)

  local count=${#pending[@]}
  if [ "$count" -eq 0 ]; then
    echo -e "${GREEN}✨ No unexecuted snippets in queue.${RESET}"
    return 0
  fi

  local targets=()
  if [ -n "$selector" ]; then
    while IFS= read -r id; do
      [ -z "$id" ] && continue
      if [[ "$id" == INVALID:* ]]; then
        echo -e "${RED}❌ Invalid ID syntax: '${id#INVALID:}'${RESET}"
        return 1
      elif [ "$id" -ge 1 ] && [ "$id" -le "$count" ] 2>/dev/null; then
        targets+=("${pending[$((id - 1))]}")
      else
        echo -e "${RED}❌ ID out of range: #$id (valid range: 1-$count)${RESET}"
        return 1
      fi
    done < <(expand_id_selection "$selector")
  else
    targets=("${pending[@]}")
  fi

  local any_fail=0
  echo -e "${BLUE}🔄 Processing ${#targets[@]} queued item(s)...${RESET}"
  local fname
  for fname in "${targets[@]}"; do
    local file="$SYNC_DIR/$fname"
    [ -f "$file" ] || continue
    echo -e "  ⚙️  Running: ${CYAN}$fname${RESET}"
    local sha status rc=0
    set +e
    sha=$(execute_file "$file")
    rc=$?
    set -e
    if [ "$rc" -eq 75 ]; then
      echo -e "     ${YELLOW}⚠️  Skipped: another execution is currently holding the lock.${RESET}" >&2
      return 75
    elif [ "$rc" -ne 0 ] || [ -z "$sha" ]; then
      echo -e "     Result: ${RED}FAIL (execution error)${RESET}"
      any_fail=1
      continue
    fi
    status=$(awk -F'\t' -v s="$sha" '$1 == s { print $3; exit }' "$LOG_INDEX")

    if [ "$status" = "OK" ]; then
      echo -e "     Result: ${GREEN}OK${RESET} (ID: $sha) -> Moved to run/"
    else
      echo -e "     Result: ${RED}FAIL${RESET} (ID: $sha) -> Moved to run/"
      any_fail=1
    fi
  done
  echo -e "${GREEN}✅ Execution complete.${RESET}"
  return "$any_fail"
}

cmd_flush() {
  ensure_runtime_dirs
  local selector="$*"
  local pending=()
  while IFS= read -r fn; do
    [ -n "$fn" ] && pending+=("$fn")
  done < <(get_sorted_pending)

  local count=${#pending[@]}
  if [ "$count" -eq 0 ]; then
    echo -e "${GREEN}✨ No pending unexecuted files to flush.${RESET}"
    return 0
  fi

  local targets=()
  if [ -n "$selector" ]; then
    while IFS= read -r id; do
      [ -z "$id" ] && continue
      if [[ "$id" == INVALID:* ]]; then
        echo -e "${RED}❌ Invalid ID syntax: '${id#INVALID:}'${RESET}"
        return 1
      elif [ "$id" -ge 1 ] && [ "$id" -le "$count" ] 2>/dev/null; then
        targets+=("${pending[$((id - 1))]}")
      else
        echo -e "${RED}❌ ID out of range: #$id (valid range: 1-$count)${RESET}"
        return 1
      fi
    done < <(expand_id_selection "$selector")
  else
    targets=("${pending[@]}")
  fi

  echo -e "${YELLOW}Moving ${#targets[@]} unexecuted file(s) to $FLUSH_DIR...${RESET}"
  local fname
  for fname in "${targets[@]}"; do
    local flush_tag dest
    flush_tag=$(date -u '+%H%M%S')
    dest=$(resolve_archive_dest "$FLUSH_DIR" "$fname" "$flush_tag")
    mv "$SYNC_DIR/$fname" "$dest" 2>/dev/null || true
    remove_from_hold_list "$fname"
    echo -e "  📦 Flushed: $(basename "$dest")"
  done
  echo -e "${GREEN}✅ Selected queue items flushed.${RESET}"
}

cmd_cat() {
  local selector="$*"
  local pending=()
  while IFS= read -r fn; do
    [ -n "$fn" ] && pending+=("$fn")
  done < <(get_sorted_pending)

  local count=${#pending[@]}
  if [ -z "$selector" ]; then
    echo -e "${RED}Usage: abash cat <#id or range> (valid range: 1-$count)${RESET}"
    return 1
  fi

  while IFS= read -r id; do
    [ -z "$id" ] && continue
    if [[ "$id" == INVALID:* ]] || [ "$id" -lt 1 ] || [ "$id" -gt "$count" ] 2>/dev/null; then
      echo -e "${RED}❌ Invalid ID: $id (valid range: 1-$count)${RESET}"
      return 1
    fi
    local fname="${pending[$((id - 1))]}"
    echo -e "${BOLD}${CYAN}==== PENDING SCRIPT #$id: $fname ====${RESET}"
    cat "$SYNC_DIR/$fname"
    echo -e "${BOLD}${CYAN}==== END OF SCRIPT #$id ====${RESET}\n"
  done < <(expand_id_selection "$selector")
}

print_log_entry() {
  local sha="$1"
  local ts="$2"
  local status="$3"
  local fname="$4"
  local idx_label="$5"

  local badge="${GREEN}[OK]${RESET}"
  [ "$status" != "OK" ] && badge="${RED}[FAIL]${RESET}"

  local logfile="$OUTPUT_DIR/$sha.log"
  echo -e "${BOLD}${CYAN}==== RUNTIME LOG START ${idx_label}: $fname | SHA: $sha | $ts UTC | $badge ${BOLD}${CYAN}====${RESET}"
  if [ -f "$logfile" ]; then
    cat "$logfile"
  else
    echo -e "${RED}[Output log file missing for ID $sha]${RESET}"
  fi
    echo -e "${BOLD}${CYAN}==== RUNTIME LOG END ${idx_label}: $fname | $ts UTC | $badge ${BOLD}${CYAN}====${RESET}"
}

cmd_std_single() {
  local target_sha="$1"
  [ -f "$LOG_INDEX" ] || return 1
  local entry
  entry=$(awk -F'\t' -v s="$target_sha" '$1 == s { line=$0 } END { if (line) print line }' "$LOG_INDEX")
  [ -z "$entry" ] && return 1
  local sha ts status fname
  IFS=$'\t' read -r sha ts status fname <<< "$entry"
  print_log_entry "$sha" "$ts" "$status" "$fname" ""
}

cmd_std() {
  local arg="${1:-}"
  local count=1
  if [[ "$arg" =~ ^-[0-9]+$ ]]; then
    count=${arg#-}
  elif [[ "$arg" =~ ^[0-9]+$ ]]; then
    count="$arg"
  fi

  if [ ! -s "$LOG_INDEX" ]; then
    echo -e "${YELLOW}No logged runs found.${RESET}"
    return 0
  fi

  local all_entries=()
  while IFS= read -r line; do
    [ -n "$line" ] && all_entries+=("$line")
  done < <(tac "$LOG_INDEX")

  local total=${#all_entries[@]}
  [ "$count" -gt "$total" ] && count="$total"

  local idx=0
  local sha ts status fname
  while [ "$idx" -lt "$count" ]; do
    IFS=$'\t' read -r sha ts status fname <<< "${all_entries[$idx]}"
    local run_num=$((total - idx))
    print_log_entry "$sha" "$ts" "$status" "$fname" "(#$run_num/$total)"
    echo ""
    idx=$((idx + 1))
  done

  if [ -t 0 ] && [ -t 1 ] && [ "$idx" -lt "$total" ] && [ -z "${ABASH_NONINTERACTIVE:-}" ]; then
    while [ "$idx" -lt "$total" ]; do
      local remaining=$((total - idx))
      printf "${YELLOW}-- Hit [Enter] for next log (%d older remaining) | [l]ive for incoming | [q]uit: ${RESET}" "$remaining"
      local user_in
      while true; do
          if ! IFS= read -r -s -n 1 user_in; then
              user_in="q"
              break
          fi
          case "$user_in" in
              "")
                  break
                  ;;
              l|L)
                  printf '\n'
                  exec abash live
                  ;;
              q|Q)
                  break
                  ;;
              *)
                  # Strictly ignore any other keystrokes
                  ;;
          esac
      done
      printf '\r\033[2K'
      printf "\033[1A\r\033[K"
      if [[ "$user_in" =~ ^[Qq] ]]; then
        break
      fi
      IFS=$'\t' read -r sha ts status fname <<< "${all_entries[$idx]}"
      local run_num=$((total - idx))
      print_log_entry "$sha" "$ts" "$status" "$fname" "(#$run_num/$total)"
      echo ""
      idx=$((idx + 1))
    done
  fi
}

render_log() {
  local arg="${1:-}"
  if [ ! -s "$LOG_INDEX" ]; then
    echo -e "${YELLOW}📜 No logged runs found.${RESET}"
    return 0
  fi

  local lines
  if [[ "$arg" =~ ^-[0-9]+$ ]]; then
    local count=${arg#-}
    lines=$(tail -n "$count" "$LOG_INDEX" | tac)
  else
    lines=$(tac "$LOG_INDEX")
  fi

  printf " %-7s  %-20s  %-36s  %-20s  %s\n" "ID" "LANDED (UTC)" "FILENAME" "RUN (UTC)" "EXIT"
  echo "--------------------------------------------------------------------------------------------------"

  local sha ts status fname
  while IFS=$'\t' read -r sha ts status fname; do
    [ -z "$sha" ] && continue

    ts="${ts// UTC/}"
    ts="${ts//UTC/}"
    ts=$(echo "$ts" | xargs)

    local run_aligned
    run_aligned=$(format_aligned_date "$ts")

    local landed_aligned
    landed_aligned=$(parse_landed_time "$fname")

    local fn_trunc
    fn_trunc=$(truncate_str "$fname" 36)

    local status_display
    if [ "$status" = "OK" ]; then
      status_display="${GREEN}[OK]${RESET}"
    else
      status_display="${RED}[FAIL]${RESET}"
    fi

    printf " %-7s  %s  %-36s  %s  %b\n" "$sha" "$landed_aligned" "$fn_trunc" "$run_aligned" "$status_display"
  done <<< "$lines"
}

cmd_log() {
  render_log "${1:-}" | page_output
}

cmd_show_shas() {
  local missing=0
  local target_sha
  for target_sha in "$@"; do
    local logfile="$OUTPUT_DIR/$target_sha.log"
    local entry=""
    [ -f "$LOG_INDEX" ] && entry=$(awk -F'\t' -v s="$target_sha" '$1 == s { line=$0 } END { if (line) print line }' "$LOG_INDEX")

    echo -e "${BOLD}=================================================================${RESET}"
    if [ -f "$logfile" ]; then
      echo -e "🔍 ${BOLD}ID:${RESET} $target_sha | Info: $entry"
      echo "-----------------------------------------------------------------"
      cat "$logfile"
    else
      echo -e "${RED}❌ ID: $target_sha not found.${RESET}"
      missing=1
    fi
    echo ""
  done
  return "$missing"
}

cmd_clear() {
  ensure_runtime_dirs
  local preserve_arg="${1:-}"

  if [[ "$preserve_arg" =~ ^\+[0-9]+$ ]]; then
    local keep=${preserve_arg#+}
    local total
    total=$(wc -l < "$LOG_INDEX" 2>/dev/null | tr -d ' ')

    if [ "$total" -le "$keep" ]; then
      echo -e "${YELLOW}Total logs ($total) <= preserved ($keep). Nothing removed.${RESET}"
      return 0
    fi

    local remove_count=$((total - keep))
    local shas_to_delete
    shas_to_delete=$(head -n "$remove_count" "$LOG_INDEX" | cut -f1)

    local s
    for s in $shas_to_delete; do
      rm -f "$OUTPUT_DIR/$s.log"
    done

    tail -n "$keep" "$LOG_INDEX" > "$LOG_INDEX.tmp" && mv "$LOG_INDEX.tmp" "$LOG_INDEX"
    echo -e "${GREEN}🧹 Removed $remove_count old run(s). Preserved last $keep entry/entries.${RESET}"
  else
    local confirm=""
    read -rp "Are you sure you want to delete ALL execution logs and outputs? (y/N): " confirm
    if [[ "$confirm" =~ ^[Yy]$ ]]; then
      rm -f "$LOG_INDEX" "$OUTPUT_DIR"/*.log
      touch "$LOG_INDEX"
      echo -e "${GREEN}🧹 All execution logs and outputs cleared. Sync files were not touched.${RESET}"
    else
      echo "Clear cancelled."
    fi
  fi
}

cmd_guide() {
  if [ -f "$REPO_GUIDE_FILE" ]; then
    cat "$REPO_GUIDE_FILE"
  elif [ -f "$GUIDE_FILE" ]; then
    cat "$GUIDE_FILE"
  elif [ -f "$SYNC_DIR/abash/guide.md" ]; then
    cat "$SYNC_DIR/abash/guide.md"
  else
    echo -e "${YELLOW}guide.md not found in $REPO_GUIDE_FILE or $ABASH_DIR/${RESET}"
    return 1
  fi
}

cmd_readme() {
  if [ -f "$REPO_README_FILE" ]; then
    cat "$REPO_README_FILE"
  elif [ -f "$README_FILE" ]; then
    cat "$README_FILE"
  elif [ -f "$SYNC_DIR/abash/readme.md" ]; then
    cat "$SYNC_DIR/abash/readme.md"
  else
    echo -e "${YELLOW}readme.md not found in $REPO_README_FILE or $ABASH_DIR/${RESET}"
    return 1
  fi
}

cmd_help() {
  cat << 'HELP'
Usage: abash [command|flags] [arguments]

Default & Interactive Log Stepping:
  <no args>            Print latest run, then press [Enter] to step through older logs
  -<n>                 Print latest <n> runs, then press [Enter] to step through older logs

Engine Control:
  status               Display engine state, last 5 runs, and pending queue (paged)
  start                Start background daemon watching Sync directory (holds pre-existing queue)
  stop                 Stop background daemon (incoming scripts stay in queue; active job finishes)
  restart              Restart background daemon cleanly while preserving hold.list
  live                 Attach real-time streaming console (Ctrl+C to detach)
  kill                 Abort an active script and its descendant process tree immediately
  retry [id]           Re-run the latest executed script (or specific 7-char run ID) from run/

Queue Management (supports single IDs, ranges, and commas: e.g. 3-9, 15):
  run|replay [ids..]   Run all pending snippets, or specific #IDs/ranges (e.g. abash run 3-9, 15)
  flush [ids..]        Flush all pending snippets, or specific #IDs/ranges (e.g. abash flush 3-9, 15)
  cat <ids..>          Inspect the contents of pending snippet(s) by #ID or range

Output & Logs:
  std [-<n>]           Print stdout/stderr for last <n> runs with interactive Enter stepping
  log, logs [-<n>]     List execution history table (paged, newest first)
  <id1> [id2..]        Print full captured output for specific 7-char run ID(s)
  clear [+<n>]         Delete all execution logs, or preserve only the most recent <n>
  --help, -h, help     Show this help message

Guide & Extension:
  guide                Print specification & prompt guide for LLMs generating code for this setup
  readme               Print internal developer manual & extension contract for AI agents
HELP
}

abash_main() {
  local subcmd="${1:-}"
  case "$subcmd" in
    __worker)
      cmd_worker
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
      cmd_kill
      ;;
    retry)
      cmd_retry "${2:-}"
      ;;
    live)
      cmd_live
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
