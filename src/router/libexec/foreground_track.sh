#!/usr/bin/env bash
# Foreground Mode 2 session tracking, query/log metadata, and engine log tee.
# Sourced by bin/arouter. Keep this file free of `exit` so the caller owns lifecycle.

FG_TRACK="${FG_TRACK:-0}"
FG_SESSION_DIR="${FG_SESSION_DIR:-}"
FG_SESSION_ID="${FG_SESSION_ID:-}"

_should_track_foreground() {
    if [[ -n "${SESSION_LABEL:-}" || -n "${ATOOLS_SESSION_DIR:-}" || "${ATOOLS_TRACK_FOREGROUND:-0}" == "1" ]]; then
        return 0
    fi
    if [[ "${SINGLE_SHOT:-0}" == "1" || "${ATOOLS_SINGLE_SHOT:-0}" == "1" ]]; then
        return 1
    fi
    if [[ "${ATOOLS_TEST_MODE:-0}" == "1" ]]; then
        return 1
    fi
    return 0
}

_foreground_session_dir() {
    if [[ -n "${ATOOLS_SESSION_DIR:-}" ]]; then
        printf '%s\n' "$ATOOLS_SESSION_DIR"
    else
        printf '%s\n' "${HOME:-/tmp}/.atools/arouter/sessions"
    fi
}

_foreground_query_summary() {
    local q=""
    if [[ -n "${INSTRUCTIONS_FILE:-}" && -r "${INSTRUCTIONS_FILE}" ]]; then
        q="$(awk 'NF { sub(/^#+[[:space:]]*/, ""); print; exit }' "$INSTRUCTIONS_FILE" 2>/dev/null || true)"
    fi
    if [[ -z "$q" ]]; then
        q="${PROMPT_ARGS[*]:-}"
    fi
    q="${q//$'\n'/ }"
    q="${q#"${q%%[![:space:]]*}"}"
    q="${q%"${q##*[![:space:]]}"}"
    if (( ${#q} > 300 )); then
        q="${q:0:297}..."
    fi
    printf '%s\n' "$q"
}

_should_tee_foreground_log() {
    [[ "${FG_TRACK:-0}" == "1" ]] || return 1
    [[ "${ATOOLS_TEST_MODE:-0}" == "1" ]] && return 1
    [[ "${ATOOLS_FOREGROUND_NO_TEE:-0}" == "1" ]] && return 1
    [[ -n "${FG_SESSION_DIR:-}" && -n "${FG_SESSION_ID:-}" ]] || return 1
    return 0
}

write_foreground_session_record() {
    FG_TRACK=0
    if ! _should_track_foreground; then
        return 0
    fi
    FG_TRACK=1
    FG_SESSION_DIR="$(_foreground_session_dir)"
    if [[ -n "${SESSION_LABEL:-}" ]]; then
        FG_SESSION_ID="$SESSION_LABEL"
    else
        FG_SESSION_ID="fg-${ENGINE:-arun}-$(date -u +%Y%m%dT%H%M%SZ)-$$"
        SESSION_LABEL="$FG_SESSION_ID"
    fi
    mkdir -p "$FG_SESSION_DIR" || return 1
    local query log_file
    query="$(_foreground_query_summary)"
    log_file="$FG_SESSION_DIR/${FG_SESSION_ID}.log"
    python3 - "$FG_SESSION_DIR" "$FG_SESSION_ID" "$ENGINE" "$MODEL" "$TARGET" "$$" "$query" "$log_file" <<'PY'
import json, os, pwd, sys, tempfile, datetime
dest_dir, sid, engine, model, tier, pid, query, log_file = sys.argv[1:9]
path = os.path.join(dest_dir, sid + ".json")
payload = {}
if os.path.isfile(path):
    try:
        with open(path, encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            payload.update(loaded)
    except Exception:
        pass
try:
    owner_user = pwd.getpwuid(os.geteuid()).pw_name
except KeyError:
    owner_user = str(os.geteuid())
payload.update({
    "id": payload.get("id") or sid,
    "name": payload.get("name") or sid,
    "label": sid,
    "session": sid,
    "pid": int(pid),
    "owner_uid": os.geteuid(),
    "owner_user": owner_user,
    "mode": "foreground",
    "engine": engine,
    "resolved_engine": engine,
    "model": model,
    "resolved_model": model,
    "tier": tier,
    "cwd": os.getcwd(),
    "query": query,
    "prompt": payload.get("prompt") or query,
    "log_file": log_file,
    "started_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
})
env_role = (os.environ.get("ATOOLS_ROLE") or "").strip()
if env_role:
    payload["role"] = env_role
env_cls = (os.environ.get("ATOOLS_EXECUTION_CLASS") or "").strip()
if env_cls:
    payload.setdefault("execution_class", env_cls)
fd, tmp = tempfile.mkstemp(prefix=sid + ".", suffix=".tmp", dir=dest_dir)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
finally:
    if os.path.exists(tmp):
        os.unlink(tmp)
PY
}

write_foreground_d61_audit() {
    [[ -n "${SESSION_LABEL:-}" && -n "${ATOOLS_SESSION_DIR:-}" ]] || return 0
    if _use_rust_arouter; then
        "$(_rust_arouter_bin)" write-session-meta --session-name "$SESSION_LABEL" --tier "$TARGET" --model "$MODEL" --engine "$ENGINE"
        return $?
    fi
    python3 -m router.cli write-session-meta --session-name "$SESSION_LABEL" --tier "$TARGET" --model "$MODEL" --engine "$ENGINE"
}

write_flat_session_exit() {
    local ec="$1"
    local dest_dir="${FG_SESSION_DIR:-${ATOOLS_SESSION_DIR:-}}"
    local sid="${FG_SESSION_ID:-${SESSION_LABEL:-}}"
    if [[ "${FG_TRACK:-0}" != "1" ]]; then
        [[ -n "${SESSION_LABEL:-}" && -n "${ATOOLS_SESSION_DIR:-}" ]] || return 0
        dest_dir="$ATOOLS_SESSION_DIR"
        sid="$SESSION_LABEL"
    fi
    [[ -n "$dest_dir" && -n "$sid" ]] || return 0
    local dest="$dest_dir/${sid}.exit"
    local tmp="${dest}.tmp"
    printf '%s\n' "$ec" > "$tmp" && mv -f "$tmp" "$dest"
}

_run_foreground_engine() {
    local ec=0
    local log=""
    if _should_tee_foreground_log; then
        log="$FG_SESSION_DIR/${FG_SESSION_ID}.log"
        mkdir -p "$FG_SESSION_DIR" || true
        : >> "$log" || true
    fi
    set +e
    if [[ -n "$log" ]]; then
        if [[ "$WATCHDOG_TIMEOUT" != "0" && "$WATCHDOG_TIMEOUT" != "off" && -x /usr/bin/timeout ]]; then
            if _sandbox_requested; then
                "${SANDBOX_ARGV[@]}" /usr/bin/timeout --foreground -k "$KILL_GRACE" "$WATCHDOG_TIMEOUT" "$@" 2>&1 | tee -a "$log"
            else
                /usr/bin/timeout --foreground -k "$KILL_GRACE" "$WATCHDOG_TIMEOUT" "$@" 2>&1 | tee -a "$log"
            fi
        else
            if _sandbox_requested; then
                "${SANDBOX_ARGV[@]}" "$@" 2>&1 | tee -a "$log"
            else
                "$@" 2>&1 | tee -a "$log"
            fi
        fi
        ec=${PIPESTATUS[0]}
    else
        if [[ "$WATCHDOG_TIMEOUT" != "0" && "$WATCHDOG_TIMEOUT" != "off" && -x /usr/bin/timeout ]]; then
            if _sandbox_requested; then
                "${SANDBOX_ARGV[@]}" /usr/bin/timeout --foreground -k "$KILL_GRACE" "$WATCHDOG_TIMEOUT" "$@"
            else
                /usr/bin/timeout --foreground -k "$KILL_GRACE" "$WATCHDOG_TIMEOUT" "$@"
            fi
        else
            if _sandbox_requested; then
                "${SANDBOX_ARGV[@]}" "$@"
            else
                "$@"
            fi
        fi
        ec=$?
    fi
    set -e
    return "$ec"
}
