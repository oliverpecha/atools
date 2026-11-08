#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

PATH="/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"; export PATH
ROOT_HOME=/root
ATOOLS_ROOT="${ROOT_HOME}/.atools"
DIGEST_DIR="${ATOOLS_ROOT}/arouter/digests"
LOCK_DIR="${ATOOLS_ROOT}/arouter/locks"
RECIPE_DIR="${ROOT_HOME}/.config/goose/recipes"
PODS_ROOT=/var/lib/atools/pods
RETRIEVER_ROOT=/var/lib/atools/retrievers
LIBEXEC=/usr/local/libexec/atools
AUTH_LOG_DIR=/var/log/atools/authoritative
MODEL_DEFAULT="${ATOOLS_MODEL:-gemini-3.8-flash}"
MAX_INPUT_BYTES="${ATOOLS_MAX_PIPED_BYTES:-32768}"
[[ "$MAX_INPUT_BYTES" =~ ^[1-9][0-9]{0,5}$ ]] && (( 10#$MAX_INPUT_BYTES <= 262144 )) || { echo "invalid ATOOLS_MAX_PIPED_BYTES (1..262144)" >&2; exit 65; }

if [[ "${ATOOLS_TEST_MODE:-0}" == 1 ]]; then
  [[ "$EUID" -eq 0 ]] || { echo "TEST_MODE is root-supervisor only" >&2; exit 77; }
  GOOSE_BIN="${ATOOLS_TEST_GOOSE_BIN:-}"
  [[ -n "$GOOSE_BIN" && -x "$GOOSE_BIN" && "$(stat -c %u "$GOOSE_BIN")" == 0 ]] || { echo "invalid root-owned test Goose executable" >&2; exit 78; }
else
  GOOSE_BIN="$(command -v goose 2>/dev/null || true)"
  [[ -n "$GOOSE_BIN" && -x "$GOOSE_BIN" ]] || { echo "goose not found" >&2; exit 127; }
fi
AROUTER_BIN="$(command -v arouter 2>/dev/null || true)"
AROUTER_REAL=""
[[ -n "$AROUTER_BIN" ]] && AROUTER_REAL="$(readlink -f "$AROUTER_BIN" 2>/dev/null || true)"

SESSION_LABEL="${ATOOLS_SESSION_NAME:-}"
if [[ -n "$SESSION_LABEL" ]]; then
  [[ "$SESSION_LABEL" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ && "$SESSION_LABEL" != *".."* ]] || { echo "invalid ATOOLS_SESSION_NAME" >&2; exit 64; }
fi
IS_SUBWORKER=false
[[ "$SESSION_LABEL" =~ -L([2-9]|[1-9][0-9]+)$ ]] && IS_SUBWORKER=true || true
if [[ "${ATOOLS_SUBWORKER_ACTIVE:-0}" == 1 && "$IS_SUBWORKER" == true ]]; then
  echo "nested Runner dispatch rejected (77)" >&2; exit 77
fi

if [[ -z "${GOOGLE_API_KEY:-}" ]]; then
    if [[ -n "${GEMINI_API_KEY:-}" ]]; then
        export GOOGLE_API_KEY="$GEMINI_API_KEY"
    elif [[ -f "$HOME/.env" ]]; then
        ENV_VAL=$(grep -E '^[[:space:]]*GOOGLE_API_KEY=' "$HOME/.env" | head -n 1 | cut -d= -f2- | sed -e 's/^["\x27]//' -e 's/["\x27]$//')
        if [[ -z "$ENV_VAL" ]]; then
            ENV_VAL=$(grep -E '^[[:space:]]*GEMINI_API_KEY=' "$HOME/.env" | head -n 1 | cut -d= -f2- | sed -e 's/^["\x27]//' -e 's/["\x27]$//')
        fi
        export GOOGLE_API_KEY="$ENV_VAL"
    fi
fi

RAW_MODEL="${1:-default}"
shift || true

case "$RAW_MODEL" in
    cheap|balanced|auto|default) MODEL="gemini-3.8-flash" ;;
    smart)                      MODEL="gemini-3.8-pro" ;;
    *)                          MODEL="$RAW_MODEL" ;;
esac

PIPED_INPUT=""
if [[ ! -t 0 ]]; then
  [[ "$MAX_INPUT_BYTES" =~ ^[0-9]+$ ]] || { echo "invalid ATOOLS_MAX_PIPED_BYTES" >&2; exit 65; }
  RAW_PIPED="$(head -c "$((MAX_INPUT_BYTES+1))")"
  BYTE_COUNT="$(printf '%s' "$RAW_PIPED" | wc -c)"
  if (( BYTE_COUNT > MAX_INPUT_BYTES )); then
    PIPED_INPUT="$(printf '%s' "$RAW_PIPED" | head -c "$MAX_INPUT_BYTES")"$'\n[TRUNCATED: piped input exceeded byte limit]'
  else PIPED_INPUT="$RAW_PIPED"; fi
fi
RAW_MODEL=""; RESUME_FLAGS=(); PROMPT_PARTS=()
while (($#)); do
  case "$1" in
    --resume)
      RESUME_FLAGS+=(--resume); shift
      if (($#)) && [[ "$1" != --* && "$1" =~ ^[A-Za-z0-9._-]{1,64}$ && "$1" != FILES:* ]]; then RESUME_FLAGS+=(--session-id "$1"); shift; fi ;;
    --session-id)
      if (($# > 1)); then RESUME_FLAGS+=(--resume --session-id "$2"); shift 2; else shift; fi ;;
    *) if [[ -z "$RAW_MODEL" ]]; then RAW_MODEL="$1"; else PROMPT_PARTS+=("$1"); fi; shift ;;
  esac
done
MODEL="${RAW_MODEL:-$MODEL_DEFAULT}"
case "$MODEL" in smart|cheap|balanced|auto|default) MODEL="$MODEL_DEFAULT" ;; esac
[[ "$MODEL" =~ ^[A-Za-z0-9._/-]{1,128}$ ]] || { echo "invalid model identifier" >&2; exit 65; }
PROMPT="${PROMPT_PARTS[*]:-}"
if [[ -n "$PIPED_INPUT" ]]; then
  [[ -n "$PROMPT" ]] && PROMPT+=$'\n\nContext / Piped Input:\n'
  PROMPT+="$PIPED_INPUT"
fi
PROMPT_BYTES="$(printf '%s' "$PROMPT" | wc -c)"
if (( PROMPT_BYTES > 65536 )); then echo "prompt exceeds 65536-byte limit" >&2; exit 65; fi

# Ensure provider credential and keyring suppression are available for L1 interactive sessions
if [[ -z "${GOOGLE_API_KEY:-}" && -f /root/.env ]]; then
  GOOGLE_API_KEY="$(python3 - /root/.env <<'PY'
import sys
for raw in open(sys.argv[1], encoding="utf-8", errors="replace"):
    s = raw.strip()
    s = s[7:].lstrip() if s.startswith("export ") else s
    if "=" not in s: continue
    k, v = s.split("=", 1)
    if k.strip() in ("GOOGLE_API_KEY", "GEMINI_API_KEY"):
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'": v = v[1:-1]
        print(v); break
PY
)"
  export GOOGLE_API_KEY
fi
export GOOSE_DISABLE_KEYRING=1

# L1: Pacer remains interactive and does not use the L2 sandbox.
if [[ "$IS_SUBWORKER" != true ]]; then
  SYS_PROMPT="$(load_recipe "$RECIPE_DIR/pacer.yaml" "$SESSION_LABEL" "$MAX_TURNS_VAL" 0 || true)"
  SYS_FLAGS=(); [[ -n "$SYS_PROMPT" ]] && SYS_FLAGS+=(--system "$SYS_PROMPT")
  if [[ -n "$PROMPT" ]]; then
    # Prefer the pane in which this wrapper was launched. ATOOLS_SESSION_NAME
    # is normally a session label; targeting it directly selects the session's
    # active pane, which may NOT be the pane running Goose when a session has
    # multiple panes. Resolve labels to a pane only when TMUX_PANE is absent.
    TARGET_PANE="${TMUX_PANE:-}"
    if [[ -z "$TARGET_PANE" && -n "${ATOOLS_SESSION_NAME:-}" ]]; then
      TARGET_PANE="$(tmux display-message -p -t "$ATOOLS_SESSION_NAME" '#{pane_id}' 2>/dev/null || true)"
    fi
    if [[ -z "$TARGET_PANE" && -n "${TMUX:-}" ]]; then
      TARGET_PANE="$(tmux display-message -p '#{pane_id}' 2>/dev/null || true)"
    fi
    if [[ -n "$TARGET_PANE" ]]; then
      (
        for _ in $(seq 1 45); do
          pane="$(tmux capture-pane -p -t "$TARGET_PANE" 2>/dev/null || true)"
          [[ "$pane" == *"extensions ready"* || "$pane" == *"Goose"* || "$pane" == *"( O )"* ]] && break
          sleep 0.2
        done
        tmux send-keys -t "$TARGET_PANE" -l "$PROMPT" 2>/dev/null || true
        sleep 0.15
        tmux send-keys -t "$TARGET_PANE" C-m 2>/dev/null || true
      ) &
    else
      echo "WARNING: no tmux pane target available; interactive prompt was not injected." >&2
    fi
  fi
  exec "$GOOSE_BIN" session "${RESUME_FLAGS[@]}" "${SYS_FLAGS[@]}" --provider google --model "$MODEL" --max-turns "$MAX_TURNS_VAL"
fi

# L2: trusted supervisor. All following filesystem, process and digest work is
# performed as root; only the Goose/verify/Retriever commands enter services.
[[ "$EUID" -eq 0 ]] || { echo "L2 supervisor must be root" >&2; exit 77; }
[[ -n "$SESSION_LABEL" ]] || { echo "L2 session label required" >&2; exit 64; }
mkdir -p "$DIGEST_DIR" "$LOCK_DIR" "$AUTH_LOG_DIR" "$PODS_ROOT" "$RETRIEVER_ROOT"
chmod 0700 "$DIGEST_DIR" "$LOCK_DIR" "$AUTH_LOG_DIR"

# Per-label exclusion plus three host-owned semaphore slots. The Runner unit
# name is stable for the label: if the supervisor is SIGKILLed, an orphaned
# systemd service remains visible and reserves its recorded slot until stopped.
DIGEST_FILE="${DIGEST_DIR}/${SESSION_LABEL}.digest"
RUNNER_UNIT="atools-runner-${SESSION_LABEL}"
exec 9>"${LOCK_DIR}/${SESSION_LABEL}.lock"
flock -n 9 || { echo "duplicate active session (73): ${SESSION_LABEL}" >&2; exit 73; }
if systemctl is-active --quiet "${RUNNER_UNIT}.service" 2>/dev/null; then
  echo "Runner service for ${SESSION_LABEL} is still active; refusing a duplicate dispatch (73)." >&2
  exit 73
fi

# Discover occupied slots from live transient Runner units, including units
# whose parent wrapper died and therefore released its flock descriptor.
declare -A ACTIVE_SLOT=()
ACTIVE_RUNNERS=0
while read -r unit _; do
  [[ "$unit" == atools-runner-*.service ]] || continue
  env_props="$(systemctl show -p Environment --value "$unit" 2>/dev/null || true)"
  if [[ "$env_props" =~ (^|[[:space:]])ATOOLS_SLOT_ID=([1-3])($|[[:space:]]) ]]; then
    slot_id="${BASH_REMATCH[2]}"
    ACTIVE_SLOT[$slot_id]=1
    ACTIVE_RUNNERS=$((ACTIVE_RUNNERS+1))
  else
    echo "Active Runner unit has no valid slot metadata: ${unit}; failing closed (75)." >&2
    exit 75
  fi
done < <(systemctl list-units --type=service --state=active,activating,deactivating,reloading --no-legend 'atools-runner-*.service' 2>/dev/null || true)
(( ACTIVE_RUNNERS < MAX_CONCURRENT_PODS )) || { echo "pod concurrency limit reached by active services (75)" >&2; exit 75; }
NEW_CAPACITY=$((MAX_CONCURRENT_PODS-ACTIVE_RUNNERS))
SLOT=""; CANDIDATES=0
for n in 1 2 3; do
  [[ "${ACTIVE_SLOT[$n]:-0}" == 1 ]] && continue
  CANDIDATES=$((CANDIDATES+1))
  (( CANDIDATES <= NEW_CAPACITY )) || break
  fd=$((9+n)); eval "exec ${fd}>\"${LOCK_DIR}/pod_slot_${n}.lock\""
  if flock -n "$fd"; then SLOT="$n"; break; fi
done
[[ -n "$SLOT" ]] || { echo "pod concurrency limit reached (75)" >&2; exit 75; }
rm -f "$DIGEST_FILE" "${DIGEST_FILE}".*.tmp
POD_GID="$(id -g atools_worker)"
POD_DIR="${PODS_ROOT}/${SESSION_LABEL}"
[[ ! -L "$POD_DIR" ]] || { echo "pod path symlink rejected" >&2; exit 78; }
mkdir -p "$POD_DIR"; chown root:root "$POD_DIR"; chmod 0711 "$POD_DIR"
POD_HOME="${POD_DIR}/home"; POD_CONFIG_HOME="${POD_HOME}/.config"; POD_CONFIG_DIR="${POD_CONFIG_HOME}/goose"
POD_WORKSPACE="${POD_DIR}/workspace"; POD_VERIFY_WORKSPACE="${POD_DIR}/verify-workspace"
POD_STATE="${POD_HOME}/.local/share/goose"
POD_CACHE="${POD_HOME}/.cache/goose"; POD_XDG_STATE="${POD_HOME}/.local/state/goose"
POD_RUNTIME="${POD_DIR}/runtime"; POD_RUNTIME_BIN="${POD_RUNTIME}/bin"; POD_TMP="${POD_RUNTIME}/tmp"
POD_META="${POD_DIR}/meta"
mkdir -p "$POD_HOME" "$POD_CONFIG_HOME" "$POD_CONFIG_DIR" "${POD_HOME}/.local" "${POD_HOME}/.local/share" \
  "$POD_STATE/sessions" "${POD_HOME}/.cache" "$POD_CACHE" "${POD_HOME}/.local/state" "$POD_XDG_STATE" \
  "$POD_WORKSPACE" "$POD_VERIFY_WORKSPACE" "$POD_RUNTIME_BIN" "$POD_TMP" "$POD_META"
chown root:root "$POD_META"; chmod 0700 "$POD_META"

# Reclaim a prior ephemeral account left behind by SIGKILL/reboot. The stable
# Runner unit and per-label flock have already established that this pod is not
# active. Only names created by this wrapper are accepted from the marker.
WORKER_MARKER="${POD_META}/worker_user"
[[ ! -L "$WORKER_MARKER" ]] || { echo "worker identity marker symlink rejected" >&2; exit 78; }
if [[ -f "$WORKER_MARKER" ]]; then
  IFS= read -r PREVIOUS_POD_USER < "$WORKER_MARKER" || true
  if [[ -n "${PREVIOUS_POD_USER:-}" ]]; then
    [[ "$PREVIOUS_POD_USER" =~ ^atools_job_[a-f0-9]{12}$ ]] || { echo "invalid previous worker identity marker" >&2; exit 78; }
    if id "$PREVIOUS_POD_USER" >/dev/null 2>&1; then
      # SIGKILL can bypass EXIT cleanup. Re-own this pod's persistent data to
      # root before deleting its old UID; useradd may then safely recycle it.
      python3 - "$POD_WORKSPACE" "$POD_VERIFY_WORKSPACE" "$POD_STATE" "$POD_CACHE" "$POD_XDG_STATE" "$POD_TMP" <<'STALE_RECLAIM'
import os,pathlib,stat,sys
for raw in sys.argv[1:]:
    root=pathlib.Path(raw)
    if not root.exists(): continue
    for base,dirs,files in os.walk(root,topdown=True,followlinks=False):
        bp=pathlib.Path(base)
        for n in list(dirs):
            q=bp/n
            if q.is_symlink(): q.unlink(); dirs.remove(n); continue
            if not stat.S_ISDIR(os.lstat(q).st_mode): raise SystemExit(f"unsafe stale directory: {q}")
            os.chown(q,0,0,follow_symlinks=False); os.chmod(q,0o700)
        for n in files:
            q=bp/n
            if q.is_symlink(): q.unlink(); continue
            st=os.lstat(q)
            if not stat.S_ISREG(st.st_mode): raise SystemExit(f"unsafe stale file: {q}")
            os.chown(q,0,0,follow_symlinks=False); os.chmod(q,0o700 if st.st_mode & 0o111 else 0o600)
        os.chown(bp,0,0,follow_symlinks=False); os.chmod(bp,0o700)
STALE_RECLAIM
      userdel "$PREVIOUS_POD_USER" || { echo "could not reclaim stale worker identity" >&2; exit 78; }
    fi
  fi
fi

# A unique transient UID per Runner invocation prevents a later pod that reuses
# the same semaphore slot from reading an earlier pod's persistent state.
POD_USER="atools_job_$(printf '%s:%s' "$SESSION_LABEL" "$$" | sha256sum | cut -c1-12)"
if getent passwd "$POD_USER" >/dev/null 2>&1; then
  echo "transient worker identity collision: ${POD_USER}" >&2; exit 78
fi
useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin --gid atools_worker --comment "Ephemeral Pacer Runner ${SESSION_LABEL}" "$POD_USER"
POD_USER_CREATED=1
trap 'userdel "${POD_USER}" >/dev/null 2>&1 || true' EXIT
POD_UID="$(id -u "$POD_USER")"
printf '%s\n' "$POD_USER" > "${WORKER_MARKER}.tmp.$$"
chown root:root "${WORKER_MARKER}.tmp.$$"; chmod 0600 "${WORKER_MARKER}.tmp.$$"
mv -f "${WORKER_MARKER}.tmp.$$" "$WORKER_MARKER"
POD_CLEANED=0
cleanup_pod_identity() {
  (( POD_CLEANED == 0 )) || return 0
  POD_CLEANED=1
  if ! python3 - "$POD_WORKSPACE" "$POD_VERIFY_WORKSPACE" "$POD_STATE" "$POD_CACHE" "$POD_XDG_STATE" "$POD_TMP" <<'POD_RECLAIM'
import os,pathlib,stat,sys
for raw in sys.argv[1:]:
    root=pathlib.Path(raw)
    if not root.exists(): continue
    for base,dirs,files in os.walk(root,topdown=True,followlinks=False):
        bp=pathlib.Path(base)
        for n in list(dirs):
            q=bp/n
            if q.is_symlink(): q.unlink(); dirs.remove(n); continue
            if not stat.S_ISDIR(os.lstat(q).st_mode): raise SystemExit(f"unsafe pod directory: {q}")
            os.chown(q,0,0,follow_symlinks=False); os.chmod(q,0o700)
        for n in files:
            q=bp/n
            if q.is_symlink(): q.unlink(); continue
            st=os.lstat(q)
            if not stat.S_ISREG(st.st_mode): raise SystemExit(f"unsafe pod file: {q}")
            os.chown(q,0,0,follow_symlinks=False); os.chmod(q,0o700 if st.st_mode & 0o111 else 0o600)
        os.chown(bp,0,0,follow_symlinks=False); os.chmod(bp,0o700)
POD_RECLAIM
  then
    echo "WARNING: pod data could not be reclaimed; retaining ephemeral account to prevent UID reuse." >&2
    return 1
  fi
  if [[ "${POD_USER_CREATED:-0}" == 1 ]]; then userdel "$POD_USER" >/dev/null 2>&1 || true; fi
}
cleanup_wrapper_resources() {
  local rc=$?
  trap - EXIT
  local unit
  for unit in "${RUNNER_UNIT:-}" "${VERIFY_UNIT:-}" "${RETRIEVER_UNIT:-}"; do
    [[ -n "$unit" ]] || continue
    if systemctl is-active --quiet "${unit}.service" 2>/dev/null; then
      timeout 5s systemctl stop "${unit}.service" >/dev/null 2>&1 || true
      systemctl kill --signal=SIGKILL "${unit}.service" >/dev/null 2>&1 || true
    fi
  done
  cleanup_pod_identity || true
  rm -f "${CRED_FILE:-}" || true
  exit "$rc"
}
trap cleanup_wrapper_resources EXIT
chown root:root "$POD_HOME" "$POD_CONFIG_HOME" "$POD_CONFIG_DIR" "${POD_HOME}/.local" "${POD_HOME}/.local/share" \
  "${POD_HOME}/.cache" "${POD_HOME}/.local/state" "$POD_RUNTIME" "$POD_RUNTIME_BIN" "$POD_META" "$POD_VERIFY_WORKSPACE"
chmod 0711 "$POD_HOME" "${POD_HOME}/.local" "${POD_HOME}/.local/share" "${POD_HOME}/.cache" "${POD_HOME}/.local/state" "$POD_RUNTIME"
chmod 0555 "$POD_CONFIG_HOME" "$POD_CONFIG_DIR" "$POD_RUNTIME_BIN"
chmod 0700 "$POD_META" "$POD_VERIFY_WORKSPACE"

# Each invocation receives a distinct short-lived UID, not merely a reusable
# slot UID. This prevents a later pod from reading prior pod state after resume.
python3 - "$POD_STATE" "$POD_CACHE" "$POD_XDG_STATE" "$POD_TMP" "$POD_UID" "$POD_GID" "$POD_WORKSPACE" <<'PY'
import os,pathlib,stat,sys
paths=[pathlib.Path(x) for x in sys.argv[1:5]]+[pathlib.Path(sys.argv[7])]
uid,gid=int(sys.argv[5]),int(sys.argv[6])
for root in paths:
    root.mkdir(parents=True,exist_ok=True)
    for base,dirs,files in os.walk(root,topdown=True,followlinks=False):
        bp=pathlib.Path(base); os.chown(bp,uid,gid,follow_symlinks=False); os.chmod(bp,0o700)
        for n in dirs:
            q=bp/n
            if q.is_symlink() or not stat.S_ISDIR(os.lstat(q).st_mode): raise SystemExit(f"unsafe pod dir: {q}")
            os.chown(q,uid,gid,follow_symlinks=False); os.chmod(q,0o700)
        for n in files:
            q=bp/n; st=os.lstat(q)
            if q.is_symlink() or not stat.S_ISREG(st.st_mode): raise SystemExit(f"unsafe pod file: {q}")
            os.chown(q,uid,gid,follow_symlinks=False); os.chmod(q,0o700 if st.st_mode & 0o111 else 0o600)
PY

cat > "${POD_CONFIG_DIR}/config.yaml" <<CFG
GOOSE_AUTO_COMPACT_THRESHOLD: 0.50
GOOSE_CONTEXT_STRATEGY: summarize
GOOSE_MAX_TOKENS: 4096
GOOSE_CLI_SHOW_COST: true
GOOSE_TELEMETRY_ENABLED: false
telemetry: false
active_provider: google
providers:
  google:
    enabled: true
    model: ${MODEL}
    configured: true
extensions:
  developer:
    enabled: true
    type: platform
    name: developer
    description: Write and edit files and execute shell commands
    display_name: Developer
    bundled: true
  analyze:
    enabled: true
    type: platform
    name: analyze
    description: Analyze code structure
    display_name: Analyze
    bundled: true
CFG
chown root:root "${POD_CONFIG_DIR}/config.yaml"; chmod 0444 "${POD_CONFIG_DIR}/config.yaml"
cat > "${POD_RUNTIME_BIN}/arouter" <<'SHIM'
#!/usr/bin/env bash
echo "Nested arouter dispatch denied by Runner policy (77)." >&2
exit 77
SHIM
cat > "${POD_RUNTIME_BIN}/goose" <<'SHIM'
#!/usr/bin/env bash
if [[ "${ATOOLS_GOOSE_INNER:-0}" == "1" && -x "${ATOOLS_REAL_GOOSE_MOUNT:-/usr/local/libexec/atools/goose.real}" ]]; then
  unset ATOOLS_GOOSE_INNER
  exec "${ATOOLS_REAL_GOOSE_MOUNT:-/usr/local/libexec/atools/goose.real}" "$@"
fi
echo "Recursive Goose CLI invocation denied by Runner policy (77)." >&2
exit 77
SHIM
chown root:root "${POD_RUNTIME_BIN}/arouter" "${POD_RUNTIME_BIN}/goose"
chmod 0555 "${POD_RUNTIME_BIN}/arouter" "${POD_RUNTIME_BIN}/goose"

# Read only the API credential needed by Goose; never source .env and never
# print the key. systemd LoadCredential copies it into the service credential
# directory. SECURITY LIMITATION: Goose and any same-UID extension/subprocess
# that inherits its environment can read this provider key. If the model/tool
# threat model includes credential exfiltration, use a restricted API broker;
# LoadCredential protects host storage, not the key from the Goose process.
if [[ "${ATOOLS_TEST_MODE:-0}" == 1 ]]; then
  # Deterministic mock lanes must never read or receive the host's real key.
  API_KEY="${ATOOLS_TEST_API_KEY:-test-placeholder-only}"
else
  API_KEY="${GOOGLE_API_KEY:-${GEMINI_API_KEY:-}}"
  if [[ -z "$API_KEY" && -f /root/.env ]]; then
    API_KEY="$(python3 - /root/.env <<'PY'
import sys
for raw in open(sys.argv[1],encoding="utf-8",errors="replace"):
    s=raw.strip(); s=s[7:].lstrip() if s.startswith("export ") else s
    if "=" not in s: continue
    k,v=s.split("=",1)
    if k.strip() in ("GOOGLE_API_KEY","GEMINI_API_KEY"):
        v=v.strip()
        if len(v)>=2 and v[0]==v[-1] and v[0] in "\\\"'": v=v[1:-1]
        print(v); break
PY
)"
  fi
fi
if [[ -z "$API_KEY" ]]; then
  printf '%s\n' 'STATUS: BLOCKED' 'FILES_TOUCHED: none' 'VERIFICATION: missing GOOGLE_API_KEY/GEMINI_API_KEY' \
    'KEY_INSIGHT_OR_BLOCKER: Trusted supervisor has no provider credential.' \
    'NEXT_FOR_L1: Configure GOOGLE_API_KEY or GEMINI_API_KEY in the supervisor environment or /root/.env.' \
    '# RUNNER_EXIT_CODE: 78' '# VERIFIER_EXIT_CODE: NOT_RUN' '# DIGEST_SOURCE: GATE_ERROR_CREDENTIAL' '# TRUST_BOUNDARY: HOST_SUPERVISOR_ONLY' > "$DIGEST_FILE"
  chmod 0600 "$DIGEST_FILE"; exit 78
fi
CRED_DIR=/run/atools-v4/credentials
install -d -o root -g root -m 0700 "$CRED_DIR"
CRED_FILE="${CRED_DIR}/${SESSION_LABEL}_$$.cred"
printf '%s' "$API_KEY" > "$CRED_FILE"; chown root:root "$CRED_FILE"; chmod 0600 "$CRED_FILE"
unset API_KEY GOOGLE_API_KEY GEMINI_API_KEY || true
trap cleanup_wrapper_resources EXIT

MAX_TURNS="${ATOOLS_MAX_TURNS:-25}"
exec goose run --provider google --model "$MODEL" --max-turns "$MAX_TURNS" --text "$PROMPT"
