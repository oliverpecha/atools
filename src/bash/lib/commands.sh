#!/usr/bin/env bash
# CLI subcommand handlers (start/stop/kill/retry/replay/flush/cat/std/log/help) (sourced by src/bash/abash.sh)
# shellcheck shell=bash
# STIGMERGY [doc-coupling: abash-cli]: Keep cmd_help() (--help) in sync with src/bash/abash.sh and docs/guide/abash_guide.md (enforced by test/test_doc_coupling.py).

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
  if _abash_tmux has-session -t "$tmux_sess" 2>/dev/null; then
    local pane_pids
    pane_pids=$(_abash_tmux list-panes -t "$tmux_sess" -F '#{pane_pid}' 2>/dev/null || true)
    local pp
    for pp in $pane_pids; do
      terminate_process_tree "$pp" TERM
    done
    sleep 0.1
    _abash_tmux kill-session -t "$tmux_sess" 2>/dev/null || true
    printf "rc=137\tend=%s\n" "$(date -u '+%Y-%m-%d %H:%M:%S')" > "$DETACHED_DIR/$target_id.done"
    if [ -f "$LOG_INDEX" ]; then
      awk -F'\t' -v OFS='\t' -v id="$target_id" '$1 == id && $3 == "DETACHED" { $3 = "FAIL" } { print }' "$LOG_INDEX" > "$LOG_INDEX.tmp.$target_id" && mv -f "$LOG_INDEX.tmp.$target_id" "$LOG_INDEX"
    fi
    rm -f "$meta_file" "$DETACHED_DIR/$target_id.runner.sh" 2>/dev/null || true
    if declare -F _abash_preserve_detached_ownership >/dev/null 2>&1; then
      _abash_preserve_detached_ownership
    fi
    echo -e "${RED}🛑 Aborted detached job:${RESET} $fname (ID: $target_id, session: $tmux_sess)"
    return 0
  fi
  # Session is gone but metadata remains: reap stale .meta/.runner.sh so kill/status converge.
  if [ -f "$meta_file" ] && [ ! -f "$DETACHED_DIR/$target_id.done" ]; then
    printf "rc=137\tend=%s\n" "$(date -u '+%Y-%m-%d %H:%M:%S')" > "$DETACHED_DIR/$target_id.done"
    if [ -f "$LOG_INDEX" ]; then
      awk -F'\t' -v OFS='\t' -v id="$target_id" '$1 == id && $3 == "DETACHED" { $3 = "FAIL" } { print }' "$LOG_INDEX" > "$LOG_INDEX.tmp.$target_id" && mv -f "$LOG_INDEX.tmp.$target_id" "$LOG_INDEX"
    fi
    rm -f "$meta_file" "$DETACHED_DIR/$target_id.runner.sh" 2>/dev/null || true
    if declare -F _abash_preserve_detached_ownership >/dev/null 2>&1; then
      _abash_preserve_detached_ownership
    fi
    echo -e "${YELLOW}Reaped stale detached job:${RESET} $fname (ID: $target_id, session: $tmux_sess)"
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

  if [ -z "${ABASH_RETRY_DIRECT:-}" ] && [ -f "$PID_FILE" ]; then
    local _dpid
    _dpid="$(cat "$PID_FILE" 2>/dev/null || true)"
    if [ -n "$_dpid" ] && kill -0 "$_dpid" 2>/dev/null && [ "$(get_state 2>/dev/null || echo LIVE)" = "LIVE" ] && [ -d "$SYNC_DIR" ] && [ -w "$SYNC_DIR" ]; then
      local _base _dst _tmp
      _base="${fname##*/}"
      _dst="$SYNC_DIR/$_base"
      if [ -e "$_dst" ]; then
        _dst="$SYNC_DIR/$(date -u +%Y%m%dT%H%M%SZ)_retry_${_base}"
      fi
      _tmp="$SYNC_DIR/.abash_retry_$$.tmp"
      cp "$rpath" "$_tmp"
      chmod 0644 "$_tmp" 2>/dev/null || true
      mv -f "$_tmp" "$_dst"
      echo -e "${BLUE}🔄 Queued retry via abash-worker: ${CYAN}${_dst##*/}${RESET}"
      echo -e "   Result: ${CYAN}[QUEUED]${RESET} -> abash-worker (PID $_dpid)"
      return 0
    fi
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
  paste [label]        Paste a script via bracketed paste, execute as bot, and print output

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

Staging, Merge & Registry:
  stage [ref|--reset]  Stage a wip/* branch for UAT (no args: status; --reset: restore main)
  merge <wip/*>        Owner-gated merge of wip/* into main (lib/merge.sh)
  drift [--fix]         Check (or sync as root) host deploy drift
  list|sessions        List active agent symbol assignments in session registry
  close <sym|session>  Close an active agent symbol/session in session registry
HELP
}

# Bot compliance-profile drift helper (keeps this file from growing past the monolith).
_abash_bot_lib_dir="${ABASH_LIB_DIR:-}"
if [ -z "$_abash_bot_lib_dir" ]; then
  _abash_bot_lib_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi
# shellcheck disable=SC1091
source "${_abash_bot_lib_dir}/drift_bot.sh"
unset _abash_bot_lib_dir
_abash_install_cmd_drift_bot_wrap
