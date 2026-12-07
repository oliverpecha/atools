#!/usr/bin/env bash
# Authoritative digest writer and signal handlers (sourced by engines/goose.sh)
# shellcheck shell=bash

replace_touched_field() {
  local block="$1" touched="$2"
  printf '%s\n' "$block" | python3 -c 'import sys; lines=sys.stdin.read().splitlines(); touched=sys.argv[1];
if len(lines)>=5 and lines[1].startswith("FILES_TOUCHED:"): lines[1]="FILES_TOUCHED: "+touched
print("\n".join(lines))' "$touched"
}

write_digest() {
  local tmp="${DIGEST_FILE}.${BASHPID}.tmp" clean_runner="" clean_verify="" block="" retr_prompt="" retr_input="" retr_raw="" allowed=""
  if (( SIGNALLED == 1 )); then
    cat > "$tmp" <<EOF
STATUS: CRASHED
FILES_TOUCHED: none
VERIFICATION: interrupted (runner_exit=${SET_EXIT})
KEY_INSIGHT_OR_BLOCKER: Runner service was interrupted; systemd cgroup stop was requested.
NEXT_FOR_L1: Inspect private pod workspace and resume after confirming service termination.
# RUNNER_EXIT_CODE: ${SET_EXIT}
# VERIFIER_EXIT_CODE: ${VERIFIER_EXIT}
# DIGEST_SOURCE: GATE_SIGNAL_RECOVERY
# TRUST_BOUNDARY: HOST_SUPERVISOR_ONLY
EOF
  elif [[ ! -s "$RUNNER_LOG" ]]; then
    cat > "$tmp" <<EOF
STATUS: DIGEST_ERROR
FILES_TOUCHED: none
VERIFICATION: authoritative_runner_log_missing (runner_exit=${SET_EXIT})
KEY_INSIGHT_OR_BLOCKER: Host supervisor did not receive Runner stdout/stderr.
NEXT_FOR_L1: Inspect transient service startup and parent log capture.
# RUNNER_EXIT_CODE: ${SET_EXIT}
# VERIFIER_EXIT_CODE: ${VERIFIER_EXIT}
# DIGEST_SOURCE: GATE_ERROR_NO_LOG
# TRUST_BOUNDARY: HOST_SUPERVISOR_ONLY
EOF
  elif (( SET_EXIT == 78 )); then
    cat > "$tmp" <<EOF
STATUS: BLOCKED
FILES_TOUCHED: none
VERIFICATION: sandbox_or_credential_initialization_failed (exit_code=78)
KEY_INSIGHT_OR_BLOCKER: Runner was not executed outside the required systemd service.
NEXT_FOR_L1: Inspect systemd sandbox and credential setup before retrying.
# RUNNER_EXIT_CODE: 78
# VERIFIER_EXIT_CODE: ${VERIFIER_EXIT}
# DIGEST_SOURCE: GATE_ERROR_SANDBOX
# TRUST_BOUNDARY: HOST_SUPERVISOR_ONLY
EOF
  else
    clean_runner="$(python3 "$LIBEXEC/digest_tool.py" redact 16000 < "$RUNNER_LOG" || true)"
    clean_verify="$(python3 "$LIBEXEC/digest_tool.py" redact 4000 < "$VERIFY_LOG" || true)"
    if (( SET_EXIT == 0 && VERIFIER_EXIT == 0 )) && ! grep -qiE 'max.*turns|turn limit|maximum number of actions' <<<"$clean_runner"; then
      block="$(printf '%s\n' "$clean_runner" | python3 "$LIBEXEC/digest_tool.py" validate 'COMPLETED|BLOCKED' 2>/dev/null || true)"
    fi
    if [[ -n "$block" && "$block" == STATUS:\ COMPLETED* && "$PUBLISH_OK" == 1 ]]; then
      block="$(replace_touched_field "$block" "$PUBLISHED_FILES")"
      cat > "$tmp" <<EOF
${block}
# RUNNER_EXIT_CODE: ${SET_EXIT}
# VERIFIER_EXIT_CODE: ${VERIFIER_EXIT}
# FILES_TOUCHED_SOURCE: HOST_ALLOWLIST_DIFF
# DIGEST_SOURCE: GATE_1_HOST_VERIFIED
# TRUST_BOUNDARY: HOST_VERIFIED
EOF
    else
      retr_prompt="$(load_recipe "$RECIPE_DIR/retriever.yaml" "$SESSION_LABEL" "$MAX_TURNS_VAL" "$SET_EXIT" || true)"
      retr_input="Session: ${SESSION_LABEL}; actual Runner exit code: ${SET_EXIT}; verifier exit code: ${VERIFIER_EXIT}."$'\n\n--- BEGIN UNTRUSTED RUNNER LOG DATA ---\n'"${clean_runner}"$'\n\n--- BEGIN HOST VERIFICATION LOG DATA ---\n'"${clean_verify}"
      if (( SET_EXIT == 0 && VERIFIER_RAN == 1 && VERIFIER_EXIT == 0 && PUBLISH_OK == 1 )); then
        allowed='HIT_MAX_TURNS|FAILED_TESTS|CRASHED|BLOCKED|COMPLETED'
      else
        allowed='HIT_MAX_TURNS|FAILED_TESTS|CRASHED|BLOCKED'
      fi
      ACTIVE_UNIT="$RETRIEVER_UNIT"
      retr_rc=0
      if retr_raw="$(run_retriever_service "$retr_prompt" "$retr_input" 2>>"$VERIFY_LOG")"; then retr_rc=0; else retr_rc=$?; fi
      ACTIVE_UNIT=""
      if (( retr_rc != 0 )); then retr_raw=""; fi
      block="$(printf '%s\n' "$retr_raw" | python3 "$LIBEXEC/digest_tool.py" validate "$allowed" 2>/dev/null || true)"
      if [[ -n "$block" ]]; then
        block="$(replace_touched_field "$block" "$PUBLISHED_FILES")"
        cat > "$tmp" <<EOF
${block}
# RUNNER_EXIT_CODE: ${SET_EXIT}
# VERIFIER_EXIT_CODE: ${VERIFIER_EXIT}
# FILES_TOUCHED_SOURCE: HOST_ALLOWLIST_DIFF
# DIGEST_SOURCE: GATE_2_RETRIEVER
# TRUST_BOUNDARY: HOST_SUPERVISED_UNVERIFIED
EOF
      else
        last_error="$(tail -n 8 "$RUNNER_LOG" | sed -E 's/(AIza[0-9A-Za-z_-]{20,}|sk-[A-Za-z0-9_-]{20,})/[REDACTED_SECRET]/g' | tail -n 1 | cut -c1-200)"
        cat > "$tmp" <<EOF
STATUS: RETRIEVER_FALLBACK
FILES_TOUCHED: ${PUBLISHED_FILES}
VERIFICATION: unavailable (runner_exit=${SET_EXIT}, verifier_exit=${VERIFIER_EXIT})
KEY_INSIGHT_OR_BLOCKER: Retriever failed or returned invalid schema. Last Runner log line: ${last_error:-unknown}
NEXT_FOR_L1: Inspect provider and sandbox diagnostics; do not assume completion.
# RUNNER_EXIT_CODE: ${SET_EXIT}
# VERIFIER_EXIT_CODE: ${VERIFIER_EXIT}
# DIGEST_SOURCE: GATE_2_FALLBACK
# TRUST_BOUNDARY: HOST_SUPERVISED_UNVERIFIED
EOF
      fi
    fi
  fi
  chmod 0600 "$tmp"
  python3 - "$tmp" <<'PY'
import os,sys
fd=os.open(sys.argv[1],os.O_RDONLY); os.fsync(fd); os.close(fd)
PY
  mv -f "$tmp" "$DIGEST_FILE"
  local -a pub_extra=()
  if [[ "${ATOOLS_TEST_MODE:-0}" == "1" && "${ATOOLS_REQUIRE_L2_NATIVE_ID:-0}" != "1" ]]; then
    pub_extra+=(--allow-mock-unmapped)
  fi
  python3 -m sessions.storage publish-l2 \
    --canonical-id "$L2_CANONICAL_ID" \
    --label "$SESSION_LABEL" \
    --runner-exit "$SET_EXIT" \
    --verifier-exit "$VERIFIER_EXIT" \
    --final-exit "${FINAL_EXIT:-$SET_EXIT}" \
    --digest-file "$DIGEST_FILE" \
    --runner-log "$RUNNER_LOG" \
    --verify-log "$VERIFY_LOG" \
    --pod-db "${POD_STATE}/sessions/sessions.db" \
    "${pub_extra[@]}"
}

on_signal() {
  trap - TERM INT HUP
  SIGNALLED=1; SET_EXIT=143
  if [[ -n "$ACTIVE_UNIT" ]]; then timeout 5s systemctl stop "${ACTIVE_UNIT}.service" >/dev/null 2>&1 || true; fi
  if [[ -n "$CONTROL_PID" ]]; then wait "$CONTROL_PID" 2>/dev/null || true; fi
  rm -f "$CRED_FILE"
  write_digest
  exit 143
}
