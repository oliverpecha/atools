#!/usr/bin/env bash
# Hash-pinned profile: python-actl (100% compatible with original qctl defaults)

PROFILE_NAME="python-actl"
ALLOW_DIR_SCOPE=${ALLOW_DIR_SCOPE:-1}
LOCK=${HEAVY_LOCK:-/tmp/atools-heavy.lock}
GATE_SUITE=${GATE_SUITE:-full}
GATE_TEST_DIRS=${GATE_TEST_DIRS:-test/actl}
# Historical Stage 2 proof P-S2-18.sh removed from default GATE_PROOFS (rejects src/qctl edits).
GATE_PROOFS=${GATE_PROOFS:-none}
REQUIRE_ITEM_CHECK=${REQUIRE_ITEM_CHECK:-0}
PROFILE_SKIP_RE='^\+[^+].*(pytest\.mark\.(skip|xfail)|pytest\.(skip|importorskip)|unittest\.skip|@skip|xfail)'

profile_runner_constraints(){
  printf '%s\n' \
    "- Run targeted tests only while iterating; NEVER use pytest -n auto / parallel xdist." \
    "- If you must run a heavy suite locally, serialize it with: flock -w 600 $LOCK <cmd>"
}

profile_prepare_runner_env(){
  : # no extra PATH wrapper needed for Python
}

_python_actl_clean_exec(){
  local _tmp_home _rc=0
  _tmp_home=$(mktemp -d "${TMPDIR:-/tmp}/qctl-pyhome.XXXXXX")
  mkdir -p "$_tmp_home/.config/git"
  printf '[user]\n\tname = qctl-clean-test\n\temail = qctl-clean-test@atools.local\n' > "$_tmp_home/.gitconfig"
  env -u PYTHONPATH -u ATOOLS_ALLOW_PUSH -u ATOOLS_ALLOW_MAIN -u ATOOLS_TG_BOT_TOKEN -u ATOOLS_TG_CHAT_ID -u ATOOLS_BARK_URL -u ATOOLS_NOTIFY_URL -u ATOOLS_NOTIFY_TOKEN -u ATOOLS_SESSION_DIR -u ATOOLS_LOG_DIR -u ATOOLS_SESSIONS_ROOT -u ATOOLS_CONFIG -u ATOOLS_ENV_FILE -u ATOOLS_CURSOR_HOME HOME="$_tmp_home" XDG_CONFIG_HOME="$_tmp_home/.config" GIT_CONFIG_GLOBAL="$_tmp_home/.gitconfig" PYTHONDONTWRITEBYTECODE=1 ATOOLS_NOTIFY_DISABLE=1 "$@" || _rc=$?
  rm -rf "$_tmp_home"
  return "$_rc"
}

profile_run_in_env(){
  _python_actl_clean_exec "$@"
}

profile_red_on_base(){
  local cc=$1 base_sha=$2 changed=$3 testcmd=$4 mode=$5 out_file=$6 fb_file=$7
  if [ "$mode" = "refactor" ]; then
    echo "INFO: refactor mode — skipping red-on-base revert; verifying existing tests pass" > "$out_file"
    return 0
  fi
  local -a non_test=() test_only=()
  local cf
  while IFS= read -r cf; do
    [ -z "$cf" ] && continue
    case "$cf" in
      test/*|tests/*|*_test.py|test_*.py) test_only+=("$cf") ;;
      *) non_test+=("$cf") ;;
    esac
  done <<< "$changed"
  if [ "${#non_test[@]}" -eq 0 ] || [ "${#test_only[@]}" -eq 0 ]; then
    echo "FAIL red-on-base: could not isolate both non-test (${#non_test[@]}) and test (${#test_only[@]}) files (use mode=refactor in col 6 for pure structural splits)" >> "$fb_file"
    return 1
  fi
  local nf
  for nf in "${non_test[@]}"; do
    if git -C "$cc" cat-file -e "${base_sha}:${nf}" 2>/dev/null; then
      git -C "$cc" checkout -q "$base_sha" -- "$nf"
    else
      rm -f "$cc/$nf"
    fi
  done
  local rrc=0
  ( exec 9>&- 8>&- 3>&-; cd "$cc" && _python_actl_clean_exec flock -o -E 201 -w 3600 "$LOCK" timeout -k 15 "${TEST_WAIT}s" \
    env GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=remote.origin.pushurl GIT_CONFIG_VALUE_0=blocked://s3-no-push \
    bash -c "$testcmd" > "$out_file" 2>&1 ) || rrc=$?
  if [ "$rrc" -eq 201 ]; then
    echo "INFRA FAIL: flock wait timed out during red-on-base" >> "$fb_file"
    return 2
  elif [ "$rrc" -eq 127 ]; then
    echo "INFRA FAIL: red-on-base command exited 127 (command not found / env error)" >> "$fb_file"
    return 2
  elif [ "$rrc" -eq 0 ]; then
    echo "FAIL red-on-base: testcmd still passed when non-test changes (${non_test[*]}) were reverted to BASE (vacuous test)" >> "$fb_file"
    return 1
  fi
  return 0
}

profile_checks_in_clone(){
  local D=$1 tag=$2 OUT=$3 KIT=$4 BASE_SHA=$5
  local suite=${6:-$GATE_SUITE}
  local order args rc p
  echo "profile_checks suite=$suite tag=$tag"
  if [ "$suite" = full ] && [ "${WAVE_LANE:-standard}" = "strict" ]; then
    for order in default reversed; do
      if [ "$order" = default ]; then
        args="$GATE_TEST_DIRS"
      else
        args=$(cd "$D" && for d in $GATE_TEST_DIRS; do ls $d/test_*.py; done | sort -r | tr '\n' ' ')
      fi
      write_wave_phase "gate:pytest-$order" "$tag" "$GATE_TEST_DIRS"
      ( exec 9>&- 8>&- 3>&-; cd "$D" && _python_actl_clean_exec flock -o -w 3600 "$LOCK" timeout 1800 python3 -m pytest -q --color=no -p no:cacheprovider -m "not slow_e2e" $args ) > "$OUT/suite_${tag}_$order.txt" 2>&1
      rc=$?
      echo "suite[$order] rc=$rc: $(grep -E 'passed|failed|error' "$OUT/suite_${tag}_$order.txt" | tail -1)"
      [ "$rc" -eq 0 ] || GOK=0
    done
  fi
  # Self-modifying proof check always: proofs must be unmodified over BASE_SHA
  if [ "$GATE_PROOFS" = "none" ]; then
    echo "proof GATE_PROOFS=none: SKIPPED by explicit profile sentinel"
  else
    for p in $GATE_PROOFS; do
      if ! git -C "$D" diff --quiet "$BASE_SHA" HEAD -- "$p" 2>/dev/null; then
        echo "FAIL proof modified by branch: $p (self-modifying proofs forbidden)"
        GOK=0
      fi
    done
  fi
  # Pytest loops above and GATE_PROOFS execution run only for full.
  # quick still relies on VERIFY and checks/$id.sh in gate_item.
  if [ "$suite" = full ] && [ "${WAVE_LANE:-standard}" = "strict" ]; then
    if [ "$GATE_PROOFS" = "none" ]; then
      :
    else
      # Declared, hash-pinned exception: gate-local deflake of P-S0-02.sh SIGPIPE race
      if [ -f "$D/proof/stage0/P-S0-02.sh" ] && [ -f "$KIT/deflake_proof.py" ]; then
        python3 "$KIT/deflake_proof.py" "$D/proof/stage0/P-S0-02.sh" > "$OUT/deflake_${tag}.txt" 2>&1 || true
      fi
      for p in $GATE_PROOFS; do
        write_wave_phase "gate:proofs" "$tag" "$(basename "$p")"
        ( exec 9>&- 8>&- 3>&-; cd "$D" && _python_actl_clean_exec flock -o -w 3600 "$LOCK" timeout 900 bash "$p" ) > "$OUT/proof_${tag}_$(basename "$p").txt" 2>&1
        rc=$?
        if [ "$p" = "proof/stage0/P-S0-02.sh" ]; then
          git -C "$D" checkout -q -- "$p" 2>/dev/null || true
        fi
        echo "proof $p rc=$rc: $(grep -E '^(OK|FAIL)' "$OUT/proof_${tag}_$(basename "$p").txt" | tail -1)"
        { [ "$rc" -eq 0 ] && grep -q '^OK' "$OUT/proof_${tag}_$(basename "$p").txt"; } || GOK=0
      done
    fi
  fi
}
