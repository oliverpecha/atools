#!/usr/bin/env bash
# Hash-pinned profile: rust-w7 (serialized offline Rust builds, <=550/<=600 LOC, Rust RED_ON_BASE)

PROFILE_NAME="rust-w7"
ALLOW_DIR_SCOPE=${ALLOW_DIR_SCOPE:-1}
LOCK=${HEAVY_LOCK:-/tmp/atools-cargo.lock}
GATE_SUITE=${GATE_SUITE:-full}
GATE_TEST_DIRS=${GATE_TEST_DIRS:-}
GATE_PROOFS=${GATE_PROOFS:-}
REQUIRE_ITEM_CHECK=${REQUIRE_ITEM_CHECK:-1}
CARGO_TARGET_DIR=${CARGO_TARGET_DIR:-/var/tmp/atools-w7-target}
CARGO_HOME=${CARGO_HOME:-/var/tmp/atools-w7-cargo-home}
RUSTUP_HOME=/usr/local/rustup
RUSTUP_TOOLCHAIN=stable-x86_64-unknown-linux-gnu
RUST_TOOLCHAIN_BIN="/usr/local/rustup/toolchains/stable-x86_64-unknown-linux-gnu/bin"
PROFILE_SKIP_RE='^\+[^+].*(#\[ignore(\]|[\([:space:]])|#\[allow\(dead_code\)\])'
export CARGO_TARGET_DIR CARGO_HOME RUSTUP_HOME RUSTUP_TOOLCHAIN

profile_apply_sccache(){
  if [ "${ATOOLS_DISABLE_SCCACHE:-0}" = "1" ] || ! command -v sccache >/dev/null 2>&1; then
    unset RUSTC_WRAPPER
    return 0
  fi
  export RUSTC_WRAPPER="$(command -v sccache)"
  export SCCACHE_DIR="${SCCACHE_DIR:-/var/tmp/atools-sccache}"
  export SCCACHE_CACHE_SIZE="${SCCACHE_CACHE_SIZE:-1G}"
  mkdir -p "$SCCACHE_DIR"
  "$RUSTC_WRAPPER" --start-server </dev/null >/dev/null 2>&1 3>&- 8>&- 9>&- || true
}

profile_cleanup_slot_target(){
  local dir=$1 slot mp
  mp=${MAXPAR:-1}
  [[ "$mp" =~ ^[0-9]+$ ]] && [ "$mp" -gt 1 ] || return 0
  case "$dir" in
    */s3-clean-*)
      slot="/var/tmp/atools-w7-target-$(printf '%s' "$dir" | sha256sum | cut -c1-8)"
      [ -n "$slot" ] && [ "$slot" != "/var/tmp/atools-w7-target" ] || return 0
      rm -rf -- "$slot"
      ;;
  esac
}

profile_ensure_cargo_wrapper(){
  profile_apply_sccache
  local wdir="${SCRATCH_ROOT:-/var/tmp}/s3-cargo-bin"
  mkdir -p "$wdir" "$CARGO_TARGET_DIR" "$CARGO_HOME"
  cat > "$CARGO_HOME/config.toml.$$" << 'CFG'
[source.crates-io]
replace-with = "vendored-sources"

[source.vendored-sources]
directory = "/usr/local/share/atools-cargo-vendor"

[build]
incremental = false

[target.x86_64-unknown-linux-gnu]
rustflags = ["-C", "link-arg=-fuse-ld=mold", "-C", "link-arg=-Wl,--thread-count=2"]
CFG
  mv -f "$CARGO_HOME/config.toml.$$" "$CARGO_HOME/config.toml"
  cat > "$wdir/cargo.$$" << 'WRAP'
#!/usr/bin/env bash
set -euo pipefail
export RUSTUP_HOME="/usr/local/rustup"
export RUSTUP_TOOLCHAIN="stable-x86_64-unknown-linux-gnu"
export PATH="/usr/local/rustup/toolchains/stable-x86_64-unknown-linux-gnu/bin:${PATH}"
export CARGO_NET_OFFLINE=true
export CARGO_INCREMENTAL=0
export CARGO_HOME="${CARGO_HOME:-/var/tmp/atools-w7-cargo-home}"
if [ "${ATOOLS_DISABLE_SCCACHE:-0}" != "1" ] && command -v sccache >/dev/null 2>&1; then
  export RUSTC_WRAPPER="$(command -v sccache)"
  export SCCACHE_DIR="${SCCACHE_DIR:-/var/tmp/atools-sccache}"
  export SCCACHE_CACHE_SIZE="${SCCACHE_CACHE_SIZE:-1G}"
  mkdir -p "$SCCACHE_DIR"
else
  unset RUSTC_WRAPPER
fi
_mp="${MAXPAR:-1}"
if [ "${CARGO_TARGET_DIR_LOCKED:-0}" != "1" ] && [[ "${_mp}" =~ ^[0-9]+$ ]] && [ "${_mp}" -gt 1 ]; then
  case "$PWD" in
    *-wt-qctl-*|*/s3-clean-*|*/qctl-clean-*)
      export CARGO_TARGET_DIR="/var/tmp/atools-w7-target-$(printf '%s' "$PWD" | sha256sum | cut -c1-8)"
      ;;
  esac
fi
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-/var/tmp/atools-w7-target}"
mkdir -p "$CARGO_TARGET_DIR" "$CARGO_HOME"
REAL_CARGO="/usr/local/rustup/toolchains/stable-x86_64-unknown-linux-gnu/bin/cargo"
if [ "${ATOOLS_CARGO_LOCK_HELD:-0}" != "1" ]; then
  exec flock -o -w 1800 /tmp/atools-cargo.lock env ATOOLS_CARGO_LOCK_HELD=1 "$0" "$@"
fi
avail_mb=$(awk '/^MemAvailable:/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 1200)
ncpu=$(nproc 2>/dev/null || echo 1)
cjobs=$(( avail_mb / 1200 ))
[ "$cjobs" -lt 1 ] && cjobs=1
[ "$cjobs" -gt "$ncpu" ] && cjobs=$ncpu
export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS_OVERRIDE:-$cjobs}"
exec "$REAL_CARGO" "$@"
WRAP
  chmod +x "$wdir/cargo.$$"
  mv -f "$wdir/cargo.$$" "$wdir/cargo"
  export PATH="$wdir:$RUST_TOOLCHAIN_BIN:$PATH"
}

profile_runner_constraints(){
  printf '%s\n' \
    "- Cargo is wrapped on PATH to serialize on $LOCK with dynamic CARGO_BUILD_JOBS (MemAvailable/1200, capped by nproc, override CARGO_BUILD_JOBS_OVERRIDE), CARGO_INCREMENTAL=0, CARGO_NET_OFFLINE=true, CARGO_TARGET_DIR=$CARGO_TARGET_DIR." \
    "- When sccache is on PATH (disable with ATOOLS_DISABLE_SCCACHE=1), the wrapper exports RUSTC_WRAPPER, SCCACHE_DIR=${SCCACHE_DIR:-/var/tmp/atools-sccache}, SCCACHE_CACHE_SIZE=${SCCACHE_CACHE_SIZE:-1G}." \
    "- When MAXPAR>1 inside a worktree or s3-clean clone, cargo uses CARGO_TARGET_DIR=/var/tmp/atools-w7-target-<pwdhash> unless CARGO_TARGET_DIR_LOCKED=1. MAXPAR=1 and integration gates keep $CARGO_TARGET_DIR." \
    "- NEVER bypass the cargo wrapper or run concurrent rustc/cargo processes (<1.6 GiB free RAM)." \
    "- NEVER leave rust/target or rust/vendor inside the worktree."
}

profile_prepare_runner_env(){
  profile_ensure_cargo_wrapper
}

profile_run_in_env(){
  profile_ensure_cargo_wrapper
  local -a scache=()
  if [ -n "${RUSTC_WRAPPER:-}" ]; then
    scache+=(
      "RUSTC_WRAPPER=$RUSTC_WRAPPER"
      "SCCACHE_DIR=$SCCACHE_DIR"
      "SCCACHE_CACHE_SIZE=$SCCACHE_CACHE_SIZE"
    )
  fi
  env -u PYTHONPATH -u ATOOLS_ALLOW_PUSH -u ATOOLS_ALLOW_MAIN -u ATOOLS_TG_BOT_TOKEN -u ATOOLS_TG_CHAT_ID -u ATOOLS_BARK_URL -u ATOOLS_NOTIFY_URL -u ATOOLS_NOTIFY_TOKEN PYTHONDONTWRITEBYTECODE=1 ATOOLS_NOTIFY_DISABLE=1 ATOOLS_CARGO_LOCK_HELD=1 \
    RUSTUP_HOME="$RUSTUP_HOME" \
    RUSTUP_TOOLCHAIN="$RUSTUP_TOOLCHAIN" \
    CARGO_NET_OFFLINE=true \
    CARGO_INCREMENTAL=0 \
    CARGO_TARGET_DIR="$CARGO_TARGET_DIR" \
    CARGO_HOME="$CARGO_HOME" \
    MAXPAR="${MAXPAR:-1}" \
    PATH="$PATH" \
    "${scache[@]}" \
    "$@"
}

profile_red_on_base(){
  local cc=$1 base_sha=$2 changed=$3 testcmd=$4 mode=$5 out_file=$6 fb_file=$7
  profile_ensure_cargo_wrapper
  if [ "$mode" = "refactor" ]; then
    echo "INFO: refactor mode — skipping red-on-base revert; existing tests must pass" > "$out_file"
    return 0
  fi
  local -a ext_tests=() src_rs=() other_prod=()
  local cf
  while IFS= read -r cf; do
    [ -z "$cf" ] && continue
    case "$cf" in
      rust/crates/*/tests/*.rs|*_tests.rs|*/tests.rs|test/*|tests/*) ext_tests+=("$cf") ;;
      rust/crates/*/src/*.rs) src_rs+=("$cf") ;;
      *) other_prod+=("$cf") ;;
    esac
  done <<< "$changed"

  local reverted=0 spliced=0 sf pf prc
  if [ $(( ${#src_rs[@]} + ${#other_prod[@]} )) -eq 0 ]; then
    echo "FAIL red-on-base: no production files changed over BASE" >> "$fb_file"
    return 1
  fi
  for sf in "${src_rs[@]}"; do
    prc=0
    python3 "$KIT/rust_revert_prod.py" "$cc" "$base_sha" "$sf" || prc=$?
    case "$prc" in
      0) spliced=$((spliced+1)); reverted=$((reverted+1)) ;;
      2)
        echo "FAIL red-on-base: rust_revert_prod.py failed to parse #[cfg(test)] in $sf" >> "$fb_file"
        return 1
        ;;
      3|4)
        if git -C "$cc" cat-file -e "${base_sha}:${sf}" 2>/dev/null; then
          git -C "$cc" checkout -q "$base_sha" -- "$sf"
        else
          rm -f "$cc/$sf"
        fi
        reverted=$((reverted+1))
        ;;
    esac
  done
  for pf in "${other_prod[@]}"; do
    if git -C "$cc" cat-file -e "${base_sha}:${pf}" 2>/dev/null; then
      git -C "$cc" checkout -q "$base_sha" -- "$pf"
    else
      rm -f "$cc/$pf"
    fi
    reverted=$((reverted+1))
  done
  if [ "${#ext_tests[@]}" -eq 0 ] && [ "$spliced" -eq 0 ]; then
    echo "FAIL red-on-base: no separate test files and no inline #[cfg(test)] deltas found (use mode=refactor for pure structural splits)" >> "$fb_file"
    return 1
  fi

  local rrc=0
  ( exec 9>&- 8>&- 3>&-; cd "$cc" && flock -o -E 201 -w 3600 "$LOCK" timeout -k 15 "${TEST_WAIT}s" \
    env -u PYTHONPATH -u ATOOLS_ALLOW_PUSH -u ATOOLS_ALLOW_MAIN -u ATOOLS_TG_BOT_TOKEN -u ATOOLS_TG_CHAT_ID -u ATOOLS_BARK_URL -u ATOOLS_NOTIFY_URL -u ATOOLS_NOTIFY_TOKEN PYTHONDONTWRITEBYTECODE=1 ATOOLS_NOTIFY_DISABLE=1 ATOOLS_CARGO_LOCK_HELD=1 \
    GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=remote.origin.pushurl GIT_CONFIG_VALUE_0=blocked://s3-no-push \
    bash -c "$testcmd" > "$out_file" 2>&1 ) || rrc=$?
  if [ "$rrc" -eq 201 ]; then
    echo "INFRA FAIL: flock wait timed out during red-on-base" >> "$fb_file"
    return 2
  elif [ "$rrc" -eq 127 ]; then
    echo "INFRA FAIL: red-on-base command exited 127 (command not found / env error)" >> "$fb_file"
    return 2
  elif [ "$rrc" -eq 0 ]; then
    echo "FAIL red-on-base: testcmd still passed after reverting production code to BASE (vacuous test)" >> "$fb_file"
    return 1
  fi
  return 0
}

profile_checks_in_clone(){
  local D=$1 tag=$2 OUT=$3 KIT=$4 BASE_SHA=$5
  local suite=${6:-$GATE_SUITE}
  profile_ensure_cargo_wrapper
  local rc=0
  echo "profile_checks suite=$suite tag=$tag"
  if [ "$suite" = full ]; then
    write_wave_phase "gate:cargo-test-clippy" "$tag" "workspace"
    ( exec 9>&- 8>&- 3>&-; cd "$D" && flock -o -w 3600 "$LOCK" env -u PYTHONPATH -u ATOOLS_ALLOW_PUSH -u ATOOLS_ALLOW_MAIN -u ATOOLS_TG_BOT_TOKEN -u ATOOLS_TG_CHAT_ID -u ATOOLS_BARK_URL -u ATOOLS_NOTIFY_URL -u ATOOLS_NOTIFY_TOKEN PYTHONDONTWRITEBYTECODE=1 ATOOLS_NOTIFY_DISABLE=1 ATOOLS_CARGO_LOCK_HELD=1 timeout 1800 \
      bash -c 'cargo test --manifest-path rust/Cargo.toml --workspace --offline && cargo clippy --manifest-path rust/Cargo.toml --workspace --all-targets --offline -- -D warnings' \
    ) > "$OUT/suite_${tag}_workspace.txt" 2>&1 || rc=$?
    echo "rust-suite rc=$rc: $(grep -E 'test result:|error\[|warning:' "$OUT/suite_${tag}_workspace.txt" | tail -3 | tr '\n' ' ')"
    [ "$rc" -eq 0 ] || GOK=0
  elif [ "$suite" = quick ]; then
    rc=0
    write_wave_phase "gate:cargo-check" "$tag" "quick workspace"
    ( exec 9>&- 8>&- 3>&-; cd "$D" && flock -o -w 3600 "$LOCK" env -u PYTHONPATH -u ATOOLS_ALLOW_PUSH -u ATOOLS_ALLOW_MAIN -u ATOOLS_TG_BOT_TOKEN -u ATOOLS_TG_CHAT_ID -u ATOOLS_BARK_URL -u ATOOLS_NOTIFY_URL -u ATOOLS_NOTIFY_TOKEN PYTHONDONTWRITEBYTECODE=1 ATOOLS_NOTIFY_DISABLE=1 ATOOLS_CARGO_LOCK_HELD=1 timeout 1800 \
      cargo check --manifest-path rust/Cargo.toml --workspace --all-targets --offline \
    ) > "$OUT/suite_${tag}_quick_check.txt" 2>&1 || rc=$?
    echo "rust-quick rc=$rc: $(tail -1 "$OUT/suite_${tag}_quick_check.txt" | tr '\n' ' ')"
    [ "$rc" -eq 0 ] || GOK=0
  fi
  # Static Wave 7 invariants (unsafe forbid, panic=abort, session_cost_report sqlite3 ban)
  local stat_rc=0
  write_wave_phase "gate:rust-static" "$tag" "invariants"
  python3 - "$D" > "$OUT/rust_static_${tag}.txt" 2>&1 << 'PYSTAT' || stat_rc=$?
import pathlib, re, sys
ws = pathlib.Path(sys.argv[1])
errs = []
unsafe_re = re.compile(r"\bunsafe\s*(\{|fn\b|impl\b|trait\b)|allow\s*\(\s*unsafe_code\s*\)")
for rs in sorted((ws / "rust/crates").rglob("*.rs")):
    rel = str(rs.relative_to(ws))
    code_lines = [re.sub(r"//.*", "", ln) for ln in rs.read_text(encoding="utf-8", errors="replace").splitlines()]
    if unsafe_re.search("\n".join(code_lines)):
        errs.append(f"UNSAFE_FORBIDDEN: {rel}")
toml = (ws / "rust/Cargo.toml").read_text(encoding="utf-8", errors="replace")
if 'panic = "abort"' not in toml:
    errs.append('CARGO_TOML: missing panic = "abort"')
if 'unsafe_code = "forbid"' not in toml:
    errs.append('CARGO_TOML: missing unsafe_code = "forbid"')
arouter_src = ws / "rust/crates/arouter/src"
scr = sorted(set(
    list(arouter_src.rglob("*session_cost_report*.rs"))
    + (list((arouter_src / "session_cost_report").rglob("*.rs")) if (arouter_src / "session_cost_report").is_dir() else [])
))
if not scr:
    errs.append("FATAL: zero *session_cost_report*.rs files matched")
else:
    blob = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in scr)
    if 'Command::new("sqlite3")' in blob or "Command::new('sqlite3')" in blob:
        errs.append("FATAL: sqlite3 CLI shell-out in session_cost_report")
if errs:
    print("\n".join(errs), file=sys.stderr)
    sys.exit(1)
print("OK: rust static checks passed")
PYSTAT
  echo "rust-static rc=$stat_rc: $(tail -1 "$OUT/rust_static_${tag}.txt")"
  [ "$stat_rc" -eq 0 ] || GOK=0
}
