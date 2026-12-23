#!/usr/bin/env bash
# Snippet execution engine and worker loop (sourced by src/bash/abash.sh)
# shellcheck shell=bash

abash_guard_script() {
  local script_path="$1"
  [ -f "$script_path" ] || return 0
  local stripped
  # Strip comment lines and single-quoted data heredocs (e.g. << 'PY'), while still
  # scanning heredocs fed directly into a shell interpreter (bash/sh/dash/zsh/ksh).
  stripped=$(awk '
    BEGIN { in_hd = 0; hd_tag = ""; strip_tabs = 0 }
    in_hd {
      line = $0
      if (strip_tabs) sub(/^\t+/, "", line)
      if (line == hd_tag) { in_hd = 0; hd_tag = ""; strip_tabs = 0 }
      next
    }
    /^[[:space:]]*#/ { next }
    {
      print
      if (match($0, /<<-?[[:space:]]*\047[A-Za-z0-9_]+\047/)) {
        if ($0 !~ /(^|[[:space:];|&(])(env[[:space:]]+[^;|&]*[[:space:]]+)?(ba|da|z|k)?sh([[:space:]]|$)/) {
          tok = substr($0, RSTART, RLENGTH)
          strip_tabs = (substr(tok, 1, 3) == "<<-") ? 1 : 0
          sub(/^<<-?[[:space:]]*\047/, "", tok)
          sub(/\047$/, "", tok)
          in_hd = 1
          hd_tag = tok
        }
      }
    }
  ' "$script_path" 2>/dev/null || true)
  [ -n "$stripped" ] || return 0

  # Fast single-fork pre-screen: skip detailed regexes when no guard trigger token is present.
  if ! printf '%s\n' "$stripped" | grep -Eq 'ATOOLS_ALLOW_MAIN|ATOOLS_ALLOW_PUSH|--no-verify|core\.hooksPath|git|hooks/'; then
    return 0
  fi

  if printf '%s\n' "$stripped" | grep -Eq '(^|[^A-Za-z0-9_])(ATOOLS_ALLOW_MAIN|ATOOLS_ALLOW_PUSH)[[:space:]]*=|(^|[[:space:];|&(])export[[:space:]]+([^;|&]*[^A-Za-z0-9_])?(ATOOLS_ALLOW_MAIN|ATOOLS_ALLOW_PUSH)([^A-Za-z0-9_]|$)'; then
    echo "blocked token: ATOOLS_ALLOW_MAIN / ATOOLS_ALLOW_PUSH (Hint: main/push overrides are Owner-only via abash merge.)"
    return 1
  fi
  if printf '%s\n' "$stripped" | grep -Eq '(^|[[:space:]"'"'"'])--no-verify([[:space:]"'"'"';|&]|$)'; then
    echo "blocked flag: --no-verify"
    return 1
  fi
  if printf '%s\n' "$stripped" | grep -Eq 'core\.hooksPath'; then
    echo "blocked git config override: core.hooksPath (Hint: use /home/bot/wt/<repo>/<slug>; anchor repo already sets hooks.)"
    return 1
  fi
  if printf '%s\n' "$stripped" | grep -Eq '(^|[[:space:];|&(])git([[:space:]]+[^;|&]+)?[[:space:]]+(merge|checkout|switch)[[:space:]]+([^;|&]*[[:space:]])?(refs/heads/)?(main|master)([[:space:];|&"'"'"')]|$)'; then
    echo "blocked direct main/master git merge/checkout/switch (Hint: work on wip/<slug> or wip/train-<domain> and hand off to Owner via abash merge.)"
    return 1
  fi
  if printf '%s\n' "$stripped" | grep -Eq '(^|[[:space:];|&(])git([[:space:]]+[^;|&]+)?[[:space:]]+update-ref[[:space:]]+([^;|&]*[[:space:]])?refs/heads/(main|master)([[:space:];|&"'"'"')]|$)'; then
    echo "blocked direct refs/heads/main|master update-ref (Hint: work on wip/<slug> or wip/train-<domain> and hand off to Owner via abash merge.)"
    return 1
  fi
  if printf '%s\n' "$stripped" | grep -Eq '\.git/hooks/'; then
    echo "blocked access to .git/hooks/ (Hint: use /home/bot/wt/<repo>/<slug>; anchor repo already sets hooks.)"
    return 1
  fi
  if printf '%s\n' "$stripped" | grep -E '(^|[/[:space:]"'"'"'])hooks/(commit-msg|pre-commit|pre-push|pre-receive|post-commit|update)([[:space:]"'"'"';|&)]|$)' | grep -Eq '(>|tee[[:space:]]|sed[[:space:]]+-i|mv[[:space:]]|cp[[:space:]]|rm[[:space:]]|chmod[[:space:]]|install[[:space:]]|write_text|open\()'; then
    echo "blocked edit to repository git hooks (Hint: use /home/bot/wt/<repo>/<slug>; anchor repo already sets hooks.)"
    return 1
  fi
  return 0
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
  orig_fname="${filepath##*/}"
  TZ=UTC printf -v ts_utc '%(%Y-%m-%d %H:%M:%S)T' -1
  # Run ID is a 7-char execution tracking identifier generated from filename and timestamp
  sha=$(printf '%s-%s-%s' "$orig_fname" "${EPOCHREALTIME:-$SECONDS}" "$$" | sha1sum)
  sha="${sha:0:7}"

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

  start_s="${EPOCHSECONDS:-$(date +%s)}"
  : > "$OUTPUT_DIR/$sha.log"

  local guard_reason=""
  if ! guard_reason=$(abash_guard_script "$destpath"); then
    local guard_msg="[BLOCKED] abash pre-execution guard rejected '$archived_fname': ${guard_reason:-policy violation}"
    printf "%s\n" "$guard_msg" >> "$OUTPUT_DIR/$sha.log"
    printf "${RED}%s${RESET}\n" "$guard_msg" >> "$LIVE_STREAM"
    printf "%s\t%s\tFAIL\t%s\n" "$sha" "$ts_utc" "$archived_fname" >> "$LOG_INDEX"
    flock -u "$lock_fd" 2>/dev/null || true
    eval "exec ${lock_fd}>&-"
    echo "$sha"
    return 0
  fi

  local _hdr="" _prov="" _sess="" _sym="" _model="" _reg_out="" _reg_sym="" _reg_glyph="" _reg_sess=""
  local _hline="" _hn=0
  while [ "$_hn" -lt 5 ] && IFS= read -r _hline; do
    _hn=$((_hn + 1))
    if [[ "$_hline" =~ ^[[:space:]]*#[[:space:]]*abash: ]]; then
      _hdr="$_hline"
      break
    fi
  done < "$destpath"
  if [ -n "$_hdr" ]; then
    [[ "$_hdr" =~ provider=([A-Za-z0-9_.-]+) ]] && _prov="${BASH_REMATCH[1]}"
    [[ "$_hdr" =~ session=([A-Za-z0-9_.-]+) ]] && _sess="${BASH_REMATCH[1]}"
    [[ "$_hdr" =~ symbol=([A-Za-z0-9_.-]+) ]] && _sym="${BASH_REMATCH[1]}"
    [[ "$_hdr" =~ model=([A-Za-z0-9_.:-]+) ]] && _model="${BASH_REMATCH[1]}"
  fi
  [ -z "$_prov" ] && [[ "$archived_fname" == gemini-code* ]] && _prov="gemini"
  if [ -n "$_sess" ] || [ -n "$_sym" ]; then
    _reg_out=$($REPO_ROOT/bin/abash-registry assign --provider "$_prov" --session "$_sess" --symbol "${_sym:-tbd}" 2>/dev/null || true)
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
      if [ -z "$_model" ]; then
        _model="unknown"
        local _mwarn="[WARN] Missing mandatory model=<name> in # abash: header; defaulting to model=unknown. Ask the owner if you do not know your model."
        printf "%s\n" "$_mwarn" >> "$OUTPUT_DIR/$sha.log"
        printf "%s\n" "$_mwarn" >> "$LIVE_STREAM"
      fi
      export ABASH_PROVIDER="${_prov:-unknown}" ABASH_SESSION="$_reg_sess" ABASH_SYMBOL="$_reg_sym" ABASH_GLYPH="$_reg_glyph" ABASH_MODEL="$_model"
      export GIT_AUTHOR_NAME="${_reg_glyph} ${_reg_sym} session=${_reg_sess} engine=abash provider=${_prov:-unknown} model=${_model}"
      local _author_email="${ATOOLS_GIT_AUTHOR_EMAIL:-$(git config user.email 2>/dev/null || true)}"
      export GIT_AUTHOR_EMAIL="${_author_email:-bot@atools.local}"
    fi
  fi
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

unset ATOOLS_ALLOW_MAIN ATOOLS_ALLOW_PUSH
env -u ATOOLS_ALLOW_MAIN -u ATOOLS_ALLOW_PUSH DEBIAN_FRONTEND=noninteractive bash "$DESTPATH" < /dev/null >> "$OUT_LOG" 2>&1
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
    env -u ATOOLS_ALLOW_MAIN -u ATOOLS_ALLOW_PUSH DEBIAN_FRONTEND=noninteractive stdbuf -oL -eL bash "$destpath" < /dev/null > "$fifo" 2>&1 &
  else
    env -u ATOOLS_ALLOW_MAIN -u ATOOLS_ALLOW_PUSH DEBIAN_FRONTEND=noninteractive bash "$destpath" < /dev/null > "$fifo" 2>&1 &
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

  end_s="${EPOCHSECONDS:-$(date +%s)}"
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
  local _reg_dir="${REGISTRY_DIR:-${SYSTEM_DIR:-${SYNC_DIR}/abash}/session_registry}"
  [ -d "$_reg_dir" ] || mkdir -p "$_reg_dir"
  printf "%s\t%s\t%s\t%s\t%s\t%s\n" "$sha" "$status" "${_prov:-unknown}" "${_reg_sym:-}" "${_reg_glyph:-}" "$_disp_fn" > "$_reg_dir/latest.tsv"
  local end_utc=""
  TZ=UTC printf -v end_utc '%(%Y-%m-%d %H:%M:%S)T' -1
  printf "${BOLD}${CYAN}==== RUNTIME LOG END: %s | %b ${BOLD}${CYAN}(%ds) | %s UTC ====${RESET}\n" "$archived_fname" "$status_badge" "$dur" "$end_utc" >> "$LIVE_STREAM"

  flock -u "$lock_fd" 2>/dev/null || true
  eval "exec ${lock_fd}>&-"

  echo "$sha"
  return 0
}

promote_untitled_scripts() {
  [ -d "$SYNC_DIR" ] || return 0
  local _old_nullglob
  _old_nullglob=$(shopt -p nullglob 2>/dev/null || echo "shopt -u nullglob")
  shopt -s nullglob
  local f base target_name line n has_abash out_stem ts_pfx dest
  for f in "$SYNC_DIR"/Untitled*; do
    [ -f "$f" ] && [ ! -L "$f" ] && [ -s "$f" ] || continue
    base="${f##*/}"
    # Only extensionless Untitled variants (skip Untitled.txt, Untitled.md, etc.)
    [[ "$base" == *.* ]] && continue
    [[ "$base" =~ ^Untitled([-_0-9[:space:]()]+)?$ ]] || continue
    if [ -s "$HOLD_FILE" ] && grep -Fxq "$base" "$HOLD_FILE" 2>/dev/null; then
      continue
    fi
    target_name=""
    has_abash=0
    out_stem=""
    n=0
    while [ "$n" -lt 25 ] && IFS= read -r line; do
      n=$((n + 1))
      if [[ "$line" =~ ▶[[:space:]]+([^[:space:]/]+\.sh) ]]; then
        target_name="${BASH_REMATCH[1]}"
        break
      fi
      if [ "$n" -le 5 ] && [[ "$line" =~ ^[[:space:]]*#[[:space:]]*abash: ]]; then
        has_abash=1
      fi
      if [ -z "$out_stem" ] && [[ "$line" =~ ^[[:space:]]*OUT=(.+)$ ]]; then
        local _ob="${BASH_REMATCH[1]}"
        _ob="${_ob%%[[:space:]#]*}"
        _ob="${_ob#\"}"
        _ob="${_ob%\"}"
        _ob="${_ob#'}"
        _ob="${_ob%'}"
        _ob="${_ob##*/}"
        _ob="${_ob%.txt}"
        [ -n "$_ob" ] && out_stem="$_ob"
      fi
    done < "$f"
    if [ -z "$target_name" ] && [ "$has_abash" -eq 1 ] && [ -n "$out_stem" ]; then
      target_name="${out_stem}.sh"
    fi
    [ -n "$target_name" ] || continue
    if [[ ! "$target_name" =~ ^[0-9]+T[0-9]+Z_.+\.sh$ ]] && [[ "$target_name" != gemini-code-*.sh ]]; then
      TZ=UTC printf -v ts_pfx '%(%Y%m%dT%H%MZ)T' -1
      target_name="${ts_pfx}_${target_name}"
    fi
    dest="$SYNC_DIR/$target_name"
    if [ -e "$dest" ]; then
      dest="$SYNC_DIR/${target_name%.sh}.${EPOCHSECONDS:-$SECONDS}.sh"
    fi
    mv -n "$f" "$dest" 2>/dev/null || true
  done
  eval "$_old_nullglob"
}

get_unexecuted() {
  [ -d "$SYNC_DIR" ] || return 0
  local _old_nullglob
  _old_nullglob=$(shopt -p nullglob 2>/dev/null || echo "shopt -u nullglob")
  shopt -s nullglob
  local file
  for file in "$SYNC_DIR"/gemini-code-*.sh "$SYNC_DIR"/[0-9]*T*Z_*.sh; do
    [ -f "$file" ] && [ ! -L "$file" ] || continue
    printf '%s\n' "$file"
  done
  eval "$_old_nullglob"
}

get_sorted_pending() {
  [ -d "$SYNC_DIR" ] || return 0
  local _old_nullglob
  _old_nullglob=$(shopt -p nullglob 2>/dev/null || echo "shopt -u nullglob")
  shopt -s nullglob
  local matched=() file
  for file in "$SYNC_DIR"/gemini-code-*.sh "$SYNC_DIR"/[0-9]*T*Z_*.sh; do
    [ -f "$file" ] && [ ! -L "$file" ] || continue
    matched+=("$file")
  done
  eval "$_old_nullglob"

  local count=${#matched[@]}
  [ "$count" -eq 0 ] && return 0
  if [ "$count" -eq 1 ]; then
    printf '%s\n' "${matched[0]##*/}"
    return 0
  fi

  local items_with_epoch=() f fname ep
  for f in "${matched[@]}"; do
    fname="${f##*/}"
    ep=$(get_file_epoch "$fname" "$f")
    items_with_epoch+=("$ep $fname")
  done
  printf '%s\n' "${items_with_epoch[@]}" | sort -k1,1n -k2,2 | cut -d' ' -f2-
}

cmd_worker() {
  ensure_runtime_dirs

  # Singleton daemon guard per ABASH_DIR (does not restrict concurrent detached scripts).
  exec 9>"$ABASH_DIR/worker.lock"
  if ! flock -n 9; then
    exec 9>&-
    return 0
  fi

  local WORKER_STOP=0
  local INOTIFY_PID=""
  local inotify_fd=""
  trap 'WORKER_STOP=1; [ -n "${INOTIFY_PID:-}" ] && kill "$INOTIFY_PID" 2>/dev/null || true' TERM INT

  local last_archive_s=-60
  if command -v inotifywait >/dev/null 2>&1; then
    exec {inotify_fd}< <(inotifywait -m -q -e close_write -e moved_to --format '%f' "$SYNC_DIR" 2>/dev/null 9>&-)
    INOTIFY_PID=$!
  fi

  while [ "$WORKER_STOP" -eq 0 ]; do
    local state
    state=$(get_state)
    if [ $((SECONDS - last_archive_s)) -ge 60 ]; then
      archive_stale_script_outputs
      last_archive_s=$SECONDS
    fi
    if [ "$state" = "LIVE" ]; then
      promote_untitled_scripts
      while IFS= read -r fname; do
        [ -n "$fname" ] || continue
        [ "$WORKER_STOP" -eq 1 ] && break
        local filepath="$SYNC_DIR/$fname"
        [ -f "$filepath" ] && [ ! -L "$filepath" ] || continue

        if [ -f "$HOLD_FILE" ] && grep -Fxq "$fname" "$HOLD_FILE" 2>/dev/null; then
          continue
        fi

        # Close FD 9 (and inotify pipe if open) so children never inherit worker FDs.
        if [ -n "$inotify_fd" ]; then
          eval "execute_file \"$filepath\" >/dev/null 2>&1 9>&- ${inotify_fd}<&-" || true
        else
          execute_file "$filepath" >/dev/null 2>&1 9>&- || true
        fi
      done < <(get_sorted_pending)
    fi

    [ "$WORKER_STOP" -eq 1 ] && break

    if [ -n "$inotify_fd" ]; then
      local _ev=""
      if read -r -t 2 -u "$inotify_fd" _ev; then
        # Ignore dotfile staging writes (e.g. .abash_paste.*) until the atomic mv arrives.
        while [[ "$_ev" == .* ]] && read -r -t 0.05 -u "$inotify_fd" _ev; do :; done
        # Drain any coalesced events already queued in the pipe.
        while read -r -t 0 -u "$inotify_fd"; do
          read -r -t 0.01 -u "$inotify_fd" _ev || break
        done
      elif [ -n "$INOTIFY_PID" ] && ! kill -0 "$INOTIFY_PID" 2>/dev/null; then
        eval "exec ${inotify_fd}<&-" 2>/dev/null || true
        exec {inotify_fd}< <(inotifywait -m -q -e close_write -e moved_to --format '%f' "$SYNC_DIR" 2>/dev/null 9>&-)
        INOTIFY_PID=$!
      fi
    else
      sleep 0.25
    fi
  done

  if [ -n "$INOTIFY_PID" ]; then
    kill "$INOTIFY_PID" 2>/dev/null || true
    wait "$INOTIFY_PID" 2>/dev/null || true
  fi
  if [ -n "$inotify_fd" ]; then
    eval "exec ${inotify_fd}<&-" 2>/dev/null || true
  fi
  flock -u 9 2>/dev/null || true
  exec 9>&-
}
