#!/usr/bin/env bash
# Hermetic check/fix tests for abash drift bot compliance-profile sync.
set -uo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ABASH_BIN="$REPO_DIR/bin/abash"
PASS=0
FAIL=0
T="$(mktemp -d /tmp/abash_bot_drift.XXXXXX)"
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

init_host_repo() {
  local repo="$1"
  mkdir -p "$repo"
  git -C "$repo" init -q
  git -C "$repo" config user.email "bot@atools.local"
  git -C "$repo" config user.name "abash-test"
  printf 'seed\n' > "$repo/README"
  git -C "$repo" add README
  git -C "$repo" commit -q -m "seed"
}

run_drift() {
  ABASH_BOT_HOME="$FAKE_BOT_HOME" \
  ABASH_REPO_ROOT="$REPO_DIR" \
  ABASH_DRIFT_REPO="$HOST_REPO" \
  ABASH_DRIFT_ALLOW_NONROOT=1 \
  ABASH_NONINTERACTIVE=1 \
  "$ABASH_BIN" drift "$@"
}

t_check_fail_fix_check_and_audit() {
  FAKE_BOT_HOME="$T/bot_home"
  HOST_REPO="$T/host_repo"
  mkdir -p "$FAKE_BOT_HOME"
  init_host_repo "$HOST_REPO"

  local out rc=0
  out="$(run_drift 2>&1)" || rc=$?
  [[ "$rc" -ne 0 && "$out" == *"[DRIFT] bot profile:"* ]] || return 1

  run_drift --fix >/dev/null || return 1

  rc=0
  out="$(run_drift 2>&1)" || rc=$?
  [[ "$rc" -eq 0 && "$out" == *"[OK]"* ]] || return 1

  [[ -x "$FAKE_BOT_HOME/.config/git/hooks/pre-commit" ]] || return 1
  cmp -s "$REPO_DIR/hooks/pre-commit" "$FAKE_BOT_HOME/.config/git/hooks/pre-commit" || return 1
  cmp -s "$REPO_DIR/rules/git-safety.md" "$FAKE_BOT_HOME/.cursor/rules/git-safety.md" || return 1
  [[ "$(git config --file "$FAKE_BOT_HOME/.gitconfig" --get core.hooksPath)" == "$FAKE_BOT_HOME/.config/git/hooks" ]] || return 1

  HOME="$FAKE_BOT_HOME" PATH="$FAKE_BOT_HOME/.local/bin:$PATH" \
    bash "$REPO_DIR/audit/atools-compliance_audit.sh" --cursor
}

t_skip_missing_bot_home() {
  FAKE_BOT_HOME="$T/does_not_exist"
  HOST_REPO="$T/host_repo_skip"
  init_host_repo "$HOST_REPO"
  local out rc=0
  out="$(run_drift 2>&1)" || rc=$?
  [[ "$rc" -eq 0 && "$out" == *"[OK]"* && "$out" != *"[DRIFT] bot profile:"* ]]
}

check T1_check_fail_fix_check_and_audit t_check_fail_fix_check_and_audit
check T2_skip_missing_bot_home t_skip_missing_bot_home

echo "=========================================="
echo "Bot Drift Suite Summary: $PASS Passed, $FAIL Failed"
echo "=========================================="
[[ "$FAIL" -eq 0 ]]
