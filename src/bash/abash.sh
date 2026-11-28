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
  mkdir -p "$ABASH_DIR" "$OUTPUT_DIR" "$DETACHED_DIR" "$SYNC_DIR" "$RUN_DIR" "$FLUSH_DIR" "$SCRIPT_OUTPUT_DIR"
  [ ! -f "$STATE_FILE" ] && echo "STOPPED" > "$STATE_FILE"
  [ ! -f "$LOG_INDEX" ] && touch "$LOG_INDEX"
  [ ! -f "$HOLD_FILE" ] && touch "$HOLD_FILE"
  [ ! -f "$LIVE_STREAM" ] && touch "$LIVE_STREAM"
  return 0
}

# Move script output artifacts older than 30 minutes into output/archived/
archive_stale_script_outputs() {
  [ -d "$SCRIPT_OUTPUT_DIR" ] || return 0
  local stale=()
  while IFS= read -r -d '' item; do
    stale+=("$item")
  done < <(find "$SCRIPT_OUTPUT_DIR" -mindepth 1 -maxdepth 1 ! -name "archived" -mmin +30 -print0 2>/dev/null)

  if [ ${#stale[@]} -gt 0 ]; then
    mkdir -p "$SCRIPT_ARCHIVE_DIR"
    local item
    for item in "${stale[@]}"; do
      mv -f "$item" "$SCRIPT_ARCHIVE_DIR/" 2>/dev/null || true
    done
  fi
}

# Parse '# abash: detach [id=<name>]' directive from script header (first 25 lines)
parse_detach_directive() {
  local filepath="$1"
  local line
  line=$(head -n 25 "$filepath" 2>/dev/null | grep -E '^[[:space:]]*#[[:space:]]*abash:[[:space:]]*detach([[:space:]]|$)' | head -n 1 || true)
  [ -n "$line" ] || return 1
  local custom_id=""
  if [[ "$line" =~ id=([A-Za-z0-9_.-]+) ]]; then
    custom_id="${BASH_REMATCH[1]}"
  fi
  echo "$custom_id"
  return 0
}

format_elapsed_compact() {
  local secs="${1:-0}"
  [ "$secs" -lt 0 ] 2>/dev/null && secs=0
  if [ "$secs" -lt 60 ]; then
    printf "%ds" "$secs"
  elif [ "$secs" -lt 3600 ]; then
    printf "%dm %02ds" $((secs / 60)) $((secs % 60))
  else
    printf "%dh %02dm" $((secs / 3600)) $(((secs % 3600) / 60))
  fi
}

# Reconcile detached jobs (detect dead tmux sessions if wrapper was killed externally)
reconcile_detached_jobs() {
  [ -d "$DETACHED_DIR" ] || return 0
  local meta_file
  for meta_file in "$DETACHED_DIR"/*.meta; do
    [ -f "$meta_file" ] || continue
    local sha ts_utc fname start_s tmux_sess label
    IFS=$'	' read -r sha ts_utc fname start_s tmux_sess label < "$meta_file" || continue
    [ -n "$sha" ] || continue
    if [ -f "$DETACHED_DIR/$sha.done" ]; then
      rm -f "$meta_file" 2>/dev/null || true
      continue
    fi
    if ! tmux -L "$TMUX_SOCKET" has-session -t "$tmux_sess" 2>/dev/null; then
      printf "rc=137	end=%s
" "$(date -u '+%Y-%m-%d %H:%M:%S')" > "$DETACHED_DIR/$sha.done"
      if [ -f "$LOG_INDEX" ]; then
        awk -F'	' -v OFS='	' -v id="$sha" '$1 == id && $3 == "DETACHED" { $3 = "FAIL" } { print }' "$LOG_INDEX" > "$LOG_INDEX.tmp" && mv -f "$LOG_INDEX.tmp" "$LOG_INDEX"
      fi
      rm -f "$meta_file" 2>/dev/null || true
    fi
  done
}

# List active detached jobs: sha 	 label 	 fname 	 start_s 	 tmux_sess
list_active_detached() {
  [ -d "$DETACHED_DIR" ] || return 0
  local meta_file
  for meta_file in "$DETACHED_DIR"/*.meta; do
    [ -f "$meta_file" ] || continue
    local sha ts_utc fname start_s tmux_sess label
    IFS=$'	' read -r sha ts_utc fname start_s tmux_sess label < "$meta_file" || continue
    [ -n "$sha" ] || continue
    [ -f "$DETACHED_DIR/$sha.done" ] && continue
    if tmux -L "$TMUX_SOCKET" has-session -t "$tmux_sess" 2>/dev/null; then
      printf "%s	%s	%s	%s	%s
" "$sha" "${label:--}" "$fname" "${start_s:-0}" "$tmux_sess"
    fi
  done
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

  start_s=$(date +%s)
  : > "$OUTPUT_DIR/$sha.log"

  local detach_label=""
  if detach_label=$(parse_detach_directive "$destpath"); then
    if ! command -v tmux >/dev/null 2>&1; then
      printf "[FAIL] # abash: detach requested, but tmux is not installed.\n" >> "$OUTPUT_DIR/$sha.log"
      printf "%s\t%s\tFAIL\t%s\n" "$sha" "$ts_utc" "$archived_fname" >> "$LOG_INDEX"
      flock -u "$lock_fd" 2>/dev/null || true
      eval "exec ${lock_fd}>&-"
      echo "$sha"
      return 0
    fi

    local tmux_sess="abash-$sha"
    local wrapper="$DETACHED_DIR/$sha.runner.sh"
    local label_disp="${detach_label:-$sha}"
    printf "%s\t%s\t%s\t%s\t%s\t%s\n" "$sha" "$ts_utc" "$archived_fname" "$start_s" "$tmux_sess" "$label_disp" > "$DETACHED_DIR/$sha.meta"

    cat > "$wrapper" << 'WRAP_EOF'
#!/usr/bin/env bash
set +e
SHA="$1"
DESTPATH="$2"
ARCHIVED_FNAME="$3"
START_S="$4"
OUT_LOG="$5"
LOG_INDEX="$6"
DETACHED_DIR="$7"

DEBIAN_FRONTEND=noninteractive bash "$DESTPATH" < /dev/null >> "$OUT_LOG" 2>&1
RC=$?
END_S=$(date +%s)
DUR=$((END_S - START_S))
END_UTC=$(date -u '+%Y-%m-%d %H:%M:%S')

if [ "$RC" -eq 0 ]; then
  ST="OK"
else
  ST="FAIL"
fi

printf "
==== DETACHED LOG END: %s | [%s] (rc=%d, %ds) | %s UTC ====
" "$ARCHIVED_FNAME" "$ST" "$RC" "$DUR" "$END_UTC" >> "$OUT_LOG"
printf "rc=%d	end=%s	dur=%d
" "$RC" "$END_UTC" "$DUR" > "$DETACHED_DIR/$SHA.done"

if [ -f "$LOG_INDEX" ]; then
  awk -F'	' -v OFS='	' -v id="$SHA" -v st="$ST" '$1 == id && $3 == "DETACHED" { $3 = st } { print }' "$LOG_INDEX" > "$LOG_INDEX.tmp.$SHA" && mv -f "$LOG_INDEX.tmp.$SHA" "$LOG_INDEX"
fi
rm -f "$DETACHED_DIR/$SHA.meta" "$DETACHED_DIR/$SHA.runner.sh" 2>/dev/null || true
WRAP_EOF
    chmod +x "$wrapper"

    printf "==== DETACHED LOG START: %s | ID: %s | Label: %s | %s UTC ====
" "$archived_fname" "$sha" "$label_disp" "$ts_utc" >> "$OUTPUT_DIR/$sha.log"
    printf "\n${BOLD}${CYAN}==== [DETACHED] %s | ID: %s | Label: %s | Session: %s | %s UTC ====${RESET}\n" "$archived_fname" "$sha" "$label_disp" "$tmux_sess" "$ts_utc" >> "$LIVE_STREAM"

    tmux -L "$TMUX_SOCKET" new-session -d -s "$tmux_sess" "bash '$wrapper' '$sha' '$destpath' '$archived_fname' '$start_s' '$OUTPUT_DIR/$sha.log' '$LOG_INDEX' '$DETACHED_DIR'"
    printf "%s\t%s\tDETACHED\t%s\n" "$sha" "$ts_utc" "$archived_fname" >> "$LOG_INDEX"

    flock -u "$lock_fd" 2>/dev/null || true
    eval "exec ${lock_fd}>&-"

    echo "$sha"
    return 0
  fi

  echo "$archived_fname (ID: $sha | Started: $ts_utc UTC)" > "$ACTIVE_FILE"
  printf "\n${BOLD}${CYAN}==== RUNTIME LOG START: %s | %s UTC ====${RESET}\n" "$archived_fname" "$ts_utc" >> "$LIVE_STREAM"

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

  if [ "$dur" -gt 180 ]; then
    local warn_msg="[WARN] Foreground script '$archived_fname' ran for ${dur}s (>180s) and blocked the queue. Add '# abash: detach' at the top of long scripts."
    printf "%s\n" "$warn_msg" >> "$OUTPUT_DIR/$sha.log"
    printf "${YELLOW}%s${RESET}\n" "$warn_msg" >> "$LIVE_STREAM"
  fi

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
    archive_stale_script_outputs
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

format_status_badge() {
  local st="$1"
  case "$st" in
    OK)       printf "${GREEN}[OK]${RESET}" ;;
    DETACHED) printf "${CYAN}[DETACH]${RESET}" ;;
    *)        printf "${RED}[FAIL]${RESET}" ;;
  esac
}

# Attach/stream a specific run ID from line 1 until exit or Ctrl+C
stream_run_from_start() {
  local target_sha="$1"
  local logfile="$OUTPUT_DIR/$target_sha.log"
  if [ ! -f "$logfile" ]; then
    echo -e "${RED}❌ Log file not found for ID: $target_sha${RESET}"
    return 1
  fi

  echo -e "${BOLD}${CYAN}--- Streaming $target_sha from start (Press Ctrl+C to detach) ---${RESET}"
  (
    trap 'exit 0' INT TERM
    tail -n +1 -f "$logfile" &
    local tpid=$!
    while kill -0 "$tpid" 2>/dev/null; do
      local still_running=0
      if [ -f "$ACTIVE_FILE" ] && grep -q "ID: $target_sha " "$ACTIVE_FILE" 2>/dev/null; then
        still_running=1
      elif [ -f "$DETACHED_DIR/$target_sha.meta" ] && [ ! -f "$DETACHED_DIR/$target_sha.done" ]; then
        still_running=1
      fi
      if [ "$still_running" -eq 0 ]; then
        sleep 0.25
        kill "$tpid" 2>/dev/null || true
        break
      fi
      sleep 0.3
    done
    wait "$tpid" 2>/dev/null || true
  ) || true
  echo ""
  echo -e "${BOLD}${CYAN}--- Detached from stream ($target_sha) ---${RESET}"
}

# Collect running jobs (FG + DETACH) into _RUN_ROWS ("kind	id	label	fname	elapsed_s	last_line")
collect_running_jobs() {
  _RUN_ROWS=()
  local now_s
  now_s=$(date +%s)

  if [[ -f "$ACTIVE_PID_FILE" && -s "$ACTIVE_PID_FILE" ]]; then
    local apid
    apid=$(tr -d '[:space:]' < "$ACTIVE_PID_FILE" 2>/dev/null || true)
    if [[ -n "$apid" ]] && kill -0 "$apid" 2>/dev/null; then
      local jdesc="" fg_sha="active" fg_fname="active" el_s=0
      [ -f "$ACTIVE_FILE" ] && jdesc=$(cat "$ACTIVE_FILE" 2>/dev/null || true)
      fg_fname=$(echo "$jdesc" | awk '{print $1}')
      if [[ "$jdesc" =~ ID:[[:space:]]*([0-9a-f]{7}) ]]; then
        fg_sha="${BASH_REMATCH[1]}"
      fi
      if [ -d "/proc/$apid" ]; then
        local pstart
        pstart=$(stat -c %Y "/proc/$apid" 2>/dev/null || echo "$now_s")
        el_s=$((now_s - pstart))
      fi
      local last_out=""
      if [ -f "$OUTPUT_DIR/$fg_sha.log" ] && [ -s "$OUTPUT_DIR/$fg_sha.log" ]; then
        last_out=$(grep -v '^[[:space:]]*$' "$OUTPUT_DIR/$fg_sha.log" 2>/dev/null | tail -n 1 | tr '	
' '  ')
      fi
      _RUN_ROWS+=("$(printf "FG	%s	PID:%s	%s	%s	%s" "$fg_sha" "$apid" "$fg_fname" "$el_s" "$last_out")")
    fi
  fi

  local dline
  while IFS= read -r dline; do
    [ -n "$dline" ] || continue
    local d_sha d_label d_fname d_start d_sess
    IFS=$'	' read -r d_sha d_label d_fname d_start d_sess <<< "$dline"
    local el_s=$((now_s - ${d_start:-$now_s}))
    local last_out=""
    if [ -f "$OUTPUT_DIR/$d_sha.log" ] && [ -s "$OUTPUT_DIR/$d_sha.log" ]; then
      last_out=$(grep -v '^[[:space:]]*$' "$OUTPUT_DIR/$d_sha.log" 2>/dev/null | tail -n 1 | tr '	
' '  ')
    fi
    _RUN_ROWS+=("$(printf "DETACH	%s	%s	%s	%s	%s" "$d_sha" "$d_label" "$d_fname" "$el_s" "$last_out")")
  done < <(list_active_detached)
}

render_status_frame() {
  local interactive="${1:-0}"
  local sel_idx="${2:-0}"

  if [ -d "$DETACHED_DIR" ] && [ -w "$DETACHED_DIR" ]; then
    reconcile_detached_jobs
  fi

  local state daemon_stat total_runs
  state=$(get_state)

  if is_daemon_running; then
    daemon_stat="${GREEN}Running (PID $(tr -d '[:space:]' < "$PID_FILE" 2>/dev/null))${RESET}"
  else
    daemon_stat="${RED}Stopped${RESET}"
  fi

  collect_running_jobs

  local pending_oldest_first=()
  while IFS= read -r fn; do
    [ -n "$fn" ] && pending_oldest_first+=("$fn")
  done < <(get_sorted_pending)

  if [ -f "$LOG_INDEX" ]; then
    total_runs=$(wc -l < "$LOG_INDEX" 2>/dev/null | tr -d ' ')
  else
    total_runs=0
  fi

  _STATUS_ITEMS=()
  local row_idx=0

  echo -e "= 🛠️  ${BOLD}ABASH STATUS${RESET} ====================================================================================="
  echo -e " State:           $([ "$state" = "LIVE" ] && echo -e "${GREEN}🟢 LIVE${RESET}" || echo -e "${YELLOW}⏸️  STOPPED${RESET}")"
  echo -e " Background:      $daemon_stat"
  echo -e " Sync Directory:  ${CYAN}$SYNC_DIR${RESET}"
  echo -e " Output Dir:      ${CYAN}$SCRIPT_OUTPUT_DIR${RESET} (auto-archived after 30m)"
  echo -e " Completed (run): ${CYAN}$RUN_DIR${RESET}"
  echo -e " Flushed:         ${CYAN}$FLUSH_DIR${RESET}"
  echo -e " Runtime Dir:     ${CYAN}$ABASH_DIR${RESET}"
  echo -e " Logged Runs:     $total_runs"
  echo -e " Running / Queue: ${#_RUN_ROWS[@]} running, ${#pending_oldest_first[@]} pending"
  echo ""

  # Category 1: Running
  echo -e " ${BOLD}[● 1. RUNNING (${#_RUN_ROWS[@]})]${RESET}"
  echo "----------------------------------------------------------------------------------------------------"
  printf "    %-7s  %-7s  %-14s  %-34s  %-9s  %s
" "ID" "MODE" "LABEL/PID" "FILENAME" "ELAPSED" "LATEST OUTPUT"
  echo "----------------------------------------------------------------------------------------------------"
  if [ ${#_RUN_ROWS[@]} -gt 0 ]; then
    local rline
    for rline in "${_RUN_ROWS[@]}"; do
      local r_mode r_sha r_lbl r_fn r_els r_last
      IFS=$'	' read -r r_mode r_sha r_lbl r_fn r_els r_last <<< "$rline"
      _STATUS_ITEMS+=("running	$r_sha	$r_mode	$r_fn")
      local is_sel=0
      [ "$interactive" -eq 1 ] && [ "$row_idx" -eq "$sel_idx" ] && is_sel=1
      local gutter="   "
      [ "$is_sel" -eq 1 ] && gutter=" ${CYAN}❯${RESET} "
      local el_fmt fn_t lbl_t last_t mode_c
      el_fmt=$(format_elapsed_compact "$r_els")
      fn_t=$(truncate_str "$r_fn" 34)
      lbl_t=$(truncate_str "$r_lbl" 14)
      last_t=$(truncate_str "${r_last:-...}" 22)
      if [ "$r_mode" = "DETACH" ]; then
        mode_c="${CYAN}DETACH${RESET} "
      else
        mode_c="${YELLOW}FG${RESET}     "
      fi
      if [ "$is_sel" -eq 1 ]; then
        printf "%b${BOLD}${GREEN} %-7s${RESET}  %b  %-14s  ${BOLD}%-34s${RESET}  ${GREEN}%-9s${RESET}  %s
" "$gutter" "$r_sha" "$mode_c" "$lbl_t" "$fn_t" "$el_fmt" "$last_t"
      else
        printf "%b %-7s  %b  %-14s  %-34s  ${GREEN}%-9s${RESET}  %s
" "$gutter" "$r_sha" "$mode_c" "$lbl_t" "$fn_t" "$el_fmt" "$last_t"
      fi
      row_idx=$((row_idx + 1))
    done
  else
    echo -e "    ${CYAN}(No active foreground or detached scripts running)${RESET}"
  fi

  # Category 2: Pending
  echo ""
  echo -e " ${BOLD}[⏳ 2. PENDING (${#pending_oldest_first[@]})]${RESET}"
  echo "----------------------------------------------------------------------------------------------------"
  printf "    %-8s %-20s  %-42s  %s
" "QUEUE #" "LANDED (UTC)" "FILENAME (NEWEST FIRST)" "STATE"
  echo "----------------------------------------------------------------------------------------------------"
  local count=${#pending_oldest_first[@]}
  if [ "$count" -gt 0 ]; then
    local idx
    for ((idx = count - 1; idx >= 0; idx--)); do
      local item="${pending_oldest_first[$idx]}"
      local cur_num=$((idx + 1))
      _STATUS_ITEMS+=("pending	$cur_num	$item	$item")
      local is_sel=0
      [ "$interactive" -eq 1 ] && [ "$row_idx" -eq "$sel_idx" ] && is_sel=1
      local gutter="   "
      [ "$is_sel" -eq 1 ] && gutter=" ${CYAN}❯${RESET} "
      local landed_aligned fn_trunc state_label
      landed_aligned=$(parse_landed_time "$item")
      fn_trunc=$(truncate_str "$item" 42)
      state_label="⏳ Queued"
      if [ -f "$HOLD_FILE" ] && grep -Fxq "$item" "$HOLD_FILE" 2>/dev/null; then
        state_label="⏸️  On hold"
      fi
      if [ "$is_sel" -eq 1 ]; then
        printf "%b${BOLD}#%-7d %s  %-42s  %s${RESET}
" "$gutter" "$cur_num" "$landed_aligned" "$fn_trunc" "$state_label"
      else
        printf "%b#%-7d %s  %-42s  %s
" "$gutter" "$cur_num" "$landed_aligned" "$fn_trunc" "$state_label"
      fi
      row_idx=$((row_idx + 1))
    done
  else
    echo -e "    ${GREEN}✨ All snippets executed. Queue is clean.${RESET}"
  fi

  # Category 3: Recent (Last 5 processed)
  echo ""
  echo -e " ${BOLD}[○ 3. RECENT (Last 5 Processed)]${RESET}"
  echo "----------------------------------------------------------------------------------------------------"
  printf "    %-7s  %-20s  %-36s  %-20s  %s
" "ID" "LANDED (UTC)" "FILENAME" "RUN (UTC)" "EXIT"
  echo "----------------------------------------------------------------------------------------------------"
  if [ -s "$LOG_INDEX" ]; then
    local recent_lines
    recent_lines=$(tail -n 5 "$LOG_INDEX" | tac)
    while IFS=$'	' read -r sha ts status fname; do
      [ -z "$sha" ] && continue
      _STATUS_ITEMS+=("recent	$sha	$status	$fname")
      local is_sel=0
      [ "$interactive" -eq 1 ] && [ "$row_idx" -eq "$sel_idx" ] && is_sel=1
      local gutter="   "
      [ "$is_sel" -eq 1 ] && gutter=" ${CYAN}❯${RESET} "

      ts="${ts// UTC/}"
      ts="${ts//UTC/}"
      ts=$(echo "$ts" | xargs)

      local run_aligned landed_aligned fn_trunc status_display
      run_aligned=$(format_aligned_date "$ts")
      landed_aligned=$(parse_landed_time "$fname")
      fn_trunc=$(truncate_str "$fname" 36)
      status_display=$(format_status_badge "$status")

      if [ "$is_sel" -eq 1 ]; then
        printf "%b${BOLD}%-7s${RESET}  %s  ${BOLD}%-36s${RESET}  %s  %b
" "$gutter" "$sha" "$landed_aligned" "$fn_trunc" "$run_aligned" "$status_display"
      else
        printf "%b%-7s  %s  %-36s  %s  %b
" "$gutter" "$sha" "$landed_aligned" "$fn_trunc" "$run_aligned" "$status_display"
      fi
      row_idx=$((row_idx + 1))
    done <<< "$recent_lines"
  else
    echo "    (No processed runs yet)"
  fi

  if [ "$interactive" -eq 1 ]; then
    echo "----------------------------------------------------------------------------------------------------"
    echo -e " ${BOLD}Keys:${RESET} [↑/↓] Nav  [Enter/a] Attach/View from start  [o] Full log  [r] Run/Retry  [k] Kill  [q] Quit"
  fi
  echo "===================================================================================================="
}

render_status() {
  render_status_frame 0 0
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

  if [[ ! -t 0 || ! -t 1 ]] || [[ ! -e /dev/tty ]] || [[ -n "${ABASH_NONINTERACTIVE:-}" ]]; then
    _cmd_status_render "$@"
    return 0
  fi

  local sel_idx=0
  local prev_lines=0
  local stty_saved=""
  stty_saved=$(stty -g < /dev/tty 2>/dev/null || true)
  trap '[ -n "$stty_saved" ] && stty "$stty_saved" < /dev/tty 2>/dev/null || true' RETURN

  while true; do
    local frame_out
    frame_out=$(render_status_frame 1 "$sel_idx")
    local total_items=${#_STATUS_ITEMS[@]}
    if [ "$total_items" -gt 0 ] && [ "$sel_idx" -ge "$total_items" ]; then
      sel_idx=$((total_items - 1))
      frame_out=$(render_status_frame 1 "$sel_idx")
    fi

    if [ "$prev_lines" -gt 0 ]; then
      printf "
[%dA[J" "$prev_lines"
    fi
    printf "%s
" "$frame_out"
    prev_lines=$(printf "%s
" "$frame_out" | wc -l)

    local key=""
    IFS= read -rsn1 -t 1 key < /dev/tty || true
    if [ "$key" = $'' ]; then
      local seq=""
      IFS= read -rsn2 -t 0.05 seq < /dev/tty || true
      key="${key}${seq}"
    fi

    case "$key" in
      "")
        # 1s tick timeout vs Enter key
        ;;
      $'[A'|w|W)
        [ "$sel_idx" -gt 0 ] && sel_idx=$((sel_idx - 1))
        ;;
      $'[B'|s|S)
        [ "$total_items" -gt 0 ] && [ "$sel_idx" -lt $((total_items - 1)) ] && sel_idx=$((sel_idx + 1))
        ;;
      a|A|o|O)
        if [ "$total_items" -gt 0 ]; then
          local itype iid imode ifname
          IFS=$'	' read -r itype iid imode ifname <<< "${_STATUS_ITEMS[$sel_idx]}"
          [ -n "$stty_saved" ] && stty "$stty_saved" < /dev/tty 2>/dev/null || true
          echo ""
          if [ "$itype" = "running" ]; then
            stream_run_from_start "$iid"
          elif [ "$itype" = "recent" ]; then
            cmd_show_shas "$iid" | page_output
          elif [ "$itype" = "pending" ]; then
            cmd_cat "$iid" | page_output
          fi
          prev_lines=0
        fi
        ;;
      r|R)
        if [ "$total_items" -gt 0 ]; then
          local itype iid imode ifname
          IFS=$'	' read -r itype iid imode ifname <<< "${_STATUS_ITEMS[$sel_idx]}"
          echo ""
          if [ "$itype" = "pending" ]; then
            cmd_replay "$iid" || true
            sleep 0.5
          elif [ "$itype" = "recent" ]; then
            cmd_retry "$iid" || true
            sleep 0.5
          fi
          prev_lines=0
        fi
        ;;
      k|K)
        if [ "$total_items" -gt 0 ]; then
          local itype iid imode ifname
          IFS=$'	' read -r itype iid imode ifname <<< "${_STATUS_ITEMS[$sel_idx]}"
          if [ "$itype" = "running" ]; then
            echo ""
            cmd_kill "$iid" || true
            sleep 0.3
            prev_lines=0
          fi
        fi
        ;;
      q|Q|$'')
        echo ""
        return 0
        ;;
    esac
  done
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

kill_detached_by_id() {
  local target_id="$1"
  local meta_file="$DETACHED_DIR/$target_id.meta"
  local tmux_sess="abash-$target_id"
  local fname="$target_id"
  if [ -f "$meta_file" ]; then
    local sha ts_utc fn start_s sess lbl
    IFS=$'	' read -r sha ts_utc fn start_s sess lbl < "$meta_file" || true
    [ -n "$sess" ] && tmux_sess="$sess"
    [ -n "$fn" ] && fname="$fn"
  fi
  if tmux -L "$TMUX_SOCKET" has-session -t "$tmux_sess" 2>/dev/null; then
    local pane_pids
    pane_pids=$(tmux -L "$TMUX_SOCKET" list-panes -t "$tmux_sess" -F '#{pane_pid}' 2>/dev/null || true)
    local pp
    for pp in $pane_pids; do
      terminate_process_tree "$pp" TERM
    done
    sleep 0.1
    tmux -L "$TMUX_SOCKET" kill-session -t "$tmux_sess" 2>/dev/null || true
    printf "rc=137	end=%s
" "$(date -u '+%Y-%m-%d %H:%M:%S')" > "$DETACHED_DIR/$target_id.done"
    if [ -f "$LOG_INDEX" ]; then
      awk -F'	' -v OFS='	' -v id="$target_id" '$1 == id && $3 == "DETACHED" { $3 = "FAIL" } { print }' "$LOG_INDEX" > "$LOG_INDEX.tmp.$target_id" && mv -f "$LOG_INDEX.tmp.$target_id" "$LOG_INDEX"
    fi
    rm -f "$meta_file" "$DETACHED_DIR/$target_id.runner.sh" 2>/dev/null || true
    echo -e "${RED}🛑 Aborted detached job:${RESET} $fname (ID: $target_id, session: $tmux_sess)"
    return 0
  fi
  return 1
}

cmd_kill() {
  local target_id="${1:-}"
  if [ -n "$target_id" ]; then
    if [ -f "$ACTIVE_FILE" ] && grep -q "ID: $target_id " "$ACTIVE_FILE" 2>/dev/null; then
      target_id=""
    elif kill_detached_by_id "$target_id"; then
      return 0
    else
      echo -e "${YELLOW}No running job found with ID '$target_id'.${RESET}"
      return 1
    fi
  fi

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

  # If no foreground job is active, check if a single detached job is running
  local active_det=()
  local dline
  while IFS= read -r dline; do
    [ -n "$dline" ] && active_det+=("$dline")
  done < <(list_active_detached)

  if [ "${#active_det[@]}" -eq 1 ]; then
    local sole_sha
    sole_sha=$(echo "${active_det[0]}" | cut -f1)
    kill_detached_by_id "$sole_sha"
    return $?
  elif [ "${#active_det[@]}" -gt 1 ]; then
    echo -e "${YELLOW}Multiple detached jobs are running. Specify an ID: abash kill <id>${RESET}"
    local item
    for item in "${active_det[@]}"; do
      echo "  - $(echo "$item" | cut -f1) ($(echo "$item" | cut -f3))"
    done
    return 1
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
    entry=$(awk -F'	' -v s="$target_sha" '$1 == s { line=$0 } END { if (line) print line }' "$LOG_INDEX")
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

  status=$(awk -F'	' -v s="$new_sha" '$1 == s { print $3; exit }' "$LOG_INDEX")
  if [ "$status" = "OK" ]; then
    echo -e "   Result: ${GREEN}[OK]${RESET} (New ID: $new_sha)"
    cmd_std_single "$new_sha"
    return 0
  elif [ "$status" = "DETACHED" ]; then
    echo -e "   Result: ${CYAN}[DETACHED]${RESET} (New ID: $new_sha) -> Running in tmux"
    return 0
  else
    echo -e "   Result: ${RED}[FAIL]${RESET} (New ID: $new_sha)"
    cmd_std_single "$new_sha"
    return 1
  fi
}

cmd_live() {
  ensure_runtime_dirs
  local target_id="${1:-}"
  if [ -n "$target_id" ]; then
    stream_run_from_start "$target_id"
    return $?
  fi

  # If a foreground script is currently active, stream its full log from line 1
  if [[ -f "$ACTIVE_PID_FILE" && -s "$ACTIVE_PID_FILE" ]] && [[ -f "$ACTIVE_FILE" ]]; then
    local apid jdesc fg_sha=""
    apid=$(tr -d '[:space:]' < "$ACTIVE_PID_FILE" 2>/dev/null || true)
    jdesc=$(cat "$ACTIVE_FILE" 2>/dev/null || true)
    if [[ "$jdesc" =~ ID:[[:space:]]*([0-9a-f]{7}) ]]; then
      fg_sha="${BASH_REMATCH[1]}"
    fi
    if [[ -n "$apid" ]] && kill -0 "$apid" 2>/dev/null && [[ -n "$fg_sha" ]] && [[ -f "$OUTPUT_DIR/$fg_sha.log" ]]; then
      stream_run_from_start "$fg_sha"
      return $?
    fi
  fi

  local stream_file="$LIVE_STREAM"
  echo -e "[1;36m--- Attached to live execution stream (showing current output + live updates; Ctrl+C to detach) ---[0m"
  (
    trap 'exit 0' INT TERM
    tail -n +1 -f "$stream_file"
  ) || true
  echo ""
  echo -e "[1;36m--- Detached from live stream ---[0m"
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
    elif [ "$status" = "DETACHED" ]; then
      echo -e "     Result: ${CYAN}DETACHED${RESET} (ID: $sha) -> Running in tmux (moved to run/)"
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

  local badge
  badge=$(format_status_badge "$status")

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
    status_display=$(format_status_badge "$status")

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
  status               Interactive live explorer (Running, Pending, Recent; 1s refresh) or static table
  start                Start background daemon watching Sync directory (holds pre-existing queue)
  stop                 Stop background daemon (incoming scripts stay in queue; active job finishes)
  restart              Restart background daemon cleanly while preserving hold.list
  live [id]            Stream running job from line 1 (or live console with current buffer; Ctrl+C to detach)
  kill [id]            Abort active foreground script or specific detached tmux job (<id>)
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
