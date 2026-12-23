#!/usr/bin/env bash
# Live status rendering, PTY frames, and streaming monitor (sourced by src/bash/abash.sh)
# shellcheck shell=bash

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
  local raw_mode="${2:-0}"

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

  [ "$raw_mode" -eq 0 ] && echo -e "${BOLD}${CYAN}--- Streaming $target_sha from start (Press Ctrl+C or q to detach) ---${RESET}"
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
      elif command -v tmux >/dev/null 2>&1 && tmux -L "$TMUX_SOCKET" has-session -t "abash-$target_sha" 2>/dev/null; then
        still_running=1
      fi
      if [ "$still_running" -eq 0 ]; then
        sleep 0.25
        kill "$tpid" 2>/dev/null || true
        break
      fi
      if [ -t 0 ]; then
        local skey=""
        IFS= read -rsn1 -t 0.1 skey
        if [ "$skey" = "q" ] || [ "$skey" = "Q" ] || [ "$skey" = $'\x03' ]; then
          kill "$tpid" 2>/dev/null || true
          break
        fi
      else
        sleep 0.1
      fi
    done
    wait "$tpid" 2>/dev/null || true
  ) || true
  if [ "$raw_mode" -eq 0 ]; then
    echo ""
    echo -e "${BOLD}${CYAN}--- Detached from stream ($target_sha) ---${RESET}"
  fi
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
    if [ "$(_abash_effective_uid)" -ne 0 ] || [ "$ABASH_DIR" != "/var/log/abash" ]; then
      reconcile_detached_jobs
    fi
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
  local _st_dropin="${ABASH_STAGE_DROPIN:-/etc/systemd/system/abash-worker.service.d/staging.conf}"
  if [ -f "$_st_dropin" ]; then
    local _st_ref _st_sha
    _st_ref=$(awk -F': ' '/^# abash-stage-ref: /{print $2; exit}' "$_st_dropin" 2>/dev/null || echo "unknown")
    _st_sha=$(awk -F': ' '/^# abash-stage-sha: /{print $2; exit}' "$_st_dropin" 2>/dev/null || echo "?")
    echo -e " Staging:         ${YELLOW}⚠️  ${_st_ref} (${_st_sha}) — run 'abash stage --reset'${RESET}"
  fi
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
  if declare -F _abash_deploy_drift_banner >/dev/null 2>&1; then
    _abash_deploy_drift_banner "${REPO_ROOT:-/root/atools}"
  fi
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
import errno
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

_stop_requested = False

def _request_stop(signum=None, frame=None):
    global _stop_requested
    _stop_requested = True

signal.signal(signal.SIGHUP, _request_stop)
signal.signal(signal.SIGTERM, _request_stop)

def _idle_timeout_sec() -> float:
    raw = os.environ.get("ABASH_STATUS_IDLE_SEC", "7200")
    try:
        val = float(raw)
    except (TypeError, ValueError):
        val = 7200.0
    if val < 0:
        val = 7200.0
    return val

def _dead_pty_oserror(exc: BaseException) -> bool:
    return isinstance(exc, OSError) and getattr(exc, "errno", None) in (errno.EIO, errno.EBADF)

def _tty_lost() -> bool:
    try:
        if not os.isatty(fd):
            return True
    except OSError:
        return True
    try:
        if not sys.stdout.isatty():
            return True
    except Exception:
        return True
    return False

def _should_exit_loop() -> bool:
    return _stop_requested or os.getppid() == 1 or _tty_lost()

def _write_stdout(text: str) -> None:
    sys.stdout.write(text)
    sys.stdout.flush()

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
    except InterruptedError:
        return ""
    except OSError as exc:
        if _dead_pty_oserror(exc):
            raise
        raise

tmp_meta_fd, tmp_meta = tempfile.mkstemp(prefix="abash_status_meta.")
os.close(tmp_meta_fd)

sel_idx = 0
prev_lines = 0

def clear_frame():
    global prev_lines
    if prev_lines > 0:
        _write_stdout(f"\r\033[{prev_lines}A\033[J")
        prev_lines = 0

def fetch_frame(idx: int):
    try:
        res = subprocess.run(
            [self_bin, "__status_frame", "1", str(idx), tmp_meta],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except OSError as exc:
        return [f"[abash status] transient error fetching frame: {exc} (retrying...)"], []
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

idle_sec = _idle_timeout_sec()
last_key_ts = time.monotonic()

try:
    enter_cbreak()
    while True:
        if _should_exit_loop():
            break
        if time.monotonic() - last_key_ts >= idle_sec:
            break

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
        try:
            if prev_lines > 0:
                sys.stdout.write(f"\r\033[{prev_lines}A\033[J")
            sys.stdout.write(content + "\n")
            sys.stdout.flush()
        except OSError as exc:
            if _dead_pty_oserror(exc):
                break
            raise
        prev_lines = physical_rows(clipped, term_cols)

        try:
            k = read_key(timeout=1.0)
        except OSError as exc:
            if _dead_pty_oserror(exc):
                break
            raise
        if _should_exit_loop():
            break
        if k:
            last_key_ts = time.monotonic()
        elif time.monotonic() - last_key_ts >= idle_sec:
            break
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
            try:
                _write_stdout("\n")
            except OSError as exc:
                if not _dead_pty_oserror(exc):
                    raise
            break
except KeyboardInterrupt:
    try:
        _write_stdout("\n")
    except OSError:
        pass
except OSError as exc:
    if not _dead_pty_oserror(exc):
        raise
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
