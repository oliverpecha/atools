#!/usr/bin/env bash
# ==============================================================================
# ABASH - Staging worktree UAT helper (root-only systemd drop-in manager)
# ==============================================================================

_abash_stage_usage() {
  cat << 'USAGE'
Usage: abash stage [<ref> | --reset | --help]

  abash stage           Show current staging status (main vs staged ref)
  abash stage <ref>     Stage a branch/ref in an isolated worktree and point abash-worker at it
  abash stage --reset   Remove staging drop-in + worktree and restore abash-worker to main
USAGE
}

_abash_stage_status() {
  local dropin="$1"
  if [ -f "$dropin" ]; then
    local sref ssha swt
    sref=$(awk -F': ' '/^# abash-stage-ref: /{print $2; exit}' "$dropin" 2>/dev/null || echo "unknown")
    ssha=$(awk -F': ' '/^# abash-stage-sha: /{print $2; exit}' "$dropin" 2>/dev/null || echo "?")
    swt=$(awk -F': ' '/^# abash-stage-wt: /{print $2; exit}' "$dropin" 2>/dev/null || echo "?")
    echo "Staging: ACTIVE ($sref @ $ssha)"
    echo "Worktree: $swt"
    echo "Drop-in:  $dropin"
    echo "Reset:    abash stage --reset"
  else
    echo "Staging: OFF (running main from ${ABASH_STAGE_REPO:-/root/atools})"
  fi
}

cmd_stage() {
  local arg="${1:-}"
  local repo="${ABASH_STAGE_REPO:-/root/atools}"
  local remote="${ABASH_STAGE_REMOTE:-/srv/git/atools.git}"
  local wt="${ABASH_STAGE_WT:-/root/wt/atools/abash-stage}"
  local unit="${ABASH_STAGE_UNIT:-abash-worker}"
  local dropin="${ABASH_STAGE_DROPIN:-/etc/systemd/system/${unit}.service.d/staging.conf}"
  local sctl="${ABASH_STAGE_SYSTEMCTL:-systemctl}"

  case "$arg" in
    ""|status)
      _abash_stage_status "$dropin"
      return 0
      ;;
    -h|--help|help)
      _abash_stage_usage
      return 0
      ;;
  esac

  if [ "$(_abash_effective_uid)" -ne 0 ]; then
    echo "ERROR: 'abash stage' mutations require root." >&2
    return 1
  fi

  if [ "$arg" = "--reset" ] || [ "$arg" = "reset" ] || [ "$arg" = "off" ]; then
    local changed=0
    if [ -f "$dropin" ]; then
      rm -f "$dropin"
      changed=1
    fi
    if [ -d "$wt" ]; then
      git -C "$repo" worktree remove --force "$wt" 2>/dev/null || rm -rf "$wt"
      git -C "$repo" worktree prune 2>/dev/null || true
      changed=1
    fi
    if [ "$changed" -eq 0 ]; then
      echo "Already on main (nothing staged)."
      return 0
    fi
    "$sctl" daemon-reload
    "$sctl" restart "$unit"
    echo "Reset $unit back to main ($repo)."
    return 0
  fi

  local ref="$arg"
  local fetch_ref="${ref#origin/}"
  local target_sha=""
  if git -C "$repo" fetch "$remote" "$fetch_ref" >/dev/null 2>&1; then
    target_sha="$(git -C "$repo" rev-parse FETCH_HEAD)"
  elif target_sha="$(git -C "$repo" rev-parse --verify "${ref}^{commit}" 2>/dev/null)"; then
    :
  else
    echo "ERROR: could not resolve ref '$ref' from $remote or $repo." >&2
    return 1
  fi
  local short_sha="${target_sha:0:7}"

  if [ -d "$wt" ]; then
    git -C "$repo" worktree remove --force "$wt" 2>/dev/null || rm -rf "$wt"
  fi
  git -C "$repo" worktree prune 2>/dev/null || true
  mkdir -p "$(dirname "$wt")"
  git -C "$repo" worktree add --detach "$wt" "$target_sha" >/dev/null
  chmod a+rx "$(dirname "$wt")" "$wt" 2>/dev/null || true

  mkdir -p "$(dirname "$dropin")"
  printf '%s\n' \
    "# abash-stage-ref: $ref" \
    "# abash-stage-sha: $short_sha" \
    "# abash-stage-wt: $wt" \
    "[Service]" \
    "ExecStart=" \
    "ExecStart=$wt/bin/abash start" \
    "ExecStop=" \
    "ExecStop=$wt/bin/abash stop" \
    > "$dropin"

  "$sctl" daemon-reload
  "$sctl" restart "$unit"
  echo "Staged $ref ($short_sha) at $wt and restarted $unit."
  echo -e "${YELLOW}⚠️  HINT: Staging is active — run 'abash stage --reset' when finished testing to restore main.${RESET}"
}
