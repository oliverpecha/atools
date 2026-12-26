#!/usr/bin/env bash
# Shared, hash-pinned helpers for qctl-next launchkit_v2.
# Always sourced via absolute path after SHA256SUMS verification.

SUBJECT_RE='^(feat|fix|refactor|perf|test|proof|audit|eval|spec|chore|docs)(\([a-z0-9_./-]+\))?: [^ ].* \(WI-[A-Za-z0-9_-]+\)$'
TAG_RE='^WI-[A-Z0-9_]+(-[A-Z0-9_]+)+$'
SLUG_RE='^[a-z0-9-]+$'

# Delegate to the canonical commit-msg hook when one is installed.
# Order: core.hooksPath/commit-msg (host copy), else $REPO/hooks/commit-msg.
# External repos with neither fall back to SUBJECT_RE plus the three body sections.
validate_commit_msg_canonical(){
  local wt_dir=$1 expected_id=$2 rev=${3:-HEAD}
  (
    tmp_msg=$(mktemp)
    trap 'rm -f "$tmp_msg"' EXIT
    if ! git -C "$wt_dir" log -1 --format=%B "$rev" > "$tmp_msg"; then
      printf '%s\n' "FAIL commit message unreadable"
      exit 1
    fi
    subj=$(git -C "$wt_dir" log -1 --format=%s "$rev") || {
      printf '%s\n' "FAIL commit subject unreadable"
      exit 1
    }
    if ! grep -qF "($expected_id)" <<<"$subj"; then
      printf "FAIL subject lacks (%s): '%s'\n" "$expected_id" "$subj"
      exit 1
    fi
    hooks_dir=$(git -C "$wt_dir" config --get core.hooksPath || true)
    if [ -n "$hooks_dir" ]; then
      hook_bin="${hooks_dir}/commit-msg"
    else
      hook_bin="${REPO:-$wt_dir}/hooks/commit-msg"
    fi
    if [ -x "$hook_bin" ] && [ ! -L "$hook_bin" ]; then
      hook_out=$("$hook_bin" "$tmp_msg" 2>&1) && hook_rc=0 || hook_rc=$?
      if [ "$hook_rc" -ne 0 ]; then
        printf '%s\n' "FAIL commit-msg hook:"
        printf '%s\n' "$hook_out" | awk '
          /^VIOLATIONS:/ {show=1}
          show {print}
        '
        exit 1
      fi
      exit 0
    fi
    if [[ ! "$subj" =~ $SUBJECT_RE ]]; then
      printf "FAIL subject format: '%s' (expected: <type>(<scope>): <summary> (%s) with type in feat|fix|refactor|perf|test|proof|audit|eval|spec|chore|docs)\n" "$subj" "$expected_id"
      exit 1
    fi
    body=$(git -C "$wt_dir" log -1 --format=%b "$rev")
    miss=0
    for k in "Why" "What changed" "Result"; do
      if ! grep -Fq "$k" <<<"$body"; then
        printf 'FAIL commit body missing section: %s\n' "$k"
        miss=1
      fi
    done
    exit "$miss"
  )
}

verify_kit_pins(){
  local kit_dir=$1
  [ -f "$kit_dir/SHA256SUMS" ] || return 0
  ( cd "$kit_dir" && sha256sum -c --quiet SHA256SUMS )
}

resolve_repo_context(){
  unset GIT_COMMON_DIR GIT_DIR GIT_WORK_TREE
  local raw_r="${REPO:-${R:-/root/atools}}"
  R=$(cd "$raw_r" 2>/dev/null && pwd) || { echo "FATAL: repo dir not found: $raw_r" >&2; return 2; }
  S3_GIT_COMMON_DIR=$(git -C "$R" rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || { echo "FATAL: not a git repo: $R" >&2; return 2; }
  BASE_REF=${BASE_REF:-main}
  local base_input="${BASE_SHA:-${BASE:-$BASE_REF}}"
  BASE_SHA=$(git -C "$R" rev-parse --verify "${base_input}^{commit}" 2>/dev/null) || { echo "FATAL: invalid BASE_SHA/BASE_REF: $base_input" >&2; return 2; }
  BASE="$BASE_SHA"
  WT_ROOT=${WT_ROOT:-"${R}-wt-qctl"}
  export REPO="$R" R S3_GIT_COMMON_DIR BASE_REF BASE_SHA BASE WT_ROOT
}

wt_path_for(){
  local id=$1
  printf '%s-%s\n' "$WT_ROOT" "$id"
}

wt_admin_dir_for(){
  local wt=$1
  printf '%s/worktrees/%s\n' "$S3_GIT_COMMON_DIR" "$(basename "$wt")"
}

resolve_hooks_dir(){
  local r=$1 gdir=$2
  local cfg
  cfg=$(git -C "$r" config --get core.hooksPath 2>/dev/null || true)
  if [ -n "$cfg" ]; then
    if [[ "$cfg" = /* ]]; then
      printf '%s\n' "$cfg"
    else
      printf '%s/%s\n' "$r" "$cfg"
    fi
  else
    printf '%s/hooks\n' "$gdir"
  fi
}

hash_hooks_dir(){
  local hdir=$1
  find "$hdir" -maxdepth 2 -type f -exec sha256sum {} + 2>/dev/null | LC_ALL=C sort | sha256sum | awk '{print $1}'
}

validate_scope_entry(){
  local sf=$1 allow_dir=${2:-0}
  [ -n "$sf" ] || return 1
  case "$sf" in
    /*|.|./|*'..'*|.git|*/.git|.git/*|*/.git/*|*[\*\?\[]*|*//*|./?*|*/./*|*/.) return 1 ;;
  esac
  if [[ "$sf" == */ ]]; then
    [ "$allow_dir" = "1" ] || return 1
  fi
  return 0
}

path_in_scope(){
  local f=$1 allowed=$2 allow_dir=${3:-0} a
  for a in $allowed; do
    case "$a" in
      */)
        if [ "$allow_dir" = "1" ] && [[ "$f" == "${a}"* ]]; then
          return 0
        fi
        ;;
      *)
        if [ "$f" = "$a" ]; then
          return 0
        fi
        ;;
    esac
  done
  return 1
}

snap_refs(){
  local r=$1
  # Code Lock #2a: only the wave target ref, tags, and remotes. Sibling branches
  # (main while BASE_REF is a stage branch, or other wip/* worktrees) stay out.
  git -C "$r" for-each-ref --format='%(refname) %(objectname)' "refs/heads/${BASE_REF:-main}" refs/tags refs/remotes 2>/dev/null | LC_ALL=C sort || true
}

snap_dirty(){
  local r=$1 gdir=${2:-}
  : "${gdir:-}"
  # Dirty state is this wave's REPO worktree only. A sibling checkout must not trip EXIT-13.
  {
    printf '=== %s ===\n' "$r"
    if [ -d "$r" ]; then
      GIT_OPTIONAL_LOCKS=0 git -C "$r" status --porcelain=v1 --untracked-files=normal 2>/dev/null || true
    fi
  } | sha256sum | awk '{print $1}'
}

snap_remotes(){
  local r=$1
  git -C "$r" for-each-ref --format='%(refname) %(objectname)' refs/remotes 2>/dev/null \
    | LC_ALL=C sort | sha256sum | awk '{print $1}'
}

best_effort_ls_remote(){
  local r=$1 url
  url=$(git -C "$r" remote get-url origin 2>/dev/null || true)
  [ -n "$url" ] || { echo "NO_ORIGIN"; return 0; }
  local out
  if out=$(GIT_TERMINAL_PROMPT=0 timeout 8 git -C "$r" ls-remote origin 2>/dev/null); then
    printf '%s\n' "$out" | LC_ALL=C sort | sha256sum | awk '{print $1}'
  else
    echo "UNREACHABLE"
  fi
}

# Live wave heartbeat. No-op unless PHASE_FILE's directory exists, or OUT is a directory.
# Sibling keys under "items" are preserved so MAXPAR>1 fanout pipelines can update different ids.
write_wave_phase(){
  local phase_badge=${1:-}
  local item_id=${2:-}
  local detail=${3:-}
  local dest parent tmp
  if [ -n "${PHASE_FILE:-}" ]; then
    dest=$PHASE_FILE
    parent=$(dirname -- "$dest")
    [ -d "$parent" ] || return 0
  elif [ -n "${OUT:-}" ] && [ -d "${OUT}" ]; then
    dest="${OUT}/phase.json"
    parent=$OUT
  else
    return 0
  fi
  tmp="${parent}/phase.json.tmp.$$"
  (
    flock -w 5 9 || exit 0
    PHASE_BADGE=$phase_badge PHASE_ITEM=$item_id PHASE_DETAIL=$detail \
      PHASE_DEST=$dest PHASE_TMP=$tmp python3 - << 'PY' && mv -f "$tmp" "$dest"
import json, os, time
from datetime import datetime, timezone
dest = os.environ["PHASE_DEST"]
tmp = os.environ["PHASE_TMP"]
badge = os.environ.get("PHASE_BADGE", "")
item = os.environ.get("PHASE_ITEM", "")
detail = os.environ.get("PHASE_DETAIL", "")
now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
epoch = int(time.time())
items = {}
if os.path.isfile(dest):
    try:
        with open(dest, encoding="utf-8") as fh:
            prev = json.load(fh)
        if isinstance(prev, dict) and isinstance(prev.get("items"), dict):
            items = prev["items"]
    except Exception:
        items = {}
if item:
    items[item] = {"phase": badge, "updated_at": now, "detail": detail}
doc = {
    "updated_at": now,
    "updated_epoch": epoch,
    "phase": badge,
    "detail": detail,
    "items": items,
}
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(doc, fh, ensure_ascii=False, separators=(",", ":"))
    fh.write("\n")
PY
  ) 9>/tmp/atools-git-wt.lock || true
}
# Canonical Stigmergic Batch Notification Contract (Engine-Agnostic):
# - Every automated detached arouter --detach worker/verifier in qctl MUST pass:
#     ATOOLS_NOTIFY_DISABLE=1 ATOOLS_NOTIFY_POLICY=rollup ATOOLS_GROUP_ID="s3-${RUN_TAG}" ATOOLS_ROLE="<worker|verifier>"
# - Do NOT add fake -L2 suffixes to non-Goose-pod worktree runners; keeping standard execution_class
#   with notify_policy=rollup mutes unsolicited Telegram/Bark/Push spam while preserving 1-tap /sessions attach!

s3_emit_campaign_summary(){
  local mode=${CAMPAIGN_NOTIFY:-summary}
  [ "${GO:-0}" = "1" ] || return 0
  [ "$mode" = "summary" ] || return 0
  local cname=$1 profile=$2 exit_code=$3 integ=$4 tamper=$5 result_tsv=$6 base_sha=$7
  PYTHONPATH=/root/atools/src python3 - "$cname" "$profile" "$exit_code" "$integ" "$tamper" "$result_tsv" "$base_sha" << 'PYSUM' 2>/dev/null || true
import pathlib, sys
cname, profile, code_s, integ, tamper, tsv_path, base_sha = sys.argv[1:8]
code = int(code_s)
rows = []
p = pathlib.Path(tsv_path)
if p.is_file():
    for ln in p.read_text(encoding="utf-8", errors="replace").splitlines()[1:]:
        parts = ln.split("\t")
        if len(parts) >= 3:
            rows.append((parts[0], parts[1], parts[2], parts[5] if len(parts) > 5 else ""))
total = len(rows)
ok_n = sum(1 for _, st, gr, _ in rows if st == "APPROVE" and gr == "PASS")
icon = "✅" if code == 0 else ("🚨" if code == 13 else "⚠️")
lines = [
    f"📊 [qctl] {cname} {icon} exit {code} ({ok_n}/{total} gated · profile {profile})",
    f"integ: {integ} · tamper: {tamper} · base: {base_sha[:8]}",
]
for tag, st, gr, why in rows[:10]:
    mark = "🟢" if (st == "APPROVE" and gr == "PASS") else "🔴"
    tail = f" — {why[:60]}" if why and mark == "🔴" else ""
    lines.append(f"{mark} {tag}: {st} / gate:{gr}{tail}")
def send_telegram(session, sha, text, extra=None, **kwargs):
    import json as _json
    import os as _os
    import subprocess as _sp
    import urllib.request as _url
    if _os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    payload = dict(extra or {})
    payload.update(kwargs)
    afleet = "/root/atools/bin/afleet"
    if _os.path.isfile(afleet) and _os.access(afleet, _os.X_OK):
        try:
            proc = _sp.run(
                [afleet, "notify", "send", str(session), str(sha), str(text)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode == 0:
                return True
        except Exception:
            pass
    token = _os.environ.get("ATOOLS_TG_BOT_TOKEN") or ""
    chat = _os.environ.get("ATOOLS_TG_CHAT_ID") or ""
    if not token or not chat:
        return False
    body = _json.dumps({
        "chat_id": chat,
        "text": str(text),
        "disable_notification": bool(payload.get("disable_notification")),
    }).encode("utf-8")
    req = _url.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with _url.urlopen(req, timeout=8) as resp:
            return 200 <= getattr(resp, "status", 200) < 300
    except Exception:
        return False

send_telegram(
    "arouter-fleet",
    base_sha[:8],
    "\n".join(lines),
    extra={
        "mode": "system",
        "general_group": "bench_alert",
        "footer": f"📊 qctl · {cname}",
        "disable_notification": (code == 0),
    },
)
PYSUM
}
