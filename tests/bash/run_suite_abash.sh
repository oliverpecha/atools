#!/usr/bin/env bash
set -uo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ABASH_BIN="$REPO_DIR/bin/abash"

PASS=0
FAIL=0

T="$(mktemp -d /tmp/abash_suite.XXXXXX)"
trap 'rm -rf "$T"' EXIT INT TERM

check() {
  local name="$1"
  shift
  local log="$T/${name}.log"
  if ( "$@" ) >"$log" 2>&1; then
    echo "Running $name... [PASS]"
    PASS=$((PASS + 1))
  else
    echo "Running $name... [FAIL]"
    sed 's/^/  | /' "$log"
    FAIL=$((FAIL + 1))
  fi
}

# T1: Read-only commands do NOT create runtime or sync directories
t_readonly_no_side_effects() {
  local rt="$T/t1_rt"
  local sy="$T/t1_sync"
  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" --help >/dev/null || return 1
  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" status >/dev/null || return 1
  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" log >/dev/null || return 1
  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" std >/dev/null || return 1
  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" guide >/dev/null || return 1
  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" readme >/dev/null || return 1
  [[ ! -e "$rt" && ! -e "$sy" ]]
}

# T2: direct execution and 7-char ID lookup
t_direct_run_and_lookup() {
  local rt="$T/t2_rt"
  local sy="$T/t2_sync"
  mkdir -p "$sy"
  cat << 'EOF' > "$sy/20261031T2100Z_hello.sh"
#!/usr/bin/env bash
echo "HELLO_FROM_ABASH"
EOF
  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" run 1 || return 1
  local run_id
  run_id=$(cut -f1 "$rt/history.log")
  [[ "$run_id" =~ ^[0-9a-f]{7}$ ]] || return 1
  local out
  out=$(ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" "$run_id") || return 1
  [[ "$out" == *"HELLO_FROM_ABASH"* ]]
}

# T3: Hold-list removal including removing the final held entry
t_hold_list_final_entry_removal() {
  local rt="$T/t3_rt"
  local sy="$T/t3_sync"
  mkdir -p "$sy"
  printf '#!/usr/bin/env bash\necho "HELD_ONE"\n' > "$sy/gemini-code-1793000000001.sh"

  # Start daemon: should put pre-existing pending script into hold.list
  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" start || return 1
  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" stop || return 1

  grep -Fxq "gemini-code-1793000000001.sh" "$rt/hold.list" || return 1

  # Manual run removes the single final entry from hold.list cleanly
  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" run 1 || return 1
  [[ ! -s "$rt/hold.list" ]]
}

# T4: Archive collision safety (same filename arriving twice never overwrites run/)
t_archive_no_overwrite() {
  local rt="$T/t4_rt"
  local sy="$T/t4_sync"
  mkdir -p "$sy"

  printf '#!/usr/bin/env bash\necho "FIRST_VERSION"\n' > "$sy/20261031T2105Z_dup.sh"
  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" run 1 || return 1

  printf '#!/usr/bin/env bash\necho "SECOND_VERSION"\n' > "$sy/20261031T2105Z_dup.sh"
  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" run 1 || return 1

  local count
  count=$(find "$sy/abash/run" -maxdepth 1 -type f -name "20261031T2105Z_dup*.sh" | wc -l)
  [[ "$count" -eq 2 ]] || return 1
  grep -q "FIRST_VERSION" "$sy/abash/run/20261031T2105Z_dup.sh" || return 1

  # Retrying the first SHA runs FIRST_VERSION, retrying the second SHA runs SECOND_VERSION
  local sha1 sha2 out1 out2
  sha1=$(sed -n '1p' "$rt/history.log" | cut -f1)
  sha2=$(sed -n '2p' "$rt/history.log" | cut -f1)
  out1=$(ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" retry "$sha1") || return 1
  out2=$(ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" retry "$sha2") || return 1
  [[ "$out1" == *"FIRST_VERSION"* && "$out2" == *"SECOND_VERSION"* ]]
}

# T5: Error propagation on failed execution in run and retry
t_error_propagation() {
  local rt="$T/t5_rt"
  local sy="$T/t5_sync"
  mkdir -p "$sy"
  printf '#!/usr/bin/env bash\necho "FAILING_NOW"\nexit 17\n' > "$sy/20261031T2110Z_fail.sh"

  if ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" run 1; then
    echo "Expected non-zero exit from failing script in run"
    return 1
  fi
  local st
  st=$(tail -n 1 "$rt/history.log" | cut -f3)
  [[ "$st" == "FAIL" ]] || return 1

  if ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" retry; then
    echo "Expected non-zero exit from failing script in retry"
    return 1
  fi
}

# T6: Shared execution lock prevents concurrent execution between two runners
t_shared_execution_lock() {
  local rt="$T/t6_rt"
  local sy="$T/t6_sync"
  mkdir -p "$sy"
  printf '#!/usr/bin/env bash\nsleep 1.5\necho "DONE_SLOW"\n' > "$sy/20261031T2115Z_slow1.sh"
  printf '#!/usr/bin/env bash\necho "DONE_FAST"\n' > "$sy/20261031T2116Z_slow2.sh"

  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" run 1 &
  local bg_pid=$!
  sleep 0.3

  local rc=0
  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" run 1 || rc=$?
  wait "$bg_pid" || return 1
  [[ "$rc" -eq 75 ]]
}

# T7: Kill terminates child and descendant processes and leaves no orphan tee
t_kill_descendants_and_no_orphan_tee() {
  local rt="$T/t7_rt"
  local sy="$T/t7_sync"
  mkdir -p "$sy"
  cat << 'EOF' > "$sy/20261031T2120Z_tree.sh"
#!/usr/bin/env bash
sleep 60 &
echo "CHILD_SLEEP_PID=$!"
wait
EOF

  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" run 1 >/dev/null 2>&1 &
  local runner_pid=$!
  sleep 0.4

  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" kill || return 1
  wait "$runner_pid" 2>/dev/null || true

  local st
  st=$(tail -n 1 "$rt/history.log" | cut -f3)
  [[ "$st" == "FAIL" ]] || return 1

  # Ensure no tee process referencing $rt remains alive
  ! pgrep -f "$rt/outputs" >/dev/null 2>&1
}

# T8: Symlinks in Sync are ignored and rejected
t_reject_symlinks() {
  local rt="$T/t8_rt"
  local sy="$T/t8_sync"
  mkdir -p "$sy"
  printf '#!/usr/bin/env bash\necho "REAL"\n' > "$T/outside.sh"
  ln -s "$T/outside.sh" "$sy/20261031T2125Z_sym.sh"

  local out
  out=$(ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" status)
  [[ "$out" == *"Queue Pending:   0"* ]]
}

# T9: Stale PID protection (unrelated process in daemon.pid is not signaled or reported running)
t_stale_pid_protection() {
  local rt="$T/t9_rt"
  local sy="$T/t9_sync"
  mkdir -p "$rt" "$sy"
  sleep 30 &
  local unrelated_pid=$!
  echo "$unrelated_pid" > "$rt/daemon.pid"
  echo "LIVE" > "$rt/state"

  local out
  out=$(ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" status)
  [[ "$out" == *"Stopped"* ]] || { kill "$unrelated_pid" 2>/dev/null || true; return 1; }

  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" stop >/dev/null
  # Unrelated sleep process must still be alive!
  kill -0 "$unrelated_pid" 2>/dev/null || return 1
  kill "$unrelated_pid" 2>/dev/null || true
}

# T10: Range and comma selectors in cat and flush
t_selectors_cat_and_flush() {
  local rt="$T/t10_rt"
  local sy="$T/t10_sync"
  mkdir -p "$sy"
  printf '#!/usr/bin/env bash\necho "S1"\n' > "$sy/20261031T2101Z_s1.sh"
  printf '#!/usr/bin/env bash\necho "S2"\n' > "$sy/20261031T2102Z_s2.sh"
  printf '#!/usr/bin/env bash\necho "S3"\n' > "$sy/20261031T2103Z_s3.sh"

  local cat_out
  cat_out=$(ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" cat "1, 3") || return 1
  [[ "$cat_out" == *"S1"* && "$cat_out" != *"S2"* && "$cat_out" == *"S3"* ]] || return 1

  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" flush "1-2" || return 1
  [[ -f "$sy/abash/flushed/20261031T2101Z_s1.sh" && -f "$sy/abash/flushed/20261031T2102Z_s2.sh" && -f "$sy/20261031T2103Z_s3.sh" ]]
}

check T1_readonly_no_side_effects t_readonly_no_side_effects
check T2_direct_run_and_lookup t_direct_run_and_lookup
check T3_hold_list_final_entry_removal t_hold_list_final_entry_removal
check T4_archive_no_overwrite t_archive_no_overwrite
check T5_error_propagation t_error_propagation
check T6_shared_execution_lock t_shared_execution_lock
check T7_kill_descendants_and_no_orphan_tee t_kill_descendants_and_no_orphan_tee
check T8_reject_symlinks t_reject_symlinks
check T9_stale_pid_protection t_stale_pid_protection
# T11: # abash: detach runs in tmux without blocking queue and tracks in status/kill
t_detach_directive_and_kill() {
  command -v tmux >/dev/null 2>&1 || return 0
  local rt="$T/t11_rt"
  local sy="$T/t11_sync"
  local sock="abash_test_$$"
  mkdir -p "$sy"
  cat << 'EOF' > "$sy/20261031T2130Z_long_detached.sh"
#!/usr/bin/env bash
# abash: detach id=bgjob1
echo "DETACH_STARTED"
sleep 15
echo "DETACH_FINISHED"
EOF
  printf '#!/usr/bin/env bash
echo "FAST_FOLLOWUP"
' > "$sy/20261031T2131Z_fast.sh"

  # Run detached script: returns immediately without blocking
  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_TMUX_SOCKET="$sock" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" run 1 || return 1

  # Queue is immediately unlocked so fast script runs right away
  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_TMUX_SOCKET="$sock" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" run 1 || return 1

  sleep 0.3
  local det_sha
  det_sha=$(grep "20261031T2130Z_long_detached.sh" "$rt/history.log" | cut -f1)
  [[ "$det_sha" =~ ^[0-9a-f]{7}$ ]] || return 1

  local st_out
  st_out=$(ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_TMUX_SOCKET="$sock" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" status)
  [[ "$st_out" == *"1. RUNNING (1)"* && "$st_out" == *"bgjob1"* ]] || return 1

  # Kill detached job by ID
  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_TMUX_SOCKET="$sock" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" kill "$det_sha" || return 1
  tmux -L "$sock" kill-server 2>/dev/null || true

  local final_st
  final_st=$(grep "^$det_sha" "$rt/history.log" | cut -f3)
  [[ "$final_st" == "FAIL" ]]
}

# T12: Stale script outputs (>30m) are archived to output/archived/
t_archive_stale_outputs() {
  local rt="$T/t12_rt"
  local sy="$T/t12_sync"
  mkdir -p "$sy/abash/output"
  echo "OLD" > "$sy/abash/output/old_report.txt"
  echo "NEW" > "$sy/abash/output/new_report.txt"
  touch -d "45 minutes ago" "$sy/abash/output/old_report.txt"

  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" start || return 1
  sleep 0.4
  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" stop || return 1

  [[ -f "$sy/abash/output/archived/old_report.txt" && -f "$sy/abash/output/new_report.txt" ]]
}

check T10_selectors_cat_and_flush t_selectors_cat_and_flush
check T11_detach_directive_and_kill t_detach_directive_and_kill
check T12_archive_stale_outputs t_archive_stale_outputs

echo "=========================================="
echo "Abash Suite Summary: $PASS Passed, $FAIL Failed"
echo "=========================================="
[[ "$FAIL" -eq 0 ]]
