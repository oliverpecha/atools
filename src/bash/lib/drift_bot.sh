#!/usr/bin/env bash
# Non-root /home/bot compliance-profile drift for abash drift [--fix].
# Overrides: ABASH_BOT_HOME (default /home/bot), ABASH_REPO_ROOT.

_abash_bot_home() {
  printf '%s' "${ABASH_BOT_HOME:-/home/bot}"
}

_abash_bot_repo() {
  printf '%s' "${ABASH_REPO_ROOT:-${ABASH_DRIFT_REPO:-${REPO_ROOT:-/root/atools}}}"
}

_abash_bot_profile_applicable() {
  local home repo
  home="$(_abash_bot_home)"
  repo="$(_abash_bot_repo)"
  [ -d "$home" ] || return 1
  [ -f "$repo/hooks/pre-commit" ] && [ -f "$repo/rules/git-safety.md" ]
}

_abash_bot_cmp() {
  local src="$1" dst="$2"
  [ -f "$src" ] && [ -f "$dst" ] && cmp -s "$src" "$dst"
}

_abash_bot_hooks_path() {
  local home="$1" cfg=""
  if [ -f "$home/.gitconfig" ]; then
    cfg="$(git config --file "$home/.gitconfig" --get core.hooksPath 2>/dev/null || true)"
  fi
  if [ -z "$cfg" ] && [ "${HOME:-}" = "$home" ]; then
    cfg="$(git config --global --get core.hooksPath 2>/dev/null || true)"
  fi
  printf '%s' "$cfg"
}

_abash_bot_operator_src() {
  local repo="$1"
  if [ -f "$repo/.cursor/skills/atools.md" ]; then
    printf '%s' "$repo/.cursor/skills/atools.md"
  elif [ -f /root/.cursor/skills/atools.md ]; then
    printf '%s' /root/.cursor/skills/atools.md
  fi
}

_abash_bot_drift_lines() {
  _abash_bot_profile_applicable || return 0
  local home repo hook_src hook_dst rules_src rules_dst worker_src worker_dst
  local op_src op_dst hp expect
  home="$(_abash_bot_home)"
  repo="$(_abash_bot_repo)"
  hook_src="$repo/hooks/pre-commit"
  hook_dst="$home/.config/git/hooks/pre-commit"
  rules_src="$repo/rules/git-safety.md"
  rules_dst="$home/.cursor/rules/git-safety.md"
  worker_src="$repo/.cursor/skills/atools-repair/SKILL.md"
  worker_dst="$home/.cursor/skills/atools-repair/SKILL.md"
  op_src="$(_abash_bot_operator_src "$repo")"
  op_dst="$home/.cursor/skills/atools.md"

  if [ ! -f "$hook_dst" ] || [ ! -x "$hook_dst" ] || ! _abash_bot_cmp "$hook_src" "$hook_dst"; then
    printf '[DRIFT] bot profile: %s missing, not executable, or != %s\n' "$hook_dst" "$hook_src"
  fi
  if ! _abash_bot_cmp "$rules_src" "$rules_dst"; then
    printf '[DRIFT] bot profile: %s missing or != %s\n' "$rules_dst" "$rules_src"
  fi
  if [ -f "$worker_src" ] && ! _abash_bot_cmp "$worker_src" "$worker_dst"; then
    printf '[DRIFT] bot profile: %s missing or != %s\n' "$worker_dst" "$worker_src"
  fi
  if [ -n "$op_src" ] && ! _abash_bot_cmp "$op_src" "$op_dst"; then
    printf '[DRIFT] bot profile: %s missing or != %s\n' "$op_dst" "$op_src"
  elif [ -z "$op_src" ] && [ ! -f "$op_dst" ]; then
    printf '[DRIFT] bot profile: %s missing\n' "$op_dst"
  fi
  if [ ! -x "$home/.local/bin/arouter" ]; then
    printf '[DRIFT] bot profile: %s/.local/bin/arouter missing or not executable\n' "$home"
  fi
  if [ ! -x "$home/.local/bin/asessions" ]; then
    printf '[DRIFT] bot profile: %s/.local/bin/asessions missing or not executable\n' "$home"
  fi
  if [ ! -f "$home/.cursor/cli-config.json" ]; then
    printf '[DRIFT] bot profile: %s/.cursor/cli-config.json missing\n' "$home"
  fi
  expect="$home/.config/git/hooks"
  hp="$(_abash_bot_hooks_path "$home")"
  hp="${hp%/}"
  if [ "$hp" != "$expect" ]; then
    printf '[DRIFT] bot profile: core.hooksPath is %s (want %s)\n' "${hp:-unset}" "$expect"
  fi
}

_abash_bot_can_fix() {
  local home owner
  home="$(_abash_bot_home)"
  [ "$(id -u)" -eq 0 ] && return 0
  [ -d "$home" ] || return 1
  owner="$(stat -c '%u' "$home" 2>/dev/null || true)"
  [ -n "$owner" ] && [ "$owner" = "$(id -u)" ]
}

_abash_bot_chown() {
  if [ "$(id -u)" -eq 0 ] && id -u bot >/dev/null 2>&1; then
    chown bot:bot "$@" 2>/dev/null || true
  fi
}

_abash_bot_install_file() {
  local src="$1" dst="$2" mode="$3" tmp
  mkdir -p "$(dirname "$dst")"
  tmp="${dst}.new.$$"
  cp "$src" "$tmp"
  chmod "$mode" "$tmp"
  mv -f "$tmp" "$dst"
  _abash_bot_chown "$dst" "$(dirname "$dst")"
}

_abash_bot_install_bin() {
  local src="$1" dst="$2"
  [ -e "$src" ] || return 0
  _abash_bot_install_file "$src" "$dst" 0755
}

_abash_bot_write_cli_config() {
  local dst="$1" tmp
  [ -f "$dst" ] && return 0
  mkdir -p "$(dirname "$dst")"
  tmp="${dst}.new.$$"
  if [ -f /root/.cursor/cli-config.json ] && [ -r /root/.cursor/cli-config.json ]; then
    cp /root/.cursor/cli-config.json "$tmp"
  else
    cat > "$tmp" << 'EOF'
{
  "version": 1,
  "approvalMode": "allowlist",
  "permissions": {
    "allow": ["Shell(ls)", "Shell(git status)"],
    "deny": ["Shell(git push*)", "Shell(git push)", "Shell(rm -rf /)", "Shell(git commit *--no-verify*)", "Shell(git commit *-n *)", "Shell(git commit *-n)"]
  }
}
EOF
  fi
  chmod 0644 "$tmp"
  mv -f "$tmp" "$dst"
  _abash_bot_chown "$dst" "$(dirname "$dst")"
}

_abash_bot_drift_fix() {
  _abash_bot_profile_applicable || return 0
  _abash_bot_can_fix || {
    echo "ERROR: 'abash drift --fix' bot profile requires root or ownership of $(_abash_bot_home)." >&2
    return 1
  }
  local home repo op_src
  home="$(_abash_bot_home)"
  repo="$(_abash_bot_repo)"
  mkdir -p "$home/.config/git/hooks" "$home/.cursor/rules" "$home/.cursor/skills/atools-repair" "$home/.local/bin"
  _abash_bot_chown "$home/.config" "$home/.config/git" "$home/.config/git/hooks" \
    "$home/.cursor" "$home/.cursor/rules" "$home/.cursor/skills" "$home/.cursor/skills/atools-repair" \
    "$home/.local" "$home/.local/bin"
  _abash_bot_install_file "$repo/hooks/pre-commit" "$home/.config/git/hooks/pre-commit" 0755
  _abash_bot_install_file "$repo/rules/git-safety.md" "$home/.cursor/rules/git-safety.md" 0644
  if [ -f "$repo/.cursor/skills/atools-repair/SKILL.md" ]; then
    _abash_bot_install_file "$repo/.cursor/skills/atools-repair/SKILL.md" \
      "$home/.cursor/skills/atools-repair/SKILL.md" 0644
  fi
  op_src="$(_abash_bot_operator_src "$repo")"
  if [ -n "$op_src" ]; then
    _abash_bot_install_file "$op_src" "$home/.cursor/skills/atools.md" 0644
  fi
  _abash_bot_install_bin "$repo/bin/arouter" "$home/.local/bin/arouter"
  _abash_bot_install_bin "$repo/bin/asessions" "$home/.local/bin/asessions"
  _abash_bot_write_cli_config "$home/.cursor/cli-config.json"
  git config --file "$home/.gitconfig" core.hooksPath "$home/.config/git/hooks"
  chmod 0644 "$home/.gitconfig"
  _abash_bot_chown "$home/.gitconfig"
  echo "[OK] bot profile synced at $home"
}

_abash_cmd_drift_with_bot() {
  local do_fix=0 host_out="" host_rc=0 bot_out="" bot_rc=0
  [ "${1:-}" = "--fix" ] && do_fix=1

  if [ "$do_fix" -eq 0 ]; then
    host_out="$(_abash_cmd_drift_host "$@")" || host_rc=$?
    bot_out="$(_abash_bot_drift_lines)" || true
    if [ -n "$bot_out" ]; then
      bot_rc=1
    fi
    if [ "$host_rc" -eq 0 ] && [ "$bot_rc" -eq 0 ]; then
      printf '%s\n' "$host_out"
      return 0
    fi
    if [ "$host_rc" -ne 0 ]; then
      printf '%s\n' "$host_out"
    fi
    [ -n "$bot_out" ] && printf '%s\n' "$bot_out"
    if [ "$host_rc" -eq 0 ]; then
      echo "Run 'abash drift --fix' as root to sync drifted targets."
    fi
    return 1
  fi

  if _abash_bot_profile_applicable; then
    _abash_bot_drift_fix || bot_rc=$?
  fi
  if [ "$(id -u)" -eq 0 ] || [ "${ABASH_DRIFT_ALLOW_NONROOT:-}" = "1" ]; then
    _abash_cmd_drift_host --fix || host_rc=$?
  else
    host_out="$(_abash_cmd_drift_host)" || host_rc=$?
    if [ "$host_rc" -ne 0 ]; then
      printf '%s\n' "$host_out"
      echo "ERROR: 'abash drift --fix' must be run as root." >&2
    fi
  fi
  [ "$bot_rc" -eq 0 ] && [ "$host_rc" -eq 0 ]
}

_abash_wrap_cmd_drift_if_ready() {
  declare -F cmd_drift >/dev/null 2>&1 || return 0
  declare -F _abash_cmd_drift_host >/dev/null 2>&1 && return 0
  eval "$(declare -f cmd_drift | sed '1s/^cmd_drift/_abash_cmd_drift_host/')"
  cmd_drift() { _abash_cmd_drift_with_bot "$@"; }
}

_abash_install_cmd_drift_bot_wrap() {
  if declare -F cmd_drift >/dev/null 2>&1; then
    _abash_wrap_cmd_drift_if_ready
    return 0
  fi
  source() {
    builtin source "$@"
    _abash_wrap_cmd_drift_if_ready
    if declare -F _abash_cmd_drift_host >/dev/null 2>&1; then
      unset -f source
    fi
  }
}
