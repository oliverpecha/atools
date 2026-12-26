#!/usr/bin/env bash
# Hermetic G0.5 Rust drift/sync tests for abash drift and abash merge.
set -uo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ABASH_BIN="$REPO_DIR/bin/abash"
PASS=0
FAIL=0
T="$(mktemp -d /tmp/abash_rust_drift.XXXXXX)"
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

fake_builder='mkdir -p "$CARGO_TARGET_DIR/release"
for b in abench afleet arouter asessions atools-tmux; do
  printf "#!/bin/sh\necho %s\n" "$b" > "$CARGO_TARGET_DIR/release/$b"
  chmod +x "$CARGO_TARGET_DIR/release/$b"
done
if [ -n "${ABASH_FAKE_BUILD_STAMP:-}" ]; then
  printf "built\n" >> "$ABASH_FAKE_BUILD_STAMP"
fi
'

init_git_repo() {
  local repo="$1"
  mkdir -p "$repo/rust"
  git -C "$repo" init -q
  git -C "$repo" config user.email "bot@atools.local"
  git -C "$repo" config user.name "abash-test"
  printf '[workspace]\nmembers = []\n' > "$repo/rust/Cargo.toml"
  printf 'seed\n' > "$repo/README"
  git -C "$repo" add rust/Cargo.toml README
  git -C "$repo" commit -q -m "seed"
  git -C "$repo" branch -M main
}

install_bins() {
  local dest="$1" bin
  mkdir -p "$dest"
  for bin in abench afleet arouter asessions atools-tmux; do
    printf '#!/bin/sh\necho %s\n' "$bin" > "$dest/$bin"
    chmod +x "$dest/$bin"
  done
}

run_drift() {
  local repo="$1" libexec="$2"
  shift 2
  ABASH_DRIFT_REPO="$repo" \
  ABASH_RUST_LIBEXEC_DIR="$libexec" \
  ABASH_RUST_STAMP_FILE="$libexec/.rust-tree-sha" \
  ABASH_CARGO_BUILD_CMD="$fake_builder" \
  ABASH_DRIFT_ALLOW_NONROOT=1 \
  ABASH_SKIP_SYSTEMD_RUN=1 \
  AMERGE_LOCAL_REMOTE="${AMERGE_LOCAL_REMOTE:-$T/unused.git}" \
  ABASH_NONINTERACTIVE=1 \
  "$ABASH_BIN" drift "$@"
}

t_detect_missing_stamp_mismatch_and_missing_bin() {
  local repo="$T/t1_repo" libexec="$T/t1_libexec" out rc=0 sha
  init_git_repo "$repo"
  mkdir -p "$libexec"
  sha="$(git -C "$repo" rev-parse HEAD:rust)"

  out="$(run_drift "$repo" "$libexec" 2>&1)" || rc=$?
  [[ "$rc" -ne 0 && "$out" == *"[DRIFT] Rust binaries"* && "$out" == *"missing"* ]] || return 1

  install_bins "$libexec"
  printf 'deadbeefdeadbeefdeadbeefdeadbeefdeadbeef\n' > "$libexec/.rust-tree-sha"
  rc=0
  out="$(run_drift "$repo" "$libexec" 2>&1)" || rc=$?
  [[ "$rc" -ne 0 && "$out" == *"[DRIFT] Rust binaries"* && "$out" == *"deadbeefdead"* ]] || return 1

  printf '%s\n' "$sha" > "$libexec/.rust-tree-sha"
  rm -f "$libexec/arouter"
  rc=0
  out="$(run_drift "$repo" "$libexec" 2>&1)" || rc=$?
  [[ "$rc" -ne 0 && "$out" == *"[DRIFT] Rust binaries"* ]] || return 1

  run_drift "$repo" "$libexec" --fix >/dev/null || return 1
  rc=0
  out="$(run_drift "$repo" "$libexec" 2>&1)" || rc=$?
  [[ "$rc" -eq 0 && "$out" == *"[OK]"* ]]
}

t_fix_cleans_target_installs_bins_and_preserves_wip() {
  local repo="$T/t2_repo" libexec="$T/t2_libexec" bare="$T/t2.git" sha bin
  init_git_repo "$repo"
  mkdir -p "$repo/rust/target/debug"
  printf 'stray\n' > "$repo/rust/target/debug/junk"
  git clone -q --bare "$repo" "$bare"
  rm -rf "$bare/refs/heads/wip"
  mkdir -p "$libexec"
  AMERGE_LOCAL_REMOTE="$bare" run_drift "$repo" "$libexec" --fix >/dev/null || return 1
  [[ ! -e "$repo/rust/target" ]] || return 1
  sha="$(git -C "$repo" rev-parse HEAD:rust)"
  [[ "$(tr -d '[:space:]' < "$libexec/.rust-tree-sha")" == "$sha" ]] || return 1
  for bin in abench afleet arouter asessions atools-tmux; do
    [[ -x "$libexec/$bin" ]] || return 1
  done
  [[ -d "$bare/refs/heads/wip" ]] || return 1
  [[ ! -d "$repo/rust/target" ]]
}

prepare_merge_fixture() {
  local base="$1" rust_change="$2"
  local repo="$base/repo" bare="$base/origin.git"
  init_git_repo "$repo"
  git clone -q --bare "$repo" "$bare"
  git -C "$repo" remote add origin "$bare"
  git -C "$repo" checkout -q -b wip/rust-sync
  if [ "$rust_change" = "1" ]; then
    printf '[workspace]\nmembers = []\n# changed\n' > "$repo/rust/Cargo.toml"
    git -C "$repo" add rust/Cargo.toml
  else
    printf 'docs only\n' >> "$repo/README"
    git -C "$repo" add README
  fi
  git -C "$repo" commit -q -m "wip change"
  git -C "$repo" push -q origin wip/rust-sync
  git -C "$repo" checkout -q main
}

run_merge() {
  local repo="$1" bare="$2" libexec="$3" stamp="$4"
  printf 'y\nn\n' | \
    AMERGE_REPO="$repo" \
    AMERGE_LOCAL_REMOTE="$bare" \
    AMERGE_ORIGIN_REMOTE="$bare" \
    ABASH_RUST_LIBEXEC_DIR="$libexec" \
    ABASH_RUST_STAMP_FILE="$libexec/.rust-tree-sha" \
    ABASH_CARGO_BUILD_CMD="$fake_builder" \
    ABASH_FAKE_BUILD_STAMP="$stamp" \
    ABASH_DRIFT_ALLOW_NONROOT=1 \
    ABASH_MERGE_AUTO_DRIFT_FIX=1 \
    ABASH_SKIP_SYSTEMD_RUN=1 \
    ABASH_STAGE_DROPIN="$T/no-staging.conf" \
    ABASH_NONINTERACTIVE=1 \
    "$ABASH_BIN" merge wip/rust-sync
}

t_merge_cleans_target_syncs_rust_skips_unchanged_and_preserves_wip() {
  local base="$T/t3" repo libexec bare stamp sha out
  mkdir -p "$base"
  prepare_merge_fixture "$base/rust" 1
  repo="$base/rust/repo"
  bare="$base/rust/origin.git"
  libexec="$base/rust/libexec"
  stamp="$base/rust/build.stamp"
  mkdir -p "$repo/rust/target" "$libexec"
  printf 'stray\n' > "$repo/rust/target/old"
  : > "$stamp"
  out="$(run_merge "$repo" "$bare" "$libexec" "$stamp" 2>&1)" || { printf '%s\n' "$out"; return 1; }
  [[ "$out" == *"[abash merge] Cleaned stray untracked rust/target/"* ]] || return 1
  [[ ! -e "$repo/rust/target" ]] || return 1
  [[ -s "$stamp" ]] || return 1
  sha="$(git -C "$repo" rev-parse HEAD:rust)"
  [[ "$(tr -d '[:space:]' < "$libexec/.rust-tree-sha")" == "$sha" ]] || return 1
  [[ -x "$libexec/atools-tmux" ]] || return 1
  [[ -d "$bare/refs/heads/wip" ]] || return 1

  prepare_merge_fixture "$base/docs" 0
  repo="$base/docs/repo"
  bare="$base/docs/origin.git"
  libexec="$base/docs/libexec"
  stamp="$base/docs/build.stamp"
  mkdir -p "$libexec"
  : > "$stamp"
  run_merge "$repo" "$bare" "$libexec" "$stamp" >/dev/null || return 1
  [[ ! -s "$stamp" ]] || return 1
  [[ -d "$bare/refs/heads/wip" ]]
}

check T1_detect_and_fix_rust_drift t_detect_missing_stamp_mismatch_and_missing_bin
check T2_fix_cleans_target_and_preserves_wip t_fix_cleans_target_installs_bins_and_preserves_wip
check T3_merge_autoclean_autosync_and_skip t_merge_cleans_target_syncs_rust_skips_unchanged_and_preserves_wip

echo "=========================================="
echo "Rust Drift Suite Summary: $PASS Passed, $FAIL Failed"
echo "=========================================="
[[ "$FAIL" -eq 0 ]]
