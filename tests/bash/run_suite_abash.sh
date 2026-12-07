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
  sleep 0.5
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
  [[ "$st_out" == *"[● RUNNING]"* && "$st_out" == *"bgjob1"* ]] || return 1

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
# T13: # abash: detach is ignored after line 5
t_detach_only_first_5_lines() {
  local rt="$T/t13_rt"
  local sy="$T/t13_sync"
  local sock="abash_t13_$$"
  mkdir -p "$sy"
  cat << 'EOF' > "$sy/20261031T2140Z_line6.sh"
#!/usr/bin/env bash
# line 2
# line 3
# line 4
# line 5
# abash: detach id=should_not_detach
echo "RAN_IN_FOREGROUND"
EOF
  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_TMUX_SOCKET="$sock" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" run 1 || return 1
  local st
  st=$(tail -n 1 "$rt/history.log" | cut -f3)
  [[ "$st" == "OK" ]] || return 1
  ! tmux -L "$sock" ls >/dev/null 2>&1
}

# T14: Real PTY test of interactive `abash status` (CSI+SS3 arrows, 10-line output, hide RUNNING when 0, Enter/Ctrl+C/k/q)
t_interactive_status_pty() {
  command -v tmux >/dev/null 2>&1 || return 0
  command -v python3 >/dev/null 2>&1 || return 0
  local rt="$T/t14_rt"
  local sy="$T/t14_sync"
  local sock="abash_t14_$$"
  mkdir -p "$sy"

  cat << 'EOF' > "$sy/20261031T2150Z_pty_det.sh"
#!/usr/bin/env bash
# abash: detach id=ptyjob
for n in $(seq -w 1 12); do
  echo "OUT_LINE_${n}"
done
sleep 20
EOF
  printf '#!/usr/bin/env bash\necho "PTY_FAST_OK"\n' > "$sy/20261031T2151Z_pty_fast.sh"
  printf '#!/usr/bin/env bash\necho "PTY_PENDING"\n' > "$sy/20261031T2152Z_pty_pend.sh"

  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_TMUX_SOCKET="$sock" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" run 1 || return 1
  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_TMUX_SOCKET="$sock" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" run 1 || return 1
  sleep 0.5

  python3 - "$ABASH_BIN" "$rt" "$sy" "$sock" << 'PYTEST'
import fcntl, os, pty, re, select, signal, struct, subprocess, sys, termios, time

abash_bin, rt, sy, sock = sys.argv[1:5]
master, slave = pty.openpty()
fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 45, 115, 0, 0))

env = os.environ.copy()
env.pop("ABASH_NONINTERACTIVE", None)
env["ABASH_RUNTIME_DIR"] = rt
env["ABASH_SYNC_DIR"] = sy
env["ABASH_TMUX_SOCKET"] = sock
env["NO_COLOR"] = "1"
env["TERM"] = "xterm-256color"

def _attach_ctty():
    os.setsid()
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    signal.signal(signal.SIGQUIT, signal.SIG_DFL)

proc = subprocess.Popen(
    [abash_bin, "status"],
    stdin=slave, stdout=slave, stderr=slave,
    env=env, close_fds=True, preexec_fn=_attach_ctty,
)
os.close(slave)
os.set_blocking(master, False)

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

def read_until_pred(pred, desc, timeout=5.0):
    buf = ""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        r, _, _ = select.select([master], [], [], 0.1)
        if r:
            try:
                chunk = os.read(master, 16384)
                if not chunk:
                    break
                buf += chunk.decode("utf-8", errors="replace")
            except OSError:
                break
        clean = ANSI_RE.sub("", buf)
        if pred(clean):
            return clean
    raise AssertionError("Timed out waiting for %s. Got:\n%s" % (desc, ANSI_RE.sub("", buf)[-1500:]))

def read_until(needles, timeout=5.0):
    return read_until_pred(lambda c: all(n in c for n in needles), repr(needles), timeout=timeout)

def read_until_selected(substr, timeout=5.0):
    return read_until_pred(
        lambda c: any("❯" in ln and substr in ln for ln in c.splitlines()),
        f"cursor on {substr!r}",
        timeout=timeout,
    )

try:
    # 1. Initial frame: unnumbered headers + 10-line running preview + cursor on ptyjob
    out1 = read_until(["[● RUNNING]", "[⏳ PENDING]", "[○ RECENT", "ptyjob", "OUT_LINE_03", "OUT_LINE_12", "Keys:"])
    assert "1. RUNNING" not in out1 and "2. PENDING" not in out1 and "3. RECENT" not in out1, out1
    assert "OUT_LINE_01" not in out1, "Preview should show only last 10 lines, not line 01:\n" + out1
    assert any("❯" in ln and "ptyjob" in ln for ln in out1.splitlines()), "Cursor not on ptyjob:\n" + out1

    # 2. Down arrow (CSI \x1b[B) -> cursor moves to pending #1
    os.write(master, b"\x1b[B")
    read_until_selected("20261031T2152Z_pty_pend.sh")

    # 3. Down arrow (SS3 \x1bOB) -> cursor moves to first RECENT row; Enter prints log & returns immediately
    os.write(master, b"\x1bOB")
    read_until_selected("20261031T2151Z_pty_fast.sh")
    os.write(master, b"\r")
    out_rec = read_until(["PTY_FAST_OK", "[● RUNNING]", "Keys:"])
    assert "Return to status" not in out_rec, "Unexpected wait prompt:\n" + out_rec

    # 4. Up arrow (CSI \x1b[A + SS3 \x1bOA) -> cursor returns to ptyjob
    os.write(master, b"\x1b[A")
    read_until_selected("20261031T2152Z_pty_pend.sh")
    os.write(master, b"\x1bOA")
    read_until_selected("ptyjob")

    # 5. Enter on running job -> streams from line 1 (including OUT_LINE_01)
    os.write(master, b"\r")
    read_until(["Streaming", "OUT_LINE_01", "OUT_LINE_12"])

    # 6. Ctrl+C -> detaches back to explorer
    os.write(master, b"\x03")
    read_until(["Detached from stream", "[● RUNNING]", "ptyjob"])

    # 7. 'k' kills running job -> [● RUNNING] section disappears completely
    os.write(master, b"k")
    out_after_kill = read_until(["Running Jobs:    0", "[⏳ PENDING]", "Keys:"], timeout=6.0)
    last_frame = out_after_kill.split("= 🛠️  ABASH STATUS")[-1]
    assert "[● RUNNING]" not in last_frame, "RUNNING header should be hidden when 0 jobs running:\n" + last_frame
    assert "No active foreground" not in last_frame, last_frame

    # 8. 'q' exits cleanly with code 0
    os.write(master, b"q")
    rc = proc.wait(timeout=4.0)
    assert rc == 0, f"Expected exit code 0, got {rc}"
finally:
    if proc.poll() is None:
        proc.kill()
        proc.wait()
    os.close(master)
PYTEST
  local py_rc=$?
  tmux -L "$sock" kill-server 2>/dev/null || true
  return "$py_rc"
}
# T15: `abash live` prints early output produced before attach AND streams new output
t_live_prints_from_start() {
  local rt="$T/t15_rt"
  local sy="$T/t15_sync"
  mkdir -p "$sy"
  cat << 'EOF' > "$sy/20261031T2155Z_live_test.sh"
#!/usr/bin/env bash
echo "LIVE_EARLY_LINE"
sleep 1.2
echo "LIVE_LATE_LINE"
EOF

  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" run 1 >/dev/null 2>&1 &
  local run_pid=$!
  sleep 0.4

  local live_out=""
  live_out=$(timeout 1.6 env ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" "$ABASH_BIN" live 2>&1 || true)
  wait "$run_pid" || return 1

  [[ "$live_out" == *"LIVE_EARLY_LINE"* && "$live_out" == *"LIVE_LATE_LINE"* ]]
}

check T12_archive_stale_outputs t_archive_stale_outputs
check T13_detach_only_first_5_lines t_detach_only_first_5_lines
check T14_interactive_status_pty t_interactive_status_pty
# T16: Desired filename resolution, src traceability on selected row & log header, and 10 recent items
t_desired_filename_and_10_recent() {
  local rt="$T/t16_rt"
  local sy="$T/t16_sync"
  mkdir -p "$sy"

  # Create 11 runs so we verify RECENT caps at 10
  local i
  for i in $(seq -w 1 11); do
    printf '#!/usr/bin/env bash\necho "▶ 20261130T0900Z_desired_step_%s.sh"\necho "STEP_%s"\n' "$i" "$i" > "$sy/gemini-code-17960000000${i}.sh"
    ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" run 1 >/dev/null || return 1
  done

  local st_out
  st_out=$(ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" status)
  [[ "$st_out" == *"[○ RECENT (Last 10 Processed)]"* ]] || return 1
  [[ "$st_out" == *"20261130T0900Z_desired_step_11.sh"* ]] || return 1
  [[ "$st_out" == *"20261130T0900Z_desired_step_02.sh"* ]] || return 1
  [[ "$st_out" != *"20261130T0900Z_desired_step_01.sh"* ]] || return 1

  # Verify `abash <id>` header shows desired filename + src + landed
  local latest_sha id_out
  latest_sha=$(tail -n 1 "$rt/history.log" | cut -f1)
  id_out=$(ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" "$latest_sha")
  [[ "$id_out" == *"20261130T0900Z_desired_step_11.sh (src: gemini-code-1796000000011.sh | landed:"* ]] || return 1

  # Verify interactive PTY status renders `└─ src:` under selected row
  python3 - "$ABASH_BIN" "$rt" "$sy" << 'PYTEST'
import fcntl, os, pty, re, select, signal, struct, subprocess, sys, termios, time

abash_bin, rt, sy = sys.argv[1:4]
master, slave = pty.openpty()
fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 35, 115, 0, 0))

env = os.environ.copy()
env.pop("ABASH_NONINTERACTIVE", None)
env["ABASH_RUNTIME_DIR"] = rt
env["ABASH_SYNC_DIR"] = sy
env["NO_COLOR"] = "1"
env["TERM"] = "xterm-256color"

def _ctty():
    os.setsid()
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    signal.signal(signal.SIGINT, signal.SIG_DFL)

proc = subprocess.Popen(
    [abash_bin, "status"],
    stdin=slave, stdout=slave, stderr=slave,
    env=env, close_fds=True, preexec_fn=_ctty,
)
os.close(slave)
os.set_blocking(master, False)
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

try:
    buf = ""
    end = time.monotonic() + 4.0
    while time.monotonic() < end:
        r, _, _ = select.select([master], [], [], 0.1)
        if r:
            chunk = os.read(master, 16384)
            if chunk:
                buf += chunk.decode("utf-8", errors="replace")
        clean = ANSI_RE.sub("", buf)
        if "└─ src: gemini-code-1796000000011.sh | landed:" in clean and "Keys:" in clean:
            break
    else:
        raise AssertionError("Missing src trace line in PTY status:\n" + ANSI_RE.sub("", buf)[-1200:])
    os.write(master, b"q")
    assert proc.wait(timeout=3.0) == 0
finally:
    if proc.poll() is None:
        proc.kill()
        proc.wait()
    os.close(master)
PYTEST
}

check T15_live_prints_from_start t_live_prints_from_start
# T17: Provider emoji self-identification, gemini-code* fallback, and custom config addition
t_provider_emojis() {
  local rt="$T/t17_rt"
  local sy="$T/t17_sync"
  local conf="$T/t17_providers.conf"
  mkdir -p "$sy"
  cp /root/atools/config/abash_providers.conf "$conf"
  echo "acme=🧪" >> "$conf"

  printf '#!/usr/bin/env bash\necho "▶ 20261130T1001Z_gem.sh"\n' > "$sy/gemini-code-1796000001001.sh"
  printf '#!/usr/bin/env bash\n# abash: provider=anthropic\necho "▶ 20261130T1002Z_ant.sh"\n' > "$sy/20261130T1002Z_ant.sh"
  printf '#!/usr/bin/env bash\n# abash: provider=mistral\necho "▶ 20261130T1003Z_mis.sh"\n' > "$sy/20261130T1003Z_mis.sh"
  printf '#!/usr/bin/env bash\n# abash: provider=zhipu\necho "▶ 20261130T1004Z_z.sh"\n' > "$sy/20261130T1004Z_z.sh"
  printf '#!/usr/bin/env bash\n# abash: provider=acme\necho "▶ 20261130T1005Z_custom.sh"\n' > "$sy/20261130T1005Z_custom.sh"

  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_PROVIDERS_CONF="$conf" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" run >/dev/null || return 1
  local out
  out=$(ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_PROVIDERS_CONF="$conf" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" status)
  [[ "$out" == *"✨ 20261130T1001Z_gem.sh"* ]] || return 1
  [[ "$out" == *"✳️ 20261130T1002Z_ant.sh"* ]] || return 1
  [[ "$out" == *"🇫🇷 20261130T1003Z_mis.sh"* ]] || return 1
  [[ "$out" == *"🟣 20261130T1004Z_z.sh"* ]] || return 1
  [[ "$out" == *"🧪 20261130T1005Z_custom.sh"* ]]
}

# T18: Output files auto-suffixed *_OK.txt / *_FAIL.txt + external tmux socket discovery
t_output_exit_suffix_and_ext_tmux() {
  local rt="$T/t18_rt"
  local sy="$T/t18_sync"
  local ex_sock="abash_ext_$$"
  mkdir -p "$sy/abash/output"

  cat << EOF > "$sy/20261130T1010Z_ok_out.sh"
#!/usr/bin/env bash
echo "▶ 20261130T1010Z_ok_out.sh"
echo "ALL_GOOD" > "$sy/abash/output/20261130T1010Z_ok_out.txt"
EOF
  cat << EOF > "$sy/20261130T1011Z_fail_out.sh"
#!/usr/bin/env bash
echo "▶ 20261130T1011Z_fail_out.sh"
echo "BOOM" > "$sy/abash/output/20261130T1011Z_fail_out.txt"
exit 9
EOF

  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" run 1 >/dev/null || return 1
  ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" run 1 >/dev/null && return 1 || true

  [[ -f "$sy/abash/output/20261130T1010Z_ok_out_OK.txt" ]] || return 1
  [[ -f "$sy/abash/output/20261130T1011Z_fail_out_FAIL.txt" ]] || return 1
  [[ ! -f "$sy/abash/output/20261130T1010Z_ok_out.txt" ]] || return 1
  [[ ! -f "$sy/abash/output/20261130T1011Z_fail_out.txt" ]] || return 1

  # Verify external tmux session with redirected log appears in [● RUNNING]
  if command -v tmux >/dev/null 2>&1; then
    local ex_log="$T/ext_worker.log"
    tmux -L "$ex_sock" new-session -d -s ext_census "bash -c '{ echo EXT_PROGRESS_LINE_42; sleep 20; } > \"$ex_log\" 2>&1'"
    sleep 0.4
    local st
    st=$(ABASH_RUNTIME_DIR="$rt" ABASH_SYNC_DIR="$sy" ABASH_EXTRA_TMUX_SOCKETS="$ex_sock" ABASH_NONINTERACTIVE=1 "$ABASH_BIN" status)
    tmux -L "$ex_sock" kill-server 2>/dev/null || true
    [[ "$st" == *"[● RUNNING]"* && "$st" == *"ext_census"* && "$st" == *"EXT_PROGRESS_LINE_42"* ]] || return 1
  fi
  return 0
}

check T16_desired_filename_and_10_recent t_desired_filename_and_10_recent
check T17_provider_emojis t_provider_emojis
check T18_output_exit_suffix_and_ext_tmux t_output_exit_suffix_and_ext_tmux

echo "=========================================="
echo "Abash Suite Summary: $PASS Passed, $FAIL Failed"
echo "=========================================="

# Informational non-blocking length audit banner
if [[ "${ATOOLS_NO_LENGTH_AUDIT:-0}" != "1" ]] && command -v python3 >/dev/null 2>&1; then
  _AUDIT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  PYTHONPATH="$_AUDIT_ROOT/src:${PYTHONPATH:-}" python3 -m actl.length_audit "$_AUDIT_ROOT" || true
fi
[[ "$FAIL" -eq 0 ]]
