#!/usr/bin/env bash
# Transient systemd-run sandbox service helpers (sourced by engines/goose.sh)
# shellcheck shell=bash

service_base_props() {
  local uid="$1" gid="$2" workdir="$3" rw_paths="$4" extra_inaccessible="${5:-}"
  local -a inaccessible_paths=()
  local candidate
  for candidate in /etc/shadow /etc/gshadow /run/dbus/system_bus_socket /run/systemd/private /run/docker.sock /var/run/docker.sock; do
    [[ -e "$candidate" || -L "$candidate" ]] && inaccessible_paths+=("$candidate")
  done
  [[ -n "$AROUTER_BIN" && "$AROUTER_BIN" != /root/* && "$AROUTER_BIN" != /home/* && ( -e "$AROUTER_BIN" || -L "$AROUTER_BIN" ) ]] && inaccessible_paths+=("$AROUTER_BIN")
  [[ -n "$AROUTER_REAL" && "$AROUTER_REAL" != "$AROUTER_BIN" && "$AROUTER_REAL" != /root/* && "$AROUTER_REAL" != /home/* && ( -e "$AROUTER_REAL" || -L "$AROUTER_REAL" ) ]] && inaccessible_paths+=("$AROUTER_REAL")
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
    -p KillMode=control-group -p TimeoutStopSec=3s -p SendSIGKILL=yes -p RuntimeMaxSec=900
    -p TasksMax=128 -p MemoryMax=2G -p UMask=0077
    -p "ReadWritePaths=${rw_paths}" -p "InaccessiblePaths=${inaccessible}"
  )
}

run_sandbox_preflight() {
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
