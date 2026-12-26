#!/usr/bin/env bash
# Transient systemd-run sandbox service helpers (sourced by engines/goose.sh)
# shellcheck shell=bash

watchdog_to_runtime_max_sec() {
  local raw="${WATCHDOG_TIMEOUT:-${ATOOLS_TIMEOUT:-}}"
  raw="${raw,,}"
  raw="${raw// /}"
  if [[ -z "$raw" || "$raw" == "off" || "$raw" == "0" || "$raw" == "0s" || "$raw" == "0m" || "$raw" == "0h" ]]; then
    printf '%s' 1800
    return
  fi
  if [[ "$raw" =~ ^([0-9]+)(\.[0-9]+)?s$ ]]; then printf '%s' "${BASH_REMATCH[1]}"; return; fi
  if [[ "$raw" =~ ^([0-9]+)m$ ]]; then printf '%s' $((10#${BASH_REMATCH[1]} * 60)); return; fi
  if [[ "$raw" =~ ^([0-9]+)h$ ]]; then printf '%s' $((10#${BASH_REMATCH[1]} * 3600)); return; fi
  if [[ "$raw" =~ ^([0-9]+)d$ ]]; then printf '%s' $((10#${BASH_REMATCH[1]} * 86400)); return; fi
  if [[ "$raw" =~ ^[0-9]+$ ]]; then printf '%s' $((10#$raw * 60)); return; fi
  printf '%s' 1800
}

service_base_props() {
  local uid="$1" gid="$2" workdir="$3" rw_paths="$4" extra_inaccessible="${5:-}"
  local runtime_max
  runtime_max="$(watchdog_to_runtime_max_sec)"
  local -a inaccessible_paths=()
  local candidate
  for candidate in /etc/shadow /etc/gshadow /run/dbus/system_bus_socket /run/systemd/private /run/docker.sock /var/run/docker.sock; do
    [[ -e "$candidate" || -L "$candidate" ]] && inaccessible_paths+=("$candidate")
  done
  [[ -n "${AROUTER_BIN:-}" && "$AROUTER_BIN" != /root/* && "$AROUTER_BIN" != /home/* && ( -e "$AROUTER_BIN" || -L "$AROUTER_BIN" ) ]] && inaccessible_paths+=("$AROUTER_BIN")
  [[ -n "${AROUTER_REAL:-}" && "$AROUTER_REAL" != "${AROUTER_BIN:-}" && "$AROUTER_REAL" != /root/* && "$AROUTER_REAL" != /home/* && ( -e "$AROUTER_REAL" || -L "$AROUTER_REAL" ) ]] && inaccessible_paths+=("$AROUTER_REAL")
  if [[ -n "$extra_inaccessible" ]]; then
    local -a extras=(); read -r -a extras <<< "$extra_inaccessible"
    for candidate in "${extras[@]}"; do [[ -e "$candidate" || -L "$candidate" ]] && inaccessible_paths+=("$candidate"); done
  fi
  local inaccessible="${inaccessible_paths[*]}"
  SERVICE_PROPS=(
    -p "User=${uid}" -p "Group=${gid}" -p "SupplementaryGroups=" -p "WorkingDirectory=${workdir}"
    -p ProtectSystem=strict -p ProtectHome=yes -p PrivateTmp=yes -p PrivateDevices=yes -p PrivateIPC=yes
    -p NoNewPrivileges=yes -p CapabilityBoundingSet= -p AmbientCapabilities=
    -p ProtectKernelTunables=yes -p ProtectKernelModules=yes -p ProtectControlGroups=yes
    -p ProtectKernelLogs=yes -p ProtectClock=yes -p ProtectHostname=yes
    -p LockPersonality=yes -p RestrictSUIDSGID=yes -p RestrictNamespaces=yes
    -p RestrictRealtime=yes -p SystemCallArchitectures=native
    -p "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6"
    # Hide other users' process details without removing /proc system metadata
    # some CLI/runtime libraries expect to read.
    -p ProtectProc=invisible
    -p KillMode=control-group -p TimeoutStopSec=3s -p SendSIGKILL=yes -p "RuntimeMaxSec=${runtime_max}"
    -p TasksMax=128 -p MemoryMax=2G -p UMask=0077
    -p "ReadWritePaths=${rw_paths}" -p "InaccessiblePaths=${inaccessible}"
  )
}

run_sandbox_preflight() {
  if [[ "${ATOOLS_IN_SANDBOX_UNIT:-0}" == "1" ]]; then
    return 0
  fi
  service_base_props "$POD_USER" atools_worker "$POD_WORKSPACE" \
    "$POD_WORKSPACE $POD_STATE $POD_CACHE $POD_XDG_STATE $POD_TMP"
  local -a LIBEXEC_CRED_BIND=()
  if [[ "${LIBEXEC}/credential_exec.sh" != "/usr/local/libexec/atools/credential_exec.sh" ]]; then
    LIBEXEC_CRED_BIND=(-p "BindReadOnlyPaths=${LIBEXEC}/credential_exec.sh:/usr/local/libexec/atools/credential_exec.sh")
  fi
  SERVICE_PROPS+=( -p "LoadCredential=google_api_key:${CRED_FILE}" "${LIBEXEC_CRED_BIND[@]}" )
  local unit="atools-preflight-${SESSION_LABEL}-$$" rc=0
  if env -u GOOGLE_API_KEY -u GEMINI_API_KEY -u NVIDIA_API_KEY -u "$CRED_ENV_KEY" systemd-run --unit="$unit" --wait --pipe --collect \
    "${SERVICE_PROPS[@]}" --setenv="HOME=${POD_HOME}" --setenv="TMPDIR=${POD_TMP}" -- \
    /bin/bash -c 'test -x "$1" && test -r "$CREDENTIALS_DIRECTORY/google_api_key" && test "$(id -u)" = "$2" && test "$(awk "/^CapEff:/{print \$2}" /proc/self/status)" = 0000000000000000' _ "$GOOSE_BIN" "$POD_UID" >/dev/null; then
    return 0
  else
    rc=$?
    echo "SANDBOX_PREFLIGHT_FAILED unit=${unit} rc=${rc} goose=${GOOSE_BIN} uid=${POD_UID}" >&2
    if command -v journalctl >/dev/null 2>&1; then
      journalctl -u "${unit}.service" --no-pager -n 30 >&2 || true
    fi
    return "$rc"
  fi
}

run_runner_service() {
  if [[ "${ATOOLS_IN_SANDBOX_UNIT:-0}" == "1" ]]; then
    "$GOOSE_BIN" run "${SESS_ARGS[@]}" "${SYS_FLAGS[@]}" \
      --provider "$GOOSE_WIRE_PROVIDER" --model "$MODEL" "${MAX_TURNS_FLAGS[@]}" --max-tool-repetitions 3 --text "$PROMPT"
    return $?
  fi
  local -a LIBEXEC_CRED_BIND=()
  if [[ "${LIBEXEC}/credential_exec.sh" != "/usr/local/libexec/atools/credential_exec.sh" ]]; then
    LIBEXEC_CRED_BIND=(-p "BindReadOnlyPaths=${LIBEXEC}/credential_exec.sh:/usr/local/libexec/atools/credential_exec.sh")
  fi
  service_base_props "$POD_USER" atools_worker "$POD_WORKSPACE" \
    "$POD_WORKSPACE $POD_STATE $POD_CACHE $POD_XDG_STATE $POD_TMP"
  SERVICE_PROPS+=(
    -p "LoadCredential=google_api_key:${CRED_FILE}"
    "${LIBEXEC_CRED_BIND[@]}"
    -p "BindReadOnlyPaths=${GOOSE_BIN}:/usr/local/libexec/atools/goose.real"
    -p "BindReadOnlyPaths=${POD_RUNTIME_BIN}/goose:${GOOSE_BIN}"
  )
  local pod_path="${POD_RUNTIME_BIN}:/usr/local/bin:/usr/bin:/bin"
  env -u GOOGLE_API_KEY -u GEMINI_API_KEY -u NVIDIA_API_KEY -u "$CRED_ENV_KEY" systemd-run --unit="$RUNNER_UNIT" --wait --pipe --collect --quiet \
    "${SERVICE_PROPS[@]}" \
    --setenv="HOME=${POD_HOME}" --setenv="XDG_CONFIG_HOME=${POD_CONFIG_HOME}" \
    --setenv="XDG_DATA_HOME=${POD_HOME}/.local/share" --setenv="XDG_CACHE_HOME=${POD_HOME}/.cache" \
    --setenv="XDG_STATE_HOME=${POD_HOME}/.local/state" --setenv="TMPDIR=${POD_TMP}" \
    --setenv="PATH=${pod_path}" --setenv="GOOSE_PROVIDER=${GOOSE_WIRE_PROVIDER}" --setenv="ATOOLS_CRED_ENV_KEY=${CRED_ENV_KEY}" --setenv="GOOSE_MODEL=${MODEL}" \
    --setenv="GOOSE_DISABLE_KEYRING=1" --setenv="GOOSE_TELEMETRY=false" --setenv="GOOSE_TELEMETRY_ENABLED=false" \
    --setenv="GOOSE_AUTO_COMPACT_THRESHOLD=${EFFECTIVE_COMPACT_THRESHOLD}" \
    --setenv="GOOSE_CONTEXT_STRATEGY=${GOOSE_CONTEXT_STRATEGY:-summarize}" \
    --setenv="GOOSE_MAX_TOKENS=${GOOSE_MAX_TOKENS:-65536}" --setenv="ATOOLS_SUBWORKER_ACTIVE=1" \
    --setenv="ATOOLS_PROGRESS_MODE=silent" \
    ${ATOOLS_THINKING:+--setenv="ATOOLS_THINKING=${ATOOLS_THINKING}"} ${GOOSE_THINKING_EFFORT:+--setenv="GOOSE_THINKING_EFFORT=${GOOSE_THINKING_EFFORT}"} ${GOOGLE_HOST:+--setenv="GOOGLE_HOST=${GOOGLE_HOST}"} \
    --setenv="ATOOLS_NOTIFY_DISABLE=1" --setenv="ATOOLS_SESSION_LABEL=${SESSION_LABEL}" --setenv="ATOOLS_SESSION_NAME=${SESSION_LABEL}" \
    --setenv="ATOOLS_SLOT_ID=${SLOT}" --setenv="ATOOLS_POD_CONFIG=${POD_CONFIG_DIR}/config.yaml" -- \
    /usr/local/libexec/atools/credential_exec.sh -- "$GOOSE_BIN" run "${SESS_ARGS[@]}" "${SYS_FLAGS[@]}" \
    --provider "$GOOSE_WIRE_PROVIDER" --model "$MODEL" "${MAX_TURNS_FLAGS[@]}" --max-tool-repetitions 3 --text "$PROMPT"
}

run_verify_service() {
  if [[ "${ATOOLS_IN_SANDBOX_UNIT:-0}" == "1" ]]; then
    /bin/bash --noprofile --norc -euo pipefail -c "$VERIFY_CMD"
    return $?
  fi
  service_base_props "$POD_USER" atools_worker "$POD_VERIFY_WORKSPACE" "$POD_VERIFY_WORKSPACE $POD_TMP"
  SERVICE_PROPS+=( -p PrivateNetwork=yes -p "RestrictAddressFamilies=AF_UNIX" )
  env -u GOOGLE_API_KEY -u GEMINI_API_KEY -u NVIDIA_API_KEY -u "$CRED_ENV_KEY" systemd-run --unit="$VERIFY_UNIT" --wait --pipe --collect --quiet \
    "${SERVICE_PROPS[@]}" --setenv="HOME=${POD_HOME}" --setenv="TMPDIR=${POD_TMP}" \
    --setenv="PATH=/usr/local/bin:/usr/bin:/bin" --setenv="ATOOLS_SUBWORKER_ACTIVE=1" -- \
    /bin/bash --noprofile --norc -euo pipefail -c "$VERIFY_CMD"
}

run_retriever_service() {
  local system_prompt="$1" input="$2" ret_user ret_uid gid ret_dir ret_home ret_cfg ret_state ret_cache ret_tmp ret_out="" ret_rc=0
  if [[ -z "${system_prompt//[[:space:]]/}" ]]; then
    echo "trusted Retriever recipe is missing or empty; refusing an unprompted Retriever invocation" >&2
    return 78
  fi
  ret_user="atools_ret_$(printf '%s:%s' "$SESSION_LABEL" "$$" | sha256sum | cut -c1-12)"
  if getent passwd "$ret_user" >/dev/null 2>&1; then
    echo "transient Retriever identity collision" >&2; return 78
  fi
  useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin --gid atools_worker     --comment "Ephemeral Pacer Retriever ${SESSION_LABEL}" "$ret_user"
  ret_uid="$(id -u "$ret_user")"; gid="$POD_GID"
  ret_dir="${RETRIEVER_ROOT}/${SESSION_LABEL}_$$"
  ret_home="${ret_dir}/home"; ret_cfg="${ret_home}/.config/goose"; ret_state="${ret_home}/.local/share/goose"
  ret_cache="${ret_home}/.cache"; ret_tmp="${ret_dir}/tmp"
  if ! mkdir -p "$ret_cfg" "$ret_state" "$ret_cache" "$ret_tmp"; then
    userdel "$ret_user" >/dev/null 2>&1 || true; return 78
  fi
  chown root:root "$ret_dir" "$ret_home" "${ret_home}/.config" "$ret_cfg" "${ret_home}/.local" "${ret_home}/.local/share"
  chmod 0711 "$ret_dir" "$ret_home" "${ret_home}/.local" "${ret_home}/.local/share"
  chmod 0555 "${ret_home}/.config" "$ret_cfg"
  chown "$ret_uid:$gid" "$ret_state" "$ret_cache" "$ret_tmp"; chmod 0700 "$ret_state" "$ret_cache" "$ret_tmp"
  cat > "${ret_cfg}/config.yaml" <<CFG
active_provider: ${GOOSE_WIRE_PROVIDER}
providers:
  ${GOOSE_WIRE_PROVIDER}:
    enabled: true
    model: ${MODEL}
    configured: true
extensions: {}
telemetry: false
GOOSE_TELEMETRY_ENABLED: false
CFG
  chown root:root "${ret_cfg}/config.yaml"; chmod 0444 "${ret_cfg}/config.yaml"
  service_base_props "$ret_user" atools_worker "$ret_dir" "$ret_state $ret_cache $ret_tmp" "$POD_DIR $AUTH_LOG_DIR $DIGEST_DIR $LOCK_DIR"
  SERVICE_PROPS+=( -p "LoadCredential=google_api_key:${CRED_FILE}" )
  local -a ret_sys_flags=()
  [[ -n "$system_prompt" ]] && ret_sys_flags+=(--system "$system_prompt")
  if [[ "${ATOOLS_FORCE_RETRIEVER_FAIL:-0}" != 1 ]]; then
    if ret_out="$(timeout 42s env -u GOOGLE_API_KEY -u GEMINI_API_KEY -u NVIDIA_API_KEY -u "$CRED_ENV_KEY" systemd-run --unit="$RETRIEVER_UNIT" --wait --pipe --collect --quiet \
      "${SERVICE_PROPS[@]}" -p RuntimeMaxSec=35s --setenv="HOME=${ret_home}" --setenv="XDG_CONFIG_HOME=${ret_home}/.config" \
      --setenv="XDG_DATA_HOME=${ret_home}/.local/share" --setenv="XDG_CACHE_HOME=${ret_cache}" \
      --setenv="TMPDIR=${ret_tmp}" --setenv="PATH=/usr/local/bin:/usr/bin:/bin" \
      --setenv="GOOSE_PROVIDER=${GOOSE_WIRE_PROVIDER}" --setenv="GOOSE_MODEL=${MODEL}" --setenv="ATOOLS_CRED_ENV_KEY=${CRED_ENV_KEY}" ${GOOGLE_HOST:+--setenv="GOOGLE_HOST=${GOOGLE_HOST}"} \
      --setenv="GOOSE_DISABLE_KEYRING=1" --setenv="GOOSE_TELEMETRY=false" -- \
      /usr/local/libexec/atools/credential_exec.sh -- "$GOOSE_BIN" run --no-session "${ret_sys_flags[@]}" --provider "$GOOSE_WIRE_PROVIDER" --model "$MODEL" --max-turns 1 --text "$input" 2>/dev/null)"; then
      ret_rc=0
    else ret_rc=$?; fi
  else ret_rc=1; fi
  # A timed-out systemd-run client can leave its transient service behind.
  # Stop the cgroup before removing the Retriever's HOME or UID. Use the same
  # canonical unit variable used at creation (RETRIEVER_UNIT).
  if systemctl is-active --quiet "${RETRIEVER_UNIT}.service" 2>/dev/null; then
    timeout 5s systemctl stop "${RETRIEVER_UNIT}.service" >/dev/null 2>&1 || true
    systemctl kill --signal=SIGKILL "${RETRIEVER_UNIT}.service" >/dev/null 2>&1 || true
  fi
  rm -rf "$ret_dir"
  userdel "$ret_user" >/dev/null 2>&1 || true
  printf '%s' "$ret_out"
  return "$ret_rc"
}

# Headless ATOOLS_WORKTREE_MODE=1: goose run in caller git cwd (no TUI, no pod_fs).
run_worktree_headless() {
  local CUR_CWD WT_HOME WT_TMP WT_DATA_HOME WT_SPAWN_EPOCH TEMP_INSTR="" SESSION_UUID WT_EC=0 WT_CRED_FILE=""
  local -a WT_NAME_FLAGS=() WT_RUN=() WT_ENV=() WT_PROPS=() WT_RW=() WT_BIND_RO=()
  CUR_CWD="$(pwd -P)"
  WT_SPAWN_EPOCH="$(date -u +%s)"
  [[ -n "$GOOSE_BIN" && -x "$GOOSE_BIN" ]] || { echo "goose not found" >&2; exit 127; }

  WT_HOME="$(mktemp -d "${TMPDIR:-/tmp}/atools-wt-home-XXXXXX")"
  WT_TMP="${WT_HOME}/tmp"
  mkdir -p "$WT_HOME/.config/goose" "$WT_HOME/.local/share" "$WT_TMP"
  WT_DATA_HOME="$WT_HOME/.local/share"
  if [[ -n "${HOME:-}" && "${HOME}" != "/nonexistent" ]] && mkdir -p "${XDG_DATA_HOME:-${HOME}/.local/share}/goose/sessions" 2>/dev/null && [[ -w "${XDG_DATA_HOME:-${HOME}/.local/share}/goose/sessions" ]]; then
    WT_DATA_HOME="${XDG_DATA_HOME:-${HOME}/.local/share}"
  fi
  if [[ -d /root/.config/goose/custom_providers && -r /root/.config/goose/custom_providers ]]; then
    cp -a /root/.config/goose/custom_providers "$WT_HOME/.config/goose/" 2>/dev/null || true
  fi
  cleanup_worktree_headless() {
    [[ -n "${TEMP_INSTR:-}" && -f "$TEMP_INSTR" ]] && rm -f "$TEMP_INSTR" 2>/dev/null || true
    [[ -n "${WT_HOME:-}" && -d "$WT_HOME" ]] && rm -rf "$WT_HOME" 2>/dev/null || true
    [[ -n "${WT_CRED_FILE:-}" && -f "$WT_CRED_FILE" ]] && rm -f "$WT_CRED_FILE" 2>/dev/null || true
  }
  trap cleanup_worktree_headless EXIT

  SESSION_UUID="${ATOOLS_CANONICAL_ID:-}"
  if [[ -n "$SESSION_LABEL" || -n "$SESSION_UUID" ]]; then
    local -a WT_INIT_ARGS=(init-session --label "${SESSION_LABEL:-worktree-$(date +%s)}" --engine goose --model "$MODEL" --cwd "$CUR_CWD")
    [[ -n "${ATOOLS_TIER:-}" ]] && WT_INIT_ARGS+=(--tier "$ATOOLS_TIER")
    [[ -n "$SESSION_UUID" ]] && WT_INIT_ARGS+=(--canonical-id "$SESSION_UUID")
    SESSION_UUID="$(_atools_storage "${WT_INIT_ARGS[@]}" 2>/dev/null || echo "$SESSION_UUID")"
    [[ -n "$SESSION_UUID" ]] && export ATOOLS_CANONICAL_ID="$SESSION_UUID"
  fi
  if [[ -n "$SESSION_UUID" ]]; then
    WT_NAME_FLAGS=(--name "$SESSION_UUID")
  else
    WT_NAME_FLAGS=(--no-session)
  fi

  local SYS_FLAGS=() SYS_PROMPT=""
  SYS_PROMPT="$(load_recipe "$RECIPE_DIR/pacer.yaml" "${SESSION_LABEL:-worktree}" "${MAX_TURNS_VAL:-50}" 0 || true)"
  [[ -n "$SYS_PROMPT" ]] && SYS_FLAGS+=(--system "$SYS_PROMPT")

  local EFFECTIVE_INSTR=""
  if [[ -n "${INSTR_FILE:-}" && -n "$PROMPT" ]]; then
    [[ -f "$INSTR_FILE" && -r "$INSTR_FILE" ]] || { echo "instructions file not found or unreadable: $INSTR_FILE" >&2; exit 64; }
    TEMP_INSTR="$(mktemp "$WT_TMP/atools-wt-instr-XXXXXX.txt")"
    cat "$INSTR_FILE" > "$TEMP_INSTR"
    printf '\n\n%s\n' "$PROMPT" >> "$TEMP_INSTR"
    EFFECTIVE_INSTR="$TEMP_INSTR"
  elif [[ -n "${INSTR_FILE:-}" ]]; then
    [[ -f "$INSTR_FILE" && -r "$INSTR_FILE" ]] || { echo "instructions file not found or unreadable: $INSTR_FILE" >&2; exit 64; }
    EFFECTIVE_INSTR="$INSTR_FILE"
  fi

  WT_RUN=("$GOOSE_BIN" run "${WT_NAME_FLAGS[@]}" "${RESUME_FLAGS[@]}" "${SYS_FLAGS[@]}" \
    --provider "$GOOSE_WIRE_PROVIDER" --model "$MODEL" "${MAX_TURNS_FLAGS[@]}" --max-tool-repetitions 3)
  if [[ -n "$EFFECTIVE_INSTR" && -z "$PROMPT" ]]; then
    WT_RUN+=(--instructions "$EFFECTIVE_INSTR")
  elif [[ -n "$EFFECTIVE_INSTR" ]]; then
    WT_RUN+=(--instructions "$EFFECTIVE_INSTR")
  else
    WT_RUN+=(--text "$PROMPT")
  fi

  WT_ENV=(env -u ATOOLS_USE_PY -u ATOOLS_RUST_ALL -u ATOOLS_RUST_ASESSIONS -u ATOOLS_RUST_ABENCH \
    -u ATOOLS_RUST_AROUTER -u ATOOLS_RUST_AFLEET -u ATOOLS_RUST_TMUX \
    "HOME=$WT_HOME" "XDG_CONFIG_HOME=$WT_HOME/.config" "XDG_DATA_HOME=$WT_DATA_HOME" \
    "TMPDIR=$WT_TMP")
  [[ -n "${GOOGLE_HOST:-}" ]] && WT_ENV+=("GOOGLE_HOST=${GOOGLE_HOST}")
  [[ -n "${ATOOLS_THINKING:-}" ]] && WT_ENV+=("ATOOLS_THINKING=${ATOOLS_THINKING}")
  [[ -n "${GOOSE_THINKING_EFFORT:-}" ]] && WT_ENV+=("GOOSE_THINKING_EFFORT=${GOOSE_THINKING_EFFORT}")
  [[ -n "${EFFECTIVE_COMPACT_THRESHOLD:-}" ]] && WT_ENV+=("GOOSE_AUTO_COMPACT_THRESHOLD=${EFFECTIVE_COMPACT_THRESHOLD}")

  local -a WT_SD_ENV=(
    --setenv="GOOSE_AUTO_COMPACT_THRESHOLD=${EFFECTIVE_COMPACT_THRESHOLD}"
    --setenv="GOOSE_CONTEXT_STRATEGY=${GOOSE_CONTEXT_STRATEGY:-summarize}"
    --setenv="GOOSE_MAX_TOKENS=${GOOSE_MAX_TOKENS:-65536}"
    ${GOOGLE_HOST:+--setenv="GOOGLE_HOST=${GOOGLE_HOST}"}
    ${ATOOLS_THINKING:+--setenv="ATOOLS_THINKING=${ATOOLS_THINKING}"}
    ${GOOSE_THINKING_EFFORT:+--setenv="GOOSE_THINKING_EFFORT=${GOOSE_THINKING_EFFORT}"}
  )

  local wt_direct=0
  if [[ "${ATOOLS_IN_SANDBOX_UNIT:-0}" == "1" ]]; then
    # Already inside arouter-sbx-<session>.service: do not nest systemd-run.
    wt_direct=1
  elif [[ "${ATOOLS_TEST_MODE:-0}" == "1" && "${ATOOLS_WORKTREE_NO_SYSTEMD:-0}" == "1" ]]; then
    wt_direct=1
  fi

  set +e
  if (( wt_direct == 1 )); then
    "${WT_ENV[@]}" "${WT_RUN[@]}"
    WT_EC=$?
  else
    [[ "$EUID" -eq 0 ]] || { echo "worktree systemd-run requires root or ATOOLS_IN_SANDBOX_UNIT=1" >&2; exit 77; }
    local runtime_max unit outbox inbox extra p
    runtime_max="$(watchdog_to_runtime_max_sec)"
    unit="atools-wt-${SESSION_LABEL:-$$}-$$"
    WT_RW=("$CUR_CWD" "$WT_HOME")
    [[ "$WT_DATA_HOME" != "$WT_HOME/.local/share" && -d "$WT_DATA_HOME" ]] && WT_RW+=("$WT_DATA_HOME")
    if [[ -n "${ATOOLS_EXTRA_RW_PATHS:-}" ]]; then
      # shellcheck disable=SC2206
      extra=(${ATOOLS_EXTRA_RW_PATHS})
      for p in "${extra[@]}"; do
        [[ -e "$p" || -d "$p" ]] && WT_RW+=("$p")
      done
    fi
    outbox="$(realpath -m "${CUR_CWD}/../../mailboxes/implementer/outbox")"
    [[ -d "$outbox" ]] && WT_RW+=("$outbox")
    inbox="$(realpath -m "${CUR_CWD}/../../mailboxes/implementer/inbox")"
    [[ -d "$inbox" ]] && WT_BIND_RO+=(-p "BindReadOnlyPaths=${inbox}:${inbox}")
    if [[ -d /root/atools ]]; then
      WT_BIND_RO+=(-p "BindReadOnlyPaths=/root/atools:/root/atools")
    fi
    local goose_dir
    goose_dir="$(dirname "$GOOSE_BIN")"
    [[ "$goose_dir" != /usr/bin && "$goose_dir" != /usr/local/bin && "$goose_dir" != /bin ]] && WT_RW+=("$goose_dir")

    local cred_bind=()
    if [[ "${ATOOLS_TEST_MODE:-0}" != "1" && -n "${CRED_ENV_KEY:-}" && -n "${!CRED_ENV_KEY:-}" ]]; then
      install -d -o root -g root -m 0700 /run/atools-v4/credentials
      WT_CRED_FILE="/run/atools-v4/credentials/wt_${SESSION_LABEL:-$$}_$$.cred"
      printf '%s' "${!CRED_ENV_KEY}" > "$WT_CRED_FILE"
      chmod 0600 "$WT_CRED_FILE"
      cred_bind=(-p "LoadCredential=provider_api_key:${WT_CRED_FILE}")
      if [[ "${LIBEXEC}/credential_exec.sh" != "/usr/local/libexec/atools/credential_exec.sh" ]]; then
        cred_bind+=(-p "BindReadOnlyPaths=${LIBEXEC}/credential_exec.sh:/usr/local/libexec/atools/credential_exec.sh")
      fi
    fi

    WT_PROPS=(
      -p "WorkingDirectory=${CUR_CWD}"
      -p "RuntimeMaxSec=${runtime_max}"
      -p KillMode=control-group -p TimeoutStopSec=3s -p SendSIGKILL=yes
      # RuntimeMaxSec stays aligned with WATCHDOG_TIMEOUT when not already in arouter-sbx.
      -p ProtectSystem=strict -p ProtectHome=tmpfs -p PrivateTmp=no
      -p "ReadWritePaths=${WT_RW[*]}"
      "${WT_BIND_RO[@]}"
      "${cred_bind[@]}"
    )
    if [[ -n "$WT_CRED_FILE" ]]; then
      env -u ATOOLS_USE_PY -u ATOOLS_RUST_ALL -u ATOOLS_RUST_ASESSIONS -u ATOOLS_RUST_ABENCH \
        -u ATOOLS_RUST_AROUTER -u ATOOLS_RUST_AFLEET -u ATOOLS_RUST_TMUX \
        -u GOOGLE_API_KEY -u GEMINI_API_KEY -u NVIDIA_API_KEY -u "${CRED_ENV_KEY}" \
        systemd-run --unit="$unit" --wait --pipe --collect "${WT_PROPS[@]}" \
        --setenv="HOME=${WT_HOME}" --setenv="XDG_CONFIG_HOME=${WT_HOME}/.config" \
        --setenv="XDG_DATA_HOME=${WT_DATA_HOME}" --setenv="TMPDIR=${WT_TMP}" \
        --setenv="PATH=/usr/local/bin:/usr/bin:/bin" \
        --setenv="GOOSE_PROVIDER=${GOOSE_WIRE_PROVIDER}" --setenv="GOOSE_MODEL=${MODEL}" \
        --setenv="ATOOLS_CRED_ENV_KEY=${CRED_ENV_KEY}" --setenv="GOOSE_DISABLE_KEYRING=1" \
        --setenv="ATOOLS_WORKTREE_MODE=1" --setenv="ATOOLS_IN_SANDBOX_UNIT=1" \
        "${WT_SD_ENV[@]}" \
        -- /usr/local/libexec/atools/credential_exec.sh -- "${WT_RUN[@]}"
      WT_EC=$?
    else
      env -u ATOOLS_USE_PY -u ATOOLS_RUST_ALL -u ATOOLS_RUST_ASESSIONS -u ATOOLS_RUST_ABENCH \
        -u ATOOLS_RUST_AROUTER -u ATOOLS_RUST_AFLEET -u ATOOLS_RUST_TMUX \
        systemd-run --unit="$unit" --wait --pipe --collect "${WT_PROPS[@]}" \
        --setenv="HOME=${WT_HOME}" --setenv="XDG_CONFIG_HOME=${WT_HOME}/.config" \
        --setenv="XDG_DATA_HOME=${WT_DATA_HOME}" --setenv="TMPDIR=${WT_TMP}" \
        --setenv="PATH=/usr/local/bin:/usr/bin:/bin" \
        --setenv="GOOSE_PROVIDER=${GOOSE_WIRE_PROVIDER}" --setenv="GOOSE_MODEL=${MODEL}" \
        --setenv="GOOSE_DISABLE_KEYRING=1" --setenv="ATOOLS_WORKTREE_MODE=1" \
        --setenv="ATOOLS_IN_SANDBOX_UNIT=1" \
        "${WT_SD_ENV[@]}" \
        -- "${WT_RUN[@]}"
      WT_EC=$?
    fi
  fi
  set -e
  if [[ -n "${SESSION_UUID:-}" ]]; then
    local wt_db="${GOOSE_SESSIONS_DB:-${WT_DATA_HOME}/goose/sessions/sessions.db}"
    if [[ -f "$wt_db" && -r "$wt_db" ]]; then
      _atools_storage poll-l1-native-id --canonical-id "$SESSION_UUID" --db-path "$wt_db" --cwd "$CUR_CWD" --spawn-epoch "$WT_SPAWN_EPOCH" --explicit-sid "" >/dev/null 2>&1 || true
    fi
    _atools_storage record-exit --canonical-id "$SESSION_UUID" --exit-code "$WT_EC" >/dev/null 2>&1 || true
  fi
  exit "$WT_EC"
}
