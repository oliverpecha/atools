#!/usr/bin/env bash
# ==============================================================================
# ABASH - Host deployment drift checker & recovery (docs/guide/deploy_coupling.json)
# ==============================================================================

ABASH_RUST_LIBEXEC_DIR="${ABASH_RUST_LIBEXEC_DIR:-/usr/local/libexec/atools}"
ABASH_RUST_STAMP_FILE="${ABASH_RUST_STAMP_FILE:-${ABASH_RUST_LIBEXEC_DIR}/.rust-tree-sha}"
ABASH_RUST_BINS=(abench acp-exec afleet arouter astore asessions atools-tmux)

_abash_deploy_drift_lines() {
  local repo="${1:-${REPO_ROOT:-/root/atools}}"
  local manifest="${2:-$repo/docs/guide/deploy_coupling.json}"
  [ -f "$manifest" ] || return 0
  command -v python3 >/dev/null 2>&1 || return 0
  python3 - "$repo" "$manifest" << 'DRIFT_PY' 2>/dev/null || true
import hashlib, json, sys
from pathlib import Path

repo = Path(sys.argv[1])
manifest = Path(sys.argv[2])
try:
    data = json.loads(manifest.read_text(encoding="utf-8"))
except Exception:
    sys.exit(0)

def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()

for item in data.get("deployments", []):
    src = repo / str(item.get("source", ""))
    dst = Path(str(item.get("target", "")))
    cid = item.get("id", src.name)
    cmd = item.get("sync_cmd", f"cp {src} {dst}")
    if not src.is_file():
        continue
    if not dst.exists():
        print(f"[DRIFT] {cid}: {dst} missing -> {cmd}")
        continue
    try:
        if sha256(src) != sha256(dst):
            print(f"[DRIFT] {cid}: {item.get('source')} != {dst} -> {cmd}")
    except OSError:
        pass
DRIFT_PY
}

_abash_rust_tree_sha() {
  local repo="$1"
  git -C "$repo" rev-parse HEAD:rust 2>/dev/null || true
}

_abash_rust_stamp_value() {
  local actual="missing"
  if [ -f "$ABASH_RUST_STAMP_FILE" ]; then
    actual="$(tr -d '[:space:]' < "$ABASH_RUST_STAMP_FILE" 2>/dev/null || true)"
    [ -n "$actual" ] || actual="missing"
  fi
  printf '%s' "$actual"
}

_abash_rust_bins_ok() {
  local bin
  for bin in "${ABASH_RUST_BINS[@]}"; do
    [ -x "${ABASH_RUST_LIBEXEC_DIR}/${bin}" ] || return 1
  done
  return 0
}

_abash_rust_drift_lines() {
  local repo="${1:-${REPO_ROOT:-/root/atools}}"
  [ -f "$repo/rust/Cargo.toml" ] || return 0
  local expected actual
  expected="$(_abash_rust_tree_sha "$repo")"
  [ -n "$expected" ] || return 0
  actual="$(_abash_rust_stamp_value)"
  if ! _abash_rust_bins_ok || [ "$actual" != "$expected" ]; then
    printf '[DRIFT] Rust binaries in %s out of sync with HEAD:rust (%s vs %s). Run: abash drift --fix\n' \
      "$ABASH_RUST_LIBEXEC_DIR" "${expected:0:12}" "${actual:-missing}"
  fi
}

_abash_clean_untracked_rust_target() {
  local repo="$1"
  [ -d "$repo/rust/target" ] || return 0
  if git -C "$repo" ls-files --error-unmatch rust/target >/dev/null 2>&1; then
    return 0
  fi
  rm -rf "$repo/rust/target"
}

_abash_preserve_bare_wip_refs() {
  local bare_repo="${1:-${AMERGE_LOCAL_REMOTE:-/srv/git/atools.git}}"
  [ -d "${bare_repo}/refs/heads" ] || return 0
  install -d -m 2775 -o root -g bot "${bare_repo}/refs/heads/wip" 2>/dev/null \
    || mkdir -p "${bare_repo}/refs/heads/wip"
}

_abash_require_drift_fix_priv() {
  if [ "$(id -u)" -eq 0 ] || [ "${ABASH_DRIFT_ALLOW_NONROOT:-}" = "1" ]; then
    return 0
  fi
  echo "ERROR: 'abash drift --fix' must be run as root." >&2
  return 1
}

_abash_rust_cargo_build() {
  local repo="$1" tmp_target="$2"
  export CARGO_TARGET_DIR="$tmp_target"
  export RUSTUP_HOME="${RUSTUP_HOME:-/usr/local/rustup}"
  export CARGO_HOME="${CARGO_HOME:-/usr/local/cargo}"
  export PATH="/usr/local/cargo/bin:$PATH"
  export CARGO_BUILD_JOBS=1
  export CARGO_INCREMENTAL=0
  if [ -n "${ABASH_CARGO_BUILD_CMD:-}" ]; then
    bash -c "$ABASH_CARGO_BUILD_CMD"
    return $?
  fi
  cargo build --release --manifest-path "$repo/rust/Cargo.toml" \
    -p abench -p acp-exec -p afleet -p arouter -p astore -p atools-tmux \
    --offline --locked
}

_abash_rust_locked_build() {
  local repo="$1" tmp_target="$2"
  if [ "$(id -u)" -eq 0 ] && [ -z "${ABASH_CARGO_BUILD_CMD:-}" ] \
    && [ "${ABASH_SKIP_SYSTEMD_RUN:-}" != "1" ] && command -v systemd-run >/dev/null 2>&1; then
    systemd-run --pipe --wait -p MemoryHigh=900M -p MemoryMax=1200M -p OOMScoreAdjust=300 \
      --setenv=CARGO_TARGET_DIR="$tmp_target" \
      --setenv=RUSTUP_HOME="${RUSTUP_HOME:-/usr/local/rustup}" \
      --setenv=CARGO_HOME="${CARGO_HOME:-/usr/local/cargo}" \
      --setenv=PATH="/usr/local/cargo/bin:$PATH" \
      --setenv=CARGO_BUILD_JOBS=1 \
      --setenv=CARGO_INCREMENTAL=0 \
      flock -w 900 /tmp/atools-cargo.lock \
      cargo build --release --manifest-path "$repo/rust/Cargo.toml" \
      -p abench -p acp-exec -p afleet -p arouter -p astore -p atools-tmux \
      --offline --locked
    return $?
  fi
  CARGO_TARGET_DIR="$tmp_target" flock -w 900 /tmp/atools-cargo.lock \
    bash -c 'source "$1"; _abash_rust_cargo_build "$2" "$3"' \
    _ "${BASH_SOURCE[0]}" "$repo" "$tmp_target"
}

_abash_fix_rust_binaries() {
  local repo="$1"
  [ -f "$repo/rust/Cargo.toml" ] || return 0
  local expected tmp_target bin rc=0
  expected="$(_abash_rust_tree_sha "$repo")"
  [ -n "$expected" ] || return 0
  _abash_clean_untracked_rust_target "$repo"
  tmp_target="$(mktemp -d /tmp/abash-rust-target.XXXXXX)"
  # shellcheck disable=SC2064
  trap "rm -rf '$tmp_target'" RETURN
  if ! _abash_rust_locked_build "$repo" "$tmp_target"; then
    echo "ERROR: G0.5 Rust build failed." >&2
    rm -rf "$tmp_target"
    trap - RETURN
    return 1
  fi
  install -d -m 0755 "$ABASH_RUST_LIBEXEC_DIR"
  for bin in "${ABASH_RUST_BINS[@]}"; do
    if [ ! -x "$tmp_target/release/$bin" ]; then
      echo "ERROR: missing built binary $tmp_target/release/$bin" >&2
      rc=1
      break
    fi
    install -m 0755 "$tmp_target/release/$bin" "$ABASH_RUST_LIBEXEC_DIR/${bin}.new" \
      && mv -f "$ABASH_RUST_LIBEXEC_DIR/${bin}.new" "$ABASH_RUST_LIBEXEC_DIR/$bin" || rc=1
  done
  if [ "$rc" -eq 0 ]; then
    printf '%s\n' "$expected" > "${ABASH_RUST_STAMP_FILE}.new"
    chmod 0644 "${ABASH_RUST_STAMP_FILE}.new"
    mv -f "${ABASH_RUST_STAMP_FILE}.new" "$ABASH_RUST_STAMP_FILE"
    echo "[OK] Installed G0.5 Rust binaries; stamp ${expected}"
    sha256sum "${ABASH_RUST_BINS[@]/#/${ABASH_RUST_LIBEXEC_DIR}/}"
  fi
  _abash_preserve_bare_wip_refs "${AMERGE_LOCAL_REMOTE:-/srv/git/atools.git}"
  _abash_clean_untracked_rust_target "$repo"
  rm -rf "$tmp_target"
  trap - RETURN
  return "$rc"
}

_abash_fix_deploy_drift() {
  local repo="${1:-${REPO_ROOT:-/root/atools}}"
  local manifest="$repo/docs/guide/deploy_coupling.json"
  local lines
  _abash_require_drift_fix_priv || return 1
  lines="$(_abash_deploy_drift_lines "$repo" "$manifest")"
  if [ -n "$lines" ]; then
    while IFS= read -r line; do
      local cmd="${line#* -> }"
      [ -n "$cmd" ] || continue
      echo "+ $cmd"
      bash -c "$cmd"
    done <<< "$lines"
    echo "[OK] Host deployment drift synced."
  fi
  _abash_clean_untracked_rust_target "$repo"
  _abash_fix_rust_binaries "$repo"
}

_abash_deploy_drift_banner() {
  local repo="${1:-${REPO_ROOT:-/root/atools}}"
  local lines rust_lines
  lines="$(_abash_deploy_drift_lines "$repo")"
  rust_lines="$(_abash_rust_drift_lines "$repo")"
  if [ -n "$lines" ]; then
    printf '%s\n' "" "=== Host Deploy Drift (docs/guide/deploy_coupling.json) ===" "$lines"
  fi
  if [ -n "$rust_lines" ]; then
    printf '%s\n' "" "=== G0.5 Rust Binary Drift ===" "$rust_lines"
  fi
}

cmd_drift() {
  local repo="${ABASH_DRIFT_REPO:-${REPO_ROOT:-/root/atools}}"
  local manifest="$repo/docs/guide/deploy_coupling.json"
  local do_fix=0
  if [ "${1:-}" = "--fix" ]; then
    do_fix=1
  fi
  local lines rust_lines stray=0
  lines="$(_abash_deploy_drift_lines "$repo" "$manifest")"
  rust_lines="$(_abash_rust_drift_lines "$repo")"
  if [ -d "$repo/rust/target" ] && ! git -C "$repo" ls-files --error-unmatch rust/target >/dev/null 2>&1; then
    stray=1
  fi
  if [ -z "$lines" ] && [ -z "$rust_lines" ] && { [ "$do_fix" -eq 0 ] || [ "$stray" -eq 0 ]; }; then
    echo "[OK] No host deployment drift detected."
    return 0
  fi
  [ -n "$lines" ] && printf '%s\n' "$lines"
  [ -n "$rust_lines" ] && printf '%s\n' "$rust_lines"
  if [ "$do_fix" -eq 0 ]; then
    echo "Run 'abash drift --fix' as root to sync drifted targets."
    return 1
  fi
  _abash_fix_deploy_drift "$repo"
}
