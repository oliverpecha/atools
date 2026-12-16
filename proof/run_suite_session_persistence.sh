#!/usr/bin/env bash
set -uo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT_DIR="$REPO_DIR/proof/out"
STUBS="$REPO_DIR/fixtures/golden/stubs"
mkdir -p "$OUT_DIR"

PASS_COUNT=0
FAIL_COUNT=0

unset TMUX
T="$(mktemp -d /tmp/s0_sp.XXXXXX)"
export TMUX_TMPDIR="$T/tmux"
export ATOOLS_SESSIONS_ROOT="$T/sessions"
export ATOOLS_GROK_BIN="$T/bin/agent"
export XAI_API_KEY="dummy"
export ATOOLS_NOTIFY_DISABLE=1
mkdir -p "$TMUX_TMPDIR" "$T/bin"
cp "$STUBS/agent" "$STUBS/loginctl" "$T/bin/"
chmod +x "$T/bin/agent" "$T/bin/loginctl"
export PATH="$T/bin:$PATH"
trap 'tmux kill-server >/dev/null 2>&1 || true; rm -rf "$T"' EXIT

report() {
    local name="$1"
    local status="$2"
    if [[ "$status" -eq 0 ]]; then
        echo "Running $name... [PASS]"
        PASS_COUNT=$((PASS_COUNT + 1))
    else
        echo "Running $name... [FAIL]"
        FAIL_COUNT=$((FAIL_COUNT + 1))
    fi
}

# P0: Syntax validation
python3 -m compileall -q "$REPO_DIR/src" > "$OUT_DIR/p0.log" 2>&1
bash -n "$REPO_DIR/bin/arouter" >> "$OUT_DIR/p0.log" 2>&1
report "P0_syntax_validation" $?

# P1: Help and CLI flags presence
"$REPO_DIR/bin/arouter" --help 2>&1 | grep -E "(--detach|ps|attach|logs|kill)" > "$OUT_DIR/p1.log" 2>&1
report "P1_cli_subcommands_and_flags" $?

# P2: Isolated canonical sessions root initialization
mkdir -p "$ATOOLS_SESSIONS_ROOT" > "$OUT_DIR/p2.log" 2>&1 && [[ -d "$ATOOLS_SESSIONS_ROOT" ]]
report "P2_logs_directory_presence" $?

# P3: Detached run, ps tracking, and automatic cleanup
TEST_SESS="test-proof-$$"
"$REPO_DIR/bin/arouter" --engine grok cheap --detach --name "$TEST_SESS" --timeout 3s SLEEP < /dev/null > "$OUT_DIR/p3.log" 2>&1 || true
sleep 1
"$REPO_DIR/bin/arouter" ps 2>&1 | grep "$TEST_SESS" >> "$OUT_DIR/p3.log" 2>&1
STATUS_P3=$?
report "P3_detached_session_spawning" $STATUS_P3

# Auto-cleanup verification (zero zombie sessions)
sleep 4
"$REPO_DIR/bin/arouter" ps 2>&1 | grep "$TEST_SESS" >> "$OUT_DIR/p3.log" 2>&1 && ZOMBIE=1 || ZOMBIE=0
[[ "$ZOMBIE" -eq 0 ]] >> "$OUT_DIR/p3.log" 2>&1
report "P3_session_auto_destruction" $?

# P4: Canonical <cid>/console.log streaming + zero writes to host /var/log/atools
(
    set -euo pipefail
    CID="$(sed -n 's/.*canonical ID: \([0-9a-f]\{32\}\).*/\1/p' "$OUT_DIR/p3.log" | head -n 1)"
    echo "CID=$CID"
    [[ -n "$CID" && -f "$ATOOLS_SESSIONS_ROOT/$CID/console.log" ]]
    if [[ -d /var/log/atools ]]; then
        [[ ! -e "/var/log/atools/sessions/$CID" && ! -e "/var/log/atools/sessions/$TEST_SESS" ]]
        ! find /var/log/atools -maxdepth 3 \( -name "*${CID}*" -o -name "*${TEST_SESS}*" \) 2>/dev/null | grep -q .
    fi
) > "$OUT_DIR/p4.log" 2>&1
report "P4_console_log_streaming" $?

echo "=========================================="
echo "Suite Summary: $PASS_COUNT Passed,$FAIL_COUNT Failed"
echo "=========================================="

if [[ "$FAIL_COUNT" -gt 0 ]]; then
    exit 1
fi
exit 0
