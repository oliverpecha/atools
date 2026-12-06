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

# Parse '# abash: detach [id=<name>]' directive from script header (first 5 lines)
parse_detach_directive() {
  local filepath="$1"
  local line
  line=$(head -n 5 "$filepath" 2>/dev/null | grep -E '^[[:space:]]*#[[:space:]]*abash:[[:space:]]*detach([[:space:]]|$)' | head -n 1 || true)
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
  if [ "$secs" -lt 0 ] 2>/dev/null; then
    secs=0
  fi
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
    IFS=$'\t' read -r sha ts_utc fname start_s tmux_sess label < "$meta_file" || continue
    [ -n "$sha" ] || continue
    if [ -f "$DETACHED_DIR/$sha.done" ]; then
      rm -f "$meta_file" 2>/dev/null || true
      continue
    fi
    if ! tmux -L "$TMUX_SOCKET" has-session -t "$tmux_sess" 2>/dev/null; then
      printf "rc=137\tend=%s\n" "$(date -u '+%Y-%m-%d %H:%M:%S')" > "$DETACHED_DIR/$sha.done"
      if [ -f "$LOG_INDEX" ]; then
        awk -F'\t' -v OFS='\t' -v id="$sha" '$1 == id && $3 == "DETACHED" { $3 = "FAIL" } { print }' "$LOG_INDEX" > "$LOG_INDEX.tmp" && mv -f "$LOG_INDEX.tmp" "$LOG_INDEX"
      fi
      rm -f "$meta_file" 2>/dev/null || true
    fi
  done
}

# List active detached jobs: sha \t label \t fname \t start_s \t tmux_sess
list_active_detached() {
  [ -d "$DETACHED_DIR" ] || return 0
  local meta_file
  for meta_file in "$DETACHED_DIR"/*.meta; do
    [ -f "$meta_file" ] || continue
    local sha ts_utc fname start_s tmux_sess label
    IFS=$'\t' read -r sha ts_utc fname start_s tmux_sess label < "$meta_file" || continue
    [ -n "$sha" ] || continue
    if [ -f "$DETACHED_DIR/$sha.done" ]; then
      continue
    fi
    if tmux -L "$TMUX_SOCKET" has-session -t "$tmux_sess" 2>/dev/null; then
      printf "%s\t%s\t%s\t%s\t%s\n" "$sha" "${label:--}" "$fname" "${start_s:-0}" "$tmux_sess"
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

  local today_utc yesterday_utc now_epoch target_epoch diff short_d
  today_utc=$(date -u '+%Y-%m-%d')
  yesterday_utc=$(date -u -d 'yesterday' '+%Y-%m-%d' 2>/dev/null || date -u -v-1d '+%Y-%m-%d' 2>/dev/null || echo "")
  now_epoch=$(date -u '+%s')
  target_epoch=$(date -u -d "$raw_ts" '+%s' 2>/dev/null || echo "")
  short_d=$(date -u -d "$d_part" '+%b %d' 2>/dev/null || echo "$d_part")

  local date_label="$short_d"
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
      date_label="Yest"
    else
      date_label="$short_d"
    fi
  else
    if [ "$d_part" = "$today_utc" ]; then
      date_label="Today"
    elif [ "$d_part" = "$yesterday_utc" ]; then
      date_label="Yest"
    else
      date_label="$short_d"
    fi
  fi

  printf "%-15s" "$date_label $t_part"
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

  printf "%-15s" "-"
}

format_landed_clock() {
  local fname="$1"
  local ep
  ep=$(get_file_epoch "$fname")
  if [ -n "$ep" ] && [ "$ep" -gt 0 ] 2>/dev/null; then
    date -u -d "@$ep" '+%H:%M:%S UTC' 2>/dev/null || date -u -r "$ep" '+%H:%M:%S UTC' 2>/dev/null || echo "-"
    return
  fi
  echo "-"
}

# Lookup emoji for provider key from $PROVIDERS_CONF (case-insensitive)
lookup_provider_emoji() {
  local key="${1:-}"
  [ -n "$key" ] || return 1
  [ -f "$PROVIDERS_CONF" ] || return 1
  key=$(printf '%s' "$key" | tr '[:upper:]' '[:lower:]')
  awk -F'=' -v k="$key" '
    /^[[:space:]]*(#|$)/ { next }
    {
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", $1)
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", $2)
      if (tolower($1) == k && $2 != "") { print $2; exit }
    }
  ' "$PROVIDERS_CONF" 2>/dev/null
}

# Resolve provider emoji from `# abash: ... provider=<name>` (first 5 lines) or `gemini-code*` filename
resolve_provider_emoji() {
  local orig_fname="$1"
  local fpath=""
  if [ -f "$SYNC_DIR/$orig_fname" ]; then
    fpath="$SYNC_DIR/$orig_fname"
  elif [ -f "$RUN_DIR/$orig_fname" ]; then
    fpath="$RUN_DIR/$orig_fname"
  fi

  local prov=""
  if [ -n "$fpath" ]; then
    prov=$(head -n 5 "$fpath" 2>/dev/null | grep -E '^[[:space:]]*#[[:space:]]*abash:' | grep -oE 'provider=[A-Za-z0-9_.-]+' | head -n 1 | cut -d= -f2 || true)
  fi
  if [ -z "$prov" ] && [[ "$orig_fname" == gemini-code* ]]; then
    prov="gemini"
  fi
  if [ -n "$prov" ]; then
    local em
    em=$(lookup_provider_emoji "$prov" || true)
    if [ -n "$em" ]; then
      printf "%s" "$em"
      return 0
    fi
  fi
  return 1
}

format_provider_prefix() {
  local orig_fname="$1"
  local em=""
  em=$(resolve_provider_emoji "$orig_fname" || true)
  if [ -n "$em" ]; then
    printf "%s " "$em"
  else
    printf "   "
  fi
}

# Rename script output .txt report(s) in $SCRIPT_OUTPUT_DIR to *_OK.txt or *_FAIL.txt
suffix_run_outputs() {
  local status="$1"
  local orig_fname="$2"
  local sha="$3"
  local marker="${4:-}"
  [ -d "$SCRIPT_OUTPUT_DIR" ] || return 0
  [ "$status" = "OK" ] || [ "$status" = "FAIL" ] || return 0

  local candidates=()
  local f
  if [ -n "$marker" ] && [ -f "$marker" ]; then
    while IFS= read -r -d '' f; do
      candidates+=("$f")
    done < <(find "$SCRIPT_OUTPUT_DIR" -mindepth 1 -maxdepth 1 -type f -name '*.txt' -newer "$marker" -print0 2>/dev/null)
  fi

  local disp_fn stem
  disp_fn=$(resolve_desired_filename "$orig_fname" "$sha")
  stem="${disp_fn%.sh}"
  if [ -n "$stem" ] && [ -f "$SCRIPT_OUTPUT_DIR/${stem}.txt" ]; then
    candidates+=("$SCRIPT_OUTPUT_DIR/${stem}.txt")
  fi

  local orig_stem="${orig_fname%.sh}"
  if [ -n "$orig_stem" ] && [ -f "$SCRIPT_OUTPUT_DIR/${orig_stem}.txt" ]; then
    candidates+=("$SCRIPT_OUTPUT_DIR/${orig_stem}.txt")
  fi

  for f in "${candidates[@]}"; do
    [ -f "$f" ] || continue
    local base
    base=$(basename "$f")
    if [[ "$base" == *_OK.txt || "$base" == *_FAIL.txt ]]; then
      continue
    fi
    local target="${f%.txt}_${status}.txt"
    mv -f "$f" "$target" 2>/dev/null || true
  done
}

# Discover redirected stdout log file for an external tmux session (read-only via /proc)
resolve_ext_tmux_log() {
  local sock="$1"
  local sess="$2"
  local pane_pid
  pane_pid=$(tmux -L "$sock" list-panes -t "$sess" -F '#{pane_pid}' 2>/dev/null | head -n 1 || true)
  [ -n "$pane_pid" ] || return 1

  local queue=("$pane_pid")
  local idx=0
  while [ "$idx" -lt "${#queue[@]}" ]; do
    local p="${queue[$idx]}"
    idx=$((idx + 1))
    local fd1=""
    fd1=$(readlink "/proc/$p/fd/1" 2>/dev/null || true)
    if [ -n "$fd1" ] && [ -f "$fd1" ] && [[ "$fd1" != /dev/* ]]; then
      echo "$fd1"
      return 0
    fi
    local c
    for c in $(pgrep -P "$p" 2>/dev/null || true); do
      queue+=("$c")
    done
  done
  return 1
}

# Resolve desired filename declared via `▶ <name>.sh` in script header or early output log
resolve_desired_filename() {
  local orig_fname="$1"
  local sha="${2:-}"
  local cand=""

  if [ -f "$SYNC_DIR/$orig_fname" ]; then
    cand=$(head -n 12 "$SYNC_DIR/$orig_fname" 2>/dev/null | grep -oE '▶[[:space:]]+[A-Za-z0-9_.-]+\.sh' | head -n 1 | awk '{print $2}' || true)
  fi
  if [ -z "$cand" ] && [ -f "$RUN_DIR/$orig_fname" ]; then
    cand=$(head -n 12 "$RUN_DIR/$orig_fname" 2>/dev/null | grep -oE '▶[[:space:]]+[A-Za-z0-9_.-]+\.sh' | head -n 1 | awk '{print $2}' || true)
  fi
  if [ -z "$cand" ] && [ -n "$sha" ] && [ -f "$OUTPUT_DIR/$sha.log" ]; then
    cand=$(head -n 5 "$OUTPUT_DIR/$sha.log" 2>/dev/null | grep -oE '▶[[:space:]]+[A-Za-z0-9_.-]+\.sh' | head -n 1 | awk '{print $2}' || true)
  fi

  if [ -n "$cand" ]; then
    echo "$cand"
  else
    echo "$orig_fname"
  fi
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
SCRIPT_OUTPUT_DIR="$8"
DECLARED_STEM="$9"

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

printf "\n==== DETACHED LOG END: %s | [%s] (rc=%d, %ds) | %s UTC ====\n" "$ARCHIVED_FNAME" "$ST" "$RC" "$DUR" "$END_UTC" >> "$OUT_LOG"
printf "rc=%d\tend=%s\tdur=%d\n" "$RC" "$END_UTC" "$DUR" > "$DETACHED_DIR/$SHA.done"

if [ -n "$SCRIPT_OUTPUT_DIR" ] && [ -d "$SCRIPT_OUTPUT_DIR" ]; then
  if [ -n "$DECLARED_STEM" ] && [ -f "$SCRIPT_OUTPUT_DIR/${DECLARED_STEM}.txt" ]; then
    mv -f "$SCRIPT_OUTPUT_DIR/${DECLARED_STEM}.txt" "$SCRIPT_OUTPUT_DIR/${DECLARED_STEM}_${ST}.txt" 2>/dev/null || true
  fi
fi

if [ -f "$LOG_INDEX" ]; then
  awk -F'\t' -v OFS='\t' -v id="$SHA" -v st="$ST" '$1 == id && $3 == "DETACHED" { $3 = st } { print }' "$LOG_INDEX" > "$LOG_INDEX.tmp.$SHA" && mv -f "$LOG_INDEX.tmp.$SHA" "$LOG_INDEX"
fi
rm -f "$DETACHED_DIR/$SHA.meta" "$DETACHED_DIR/$SHA.runner.sh" 2>/dev/null || true
WRAP_EOF
    chmod +x "$wrapper"

    printf "==== DETACHED LOG START: %s | ID: %s | Label: %s | %s UTC ====\n" "$archived_fname" "$sha" "$label_disp" "$ts_utc" >> "$OUTPUT_DIR/$sha.log"
    printf "\n${BOLD}${CYAN}==== [DETACHED] %s | ID: %s | Label: %s | Session: %s | %s UTC ====${RESET}\n" "$archived_fname" "$sha" "$label_disp" "$tmux_sess" "$ts_utc" >> "$LIVE_STREAM"

    local det_disp det_stem
    det_disp=$(resolve_desired_filename "$archived_fname" "")
    det_stem="${det_disp%.sh}"
    tmux -L "$TMUX_SOCKET" new-session -d -s "$tmux_sess" "bash '$wrapper' '$sha' '$destpath' '$archived_fname' '$start_s' '$OUTPUT_DIR/$sha.log' '$LOG_INDEX' '$DETACHED_DIR' '$SCRIPT_OUTPUT_DIR' '$det_stem'"
    printf "%s\t%s\tDETACHED\t%s\n" "$sha" "$ts_utc" "$archived_fname" >> "$LOG_INDEX"

    flock -u "$lock_fd" 2>/dev/null || true
    eval "exec ${lock_fd}>&-"

    echo "$sha"
    return 0
  fi
  local out_mark="$ABASH_DIR/.outmark.$sha.$$"
  touch "$out_mark" 2>/dev/null || true
  local _hdr _prov _sess _sym _reg_out _reg_sym="" _reg_glyph="" _reg_sess=""
  _hdr=$(head -n 5 "$destpath" 2>/dev/null | grep -E '^[[:space:]]*#[[:space:]]*abash:' | head -n 1 || true)
  _prov=$(printf '%s' "$_hdr" | grep -oE 'provider=[A-Za-z0-9_.-]+' | head -n 1 | cut -d= -f2 || true)
  [ -z "$_prov" ] && [[ "$archived_fname" == gemini-code* ]] && _prov="gemini"
  _sess=$(printf '%s' "$_hdr" | grep -oE 'session=[A-Za-z0-9_.-]+' | head -n 1 | cut -d= -f2 || true)
  _sym=$(printf '%s' "$_hdr" | grep -oE 'symbol=[A-Za-z0-9_.-]+' | head -n 1 | cut -d= -f2 || true)
  if [ -n "$_sess" ] || [ -n "$_sym" ]; then
    _reg_out=$(/root/atools/bin/abash-registry assign --provider "$_prov" --session "$_sess" --symbol "${_sym:-tbd}" 2>/dev/null || true)
    if [ -n "$_reg_out" ]; then
      _reg_sym=$(printf '%s' "$_reg_out" | cut -f1)
      _reg_glyph=$(printf '%s' "$_reg_out" | cut -f2)
      _reg_sess=$(printf '%s' "$_reg_out" | cut -f3)
      local _tbd_banner=""
      if [ -z "$_sym" ] || [ "$_sym" = "tbd" ]; then
        local _clean_sess="${_reg_sess//_/ }"
        _tbd_banner="[ABASH SYMBOL ASSIGNED] session=${_reg_sess} -> symbol=${_reg_sym} (${_reg_glyph}).
1) STOP using symbol=tbd; put 'symbol=${_reg_sym}' in the # abash: header of all subsequent scripts in this thread.
2) Identity Tag: Your assigned symbol ${_reg_glyph} (callsign: agent ${_reg_sym}) is your unique tag for this thread; user and inter-agent messages will use it to address you.
3) In your very next reply, explicitly ask the user to rename this chat topic title to: \"${_reg_glyph} ${_clean_sess}\""
        printf "%s\n\n" "$_tbd_banner" >> "$OUTPUT_DIR/$sha.log"
        printf "%s\n" "$_tbd_banner" >> "$LIVE_STREAM"
      else
        printf "[abash] session=%s -> symbol=%s (%s)\n" "$_reg_sess" "$_reg_sym" "$_reg_glyph" >> "$OUTPUT_DIR/$sha.log"
      fi
    fi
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

  suffix_run_outputs "$status" "$archived_fname" "$sha" "$out_mark"
  if [ -n "${_tbd_banner:-}" ] && [ -d "$SCRIPT_OUTPUT_DIR" ]; then
    local _out_f _tmp_f
    while IFS= read -r -d '' _out_f; do
      _tmp_f="${_out_f}.tbd_tmp.$$"
      { printf "%s\n\n" "$_tbd_banner"; cat "$_out_f"; } > "$_tmp_f" && mv "$_tmp_f" "$_out_f"
    done < <(find "$SCRIPT_OUTPUT_DIR" -mindepth 1 -maxdepth 1 -type f -name '*.txt' -newer "$out_mark" -print0 2>/dev/null)
  fi
  rm -f "$out_mark" 2>/dev/null || true
  printf "%s\t%s\t%s\t%s\n" "$sha" "$ts_utc" "$status" "$archived_fname" >> "$LOG_INDEX"
  local _disp_fn
  _disp_fn=$(resolve_desired_filename "$archived_fname" "$sha" 2>/dev/null || echo "$archived_fname")
  mkdir -p /home/syncer/Sync/abash/session_registry
  printf "%s\t%s\t%s\t%s\t%s\t%s\n" "$sha" "$status" "${_prov:-unknown}" "${_reg_sym:-}" "${_reg_glyph:-}" "$_disp_fn" > /home/syncer/Sync/abash/session_registry/latest.tsv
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

# Attach/stream a specific run ID or external tmux session (`sock:sess`) from line 1
stream_run_from_start() {
  local target_sha="$1"

  if [[ "$target_sha" == *:* ]]; then
    local ext_sock="${target_sha%%:*}"
    local ext_sess="${target_sha#*:}"
    local ext_log=""
    ext_log=$(resolve_ext_tmux_log "$ext_sock" "$ext_sess" || true)
    if [ -n "$ext_log" ] && [ -f "$ext_log" ]; then
      echo -e "${BOLD}${CYAN}--- Streaming external tmux ($ext_sock:$ext_sess -> $ext_log) from start (Ctrl+C or q to detach safely) ---${RESET}"
      (
        set +e
        local tpid=""
        trap '[ -n "$tpid" ] && kill "$tpid" 2>/dev/null || true; exit 0' INT TERM
        tail -n +1 -f "$ext_log" &
        tpid=$!
        while kill -0 "$tpid" 2>/dev/null; do
          if ! tmux -L "$ext_sock" has-session -t "$ext_sess" 2>/dev/null; then
            sleep 0.2
            kill "$tpid" 2>/dev/null || true
            break
          fi
          if [ -t 0 ]; then
            local skey=""
            IFS= read -rsn1 -t 0.25 skey
            if [ "$skey" = "q" ] || [ "$skey" = "Q" ] || [ "$skey" = $'\x03' ]; then
              kill "$tpid" 2>/dev/null || true
              break
            fi
          else
            sleep 0.25
          fi
        done
        wait "$tpid" 2>/dev/null || true
      ) || true
      echo ""
      echo -e "${BOLD}${CYAN}--- Detached from external stream ($ext_sock:$ext_sess) ---${RESET}"
      return 0
    fi
    echo -e "${BOLD}${CYAN}--- External tmux pane capture ($ext_sock:$ext_sess) ---${RESET}"
    tmux -L "$ext_sock" capture-pane -pt "$ext_sess" -S -200 2>/dev/null || echo "(no pane output)"
    return 0
  fi

  local logfile="$OUTPUT_DIR/$target_sha.log"
  if [ ! -f "$logfile" ]; then
    echo -e "${RED}❌ Log file not found for ID: $target_sha${RESET}"
    return 1
  fi

  echo -e "${BOLD}${CYAN}--- Streaming $target_sha from start (Press Ctrl+C or q to detach) ---${RESET}"
  (
    set +e
    local tpid=""
    trap '[ -n "$tpid" ] && kill "$tpid" 2>/dev/null || true; exit 0' INT TERM
    tail -n +1 -f "$logfile" &
    tpid=$!
    while kill -0 "$tpid" 2>/dev/null; do
      local still_running=0
      if [ -f "$ACTIVE_FILE" ] && grep -q "ID: $target_sha " "$ACTIVE_FILE" 2>/dev/null; then
        still_running=1
      elif [ -f "$DETACHED_DIR/$target_sha.meta" ] && [ ! -f "$DETACHED_DIR/$target_sha.done" ]; then
        still_running=1
      fi
      if [ "$still_running" -eq 0 ]; then
        sleep 0.2
        kill "$tpid" 2>/dev/null || true
        break
      fi
      if [ -t 0 ]; then
        local skey=""
        IFS= read -rsn1 -t 0.25 skey
        if [ "$skey" = "q" ] || [ "$skey" = "Q" ] || [ "$skey" = $'\x03' ]; then
          kill "$tpid" 2>/dev/null || true
          break
        fi
      else
        sleep 0.25
      fi
    done
    wait "$tpid" 2>/dev/null || true
  ) || true
  echo ""
  echo -e "${BOLD}${CYAN}--- Detached from stream ($target_sha) ---${RESET}"
}

# Collect running jobs (FG + DETACH + external tmux sockets) into _RUN_ROWS
collect_running_jobs() {
  _RUN_ROWS=()
  local now_s
  now_s=$(date +%s)

  if [[ -f "$ACTIVE_PID_FILE" && -s "$ACTIVE_PID_FILE" ]]; then
    local apid
    apid=$(tr -d '[:space:]' < "$ACTIVE_PID_FILE" 2>/dev/null || true)
    if [[ -n "$apid" ]] && kill -0 "$apid" 2>/dev/null; then
      local jdesc="" fg_sha="active" fg_fname="active" el_s=0
      if [ -f "$ACTIVE_FILE" ]; then
        jdesc=$(cat "$ACTIVE_FILE" 2>/dev/null || true)
      fi
      fg_fname=$(echo "$jdesc" | awk '{print $1}')
      if [[ "$jdesc" =~ ID:[[:space:]]*([0-9a-f]{7}) ]]; then
        fg_sha="${BASH_REMATCH[1]}"
      fi
      if [ -d "/proc/$apid" ]; then
        local pstart
        pstart=$(stat -c %Y "/proc/$apid" 2>/dev/null || echo "$now_s")
        el_s=$((now_s - pstart))
      fi
      _RUN_ROWS+=("$(printf "FG\t%s\tPID:%s\t%s\t%s\t%s" "$fg_sha" "$apid" "$fg_fname" "$el_s" "")")
    fi
  fi

  local dline
  while IFS= read -r dline; do
    [ -n "$dline" ] || continue
    local d_sha d_label d_fname d_start d_sess
    IFS=$'\t' read -r d_sha d_label d_fname d_start d_sess <<< "$dline"
    local el_s=$((now_s - ${d_start:-$now_s}))
    _RUN_ROWS+=("$(printf "DETACH\t%s\t%s\t%s\t%s\t%s" "$d_sha" "$d_label" "$d_fname" "$el_s" "")")
  done < <(list_active_detached)

  if [ -n "$EXTRA_TMUX_SOCKETS" ] && command -v tmux >/dev/null 2>&1; then
    local sock
    for sock in $EXTRA_TMUX_SOCKETS; do
      [ "$sock" = "$TMUX_SOCKET" ] && continue
      local sname screated
      while IFS=$'\t' read -r sname screated; do
        [ -n "$sname" ] || continue
        local el_s=$((now_s - ${screated:-$now_s}))
        _RUN_ROWS+=("$(printf "EXT\t%s:%s\ttmux:%s\t%s\t%s\t%s" "$sock" "$sname" "$sock" "$sname" "$el_s" "")")
      done < <(tmux -L "$sock" list-sessions -F $'#{session_name}\t#{session_created}' 2>/dev/null || true)
    done
  fi
}

render_status_frame() {
  local interactive="${1:-0}"
  local sel_idx="${2:-0}"
  local meta_out="${3:-}"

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

  _RUN_ROWS=()
  collect_running_jobs

  local pending_oldest_first=()
  local fn
  while IFS= read -r fn; do
    if [ -n "$fn" ]; then
      pending_oldest_first+=("$fn")
    fi
  done < <(get_sorted_pending)

  if [ -f "$LOG_INDEX" ]; then
    total_runs=$(wc -l < "$LOG_INDEX" 2>/dev/null | tr -d ' ')
  else
    total_runs=0
  fi

  _STATUS_ITEMS=()
  if [ -n "$meta_out" ]; then
    : > "$meta_out"
  fi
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
  echo -e " Running Jobs:    ${#_RUN_ROWS[@]}"
  echo -e " Queue Pending:   ${#pending_oldest_first[@]}"

  # Running section: only shown when at least one script/session is running
  if [ "${#_RUN_ROWS[@]}" -gt 0 ]; then
    echo ""
    echo -e " ${BOLD}[● RUNNING]${RESET}"
    echo "----------------------------------------------------------------------------------------------------"
    printf "    %-7s  %-7s  %-14s     %-41s  %s\n" "ID" "MODE" "LABEL/PID" "FILENAME" "ELAPSED"
    echo "----------------------------------------------------------------------------------------------------"
    local preview_id="" preview_mode=""
    local rline
    for rline in "${_RUN_ROWS[@]}"; do
      local r_mode r_sha r_lbl r_fn r_els r_last
      IFS=$'\t' read -r r_mode r_sha r_lbl r_fn r_els r_last <<< "$rline"
      local meta_rec
      meta_rec=$(printf "running\t%s\t%s\t%s" "$r_sha" "$r_mode" "$r_fn")
      _STATUS_ITEMS+=("$meta_rec")
      if [ -n "$meta_out" ]; then
        printf "%s\n" "$meta_rec" >> "$meta_out"
      fi

      local is_sel=0
      if [ "$interactive" -eq 1 ] && [ "$row_idx" -eq "$sel_idx" ]; then
        is_sel=1
        preview_id="$r_sha"
        preview_mode="$r_mode"
      fi
      if [ -z "$preview_id" ]; then
        preview_id="$r_sha"
        preview_mode="$r_mode"
      fi

      local gutter="   "
      if [ "$is_sel" -eq 1 ]; then
        gutter=" ${CYAN}❯${RESET} "
      fi
      local disp_fn prov_pfx el_fmt fn_t lbl_t id_disp mode_c
      if [ "$r_mode" = "EXT" ]; then
        disp_fn="$r_fn"
        prov_pfx="   "
        id_disp=$(truncate_str "${r_sha%%:*}" 7)
        mode_c="${BLUE}EXT${RESET}    "
      else
        disp_fn=$(resolve_desired_filename "$r_fn" "$r_sha")
        prov_pfx=$(format_provider_prefix "$r_fn")
        id_disp="$r_sha"
        if [ "$r_mode" = "DETACH" ]; then
          mode_c="${CYAN}DETACH${RESET} "
        else
          mode_c="${YELLOW}FG${RESET}     "
        fi
      fi
      el_fmt=$(format_elapsed_compact "$r_els")
      fn_t=$(truncate_str "$disp_fn" 41)
      lbl_t=$(truncate_str "$r_lbl" 14)

      if [ "$is_sel" -eq 1 ]; then
        printf "%b${BOLD}${GREEN}%-7s${RESET}  %b  %-14s  %s${BOLD}%-41s${RESET}  ${GREEN}%s${RESET}\n" "$gutter" "$id_disp" "$mode_c" "$lbl_t" "$prov_pfx" "$fn_t" "$el_fmt"
        if [ "$r_mode" != "EXT" ] && [ "$disp_fn" != "$r_fn" ]; then
          printf "      ${CYAN}└─${RESET} src: %s | landed: %s\n" "$r_fn" "$(format_landed_clock "$r_fn")"
        fi
      else
        printf "%b%-7s  %b  %-14s  %s%-41s  ${GREEN}%s${RESET}\n" "$gutter" "$id_disp" "$mode_c" "$lbl_t" "$prov_pfx" "$fn_t" "$el_fmt"
      fi
      row_idx=$((row_idx + 1))
    done

    echo "----------------------------------------------------------------------------------------------------"
    if [ "$preview_mode" = "EXT" ]; then
      local ex_sock="${preview_id%%:*}"
      local ex_sess="${preview_id#*:}"
      local ex_log=""
      ex_log=$(resolve_ext_tmux_log "$ex_sock" "$ex_sess" || true)
      if [ -n "$ex_log" ] && [ -f "$ex_log" ]; then
        echo -e " ${CYAN}Running Output (last 10 lines — $(basename "$ex_log")):${RESET}"
        tail -n 10 "$ex_log" 2>/dev/null | tr '\r\t' '  ' | sed 's/^/   │ /'
      else
        echo -e " ${CYAN}Running Output (last 10 lines — tmux -L $ex_sock $ex_sess):${RESET}"
        local cap=""
        cap=$(tmux -L "$ex_sock" capture-pane -pt "$ex_sess" 2>/dev/null | grep -v '^[[:space:]]*$' | tail -n 10 || true)
        if [ -n "$cap" ]; then
          printf "%s\n" "$cap" | tr '\r\t' '  ' | sed 's/^/   │ /'
        else
          echo "   │ (external tmux session; no terminal output captured)"
        fi
      fi
    else
      echo -e " ${CYAN}Running Output (last 10 lines):${RESET}"
      local plog="$OUTPUT_DIR/$preview_id.log"
      if [ -f "$plog" ] && [ -s "$plog" ]; then
        tail -n 10 "$plog" 2>/dev/null | tr '\r\t' '  ' | sed 's/^/   │ /'
      else
        echo "   │ (waiting for output...)"
      fi
    fi
  fi

  # Pending section
  echo ""
  echo -e " ${BOLD}[⏳ PENDING]${RESET}"
  echo "----------------------------------------------------------------------------------------------------"
  printf "    %-8s %-15s     %-46s  %s\n" "QUEUE #" "LANDED (UTC)" "FILENAME (NEWEST FIRST)" "STATE"
  echo "----------------------------------------------------------------------------------------------------"
  local count=${#pending_oldest_first[@]}
  if [ "$count" -gt 0 ]; then
    local idx
    for ((idx = count - 1; idx >= 0; idx--)); do
      local item="${pending_oldest_first[$idx]}"
      local cur_num=$((idx + 1))
      local meta_rec
      meta_rec=$(printf "pending\t%s\t%s\t%s" "$cur_num" "$item" "$item")
      _STATUS_ITEMS+=("$meta_rec")
      if [ -n "$meta_out" ]; then
        printf "%s\n" "$meta_rec" >> "$meta_out"
      fi

      local is_sel=0
      if [ "$interactive" -eq 1 ] && [ "$row_idx" -eq "$sel_idx" ]; then
        is_sel=1
      fi
      local gutter="   "
      if [ "$is_sel" -eq 1 ]; then
        gutter=" ${CYAN}❯${RESET} "
      fi
      local disp_fn prov_pfx landed_aligned fn_trunc state_label
      disp_fn=$(resolve_desired_filename "$item" "")
      prov_pfx=$(format_provider_prefix "$item")
      landed_aligned=$(parse_landed_time "$item")
      fn_trunc=$(truncate_str "$disp_fn" 46)
      state_label="⏳ Queued"
      if [ -f "$HOLD_FILE" ] && grep -Fxq "$item" "$HOLD_FILE" 2>/dev/null; then
        state_label="⏸️  On hold"
      fi
      if [ "$is_sel" -eq 1 ]; then
        printf "%b${BOLD}#%-7d %s  %s%-46s  %s${RESET}\n" "$gutter" "$cur_num" "$landed_aligned" "$prov_pfx" "$fn_trunc" "$state_label"
        if [ "$disp_fn" != "$item" ]; then
          printf "      ${CYAN}└─${RESET} src: %s | landed: %s\n" "$item" "$(format_landed_clock "$item")"
        fi
      else
        printf "%b#%-7d %s  %s%-46s  %s\n" "$gutter" "$cur_num" "$landed_aligned" "$prov_pfx" "$fn_trunc" "$state_label"
      fi
      row_idx=$((row_idx + 1))
    done
  else
    echo -e "    ${GREEN}✨ All snippets executed. Queue is clean.${RESET}"
  fi

  # Recent section (Last 10 processed)
  echo ""
  echo -e " ${BOLD}[○ RECENT (Last 10 Processed)]${RESET}"
  echo "----------------------------------------------------------------------------------------------------"
  printf "    %-7s  %-15s     %-51s  %s\n" "ID" "RUN (UTC)" "FILENAME" "EXIT"
  echo "----------------------------------------------------------------------------------------------------"
  if [ -s "$LOG_INDEX" ]; then
    local recent_lines
    recent_lines=$(tail -n 10 "$LOG_INDEX" | tac)
    local sha ts status fname
    while IFS=$'\t' read -r sha ts status fname; do
      [ -z "$sha" ] && continue
      local meta_rec
      meta_rec=$(printf "recent\t%s\t%s\t%s" "$sha" "$status" "$fname")
      _STATUS_ITEMS+=("$meta_rec")
      if [ -n "$meta_out" ]; then
        printf "%s\n" "$meta_rec" >> "$meta_out"
      fi

      local is_sel=0
      if [ "$interactive" -eq 1 ] && [ "$row_idx" -eq "$sel_idx" ]; then
        is_sel=1
      fi
      local gutter="   "
      if [ "$is_sel" -eq 1 ]; then
        gutter=" ${CYAN}❯${RESET} "
      fi

      ts="${ts// UTC/}"
      ts="${ts//UTC/}"
      ts=$(echo "$ts" | xargs)

      local disp_fn prov_pfx run_aligned fn_trunc status_display
      disp_fn=$(resolve_desired_filename "$fname" "$sha")
      prov_pfx=$(format_provider_prefix "$fname")
      run_aligned=$(format_aligned_date "$ts")
      fn_trunc=$(truncate_str "$disp_fn" 51)
      status_display=$(format_status_badge "$status")

      if [ "$is_sel" -eq 1 ]; then
        printf "%b${BOLD}%-7s${RESET}  %s  %s${BOLD}%-51s${RESET}  %b\n" "$gutter" "$sha" "$run_aligned" "$prov_pfx" "$fn_trunc" "$status_display"
        if [ "$disp_fn" != "$fname" ]; then
          printf "      ${CYAN}└─${RESET} src: %s | landed: %s\n" "$fname" "$(format_landed_clock "$fname")"
        fi
      else
        printf "%b%-7s  %s  %s%-51s  %b\n" "$gutter" "$sha" "$run_aligned" "$prov_pfx" "$fn_trunc" "$status_display"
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
  render_status_frame 0 0 ""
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

  if [[ ! -t 0 || ! -t 1 ]] || [[ -n "${ABASH_NONINTERACTIVE:-}" ]] || ! command -v python3 >/dev/null 2>&1; then
    _cmd_status_render "$@"
    return 0
  fi

  local py_code=""
  IFS= read -r -d '' py_code << 'PYSTATUS' || true
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import termios
import time
import tty

self_bin, repo_src = sys.argv[1], sys.argv[2]
sys.path.insert(0, repo_src)
try:
    from core.terminal import clip_visible, physical_rows
except Exception:
    _ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
    def clip_visible(line: str, width: int) -> str:
        plain = _ANSI_RE.sub("", line)
        return line if len(plain) <= width else plain[:width]
    def physical_rows(lines, cols: int) -> int:
        return sum(max(1, (len(_ANSI_RE.sub("", ln)) - 1) // max(1, cols) + 1) if ln else 1 for ln in lines)

fd = sys.stdin.fileno()
old_tty = termios.tcgetattr(fd)

def enter_cbreak():
    tty.setcbreak(fd)
    attrs = termios.tcgetattr(fd)
    attrs[0] &= ~(termios.ICRNL | termios.INLCR | termios.IGNCR)
    termios.tcsetattr(fd, termios.TCSADRAIN, attrs)

def restore_tty():
    try:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_tty)
    except Exception:
        pass

def run_foreground_child(cmd):
    prev_int = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        subprocess.run(cmd, preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
    finally:
        signal.signal(signal.SIGINT, prev_int)

def read_key(timeout: float = 1.0) -> str:
    try:
        ready, _, _ = select.select([fd], [], [], max(0.0, timeout))
        if not ready:
            return ""
        first = os.read(fd, 1)
        if not first:
            return "\x04"
        if first != b"\x1b":
            return first.decode("utf-8", errors="replace")
        seq = bytearray(first)
        deadline = time.monotonic() + 0.08
        while time.monotonic() < deadline:
            remain = deadline - time.monotonic()
            if not select.select([fd], [], [], max(0.0, remain))[0]:
                break
            seq.extend(os.read(fd, 32))
            if len(seq) >= 3 and seq[-1] in b"ABCDabcdefghABCDEFGH~":
                break
        return seq.decode("utf-8", errors="replace")
    except KeyboardInterrupt:
        return "\x03"

tmp_meta_fd, tmp_meta = tempfile.mkstemp(prefix="abash_status_meta.")
os.close(tmp_meta_fd)

sel_idx = 0
prev_lines = 0

def clear_frame():
    global prev_lines
    if prev_lines > 0:
        sys.stdout.write(f"\r\033[{prev_lines}A\033[J")
        sys.stdout.flush()
        prev_lines = 0

def fetch_frame(idx: int):
    res = subprocess.run(
        [self_bin, "__status_frame", "1", str(idx), tmp_meta],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    items = []
    if os.path.isfile(tmp_meta):
        with open(tmp_meta, "r", encoding="utf-8", errors="replace") as fh:
            for ln in fh:
                ln = ln.rstrip("\n")
                if ln:
                    parts = ln.split("\t")
                    if len(parts) >= 4:
                        items.append(parts)
    return res.stdout.splitlines(), items

try:
    enter_cbreak()
    while True:
        term_cols, _ = shutil.get_terminal_size((100, 30))
        term_cols = max(40, term_cols)
        rule_w = max(20, term_cols - 1)

        lines, items = fetch_frame(sel_idx)
        if items and sel_idx >= len(items):
            sel_idx = len(items) - 1
            lines, items = fetch_frame(sel_idx)
        elif not items:
            sel_idx = 0

        clipped = [clip_visible(ln, rule_w) for ln in lines]
        content = "\n".join(f"\r\033[2K{ln}" for ln in clipped)
        if prev_lines > 0:
            sys.stdout.write(f"\r\033[{prev_lines}A\033[J")
        sys.stdout.write(content + "\n")
        sys.stdout.flush()
        prev_lines = physical_rows(clipped, term_cols)

        k = read_key(timeout=1.0)
        if not k:
            continue
        if k in ("\x1b[A", "\x1bOA", "w", "W"):
            if sel_idx > 0:
                sel_idx -= 1
        elif k in ("\x1b[B", "\x1bOB", "s", "S"):
            if items and sel_idx < len(items) - 1:
                sel_idx += 1
        elif k in ("\r", "\n", "a", "A"):
            if items:
                itype, iid, imode, ifname = items[sel_idx][:4]
                clear_frame()
                restore_tty()
                try:
                    if itype == "running":
                        run_foreground_child([self_bin, "live", iid])
                    elif itype == "recent":
                        run_foreground_child([self_bin, iid])
                    elif itype == "pending":
                        run_foreground_child([self_bin, "cat", iid])
                finally:
                    enter_cbreak()
        elif k in ("o", "O"):
            if items:
                itype, iid, imode, ifname = items[sel_idx][:4]
                clear_frame()
                restore_tty()
                try:
                    if itype in ("running", "recent"):
                        run_foreground_child([self_bin, iid])
                    elif itype == "pending":
                        run_foreground_child([self_bin, "cat", iid])
                finally:
                    enter_cbreak()
        elif k in ("r", "R"):
            if items:
                itype, iid, imode, ifname = items[sel_idx][:4]
                if itype in ("pending", "recent"):
                    clear_frame()
                    restore_tty()
                    try:
                        if itype == "pending":
                            run_foreground_child([self_bin, "run", iid])
                        else:
                            run_foreground_child([self_bin, "retry", iid])
                        time.sleep(0.5)
                    finally:
                        enter_cbreak()
        elif k in ("k", "K"):
            if items:
                itype, iid, imode, ifname = items[sel_idx][:4]
                if itype == "running":
                    clear_frame()
                    restore_tty()
                    try:
                        run_foreground_child([self_bin, "kill", iid])
                        time.sleep(0.25)
                    finally:
                        enter_cbreak()
        elif k in ("q", "Q", "\x03", "\x04"):
            sys.stdout.write("\n")
            sys.stdout.flush()
            break
except KeyboardInterrupt:
    sys.stdout.write("\n")
    sys.stdout.flush()
finally:
    restore_tty()
    try:
        os.unlink(tmp_meta)
    except OSError:
        pass
PYSTATUS
  python3 -c "$py_code" "$SELF_BIN" "$REPO_ROOT/src"
  return 0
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
    IFS=$'\t' read -r sha ts_utc fn start_s sess lbl < "$meta_file" || true
    if [ -n "$sess" ]; then
      tmux_sess="$sess"
    fi
    if [ -n "$fn" ]; then
      fname="$fn"
    fi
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
    printf "rc=137\tend=%s\n" "$(date -u '+%Y-%m-%d %H:%M:%S')" > "$DETACHED_DIR/$target_id.done"
    if [ -f "$LOG_INDEX" ]; then
      awk -F'\t' -v OFS='\t' -v id="$target_id" '$1 == id && $3 == "DETACHED" { $3 = "FAIL" } { print }' "$LOG_INDEX" > "$LOG_INDEX.tmp.$target_id" && mv -f "$LOG_INDEX.tmp.$target_id" "$LOG_INDEX"
    fi
    rm -f "$meta_file" "$DETACHED_DIR/$target_id.runner.sh" 2>/dev/null || true
    echo -e "${RED}🛑 Aborted detached job:${RESET} $fname (ID: $target_id, session: $tmux_sess)"
    return 0
  fi
  return 1
}

cmd_kill() {
  local target_id="${1:-}"
  if [ -n "$target_id" ] && [[ "$target_id" == *:* ]]; then
    local ex_sock="${target_id%%:*}"
    local ex_sess="${target_id#*:}"
    if tmux -L "$ex_sock" has-session -t "$ex_sess" 2>/dev/null; then
      local pane_pids pp
      pane_pids=$(tmux -L "$ex_sock" list-panes -t "$ex_sess" -F '#{pane_pid}' 2>/dev/null || true)
      for pp in $pane_pids; do
        terminate_process_tree "$pp" TERM
      done
      sleep 0.1
      tmux -L "$ex_sock" kill-session -t "$ex_sess" 2>/dev/null || true
      echo -e "${RED}🛑 Aborted external tmux session:${RESET} $ex_sess (socket: $ex_sock)"
      return 0
    fi
    echo -e "${YELLOW}External tmux session '$ex_sess' not found on socket '$ex_sock'.${RESET}"
    return 1
  fi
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

  local active_det=()
  local dline
  while IFS= read -r dline; do
    if [ -n "$dline" ]; then
      active_det+=("$dline")
    fi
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

  local stream_file="$LIVE_STREAM"
  echo -e "\033[1;36m--- Attached to live execution stream (showing current output + live updates; Ctrl+C to detach) ---\033[0m"
  (
    trap 'exit 0' INT TERM
    tail -n +1 -f "$stream_file"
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

  local disp_fn name_info
  disp_fn=$(resolve_desired_filename "$fname" "$sha")
  if [ "$disp_fn" != "$fname" ]; then
    name_info="$disp_fn (src: $fname | landed: $(format_landed_clock "$fname"))"
  else
    name_info="$fname"
  fi

  local logfile="$OUTPUT_DIR/$sha.log"
  echo -e "${BOLD}${CYAN}==== RUNTIME LOG START ${idx_label}: $name_info | SHA: $sha | $ts UTC | $badge ${BOLD}${CYAN}====${RESET}"
  if [ -f "$logfile" ]; then
    cat "$logfile"
  else
    echo -e "${RED}[Output log file missing for ID $sha]${RESET}"
  fi
    echo -e "${BOLD}${CYAN}==== RUNTIME LOG END ${idx_label}: $name_info | $ts UTC | $badge ${BOLD}${CYAN}====${RESET}"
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

  printf " %-7s  %-15s     %-53s  %s\n" "ID" "RUN (UTC)" "FILENAME" "EXIT"
  echo "--------------------------------------------------------------------------------------------------"

  local sha ts status fname
  while IFS=$'\t' read -r sha ts status fname; do
    [ -z "$sha" ] && continue

    ts="${ts// UTC/}"
    ts="${ts//UTC/}"
    ts=$(echo "$ts" | xargs)

    local run_aligned disp_fn prov_pfx fn_trunc status_display
    run_aligned=$(format_aligned_date "$ts")
    disp_fn=$(resolve_desired_filename "$fname" "$sha")
    prov_pfx=$(format_provider_prefix "$fname")
    fn_trunc=$(truncate_str "$disp_fn" 53)
    status_display=$(format_status_badge "$status")

    printf " %-7s  %s  %s%-53s  %b\n" "$sha" "$run_aligned" "$prov_pfx" "$fn_trunc" "$status_display"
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
    if [ -f "$LOG_INDEX" ]; then
      entry=$(awk -F'\t' -v s="$target_sha" '$1 == s { line=$0 } END { if (line) print line }' "$LOG_INDEX")
    fi

    local header_info="$entry"
    if [ -n "$entry" ]; then
      local e_sha e_ts e_st e_fn disp_fn
      IFS=$'\t' read -r e_sha e_ts e_st e_fn <<< "$entry"
      disp_fn=$(resolve_desired_filename "$e_fn" "$target_sha")
      if [ -n "$e_fn" ] && [ "$disp_fn" != "$e_fn" ]; then
        header_info="$disp_fn (src: $e_fn | landed: $(format_landed_clock "$e_fn")) | $e_ts UTC | $e_st"
      elif [ -n "$e_fn" ]; then
        header_info="$e_fn | $e_ts UTC | $e_st"
      fi
    fi

    echo -e "${BOLD}=================================================================${RESET}"
    if [ -f "$logfile" ]; then
      echo -e "🔍 ${BOLD}ID:${RESET} $target_sha | $header_info"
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
