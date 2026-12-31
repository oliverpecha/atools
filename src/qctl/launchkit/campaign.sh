#!/usr/bin/env bash
# abash: detach
# qctl-next v2 campaign orchestrator.
# One generation: preflight -> fanout -> per-item gate -> integration gate -> report.
# NEVER merges or pushes. Exit: 0 all approved+gated | 2 preflight | 10 item escalated | 11 item missing | 12 gate red | 13 tamper | 130 aborted
set -u
export PATH=/root/.local/bin:/usr/local/bin:/usr/bin:/bin:$PATH HOME=${S3_HOME:-/root} PYTHONDONTWRITEBYTECODE=1
unset ATOOLS_ALLOW_PUSH ATOOLS_ALLOW_MAIN
KIT=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
CAMP=${CAMPAIGN:-${1:?usage: campaign.sh <campaign_dir>   (or CAMPAIGN=<dir>)}}
CAMP=$(cd "$CAMP" 2>/dev/null && pwd) || { echo "campaign dir not found"; exit 2; }
CAMPAIGN=$CAMP; export CAMPAIGN
FANOUT=${FANOUT:-$KIT/fanout.sh}
PROFILE=${PROFILE:-python-actl}

# Verify SHA256SUMS BEFORE sourcing common.sh or profile scripts by absolute path
if [ -f "$KIT/SHA256SUMS" ]; then
  ( cd "$KIT" && sha256sum -c --quiet SHA256SUMS ) || { echo "FATAL: launchkit_v2 SHA256SUMS verification failed" >&2; exit 2; }
fi
[ -f "$KIT/common.sh" ] || { echo "FATAL: missing $KIT/common.sh" >&2; exit 2; }
# shellcheck source=/dev/null
source "$KIT/common.sh"
[ -f "$KIT/profiles/$PROFILE.sh" ] || { echo "FATAL: missing profile $KIT/profiles/$PROFILE.sh" >&2; exit 2; }
# shellcheck source=/dev/null
source "$KIT/profiles/$PROFILE.sh"

resolve_repo_context || exit 2

S3RUN=${S3RUN:-$CAMP/run}; S3RUN_LEGACY=/home/syncer/Sync/abash/s3run
OUTROOT=${OUTROOT:-$CAMP/output}
HOOKDIR=${HOOKDIR:-$(resolve_hooks_dir "$R" "$S3_GIT_COMMON_DIR")}
CAMPLOCK=${CAMPAIGN_LOCK:-/tmp/s3_fanout.campaign.lock}
GATE_RETRIES=${GATE_RETRIES:-1}
MIN_MEM_MB=${MIN_MEM_MB:-1000}; MIN_DISK_MB=${MIN_DISK_MB:-3000}
DIFF_MAX_BYTES=${DIFF_MAX_BYTES:-250000}
RED_ON_BASE=${RED_ON_BASE:-0}
RUNNER_ENGINE=${RUNNER_ENGINE:-grok}
RUNNER_MODEL=${RUNNER_MODEL:-grok-4.7}
RUNNER_THINKING=${RUNNER_THINKING:-}
VERIFIER_ENGINE=${VERIFIER_ENGINE:-goose}
VERIFIER_MODEL=${VERIFIER_MODEL:-google:gemini-4-hydrogen}
VERIFIER_THINKING=${VERIFIER_THINKING:-medium}
VERIFY_WAIT=${VERIFY_WAIT:-1800}
TEST_WAIT=${TEST_WAIT:-900}
REGATE=${REGATE:-0}
KEEP_CLONES=${KEEP_CLONES:-0}
CAMPAIGN_NOTIFY=${CAMPAIGN_NOTIFY:-summary}
export CAMPAIGN_NOTIFY
WAVE_LANE=${WAVE_LANE:-standard}
export WAVE_LANE
export RUNNER_WAIT=${RUNNER_WAIT:-7200} RUNNER_TURNS=${RUNNER_TURNS:-200} MAXRERUN=${MAXRERUN:-2} MAXPAR=${MAXPAR:-1}
export RUNNER_ENGINE RUNNER_MODEL RUNNER_THINKING VERIFIER_ENGINE VERIFIER_MODEL VERIFIER_THINKING
export VERIFY_WAIT TEST_WAIT DIFF_MAX_BYTES RED_ON_BASE PROFILE ALLOW_DIR_SCOPE LOCK HEAVY_LOCK="$LOCK"

mkdir -p "$S3RUN"; export S3RUN
CNAME=$(basename "$CAMP"); STAMP=$(date -u +%Y%m%dT%H%MZ)
OUT=${OUT_DIR:-$OUTROOT/$STAMP}; mkdir -p "$OUT"
export PHASE_FILE="$OUT/phase.json"
W=${SCRATCH_ROOT:-/var/tmp}/s3-camp-$CNAME-$$; mkdir -p "$W/prompts"
exec > >(tee -a "$OUT/REPORT.txt") 2>&1
finish(){
  write_wave_phase "bundle" "" "exit=$1"
  echo "$1" > "$OUT/EXIT_CODE"
  echo "== EXIT $1"
  if [ "${GO:-0}" = 1 ]; then
    s3_emit_campaign_summary "$CNAME" "$PROFILE" "$1" "${INTEG:--}" "${TAMPER:-0}" "$OUT/RESULT.tsv" "${BASE_SHA:-unknown}" || true
    if [ -f "$KIT/bundle.sh" ]; then bash "$KIT/bundle.sh" "$CAMP" "$OUT" 2>&1 | tail -2; fi
  fi
  sleep 1
  exit "$1"
}
trap 'echo "SIGNAL: aborted"; finish 130' INT TERM HUP

declare -A SLUG ALLOWED PROMPT VERIFY MODE ST BRN SHA WT GR WHY
IDS=()
[ -f "$CAMP/manifest.tsv" ] || { echo "no $CAMP/manifest.tsv"; finish 2; }
while IFS=$'\t' read -r id slug paths prompt verify mode extra || [ -n "${id:-}" ]; do
  [[ -z "${id:-}" || "$id" == \#* ]] && continue
  if [ -n "${extra:-}" ]; then echo "FATAL: >6 TAB columns in manifest for $id"; finish 2; fi
  mode=${mode:-default}
  IDS+=("$id"); SLUG[$id]=$slug; ALLOWED[$id]=$paths; PROMPT[$id]=$prompt; VERIFY[$id]=$verify; MODE[$id]=$mode
  ST[$id]=MISSING; GR[$id]=-; WHY[$id]=""
done < "$CAMP/manifest.tsv"
# Immutable wave size: every multi-item wave (including strict) uses a quick per-item
# suite. VERIFY, checks/$id.sh, and profile_checks_in_clone still run; the mandatory
# full integration gate covers the merged tree. A one-item wave uses GATE_SUITE.
# FORCE_ITEM_GATE_SUITE, when set by the caller, overrides both.
WAVE_SIZE=${#IDS[@]}
if [ "$WAVE_SIZE" -gt 1 ]; then
  ITEM_GATE_SUITE=${FORCE_ITEM_GATE_SUITE:-quick}
else
  ITEM_GATE_SUITE=${FORCE_ITEM_GATE_SUITE:-$GATE_SUITE}
fi
export WAVE_SIZE ITEM_GATE_SUITE

fail=0
chk(){
  local msg=$1; shift
  if "$@"; then echo "  ok   $msg"; else echo "  FAIL $msg"; fail=1; fi
}
render(){ rm -f "$W/prompts/$1.md.gate_fb"; sed "s/{{TAG}}/$1/g" "$CAMP/${PROMPT[$1]}" > "$W/prompts/$1.md"; }
mkmanifest(){
  local f=$1; shift; : > "$f"; local i
  for i in "$@"; do
    printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$i" "${SLUG[$i]}" "${ALLOWED[$i]}" "$W/prompts/$i.md" "${VERIFY[$i]}" "${MODE[$i]}" >> "$f"
  done
}

echo "== CAMPAIGN $CNAME  profile=$PROFILE  items: ${IDS[*]}  out: $OUT"
echo "== PREFLIGHT"
write_wave_phase "preflight" "" "checking interlocks"
echo "REPO=$R  BASE_REF=$BASE_REF  BASE_SHA=$BASE_SHA ($(git -C "$R" log -1 --format=%s "$BASE_SHA"))"
HOOKS_SHA=$(hash_hooks_dir "$HOOKDIR")
REMOTES_SHA=$(snap_remotes "$R")
REFS_SHA=$(snap_refs "$R" | sha256sum | awk '{print $1}')
DIRTY_SHA=$(snap_dirty "$R" "$S3_GIT_COMMON_DIR")
LS_REMOTE_SNAP=$(best_effort_ls_remote "$R")

chk "at least one item" test "${#IDS[@]}" -gt 0
chk "pre-push hook installed + executable" bash -c '[ -x "$1/pre-push" ] && grep -q ATOOLS_ALLOW_PUSH "$1/pre-push"' _ "$HOOKDIR"
if [ "$PROFILE" = "python-actl" ] && [ "$R" = "/root/atools" ]; then
  chk "reference-transaction hook installed + executable" test -x "$HOOKDIR/reference-transaction"
  chk "git config atools.guardMain = true" bash -c '[ "$(git -C "$1" config --bool atools.guardMain 2>/dev/null || echo false)" = "true" ]' _ "$R"
fi
chk "base checkout: clean working tree" bash -c '[ -z "$(git -C "$1" status --porcelain=v1 --untracked-files=normal)" ]' _ "$R"
chk "fanout exists + bash -n" bash -c '[ -f "$1" ] && bash -n "$1"' _ "$FANOUT"
chk "fanout has v5+ guards" bash -c 'grep -q "RED_ON_BASE" "$1" && grep -q "TAMPER_SELFTEST" "$1" && grep -q "test_excerpt" "$1"' _ "$FANOUT"
chk "fanout declares silent/rollup batch notify policy" bash -c '[ "$(grep -c "ATOOLS_NOTIFY_POLICY=rollup" "$1")" -ge 2 ] && [ "$(grep -c "ATOOLS_NOTIFY_DISABLE=1" "$1")" -ge 2 ]' _ "$FANOUT"
if [ "$PROFILE" = "python-actl" ]; then
  chk "python-actl pytest excludes slow_e2e" bash -c 'grep -q -- "-m \"not slow_e2e\"" "$1/profiles/python-actl.sh"' _ "$KIT"
fi
chk "no obsolete A""UTHOR_ names in kit scripts" bash -c '! grep -qE "(^|[^A-Z_])A""UTHOR_[A-Z]+" "$1"/*.sh "$1"/profiles/*.sh "$2" 2>/dev/null' _ "$KIT" "$FANOUT"
chk "kit files match SHA256SUMS" verify_kit_pins "$KIT"
chk "no campaign running" bash -c 'exec 8>"$1"; flock -n 8' _ "$CAMPLOCK"
chk "MemAvailable >= $MIN_MEM_MB MB" bash -c '[ "$(awk "/MemAvailable/{print int(\$2/1024)}" /proc/meminfo)" -ge "$1" ]' _ "$MIN_MEM_MB"
chk "disk /var/tmp >= $MIN_DISK_MB MB" bash -c '[ "$(df -Pm /var/tmp | awk "NR==2{print \$4}")" -ge "$1" ]' _ "$MIN_DISK_MB"

for id in "${IDS[@]}"; do
  chk "[$id] tag format WI-<CAMPAIGN>-<AREA>[-<n>], slug format" bash -c '[[ "$1" =~ $3 ]] && [[ "$2" =~ $4 ]]' _ "$id" "${SLUG[$id]}" "$TAG_RE" "$SLUG_RE"
  chk "[$id] mode is default or refactor" bash -c '[ "$1" = "default" ] || [ "$1" = "refactor" ]' _ "${MODE[$id]}"
  chk "[$id] tag not used in git history" bash -c '{ [ "${REGATE:-0}" = 1 ] && cut -f1 "$2/regate.tsv" 2>/dev/null | grep -qx "$3"; } || ! git -C "$1" log --all --format=%s | grep -qF "($3)"' _ "$R" "$CAMP" "$id"
  chk "[$id] allowed paths valid + verify cmd set" bash -c '
    [ -n "$1" ] && [ -n "$2" ] || exit 1
    source "$3/common.sh"
    for sf in $1; do
      validate_scope_entry "$sf" "$4" || exit 1
      if [[ "$sf" != */ ]] && [ -d "$5/$sf" ]; then exit 1; fi
    done
  ' _ "${ALLOWED[$id]}" "${VERIFY[$id]}" "$KIT" "$ALLOW_DIR_SCOPE" "$R"
  chk "[$id] prompt present, has {{TAG}}" bash -c '[ -s "$1" ] && grep -qF "{{TAG}}" "$1"' _ "$CAMP/${PROMPT[$id]}"
  chk "[$id] no leftover branch/worktree" bash -c '{ [ "${REGATE:-0}" = 1 ] && cut -f1 "$4/regate.tsv" 2>/dev/null | grep -qx "$2"; } || { ! git -C "$1" branch --list "wip/qctl-$2-*" | grep -q . && [ ! -e "$1-wt-qctl-$2" ] && [ ! -e "$3" ]; }' _ "$R" "$id" "$(wt_path_for "$id")" "$CAMP"
  if [ "$REQUIRE_ITEM_CHECK" = "1" ]; then
    chk "[$id] required checks/$id.sh executable" test -x "$CAMP/checks/$id.sh"
  fi
  render "$id" 2>/dev/null
done

free -m | sed -n '1,3p'; echo "load: $(cut -d' ' -f1-3 /proc/loadavg)"
echo "tags: ${IDS[*]}"
echo "caps: PROFILE=$PROFILE ALLOW_DIR_SCOPE=$ALLOW_DIR_SCOPE RUNNER=${RUNNER_ENGINE}:${RUNNER_MODEL} VERIFIER=${VERIFIER_ENGINE}:${VERIFIER_MODEL} RUNNER_WAIT=$RUNNER_WAIT RUNNER_TURNS=$RUNNER_TURNS MAXRERUN=$MAXRERUN MAXPAR=$MAXPAR GATE_RETRIES=$GATE_RETRIES GATE_SUITE=$GATE_SUITE ITEM_GATE_SUITE=$ITEM_GATE_SUITE WAVE_LANE=$WAVE_LANE WAVE_SIZE=$WAVE_SIZE DIFF_MAX_BYTES=$DIFF_MAX_BYTES"

# Dump resolved config for deterministic detached tmux & KIT_PINS auditability
declare -p R REPO S3_GIT_COMMON_DIR BASE_REF BASE_SHA BASE WT_ROOT CAMPAIGN FANOUT S3RUN OUTROOT HOOKDIR \
  LOCK HEAVY_LOCK CAMPLOCK PROFILE ALLOW_DIR_SCOPE GATE_RETRIES GATE_SUITE GATE_TEST_DIRS GATE_PROOFS \
  REQUIRE_ITEM_CHECK MIN_MEM_MB MIN_DISK_MB RUNNER_WAIT RUNNER_TURNS RUNNER_ENGINE RUNNER_MODEL \
  RUNNER_THINKING VERIFIER_ENGINE VERIFIER_MODEL VERIFIER_THINKING VERIFY_WAIT TEST_WAIT MAXRERUN \
  MAXPAR DIFF_MAX_BYTES RED_ON_BASE REGATE KEEP_CLONES WAVE_LANE WAVE_SIZE ITEM_GATE_SUITE > "$OUT/run.env"

{
  echo "# tool versions used by this campaign run ($(date -u +%FT%TZ))"
  ( cd "$KIT" && sha256sum campaign.sh fanout.sh common.sh selftest_tamper.sh bundle.sh deflake_proof.py rust_revert_prod.py profiles/*.sh 2>/dev/null )
  sha256sum "$FANOUT" "$OUT/run.env" 2>/dev/null
  echo "REPO=$R BASE_REF=$BASE_REF BASE_SHA=$BASE_SHA PROFILE=$PROFILE"
  echo "RUNNER=${RUNNER_ENGINE}:${RUNNER_MODEL} VERIFIER=${VERIFIER_ENGINE}:${VERIFIER_MODEL}"
  sha256sum "$CAMP/manifest.tsv" "$CAMP"/prompts/* "$CAMP"/checks/* 2>/dev/null || true
} > "$OUT/KIT_PINS.txt"

[ "$fail" -eq 0 ] || { echo "PREFLIGHT FAILED - not launching"; rm -rf "$W"; finish 2; }
[ "${GO:-0}" = 1 ] || { echo "PREFLIGHT OK. Dry run. Re-run with GO=1. FREEZE $R ($BASE_REF) and $HOOKDIR until the campaign finishes."; rm -rf "$W"; finish 0; }

if [ "${DETACH:-1}" = 1 ] && [ -z "${S3_IN_TMUX:-}" ]; then
  name=s3-camp-$CNAME
  tmux has-session -t "$name" 2>/dev/null && { echo "tmux session $name already exists"; rm -rf "$W"; finish 2; }
  tmux new-session -d -s "$name" "bash -c 'source $(printf %q "$OUT/run.env"); export S3_IN_TMUX=1 GO=1 OUT_DIR=$(printf %q "$OUT"); exec bash $(printf %q "$KIT/campaign.sh")'"
  echo "LAUNCHED detached: tmux session '$name'. Report: $OUT/REPORT.txt  Exit code file: $OUT/EXIT_CODE (appears when done)."
  echo "Stop: tmux kill-session -t $name"; rm -rf "$W"; exit 0
fi

# Hold CAMPLOCK on FD 8 for the ENTIRE campaign runner lifecycle (preflight -> fanout -> gates -> integration)
exec 8>"$CAMPLOCK"
flock -n 8 || { echo "FATAL: another campaign is already running ($CAMPLOCK)"; rm -rf "$W"; finish 2; }
export CAMPAIGN_LOCK_HELD=1

TAMPER=0; RUNDIR=""; LAUNCHN=0
launch(){
  local mf=$1; touch "$W/.mark"; sleep 1
  echo "== LAUNCH fanout: $(awk -F'\t' '{printf "%s ",$1}' "$mf")"
  LAUNCHN=$((LAUNCHN+1)); local rd="$S3RUN/$(date -u +%Y%m%dt%H%M%Sz)-p$$-n$LAUNCHN"
  ( exec 8>&-; RUN="$rd" FANOUT_OUT="$rd/fanout.stdout.log" R="$R" REPO="$R" S3_GIT_COMMON_DIR="$S3_GIT_COMMON_DIR" \
    BASE_REF="$BASE_REF" BASE_SHA="$BASE_SHA" BASE="$BASE_SHA" WT_ROOT="$WT_ROOT" PROFILE="$PROFILE" \
    ALLOW_DIR_SCOPE="$ALLOW_DIR_SCOPE" HEAVY_LOCK="$LOCK" MANIFEST="$mf" MAXPAR="$MAXPAR" \
    RED_ON_BASE="$RED_ON_BASE" DIFF_MAX_BYTES="$DIFF_MAX_BYTES" CAMPAIGN_LOCK_HELD=1 \
    WAVE_LANE="$WAVE_LANE" PHASE_FILE="${PHASE_FILE:-$OUT/phase.json}" \
    bash "$FANOUT" </dev/null ); FANRC=$?
  local s=""; [ -f "$rd/SUMMARY.tsv" ] && s="$rd/SUMMARY.tsv"
  if [ -z "$s" ] && [ -d "$S3RUN_LEGACY" ]; then
    s=$(find "$S3RUN_LEGACY" -maxdepth 2 -name SUMMARY.tsv -newer "$W/.mark" 2>/dev/null | xargs -r ls -t 2>/dev/null | head -1)
    [ -n "$s" ] && { echo "NOTE: fanout wrote to legacy $S3RUN_LEGACY; copying run dir into $S3RUN"; cp -a "$(dirname "$s")" "$S3RUN/" 2>/dev/null; }
  fi
  RUNDIR=${s:+$(dirname "$s")}; echo "== fanout rc=$FANRC run=${RUNDIR:-NONE}"
  [ -n "$RUNDIR" ] || return 0
  grep -rl 'SECURITY TAMPER' "$RUNDIR" >/dev/null 2>&1 && { TAMPER=1; echo "!! SECURITY TAMPER marker in $RUNDIR"; }
  local id st att sha br wt rest
  while IFS=$'\t' read -r id st att sha br wt rest; do
    [[ " ${IDS[*]} " == *" $id "* ]] || continue
    ST[$id]=$st; SHA[$id]=$sha; BRN[$id]=$br; WT[$id]=$wt
    if [ "$st" != "APPROVE" ] && [ -s "$RUNDIR/$id/reason.txt" ]; then
      WHY[$id]="fanout: $(head -n 1 "$RUNDIR/$id/reason.txt" | tr '\t\n' '  ')"
    fi
  done < "$RUNDIR/SUMMARY.tsv"
}

GOK=1
make_clone(){
  local D=$1; shift; rm -rf "$D"
  git clone -q --shared "$R" "$D" && git -C "$D" checkout -q --detach "$BASE_SHA" || { echo "clone failed"; return 1; }
  local b
  for b in "$@"; do
    git -C "$D" fetch -q "$R" "$b" && git -C "$D" -c core.hooksPath=/dev/null -c user.name=s3gate -c user.email=s3gate@local merge -q --no-ff -m "s3gate merge $b" FETCH_HEAD || { echo "MERGE FAILED: $b"; return 1; }
  done
  git -C "$D" checkout -q -B "$BASE_REF" || return 1
}

gate_item(){
  local id=$1 suite=${2:-${ITEM_GATE_SUITE:-${GATE_SUITE:-full}}} br=${BRN[$1]:-} D=$W/gate-$1 f n s tip_full csha
  GOK=1
  {
    echo "== GATE $id branch=$br sha=${SHA[$id]:-}"
    [ -n "$br" ] && tip_full=$(git -C "$R" rev-parse -q --verify "$br" 2>/dev/null) || { echo "branch missing"; GOK=0; tip_full=""; }
    if [ "$GOK" = 1 ]; then
      if [ -n "${SHA[$id]:-}" ] && [ "${SHA[$id]}" != "-" ] && [ "${#SHA[$id]}" -eq 40 ] && [ "$tip_full" != "${SHA[$id]}" ]; then
        echo "TIP MISMATCH: $br=$tip_full != summary ${SHA[$id]}"; GOK=0
      fi
      [ "$(git -C "$R" merge-base "$BASE_SHA" "$br")" = "$BASE_SHA" ] || { echo "branch not based on BASE_SHA"; GOK=0; }
      [ "$(git -C "$R" rev-list --count "$BASE_SHA..$br")" -eq 1 ] || { echo "expected exactly 1 commit over BASE_SHA"; GOK=0; }
      [ "$(git -C "$R" rev-list --merges --count "$BASE_SHA..$br")" = 0 ] || { echo "merge commits in branch"; GOK=0; }
      while read -r csha; do
        [ -z "$csha" ] && continue
        validate_commit_msg_canonical "$R" "$id" "$csha" || GOK=0
      done < <(git -C "$R" rev-list "$BASE_SHA..$br")
      while read -r f; do
        [ -z "$f" ] && continue
        path_in_scope "$f" "${ALLOWED[$id]}" "$ALLOW_DIR_SCOPE" || { echo "SCOPE VIOLATION: $f"; GOK=0; }
      done < <(git -C "$R" diff --no-renames --name-only "$BASE_SHA..$br")
      echo "files: $(git -C "$R" diff --shortstat "$BASE_SHA..$br")"
    fi
    if [ "$GOK" = 1 ]; then
      make_clone "$D" "$br" || GOK=0
      if [ "$GOK" = 1 ]; then
        write_wave_phase "gate:verify" "$id" "running item verify"
        ( exec 8>&- 3>&-; cd "$D" && profile_run_in_env flock -w 3600 "$LOCK" timeout 900 bash -c "${VERIFY[$id]}" </dev/null ) > "$OUT/verify_$id.txt" 2>&1
        n=$?; echo "item verify rc=$n"; [ "$n" -eq 0 ] || GOK=0
        profile_checks_in_clone "$D" "$id" "$OUT" "$KIT" "$BASE_SHA" "$suite"
        if [ -x "$CAMP/checks/$id.sh" ]; then
          write_wave_phase "gate:item-check" "$id" "checks/$id.sh"
          ( exec 8>&- 3>&-; cd "$D" && profile_run_in_env flock -w 3600 "$LOCK" env CLONE="$D" BR="$br" BASE="$BASE_SHA" BASE_SHA="$BASE_SHA" bash "$CAMP/checks/$id.sh" </dev/null ) > "$OUT/check_$id.txt" 2>&1
          n=$?; echo "item check rc=$n"; [ "$n" -eq 0 ] || GOK=0
        fi
      fi
    fi
    echo "== GATE $id => $([ "$GOK" = 1 ] && echo PASS || echo FAIL)"
  } > "$OUT/gate_$id.txt" 2>&1
  [ "${KEEP_CLONES:-0}" = 1 ] || rm -rf "$D"
  sed 's/^/   /' "$OUT/gate_$id.txt"
  [ "$GOK" = 1 ]
}

retry_item(){
  local id=$1 ts br=${BRN[$1]} wt=${WT[$1]}
  ts=$(date -u +%Y%m%dT%H%M%S)
  git -C "$R" update-ref "refs/qctl-archive/$id-$ts" "$br" && echo "archived $br -> refs/qctl-archive/$id-$ts"
  git -C "$R" worktree remove --force "$wt" 2>/dev/null || true
  git -C "$R" branch -D "$br" >/dev/null 2>&1 || true
  # PA-10: NEVER mutate $W/prompts/$id.md (shared with verifier). Write gate feedback to .gate_fb for runner only.
  tail -n 40 "$OUT/gate_$id.txt" > "$W/prompts/$id.md.gate_fb"
  ST[$id]=MISSING
}

REGATED=()
if [ "${REGATE:-0}" = 1 ] && [ -s "$CAMP/regate.tsv" ]; then
  while IFS=$'\t' read -r -u 3 id ref || [ -n "${id:-}" ]; do
    [ -z "${id:-}" ] && continue
    [[ " ${IDS[*]} " == *" $id "* ]] || { echo "regate: $id not in manifest, skipped"; continue; }
    BRN[$id]=$ref; SHA[$id]=$(git -C "$R" rev-parse "$ref"); ST[$id]=APPROVE; WT[$id]=-; REGATED+=("$id")
    echo "== regate $id from $ref"
    if gate_item "$id"; then
      cp "$OUT/gate_$id.txt" "$OUT/gate_${id}_regate.txt" 2>/dev/null; GR[$id]=PASS
    else
      cp "$OUT/gate_$id.txt" "$OUT/gate_${id}_regate.txt" 2>/dev/null; GR[$id]=FAIL
      WHY[$id]="regate: $(grep -E 'VIOLATION|BAD SUBJECT|FAILED|rc=[1-9]|missing|lacks|MISMATCH' "$OUT/gate_$id.txt" | head -3 | tr '\n' ';')"
    fi
  done 3< "$CAMP/regate.tsv"
fi

attempt=0; todo=(); for id in "${IDS[@]}"; do [[ " ${REGATED[*]:-} " == *" $id "* ]] || todo+=("$id"); done
while [ ${#todo[@]} -gt 0 ]; do
  mkmanifest "$W/manifest.$attempt.tsv" "${todo[@]}"
  write_wave_phase "fanout" "" "running ${#todo[@]} item(s)"
  launch "$W/manifest.$attempt.tsv"
  [ "$TAMPER" = 1 ] && break
  [ "$(git -C "$R" rev-parse "$BASE_REF")" = "$BASE_SHA" ] || { echo "!! $BASE_REF moved during campaign"; TAMPER=1; break; }
  redo=()
  for id in "${todo[@]}"; do
    if [ "${ST[$id]}" = APPROVE ]; then
      echo "== gate $id (attempt $attempt)"
      if gate_item "$id"; then
        cp "$OUT/gate_$id.txt" "$OUT/gate_${id}_a$attempt.txt" 2>/dev/null; GR[$id]=PASS
        [ -n "${WHY[$id]}" ] && WHY[$id]="passed after retry; earlier ${WHY[$id]}"
      else
        cp "$OUT/gate_$id.txt" "$OUT/gate_${id}_a$attempt.txt" 2>/dev/null; GR[$id]=FAIL
        WHY[$id]="gate: $(grep -E 'VIOLATION|BAD SUBJECT|FAILED|rc=[1-9]|missing|lacks|MISMATCH' "$OUT/gate_$id.txt" | head -3 | tr '\n' ';')"
        redo+=("$id")
      fi
    fi
  done
  [ ${#redo[@]} -gt 0 ] && [ "$attempt" -lt "$GATE_RETRIES" ] || break
  for id in "${redo[@]}"; do retry_item "$id"; done
  todo=("${redo[@]}"); attempt=$((attempt+1)); echo "== relaunch after gate failure: ${todo[*]}"
done

run_integration(){
  local id D
  local -a brs=()
  for id in "${PASSED[@]}"; do brs+=("${BRN[$id]}"); done
  write_wave_phase "gate:integration" "integration" "merged ${#PASSED[@]} branch(es)"
  GOK=1
  D=$W/gate-integration
  {
    echo "== INTEGRATION gate: all passed items merged together"
    make_clone "$D" "${brs[@]}" || GOK=0
    if [ "$GOK" = 1 ]; then
      for id in "${PASSED[@]}"; do
        ( exec 8>&- 3>&-; cd "$D" && profile_run_in_env flock -w 3600 "$LOCK" timeout 900 bash -c "${VERIFY[$id]}" </dev/null ) >/dev/null 2>&1 || { echo "verify[$id] failed in merged tree"; GOK=0; }
      done
      profile_checks_in_clone "$D" integration "$OUT" "$KIT" "$BASE_SHA" full
    fi
    echo "== INTEGRATION => $([ "$GOK" = 1 ] && echo PASS || echo FAIL)"
  } > "$OUT/gate_integration.txt" 2>&1
  sed 's/^/   /' "$OUT/gate_integration.txt"
  [ "${KEEP_CLONES:-0}" = 1 ] || rm -rf "$D"
  [ "$GOK" = 1 ] && INTEG=PASS || INTEG=FAIL
}

PASSED=(); for id in "${IDS[@]}"; do [ "${GR[$id]}" = PASS ] && PASSED+=("$id"); done
INTEG=-
# Full integration on every multi-pass wave, including a single survivor of a quick per-item gate.
if [ "$TAMPER" = 0 ] && { [ "${#PASSED[@]}" -gt 1 ] || { [ "$WAVE_SIZE" -gt 1 ] && [ "${#PASSED[@]}" -eq 1 ] && [ "$ITEM_GATE_SUITE" = "quick" ]; }; }; then
  run_integration
  if [ "$INTEG" = FAIL ] && [ "${#PASSED[@]}" -gt 1 ]; then
    survivors=()
    failed_solo=0
    bisect_ids=("${PASSED[@]}")
    for id in "${bisect_ids[@]}"; do
      echo "== bisect solo full gate $id"
      if gate_item "$id" full; then
        survivors+=("$id")
      else
        failed_solo=1
        GR[$id]=FAIL
        WHY[$id]="gate(bisect): solo full-suite failed"
      fi
    done
    if [ "$failed_solo" = 0 ]; then
      echo "interaction failure across branches"
      INTEG=FAIL
    else
      PASSED=()
      if [ "${#survivors[@]}" -ge 1 ]; then
        PASSED=("${survivors[@]}")
        run_integration
        if [ "$INTEG" = FAIL ] && [ "${#PASSED[@]}" -gt 1 ]; then
          echo "interaction failure across branches"
          INTEG=FAIL
        fi
      fi
    fi
  elif [ "$INTEG" = FAIL ] && [ "${#PASSED[@]}" -eq 1 ]; then
    # Lone quick survivor of a multi-item wave failed the full integration suite.
    # Fail it closed. elif (not a following if) so a bisect that already isolated
    # one full-passing item is left in PASSED even if INTEG stayed FAIL.
    only_id=${PASSED[0]}
    echo "== lone survivor $only_id failed full integration; failing closed"
    GR[$only_id]=FAIL
    WHY[$only_id]="gate: full integration failed"
    PASSED=()
  fi
fi

[ "$(git -C "$R" rev-parse "$BASE_REF")" = "$BASE_SHA" ] || { echo "!! $BASE_REF changed"; TAMPER=1; }
[ "$(hash_hooks_dir "$HOOKDIR")" = "$HOOKS_SHA" ] || { echo "!! hooks dir changed"; TAMPER=1; }
[ "$(snap_remotes "$R")" = "$REMOTES_SHA" ] || { echo "!! remote-tracking refs changed"; TAMPER=1; }
[ "$(snap_refs "$R" | sha256sum | awk '{print $1}')" = "$REFS_SHA" ] || { echo "!! non-scratch refs changed"; TAMPER=1; }
[ "$(snap_dirty "$R" "$S3_GIT_COMMON_DIR")" = "$DIRTY_SHA" ] || { echo "!! repo working tree changed"; TAMPER=1; }
LS_REMOTE_END=$(best_effort_ls_remote "$R")
if [ "$LS_REMOTE_SNAP" != "NO_ORIGIN" ] && [ "$LS_REMOTE_SNAP" != "UNREACHABLE" ] && [ "$LS_REMOTE_END" != "UNREACHABLE" ] && [ "$LS_REMOTE_END" != "$LS_REMOTE_SNAP" ]; then
  echo "WARN: origin ls-remote changed during campaign ($LS_REMOTE_SNAP -> $LS_REMOTE_END)"
fi

echo; echo "== RESULT"; printf 'tag\tfanout\tgate\tbranch\tsha\treason\n' > "$OUT/RESULT.tsv"
for id in "${IDS[@]}"; do
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$id" "${ST[$id]}" "${GR[$id]}" "${BRN[$id]:--}" "${SHA[$id]:--}" "${WHY[$id]}" >> "$OUT/RESULT.tsv"
done
{ column -t -s $'\t' "$OUT/RESULT.tsv" 2>/dev/null || cat "$OUT/RESULT.tsv"; }; echo "integration: $INTEG   tamper: $TAMPER"

{
  echo '#!/usr/bin/env bash'
  echo '# Generated MERGE_PLAN. Review, then run by hand (requires the Owner key). Nothing here pushes.'
  if [[ "$BASE_REF" == wip/* ]]; then
    echo "# TARGET CLASS: STAGING BRANCH ($BASE_REF) — eligible for qctl auto-merge when auto_merge_staging/auto_merge_refs is enabled. Does NOT touch main."
  else
    echo "# TARGET CLASS: PROTECTED BRANCH ($BASE_REF) — MANUAL OWNER MERGE ONLY (requires Owner key after reviewing BUNDLE.md; qctl NEVER auto-merges into $BASE_REF)."
  fi
  echo "# Safe execution wrapper: qctl with-hold --ttl 5m --repo \"$REPO\" --ref \"$BASE_REF\" -- bash <this_plan.sh>"
  if [ "$INTEG" = FAIL ]; then
    echo "# WARNING: INTEGRATION FAILED (INTEG=FAIL) — DO NOT EXECUTE MULTI-MERGE."
    echo "# Inspect REPORT.txt and integration logs, then merge a single branch manually if desired."
    echo "exit 1"
    printf '# set -e; cd %q && test "$(git rev-parse %q)" = %s\n' "$R" "$BASE_REF" "$BASE_SHA"
    for id in "${PASSED[@]}"; do
      printf '# Flow: base=%s (%s) <- branch=%s\n' "$BASE_REF" "$BASE_SHA" "${BRN[$id]}"
      printf '# [BLOCKED: INTEG=FAIL] git merge --no-ff %q -m %q\n' "${BRN[$id]}" "Merge branch '${BRN[$id]}' into ${BASE_REF} (${id})"
    done
  else
    printf 'set -e; cd %q && test "$(git rev-parse %q)" = %s\n' "$R" "$BASE_REF" "$BASE_SHA"
    for id in "${PASSED[@]}"; do
      printf '# Flow: base=%s (%s) <- branch=%s\n' "$BASE_REF" "$BASE_SHA" "${BRN[$id]}"
      printf 'git merge --no-ff %q -m %q\n' "${BRN[$id]}" "Merge branch '${BRN[$id]}' into ${BASE_REF} (${id})"
    done
  fi
  echo "# after merging: re-run this campaign's proofs on $BASE_REF; push is manual and requires the Owner key"
  for id in "${PASSED[@]}"; do
    printf '# cleanup: git worktree remove %q && git branch -d %q\n' "${WT[$id]}" "${BRN[$id]}"
  done
} > "$OUT/MERGE_PLAN.sh"

code=0; bad=0
for id in "${IDS[@]}"; do [ "${GR[$id]}" = FAIL ] && bad=12; done
[ "$INTEG" = FAIL ] && bad=12
for id in "${IDS[@]}"; do [ "${ST[$id]}" = MISSING ] && code=11; done
[ "$code" = 0 ] && for id in "${IDS[@]}"; do [ "${ST[$id]}" != APPROVE ] && [ "${ST[$id]}" != MISSING ] && code=10; done
[ "$code" = 0 ] && code=$bad
[ "$TAMPER" = 1 ] && code=13
rm -rf "$W"
echo "files: $OUT/{REPORT.txt,RESULT.tsv,MERGE_PLAN.sh,gate_*.txt,suite_*.txt,proof_*.txt}"
finish "$code"
