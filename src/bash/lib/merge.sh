#!/usr/bin/env bash
# ==============================================================================
# ABASH - Owner-gated merge helper (replaces bin/amerge)
# ==============================================================================

_abash_merge_print_chain() {
  local repo="$1" local_remote="$2" origin_remote="$3" branch="$4"
  printf "%s\n" \
    "--- Command chain ---" \
    "1. cd $repo" \
    "2. git fetch $local_remote $branch" \
    "3. ATOOLS_ALLOW_MAIN=1 git merge --no-ff FETCH_HEAD -m \"Merge branch '$branch' into main\"" \
    "4. ATOOLS_ALLOW_PUSH=1 git push $local_remote main" \
    "5. (optional, prompted next) ATOOLS_ALLOW_PUSH=1 git push $origin_remote main" \
    "---------------------"
}

_abash_merge_confirm() {
  local repo="$1" local_remote="$2" origin_remote="$3" branch="$4"
  local ans="" ans2=""
  while true; do
    echo "Are you sure to merge $branch to main as root?  []"
    read -r -p "*git will fetch bot's local, merge and push back to local, [(y)es / (n)o / (d)etails]: " ans
    case "${ans,,}" in
      y|yes)
        return 0
        ;;
      n|no|"")
        echo "Cancelled. No changes made."
        return 1
        ;;
      d|details)
        echo ""
        _abash_merge_print_chain "$repo" "$local_remote" "$origin_remote" "$branch"
        echo ""
        read -r -p "Proceed with merge and push to local? [(y)es / (n)o]: " ans2
        case "${ans2,,}" in
          y|yes) return 0 ;;
          *)
            echo "Cancelled. No changes made."
            return 1
            ;;
        esac
        ;;
      *)
        echo "Please enter y, n, or d."
        ;;
    esac
  done
}

_abash_merge_reset_stage() {
  local dropin="${ABASH_STAGE_DROPIN:-/etc/systemd/system/abash-worker.service.d/staging.conf}"
  if [ -f "$dropin" ]; then
    echo "Resetting staged abash-worker back to main..."
    cmd_stage --reset || true
  fi
}

_abash_merge_push_origin() {
  local repo="$1" origin_remote="$2" push_ans=""
  read -r -p "Also push main to $origin_remote (GitHub)? [(y)es / (n)o]: " push_ans
  case "${push_ans,,}" in
    y|yes)
      ATOOLS_ALLOW_PUSH=1 git push "$origin_remote" main
      echo "Pushed main to $origin_remote."
      ;;
    *)
      echo "Skipped push to $origin_remote. Push later with: ATOOLS_ALLOW_PUSH=1 git -C $repo push $origin_remote main"
      ;;
  esac
}

_abash_merge_only_untracked_rust_target() {
  local repo="$1" line saw=0
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    case "$line" in
      '?? rust/target'|'?? rust/target/'|'?? rust/target/'*) saw=1 ;;
      *) return 1 ;;
    esac
  done <<< "$(git -C "$repo" status --porcelain)"
  [ "$saw" -eq 1 ]
}

_abash_merge_clean_stray_rust_target() {
  local repo="$1"
  [ -d "$repo/rust/target" ] || return 0
  git -C "$repo" ls-files --error-unmatch rust/target >/dev/null 2>&1 && return 0
  if _abash_merge_only_untracked_rust_target "$repo"; then
    rm -rf "$repo/rust/target"
    echo "[abash merge] Cleaned stray untracked rust/target/"
  fi
}

_abash_merge_auto_drift_fix() {
  local repo="$1" pre_merge_sha="$2"
  local rust_changed=""
  rust_changed="$(git -C "$repo" diff --name-only "$pre_merge_sha..HEAD" -- rust/ || true)"
  [ -n "$rust_changed" ] || return 0
  local auto="${ABASH_MERGE_AUTO_DRIFT_FIX:-}"
  if [ -z "$auto" ]; then
    if [ "$(id -u)" -eq 0 ]; then auto=1; else auto=0; fi
  fi
  [ "$auto" = "1" ] || return 0
  if declare -F _abash_fix_deploy_drift >/dev/null 2>&1; then
    _abash_fix_deploy_drift "$repo"
  elif declare -F cmd_drift >/dev/null 2>&1; then
    cmd_drift --fix
  fi
}

cmd_merge() {
  local repo="${AMERGE_REPO:-/root/atools}"
  local local_remote="${AMERGE_LOCAL_REMOTE:-/srv/git/atools.git}"
  local origin_remote="${AMERGE_ORIGIN_REMOTE:-origin}"
  local branch="${1:-}"

  if [ -z "$branch" ] || [[ "$branch" != wip/* ]]; then
    echo "Usage: abash merge <wip/*>" >&2
    return 2
  fi

  cd "$repo" || return 1

  _abash_merge_clean_stray_rust_target "$repo"

  if [ -n "$(git status --porcelain)" ]; then
    echo "ABORT: $repo working tree is not clean." >&2
    git status -sb >&2
    return 1
  fi

  local cur_branch
  cur_branch="$(git branch --show-current)"
  if [ "$cur_branch" != "main" ]; then
    echo "ABORT: $repo is on '$cur_branch' (expected 'main')." >&2
    return 1
  fi

  git fetch "$local_remote" "$branch"
  echo ""
  echo "=== Preview: main..FETCH_HEAD ($branch) ==="
  git log --oneline --stat "main..FETCH_HEAD"
  echo ""

  _abash_merge_confirm "$repo" "$local_remote" "$origin_remote" "$branch" || return 0

  local pre_merge_sha
  pre_merge_sha="$(git rev-parse HEAD)"
  ATOOLS_ALLOW_MAIN=1 git merge --no-ff FETCH_HEAD -m "Merge branch '$branch' into main"
  ATOOLS_ALLOW_PUSH=1 git push "$local_remote" main

  if declare -F _abash_preserve_bare_wip_refs >/dev/null 2>&1; then
    _abash_preserve_bare_wip_refs "$local_remote"
  elif [ -d "${local_remote}/refs/heads" ]; then
    install -d -m 2775 -o root -g bot "${local_remote}/refs/heads/wip" 2>/dev/null \
      || mkdir -p "${local_remote}/refs/heads/wip"
  fi
  _abash_merge_auto_drift_fix "$repo" "$pre_merge_sha" || return 1
  if [ "$(id -u)" -eq 0 ]; then
    kit_changed="$(git -C "$repo" diff --name-only "$pre_merge_sha..HEAD" -- src/qctl/launchkit/ || true)"
    if [ -n "$kit_changed" ]; then
      /root/atools/bin/qctl sync-pin --repo "$repo"
    fi
  fi

  echo ""
  echo "Merged $branch into main and pushed to $local_remote."
  _abash_merge_reset_stage
  _abash_merge_push_origin "$repo" "$origin_remote"
  if declare -F _abash_deploy_drift_banner >/dev/null 2>&1; then
    _abash_deploy_drift_banner "$repo"
  fi
}
