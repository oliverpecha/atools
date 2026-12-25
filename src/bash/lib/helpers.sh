#!/usr/bin/env bash
# Runtime directories, state, daemon, timestamp, and process helpers (sourced by src/bash/abash.sh)
# shellcheck shell=bash

# Ensure runtime directories and files exist ONLY for mutating commands.
# Read-only commands never create directories or touch files.
ensure_runtime_dirs() {
  if [ -d "$OUTPUT_DIR" ] && [ -d "$DETACHED_DIR" ] && [ -d "$RUN_DIR" ] && [ -d "$FLUSH_DIR" ] && [ -d "$SCRIPT_OUTPUT_DIR" ] && [ -f "$STATE_FILE" ] && [ -f "$LOG_INDEX" ] && [ -f "$HOLD_FILE" ] && [ -f "$LIVE_STREAM" ]; then
    return 0
  fi
  mkdir -p "$ABASH_DIR" "$OUTPUT_DIR" "$DETACHED_DIR" "$SYNC_DIR" "$RUN_DIR" "$FLUSH_DIR" "$SCRIPT_OUTPUT_DIR"
  [ ! -f "$STATE_FILE" ] && echo "STOPPED" > "$STATE_FILE"
  [ ! -f "$LOG_INDEX" ] && : > "$LOG_INDEX"
  [ ! -f "$HOLD_FILE" ] && : > "$HOLD_FILE"
  [ ! -f "$LIVE_STREAM" ] && : > "$LIVE_STREAM"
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
  [ -r "$filepath" ] || return 1
  local line="" n=0
  while [ "$n" -lt 5 ] && IFS= read -r line; do
    n=$((n + 1))
    if [[ "$line" =~ ^[[:space:]]*#[[:space:]]*abash:[[:space:]]*detach([[:space:]]|$) ]]; then
      local custom_id=""
      if [[ "$line" =~ id=([A-Za-z0-9_.-]+) ]]; then
        custom_id="${BASH_REMATCH[1]}"
      fi
      printf '%s
' "$custom_id"
      return 0
    fi
  done < "$filepath"
  return 1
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

# helpers.sh may be sourced without abash.sh; keep ABASH_TEST_EUID usable.
if ! declare -F _abash_effective_uid >/dev/null 2>&1; then
  _abash_effective_uid() {
    printf '%s' "${ABASH_TEST_EUID:-${EUID:-$(id -u)}}"
  }
fi

_abash_detached_owner() {
  printf '%s' "${ABASH_TEST_DETACHED_OWNER:-$(stat -c '%U' "$DETACHED_DIR" 2>/dev/null || true)}"
}

# Query the detached tmux socket as the directory owner when root inspects a bot-owned runtime.
_abash_tmux() {
  local owner
  owner="$(_abash_detached_owner)"
  if [ "$(_abash_effective_uid)" -eq 0 ] && [ -n "$owner" ] && [ "$owner" != "root" ]; then
    runuser -u "$owner" -- tmux -L "$TMUX_SOCKET" "$@"
  else
    tmux -L "$TMUX_SOCKET" "$@"
  fi
}

# Best-effort: keep detached artifacts owned like $DETACHED_DIR when root writes them.
_abash_preserve_detached_ownership() {
  [ "$(_abash_effective_uid)" -eq 0 ] || return 0
  [ -d "$DETACHED_DIR" ] || return 0
  local f
  for f in "$DETACHED_DIR"/* "$LOG_INDEX" "${LOG_INDEX}.tmp"; do
    [ -e "$f" ] || continue
    chown --reference="$DETACHED_DIR" "$f" 2>/dev/null || true
  done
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
    if ! _abash_tmux has-session -t "$tmux_sess" 2>/dev/null; then
      printf "rc=137\tend=%s\n" "$(date -u '+%Y-%m-%d %H:%M:%S')" > "$DETACHED_DIR/$sha.done"
      if [ -f "$LOG_INDEX" ]; then
        awk -F'\t' -v OFS='\t' -v id="$sha" '$1 == id && $3 == "DETACHED" { $3 = "FAIL" } { print }' "$LOG_INDEX" > "$LOG_INDEX.tmp" && mv -f "$LOG_INDEX.tmp" "$LOG_INDEX"
      fi
      rm -f "$meta_file" 2>/dev/null || true
    fi
  done
  _abash_preserve_detached_ownership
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
    if _abash_tmux has-session -t "$tmux_sess" 2>/dev/null; then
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
  local s=""
  if [ -f "$STATE_FILE" ] && IFS= read -r s < "$STATE_FILE" 2>/dev/null; then
    s="${s//[[:space:]]/}"
    printf '%s
' "${s:-STOPPED}"
  else
    printf '%s
' "STOPPED"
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
      local tries=0
      while kill -0 "$pid" 2>/dev/null && [ "$tries" -lt 40 ]; do
        sleep 0.05
        tries=$((tries + 1))
      done
      if kill -0 "$pid" 2>/dev/null; then
        kill -KILL "$pid" 2>/dev/null || true
      fi
    fi
    rm -f "$PID_FILE"
  fi
}

# Remove an exact entry from hold.list safely, including when removing the final entry.
remove_from_hold_list() {
  local target="$1"
  [ -s "$HOLD_FILE" ] || return 0
  grep -Fxq "$target" "$HOLD_FILE" 2>/dev/null || return 0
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
_scan_play_filename() {
  local f="$1" max_lines="$2" line="" n=0
  [ -r "$f" ] || return 1
  while [ "$n" -lt "$max_lines" ] && IFS= read -r line; do
    n=$((n + 1))
    local _play_re
    _play_re="▶[[:space:]]+([^[:space:]\"'/\\\\]+\\.sh)"
    if [[ "$line" =~ $_play_re ]]; then
      printf '%s
' "${BASH_REMATCH[1]}"
      return 0
    fi
  done < "$f"
  return 1
}

resolve_desired_filename() {
  local orig_fname="$1"
  local sha="${2:-}"
  local cand=""

  if [ -f "$SYNC_DIR/$orig_fname" ]; then
    cand=$(_scan_play_filename "$SYNC_DIR/$orig_fname" 12 || true)
  fi
  if [ -z "$cand" ] && [ -f "$RUN_DIR/$orig_fname" ]; then
    cand=$(_scan_play_filename "$RUN_DIR/$orig_fname" 12 || true)
  fi
  if [ -z "$cand" ] && [ -n "$sha" ] && [ -f "$OUTPUT_DIR/$sha.log" ]; then
    cand=$(_scan_play_filename "$OUTPUT_DIR/$sha.log" 5 || true)
  fi

  if [ -n "$cand" ]; then
    printf '%s
' "$cand"
  else
    printf '%s
' "$orig_fname"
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
  sleep 0.02
  [ -f "$filepath" ] || return 1
  s2=$(stat -c %s "$filepath" 2>/dev/null || echo 0)
  if [ "$s1" != "$s2" ]; then
    sleep 0.05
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
