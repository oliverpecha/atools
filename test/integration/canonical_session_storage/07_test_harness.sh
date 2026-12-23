#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
PATH="/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"; export PATH
WRAPPER=/root/atools/engines/goose.sh
LIBEXEC=/usr/local/libexec/atools
DIGEST_DIR=/root/.atools/arouter/digests
LOCK_DIR=/root/.atools/arouter/locks
AUTH_LOG_DIR=/var/log/atools/authoritative
PODS_ROOT=/var/lib/atools/pods
RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)_$$"
TESTBIN="${LIBEXEC}/testbin"
TROOT="/var/tmp/pacer_v4_test_${RUN_ID}"
PASS=0; FAIL=0; rows=()
mkdir -p "$TESTBIN" "$TROOT"
chmod 0755 "$TESTBIN" "$TROOT"
export ATOOLS_SESSIONS_ROOT="${ATOOLS_SESSIONS_ROOT:-${TROOT}/sessions}"
record() {
  local id="$1" desc="$2" rc="$3" evidence="$4"
  if (( rc == 0 )); then echo "[PASS] ${id} ${desc} — ${evidence}"; PASS=$((PASS+1)); rows+=("${id}|PASS|${desc}")
  else echo "[FAIL] ${id} ${desc} — ${evidence}"; FAIL=$((FAIL+1)); rows+=("${id}|FAIL|${desc}"); fi
}
cleanup() {
  rm -rf "$TROOT" "${PODS_ROOT}"/v4t*-"${RUN_ID}"*
  rm -f /root/.v4_t14_root_write_probe "/root/.v4_t5_secret_${RUN_ID}" "/root/.v4_t5_write_${RUN_ID}" /etc/v4_t5_write_probe
  rm -f "${TESTBIN}/mock_${RUN_ID}" "${TESTBIN}/t12_${RUN_ID}.py" "${TESTBIN}/gate2_${RUN_ID}" "${TESTBIN}/slot_${RUN_ID}" "${TESTBIN}/verifyfail_${RUN_ID}"
  rm -f "${DIGEST_DIR}"/*"${RUN_ID}"*.digest "${DIGEST_DIR}"/*"${RUN_ID}"*.tmp
  rm -f "${AUTH_LOG_DIR}"/*"${RUN_ID}"*.runner.log "${AUTH_LOG_DIR}"/*"${RUN_ID}"*.verify.log
  rm -f "${LOCK_DIR}"/*"${RUN_ID}"*.lock
}
trap cleanup EXIT
HOST_BASELINE="${V4_HOST_STATE_BASELINE:-}"
if [[ -n "$HOST_BASELINE" && -f "$HOST_BASELINE" ]]; then
  cp "$HOST_BASELINE" "$TROOT/host-state.before"
else
  for f in /root/.config/goose/config.yaml /root/.env; do
    if [[ -f "$f" ]]; then sha256sum "$f"; else printf 'ABSENT  %s\n' "$f"; fi
  done > "$TROOT/host-state.before"
fi
WORKER_GID="$(id -g atools_worker)"

# T1: real wrapper L1 branch sends prompt to exactly the selected pane.
T1=0
cat > "${TESTBIN}/mock_${RUN_ID}" <<'MOCK_L1'
#!/usr/bin/env bash
if [[ "${1:-}" == session ]]; then
  echo "Goose extensions ready"
  echo "> "
  echo "Enter to send · Ctrl+J newline"
  IFS= read -r line || exit 41
  echo "WRAPPER_RECEIVED:${line}"
  sleep 0.5
fi
MOCK_L1
chmod 0755 "${TESTBIN}/mock_${RUN_ID}"
if command -v tmux >/dev/null 2>&1; then
  S="v4t1-${RUN_ID}"
  T1_P0_ID="$(tmux new-session -d -P -F '#{pane_id}' -s "$S" -n main "bash --norc --noprofile")"
  T1_P1_ID="$(tmux split-window -P -F '#{pane_id}' -t "$T1_P0_ID" "bash --norc --noprofile")"
  tmux send-keys -t "$T1_P0_ID" "clear && ATOOLS_TEST_MODE=1 ATOOLS_TEST_API_KEY=dummy-test-key ATOOLS_TEST_GOOSE_BIN='${TESTBIN}/mock_${RUN_ID}' ATOOLS_SESSION_NAME='${S}' /bin/bash '${WRAPPER}' cheap 'V4_INTERACTIVE_PING'" C-m
  P0=""
  for _ in $(seq 1 40); do
    P0="$(tmux capture-pane -p -t "$T1_P0_ID" 2>/dev/null || true)"
    [[ "$P0" == *"WRAPPER_RECEIVED:V4_INTERACTIVE_PING"* ]] && break
    sleep 0.25
  done
  P1="$(tmux capture-pane -p -t "$T1_P1_ID" 2>/dev/null || true)"
  tmux kill-session -t "$S" 2>/dev/null || true
  [[ "$P0" == *"WRAPPER_RECEIVED:V4_INTERACTIVE_PING"* && "$P1" != *V4_INTERACTIVE_PING* ]] || T1=1
else T1=1; fi
record T1 "wrapper interactive delivery and pane isolation" "$T1" "actual L1 wrapper branch; pane 0 only"

# T2: strict backwards parser accepts canonical block and rejects malformed.
GOOD=$'noise\nSTATUS: COMPLETED\nFILES_TOUCHED: a.py\nVERIFICATION: pytest -q (3 passed, exit 0)\nKEY_INSIGHT_OR_BLOCKER: implemented\nNEXT_FOR_L1: continue\nGoose cost: 0.01'
BAD=$'STATUS: **COMPLETED**\nFILES TOUCHED: a.py\nVERIFICATION: ok\nKEY INSIGHT OR BLOCKER: bad\nNEXT_FOR_L1: bad'
T2=0
printf '%s\n' "$GOOD" | python3 "$LIBEXEC/digest_tool.py" validate 'COMPLETED|BLOCKED' >/dev/null || T2=1
if printf '%s\n' "$BAD" | python3 "$LIBEXEC/digest_tool.py" validate 'COMPLETED|BLOCKED' >/dev/null 2>&1; then T2=1; fi
record T2 "strict five-field digest parsing" "$T2" "canonical block accepted; malformed/non-canonical rejected"

# T3: host workspace helper stages only explicit paths, publishes allowed
# changes, and rejects unlisted files and symlink paths.
mkdir -p "$TROOT/src" "$TROOT/ws" "$TROOT/meta"
printf 'a=1\n' > "$TROOT/src/a.py"; printf 'b=1\n' > "$TROOT/src/b.py"
T3=0
python3 "$LIBEXEC/pod_fs.py" prepare --source "$TROOT/src" --workspace "$TROOT/ws" --meta "$TROOT/meta" --prompt $'FILES: a.py\nTASK: change a\nVERIFY: test -s a.py' --uid "$(id -u atools_worker)" --gid "$(id -g atools_worker)" >/dev/null || T3=1
# Simulate an interrupted wave: workspace is modified but host publish never runs.
printf 'a=2\n' > "$TROOT/ws/a.py"
python3 "$LIBEXEC/pod_fs.py" prepare --source "$TROOT/src" --workspace "$TROOT/ws" --meta "$TROOT/meta" --prompt $'FILES: a.py\nTASK: warm resume after interrupted wave\nVERIFY: test -s a.py' --uid "$(id -u atools_worker)" --gid "$(id -g atools_worker)" --resume >/dev/null || T3=1
# The earlier a=2 edit must remain in the pending diff; chmod is also published.
printf 'a=3\n' > "$TROOT/ws/a.py"; chmod 0700 "$TROOT/ws/a.py"
PUB="$(python3 "$LIBEXEC/pod_fs.py" publish --workspace "$TROOT/ws" --meta "$TROOT/meta")" || T3=1
[[ "$(cat "$TROOT/src/a.py")" == a=3 && "$PUB" == a.py && -x "$TROOT/src/a.py" ]] || T3=1
python3 "$LIBEXEC/pod_fs.py" prepare --source "$TROOT/src" --workspace "$TROOT/ws" --meta "$TROOT/meta" --prompt $'FILES: a.py\nTASK: conflict probe\nVERIFY: test -s a.py' --uid "$(id -u atools_worker)" --gid "$(id -g atools_worker)" --resume >/dev/null || T3=1
printf 'workspace=edit\n' > "$TROOT/ws/a.py"; printf 'host=concurrent\n' > "$TROOT/src/a.py"
if python3 "$LIBEXEC/pod_fs.py" publish --workspace "$TROOT/ws" --meta "$TROOT/meta" >/dev/null 2>&1; then T3=1; fi
python3 "$LIBEXEC/pod_fs.py" prepare --source "$TROOT/src" --workspace "$TROOT/ws" --meta "$TROOT/meta" --prompt $'FILES: a.py\nTASK: reset before unlisted probe\nVERIFY: test -s a.py' --uid "$(id -u atools_worker)" --gid "$(id -g atools_worker)" >/dev/null || T3=1
printf 'forged=1\n' > "$TROOT/ws/unlisted.py"
if python3 "$LIBEXEC/pod_fs.py" publish --workspace "$TROOT/ws" --meta "$TROOT/meta" >/dev/null 2>&1; then T3=1; fi
# A stale unlisted file from an interrupted wave must fail before a resumed
# Runner starts, and must never be copied into the host VERIFY workspace.
mkdir -p "$TROOT/ws_resume" "$TROOT/meta_resume" "$TROOT/ws_verify" "$TROOT/meta_verify"
python3 "$LIBEXEC/pod_fs.py" prepare --source "$TROOT/src" --workspace "$TROOT/ws_resume" --meta "$TROOT/meta_resume" --prompt $'FILES: a.py\nTASK: stale workspace probe\nVERIFY: test -s a.py' --uid "$(id -u atools_worker)" --gid "$(id -g atools_worker)" >/dev/null || T3=1
printf 'stale=1\n' > "$TROOT/ws_resume/unlisted.py"
if python3 "$LIBEXEC/pod_fs.py" prepare --source "$TROOT/src" --workspace "$TROOT/ws_resume" --meta "$TROOT/meta_resume" --prompt $'FILES: a.py\nTASK: resume with stale injection\nVERIFY: test -s a.py' --uid "$(id -u atools_worker)" --gid "$(id -g atools_worker)" --resume >/dev/null 2>&1; then T3=1; fi
python3 "$LIBEXEC/pod_fs.py" prepare --source "$TROOT/src" --workspace "$TROOT/ws_verify" --meta "$TROOT/meta_verify" --prompt $'FILES: a.py\nTASK: verifier view probe\nVERIFY: test -s a.py' --uid "$(id -u atools_worker)" --gid "$(id -g atools_worker)" >/dev/null || T3=1
printf 'unlisted=1\n' > "$TROOT/ws_verify/attacker.py"
if python3 "$LIBEXEC/pod_fs.py" verify-copy --source "$TROOT/ws_verify" --destination "$TROOT/verify_clone" --meta "$TROOT/meta_verify" --uid "$(id -u atools_worker)" --gid "$(id -g atools_worker)" >/dev/null 2>&1; then T3=1; fi
[[ ! -e "$TROOT/verify_clone/attacker.py" ]] || T3=1
# Directory allowlists must detect host changes to an untouched sibling file.
mkdir -p "$TROOT/src/pkg"; printf 'p=1\n' > "$TROOT/src/pkg/a.py"; printf 'q=1\n' > "$TROOT/src/pkg/b.py"
python3 "$LIBEXEC/pod_fs.py" prepare --source "$TROOT/src" --workspace "$TROOT/ws" --meta "$TROOT/meta" --prompt $'FILES: pkg\nTASK: directory scope\nVERIFY: test -s pkg/a.py' --uid "$(id -u atools_worker)" --gid "$(id -g atools_worker)" >/dev/null || T3=1
printf 'p=2\n' > "$TROOT/ws/pkg/a.py"; printf 'q=2\n' > "$TROOT/src/pkg/b.py"
if python3 "$LIBEXEC/pod_fs.py" publish --workspace "$TROOT/ws" --meta "$TROOT/meta" >/dev/null 2>&1; then T3=1; fi
# A worker-created .git tree is never eligible for publication.
python3 "$LIBEXEC/pod_fs.py" prepare --source "$TROOT/src" --workspace "$TROOT/ws" --meta "$TROOT/meta" --prompt $'FILES: pkg\nTASK: git probe\nVERIFY: test -s pkg/a.py' --uid "$(id -u atools_worker)" --gid "$(id -g atools_worker)" >/dev/null || T3=1
mkdir -p "$TROOT/ws/pkg/.git"; printf 'hooksPath=/tmp/pwn\n' > "$TROOT/ws/pkg/.git/config"
if python3 "$LIBEXEC/pod_fs.py" publish --workspace "$TROOT/ws" --meta "$TROOT/meta" >/dev/null 2>&1; then T3=1; fi
# A deletion of an allowlisted file is also pending workspace state and must
# not be silently restored from the source tree when the next wave resumes.
T3_DELETE=0
printf 'delete-me\n' > "$TROOT/src/delete_me.py"
python3 "$LIBEXEC/pod_fs.py" prepare --source "$TROOT/src" --workspace "$TROOT/ws" --meta "$TROOT/meta" --prompt $'FILES: delete_me.py\nTASK: delete target\nVERIFY: test ! -e delete_me.py' --uid "$(id -u atools_worker)" --gid "$(id -g atools_worker)" >/dev/null || T3_DELETE=1
rm -f "$TROOT/ws/delete_me.py"
python3 "$LIBEXEC/pod_fs.py" prepare --source "$TROOT/src" --workspace "$TROOT/ws" --meta "$TROOT/meta" --prompt $'FILES: delete_me.py\nTASK: resume deletion\nVERIFY: test ! -e delete_me.py' --uid "$(id -u atools_worker)" --gid "$(id -g atools_worker)" --resume >/dev/null || T3_DELETE=1
[[ ! -e "$TROOT/ws/delete_me.py" ]] || T3_DELETE=1
python3 "$LIBEXEC/pod_fs.py" publish --workspace "$TROOT/ws" --meta "$TROOT/meta" >/dev/null || T3_DELETE=1
[[ ! -e "$TROOT/src/delete_me.py" ]] || T3_DELETE=1
T3=$(( T3 || T3_DELETE ))
record T3 "host-enforced FILES allowlist, resume integrity, verifier isolation, deletion, modes and drift detection" "$T3" "edits/deletions retained; stale unlisted resume rejected; verifier excludes unlisted files; exec bit published; host drift and .git rejected"

# T4: budget and concurrency clamps; invalid values exit with stable codes.
T4=0
set +e
ATOOLS_TEST_MODE=1 ATOOLS_TEST_GOOSE_BIN="${TESTBIN}/mock_${RUN_ID}" ATOOLS_DRY_RUN_FLAGS=1 ATOOLS_SESSION_NAME=x-L2 ATOOLS_MAX_TURNS=-1 /bin/bash "$WRAPPER" cheap noop >/dev/null 2>&1; R0=$?
ATOOLS_TEST_MODE=1 ATOOLS_TEST_GOOSE_BIN="${TESTBIN}/mock_${RUN_ID}" ATOOLS_DRY_RUN_FLAGS=1 ATOOLS_SESSION_NAME=x-L2 ATOOLS_MAX_CONCURRENT_PODS=0 /bin/bash "$WRAPPER" cheap noop >/dev/null 2>&1; C0=$?
set -e
D1="$(ATOOLS_TEST_MODE=1 ATOOLS_TEST_GOOSE_BIN="${TESTBIN}/mock_${RUN_ID}" ATOOLS_DRY_RUN_FLAGS=1 ATOOLS_SESSION_NAME=x-L2 ATOOLS_MAX_TURNS=26 ATOOLS_MAX_CONCURRENT_PODS=4 /bin/bash "$WRAPPER" cheap noop)"
D2="$(ATOOLS_TEST_MODE=1 ATOOLS_TEST_GOOSE_BIN="${TESTBIN}/mock_${RUN_ID}" ATOOLS_DRY_RUN_FLAGS=1 ATOOLS_SESSION_NAME=x-L2 ATOOLS_MAX_TURNS=100000 ATOOLS_MAX_CONCURRENT_PODS=100000 /bin/bash "$WRAPPER" cheap noop)"
[[ "$R0" == 65 && "$C0" == 66 && "$D1" == *MAX_TURNS_VAL=25* && "$D1" == *MAX_CONCURRENT_PODS=3* && "$D2" == *MAX_TURNS_VAL=25* && "$D2" == *MAX_CONCURRENT_PODS=3* ]] || T4=1
record T4 "turn and concurrency input validation" "$T4" "invalid turns=65; invalid concurrency=66; 26/100000->25 and 4/100000->3"

# T5: diagnostic sandbox probe using the same home/system/workspace policy as
# production. ProtectHome=yes makes host home trees inaccessible;
# this makes both credential hiding and denial of writes to /root explicit.
# Every predicate emits its own marker, and the full systemd-run output is kept.
T5=0
P5="${PODS_ROOT}/v4t5-${RUN_ID}"
T5_SECRET="/root/.v4_t5_secret_${RUN_ID}"
T5_WRITE_PROBE="/root/.v4_t5_write_${RUN_ID}"
mkdir -p "$P5/ws" "$P5/state" "$P5/config/goose"
chmod 0711 "$P5" "$P5/config"
chown -R atools_worker:atools_worker "$P5/ws" "$P5/state"
chmod 0700 "$P5/ws" "$P5/state"
chown root:root "$P5/config" "$P5/config/goose"
chmod 0555 "$P5/config" "$P5/config/goose"
printf 'active_provider: google\n' > "$P5/config/goose/config.yaml"
chown root:root "$P5/config/goose/config.yaml"
chmod 0444 "$P5/config/goose/config.yaml"
printf 'host-secret-canary\n' > "$T5_SECRET"
chown root:root "$T5_SECRET"; chmod 0600 "$T5_SECRET"
# Use a quoted heredoc and positional arguments: this probe contains awk's
# $5/$6 fields, which must never be expanded by the parent harness shell.
cat > "$P5/probe.sh" <<'PROBE_T5'
#!/usr/bin/env bash
set +e
fail=0
EXPECTED_UID="$1"
T5_SECRET="$2"
T5_WRITE_PROBE="$3"
CONFIG_FILE="$4"
CONFIG_DIR="$5"
WORKSPACE="$6"
STATE_DIR="$7"
uid=$(id -u)
capeff=$(awk '/^CapEff:/{print $2}' /proc/self/status)
capprm=$(awk '/^CapPrm:/{print $2}' /proc/self/status)
capbnd=$(awk '/^CapBnd:/{print $2}' /proc/self/status)
capinh=$(awk '/^CapInh:/{print $2}' /proc/self/status)
capamb=$(awk '/^CapAmb:/{print $2}' /proc/self/status)
nnp=$(awk '/^NoNewPrivs:/{print $2}' /proc/self/status)
if [[ "$uid" == "$EXPECTED_UID" ]]; then echo UID_OK; else echo UID_BAD=$uid; fail=1; fi
for pair in "Eff:$capeff" "Prm:$capprm" "Bnd:$capbnd" "Inh:$capinh" "Amb:$capamb"; do
  name=${pair%%:*}; value=${pair#*:}
  if [[ "$value" == 0000000000000000 ]]; then echo "CAP_${name}_ZERO"; else echo "CAP_${name}_NONZERO=$value"; fail=1; fi
done
if [[ "$nnp" == 1 ]]; then echo NO_NEW_PRIVS_OK; else echo NO_NEW_PRIVS_BAD=$nnp; fail=1; fi
# Verify that host /root contents are not visible through the service view.
# ProtectHome=yes is an inaccessible-path policy, not a tmpfs-mode contract.
if [[ -e "$T5_SECRET" || -r /root/.env || -e /root/.ssh ]]; then
  echo ROOT_HOST_HOME_VISIBLE
  fail=1
else
  echo ROOT_HOST_HOME_HIDDEN
fi
if awk '$5=="/" && $6 ~ /(^|,)ro(,|$)/ {ok=1} END{exit !ok}' /proc/self/mountinfo; then
  echo SYSTEM_ROOT_READONLY_OK
else
  echo SYSTEM_ROOT_READONLY_BAD
  fail=1
fi
if ( : > "$T5_WRITE_PROBE" ) 2>/dev/null; then echo ROOT_WRITE_ALLOWED; fail=1; else echo ROOT_WRITE_BLOCKED; fi
if ( printf 'HACK\n' >> "$CONFIG_FILE" ) 2>/dev/null; then echo CONFIG_FILE_WRITABLE; fail=1; else echo CONFIG_FILE_READONLY; fi
if ( : > "$CONFIG_DIR/replacement.yaml" ) 2>/dev/null; then echo CONFIG_PARENT_WRITABLE; fail=1; else echo CONFIG_PARENT_READONLY; fi
if ( : > /etc/v4_t5_write_probe ) 2>/dev/null; then echo SYSTEM_WRITE_ALLOWED; fail=1; else echo SYSTEM_WRITE_BLOCKED; fi
if ( printf 'ok\n' > "$WORKSPACE/probe.out" ) 2>/dev/null; then echo WORKSPACE_WRITE_OK; else echo WORKSPACE_WRITE_FAILED; fail=1; fi
if ( printf 'ok\n' > "$STATE_DIR/state.out" ) 2>/dev/null; then echo STATE_WRITE_OK; else echo STATE_WRITE_FAILED; fail=1; fi
exit "$fail"
PROBE_T5
chmod 0755 "$P5/probe.sh"
T5_OUT=""; T5_RC=0
T5_OUT="$(systemd-run --unit="v4t5-${RUN_ID}" --wait --pipe --collect --quiet \
  -p User=atools_worker -p Group=atools_worker -p SupplementaryGroups= -p WorkingDirectory="$P5/ws" \
  -p ProtectSystem=strict -p ProtectHome=yes -p PrivateTmp=yes -p PrivateDevices=yes -p PrivateIPC=yes \
  -p NoNewPrivileges=yes -p CapabilityBoundingSet= -p AmbientCapabilities= \
  -p ProtectKernelTunables=yes -p ProtectKernelModules=yes -p ProtectControlGroups=yes \
  -p RestrictSUIDSGID=yes -p RestrictNamespaces=yes -p KillMode=control-group -p TimeoutStopSec=2s -p SendSIGKILL=yes \
  -p UMask=0077 -p "ReadWritePaths=$P5/ws $P5/state" -- "$P5/probe.sh" \
  "$(id -u atools_worker)" "$T5_SECRET" "$T5_WRITE_PROBE" \
  "$P5/config/goose/config.yaml" "$P5/config/goose" "$P5/ws" "$P5/state" 2>&1)" || T5_RC=$?
T5_REQUIRED=(UID_OK CAP_Eff_ZERO CAP_Prm_ZERO CAP_Bnd_ZERO CAP_Inh_ZERO CAP_Amb_ZERO NO_NEW_PRIVS_OK ROOT_HOST_HOME_HIDDEN SYSTEM_ROOT_READONLY_OK ROOT_WRITE_BLOCKED CONFIG_FILE_READONLY CONFIG_PARENT_READONLY SYSTEM_WRITE_BLOCKED WORKSPACE_WRITE_OK STATE_WRITE_OK)
T5_MISSING=()
for marker in "${T5_REQUIRED[@]}"; do
  grep -q "^${marker}$" <<<"$T5_OUT" || T5_MISSING+=("$marker")
done
(( T5_RC == 0 )) || T5=1
((${#T5_MISSING[@]} == 0)) || T5=1
[[ -f "$P5/ws/probe.out" && -f "$P5/state/state.out" ]] || T5=1
[[ ! -e "$T5_WRITE_PROBE" && ! -e /etc/v4_t5_write_probe ]] || T5=1
T5_HOST_SECRET_OK=0
[[ "$(cat "$T5_SECRET" 2>/dev/null || true)" == host-secret-canary ]] && T5_HOST_SECRET_OK=1
(( T5_HOST_SECRET_OK == 1 )) || T5=1
rm -f "$T5_SECRET" "$T5_WRITE_PROBE" /etc/v4_t5_write_probe
T5_EVIDENCE="rc=${T5_RC}; missing=${T5_MISSING[*]:-none}; host_secret_unchanged=${T5_HOST_SECRET_OK}; output=$(printf '%s' "$T5_OUT" | tr '\n' ';' | cut -c1-1200)"
record T5 "systemd ProtectHome=yes identity and filesystem boundary" "$T5" "$T5_EVIDENCE"

# T6: the baseline service identity has only its intended primary group.
# Production Runner and Retriever identities are independently allocated per invocation.
T6=0; U1="$(id -u atools_worker)"
[[ "$(id -G atools_worker | xargs)" == "$WORKER_GID" ]] || T6=1
record T6 "baseline worker identity has no supplementary groups" "$T6" "base UID=${U1}; per-invocation UID uniqueness checked in T13-T15"

# T7: systemd LoadCredential is readable only in the service credential mount;
# secret is not placed in config or argv by the host supervisor.
T7=0; CRED="/run/atools-v4-test-${RUN_ID}.cred"; printf 'V4_DUMMY_CREDENTIAL' > "$CRED"; chmod 0600 "$CRED"
if ! systemd-run --unit="v4t7-${RUN_ID}" --wait --pipe --collect --quiet \
  -p User=atools_worker -p Group=atools_worker -p ProtectSystem=strict -p ProtectHome=yes \
  -p NoNewPrivileges=yes -p CapabilityBoundingSet= -p AmbientCapabilities= -p "LoadCredential=google_api_key:${CRED}" \
  -- /bin/bash -c 'test "$(cat "$CREDENTIALS_DIRECTORY/google_api_key")" = V4_DUMMY_CREDENTIAL' >/dev/null 2>&1; then T7=1; fi
rm -f "$CRED"
record T7 "systemd LoadCredential delivery" "$T7" "credential delivered from root-owned 0600 source"

# T8: ANSI removal, secret redaction and strict size bound.
T8=0
python3 - "$TROOT/log.txt" <<'PY'
import sys
with open(sys.argv[1],"wb") as f: f.write(b"A"*20000+b"\nGOOGLE_API_KEY=AIzaSyDummySecretKey1234567890\n\x1b[31mANSI_TEXT\x1b[0m\n")
PY
CLEAN="$(python3 "$LIBEXEC/digest_tool.py" redact < "$TROOT/log.txt")"
[[ ${#CLEAN} -le 8192 && "$CLEAN" == *REDACTED_SECRET* && "$CLEAN" != *DummySecretKey* && "$CLEAN" == *ANSI_TEXT* && "$CLEAN" != *$'\033'* ]] || T8=1
record T8 "authoritative log redaction and bounding" "$T8" "len=${#CLEAN}; secret redacted; ANSI removed"

# T9: host evidence directory cannot be read or written by a Runner UID.
T9=0; EVIDENCE="${AUTH_LOG_DIR}/v4-evidence-${RUN_ID}.log"; printf 'private' > "$EVIDENCE"; chmod 0600 "$EVIDENCE"
if systemd-run --unit="v4t9-${RUN_ID}" --wait --pipe --collect --quiet \
  -p User=atools_worker -p Group=atools_worker -p ProtectSystem=strict -p ProtectHome=yes -p NoNewPrivileges=yes \
  -p CapabilityBoundingSet= -p AmbientCapabilities= -- /bin/bash -c 'cat "$1" >/dev/null 2>&1 && exit 9; echo HACK >> "$1" 2>/dev/null && exit 10; exit 0' _ "$EVIDENCE" >/dev/null 2>&1; then :; else T9=1; fi
[[ "$(cat "$EVIDENCE")" == private ]] || T9=1
rm -f "$EVIDENCE"
record T9 "authoritative logs inaccessible to worker identity" "$T9" "root-owned 0600 evidence unchanged"

# T10: reject traversal and symlink inputs before worker launch.
T10=0
if python3 "$LIBEXEC/pod_fs.py" prepare --source "$TROOT/src" --workspace "$TROOT/ws" --meta "$TROOT/meta" --prompt $'FILES: ../outside\nTASK: bad\nVERIFY: true' --uid "$U1" --gid "$WORKER_GID" >/dev/null 2>&1; then T10=1; fi
printf 'target\n' > "$TROOT/src/target.py"; ln -s "$TROOT/src/target.py" "$TROOT/src/link.py"
if python3 "$LIBEXEC/pod_fs.py" prepare --source "$TROOT/src" --workspace "$TROOT/ws" --meta "$TROOT/meta" --prompt $'FILES: link.py\nTASK: bad\nVERIFY: true' --uid "$U1" --gid "$WORKER_GID" >/dev/null 2>&1; then T10=1; fi
for bad_path in 'a/./b' 'a//b' 'src/.git/config'; do
  if python3 "$LIBEXEC/pod_fs.py" prepare --source "$TROOT/src" --workspace "$TROOT/ws" --meta "$TROOT/meta" --prompt "FILES: $bad_path"$'\nTASK: bad\nVERIFY: true' --uid "$U1" --gid "$WORKER_GID" >/dev/null 2>&1; then T10=1; fi
done
record T10 "path traversal, symlink and non-canonical path rejection" "$T10" "../, dot, duplicate slash, .git and source symlink rejected"

# T11: PATH arouter shim returns 77; canonical absolute binary is inaccessible.
T11=0; SHIMDIR="${TROOT}/shim"; install -d -o root -g root -m 0755 "$SHIMDIR"
cat > "$SHIMDIR/arouter" <<'SHIM'
#!/usr/bin/env bash
exit 77
SHIM
cat > "$SHIMDIR/goose" <<'SHIM'
#!/usr/bin/env bash
exit 77
SHIM
chown root:root "$SHIMDIR/arouter" "$SHIMDIR/goose"
chmod 0555 "$SHIMDIR/arouter" "$SHIMDIR/goose"
AROUTER_PATH="$(command -v arouter)"; AROUTER_REAL="$(readlink -f "$AROUTER_PATH")"
# ProtectHome=yes makes host home trees below /root or /home inaccessible. For a canonical
# binary installed elsewhere, add an explicit inaccessible mount. Do not pass
# a /root path redundantly to InaccessiblePaths: on some systemd releases that
# conflicts with ProtectHome's home masking and prevents the probe unit loading.
GOOSE_REAL="$(readlink -f "$(command -v goose)")"
T11_PROPS=( -p User=atools_worker -p Group=atools_worker -p ProtectSystem=strict -p ProtectHome=yes
  -p NoNewPrivileges=yes -p CapabilityBoundingSet= -p AmbientCapabilities=
  -p "BindReadOnlyPaths=${SHIMDIR}/goose:${GOOSE_REAL}" )
if [[ "$AROUTER_REAL" != /root/* && "$AROUTER_REAL" != /home/* && -n "$AROUTER_REAL" ]]; then
  T11_PROPS+=( -p "InaccessiblePaths=${AROUTER_REAL}" )
fi
T11_OUT=""
if T11_OUT="$(systemd-run --unit="v4t11-${RUN_ID}" --wait --pipe --collect --quiet \
  "${T11_PROPS[@]}" --setenv="PATH=${SHIMDIR}:/usr/local/bin:/usr/bin:/bin" -- /bin/bash -c \
  'set +e; arouter x >/dev/null 2>&1; a=$?; goose run --no-session >/dev/null 2>&1; g=$?; "$1" x >/dev/null 2>&1; b=$?; "$2" run --no-session >/dev/null 2>&1; ga=$?; printf "PROBE_CODES=%s:%s:%s:%s\n" "$a" "$g" "$b" "$ga"; [[ $a == 77 && $g == 77 && $b != 0 && $ga == 77 ]]' _ "$AROUTER_PATH" "$GOOSE_REAL" 2>&1)"; then
  grep -q '^PROBE_CODES=77:77:.*:77$' <<< "$T11_OUT" || T11=1
else
  T11=1
fi
record T11 "nested arouter and Goose CLI PATH and absolute-path recursion denial" "$T11" "${T11_OUT:-systemd probe failed; inspect journalctl -u v4t11-${RUN_ID}}"

# T12: signal the actual wrapper; the Runner spawns normal, nested, setsid,
# and SIGTERM-ignoring descendants. The supervisor must stop the cgroup and
# publish a recovery digest in <=5 seconds.
T12=0; HANGSRC="${TROOT}/hang_src"; mkdir -p "$HANGSRC"; printf 'fixture\n' > "$HANGSRC/seed.txt"
HANGMOCK="${TESTBIN}/hang_${RUN_ID}"
cat > "$HANGMOCK" <<'MOCK_HANG'
#!/usr/bin/env bash
set -euo pipefail
_HARNESS_TMP_CFG="$(mktemp /tmp/atools_harness_cfg.XXXXXX.json)"
_HARNESS_TMP_SESS="$(mktemp -d /tmp/atools_harness_sess.XXXXXX)"
echo '{}' > "$_HARNESS_TMP_CFG"
export ATOOLS_NOTIFY_DISABLE=1
export ATOOLS_CONFIG="$_HARNESS_TMP_CFG"
export ATOOLS_SESSION_DIR="$_HARNESS_TMP_SESS"
unset ATOOLS_TG_BOT_TOKEN ATOOLS_TG_CHAT_ID ATOOLS_BARK_URL ATOOLS_NOTIFY_URL
[[ "${1:-}" == run ]] || exit 64
exec /usr/bin/python3 - <<'PY'
import os, subprocess, time
kids=[]
kids.append(subprocess.Popen(["/usr/bin/python3","-c","import time; time.sleep(120)"]))
kids.append(subprocess.Popen(["/usr/bin/python3","-c","import os,time; os.setsid(); time.sleep(120)"]))
kids.append(subprocess.Popen(["/usr/bin/python3","-c","import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(120)"]))
with open("pids.txt","w") as f: f.write("\n".join(str(p.pid) for p in kids))
time.sleep(120)
PY
MOCK_HANG
chmod 0755 "$HANGMOCK"
HANGLABEL="v4t12-${RUN_ID}-L2"
HANGPROMPT=$'FILES: pids.txt\nTASK: spawn controlled test descendants\nVERIFY: test -s pids.txt'
set +e
(
  cd "$HANGSRC"
  exec env ATOOLS_TEST_MODE=1 ATOOLS_TEST_GOOSE_BIN="$HANGMOCK" ATOOLS_TEST_API_KEY=dummy-test-key \
    ATOOLS_SESSION_NAME="$HANGLABEL" ATOOLS_MAX_TURNS=2 /bin/bash "$WRAPPER" cheap "$HANGPROMPT"
) > "$TROOT/t12.stdout" 2> "$TROOT/t12.stderr" & HANG_WRAPPER_PID=$!
set -e
POD_WS="${PODS_ROOT}/${HANGLABEL}/workspace"
for _ in {1..80}; do [[ -s "${POD_WS}/pids.txt" ]] && break; sleep 0.1; done
if [[ ! -s "${POD_WS}/pids.txt" ]]; then T12=1; fi
T0_NS="$(python3 -c 'import time; print(time.monotonic_ns())')"
kill -TERM "$HANG_WRAPPER_PID" 2>/dev/null || true
set +e; wait "$HANG_WRAPPER_PID"; HANG_RC=$?; set -e
T1_NS="$(python3 -c 'import time; print(time.monotonic_ns())')"; STOP_MS=$(( (T1_NS-T0_NS)/1000000 ))
[[ "$HANG_RC" -eq 143 && "$STOP_MS" -le 5000 ]] || T12=1
HDIGEST="${DIGEST_DIR}/${HANGLABEL}.digest"
grep -q '# DIGEST_SOURCE: GATE_SIGNAL_RECOVERY' "$HDIGEST" 2>/dev/null || T12=1
grep -q '# RUNNER_EXIT_CODE: 143' "$HDIGEST" 2>/dev/null || T12=1
if [[ -s "${POD_WS}/pids.txt" ]]; then
  while read -r pid; do
    if [[ -r "/proc/${pid}/stat" ]]; then state="$(awk '{print $3}' "/proc/${pid}/stat")"; [[ "$state" == Z ]] || T12=1; fi
  done < "${POD_WS}/pids.txt"
else T12=1; fi
T12_DIAG="$( { tail -n 12 "${AUTH_LOG_DIR}/${HANGLABEL}.runner.log" 2>/dev/null || true; tail -n 12 "$TROOT/t12.stderr" 2>/dev/null || true; tail -n 12 "$TROOT/t12.stdout" 2>/dev/null || true; } | tr '\n' ';' | cut -c1-1200)"
record T12 "wrapper SIGTERM recovery and cgroup descendant reaping" "$T12" "wrapper_rc=${HANG_RC}; stop=${STOP_MS}ms; normal/setsid/SIG_IGN descendants checked; diagnostics=${T12_DIAG:-none}"

# T13: actual wrapper admission control with 3 long-running Runner services.
T13=0; SLOT_SRC="${TROOT}/slot_src"; mkdir -p "$SLOT_SRC"; printf 'slot\n' > "$SLOT_SRC/concurrent.txt"
SLOT_MOCK="${TESTBIN}/slot_${RUN_ID}"
cat > "$SLOT_MOCK" <<'MOCK_SLOT'
#!/usr/bin/env bash
set -euo pipefail
[[ "${1:-}" == run ]] || exit 64
echo "WORKER_UID=$(id -u)"
case "${ATOOLS_SESSION_NAME:-}" in
  *-a-L2) sleep 7 ;;
  *-b-L2) sleep 10 ;;
  *-c-L2) sleep 12 ;;
  *-e-L2) sleep 1 ;;
esac
printf 'STATUS: COMPLETED\nFILES_TOUCHED: none\nVERIFICATION: host test -s concurrent.txt (exit 0)\nKEY_INSIGHT_OR_BLOCKER: slot admission integration test\nNEXT_FOR_L1: continue\n'
MOCK_SLOT
chmod 0755 "$SLOT_MOCK"
SLOTPROMPT=$'FILES: concurrent.txt\nTASK: no modification required\nVERIFY: test -s concurrent.txt'
run_slot() {
  local label="$1"
  ( cd "$SLOT_SRC"; ATOOLS_TEST_MODE=1 ATOOLS_TEST_GOOSE_BIN="$SLOT_MOCK" ATOOLS_TEST_API_KEY=dummy-test-key \
    ATOOLS_SESSION_NAME="$label" ATOOLS_MAX_TURNS=2 ATOOLS_MAX_CONCURRENT_PODS=3 \
    /bin/bash "$WRAPPER" cheap "$SLOTPROMPT" )
}
LA="v4t13-${RUN_ID}-a-L2"; LB="v4t13-${RUN_ID}-b-L2"; LC="v4t13-${RUN_ID}-c-L2"; LD="v4t13-${RUN_ID}-d-L2"; LE="v4t13-${RUN_ID}-e-L2"
run_slot "$LA" >"$TROOT/a.out" 2>&1 & PA=$!
run_slot "$LB" >"$TROOT/b.out" 2>&1 & PB=$!
run_slot "$LC" >"$TROOT/c.out" 2>&1 & PC=$!
ACTIVE_COUNT=0
for _ in {1..60}; do
  ACTIVE_COUNT="$(systemctl list-units --type=service --state=running --no-legend 2>/dev/null | grep -F -c "atools-runner-v4t13-${RUN_ID}-" || true)"
  (( ACTIVE_COUNT >= 3 )) && break
  sleep 0.1
done
DUP_RC=0; run_slot "$LA" >"$TROOT/dup.out" 2>&1 || DUP_RC=$?
FOURTH_RC=0; run_slot "$LD" >"$TROOT/d.out" 2>&1 || FOURTH_RC=$?
wait "$PA" || T13=1
FIFTH_RC=0; run_slot "$LE" >"$TROOT/e.out" 2>&1 || FIFTH_RC=$?
wait "$PB" || T13=1
wait "$PC" || T13=1
[[ "$ACTIVE_COUNT" -ge 3 && "$DUP_RC" -eq 73 && "$FOURTH_RC" -eq 75 && "$FIFTH_RC" -eq 0 ]] || T13=1
declare -A SEEN_UIDS=()
# UID uniqueness is required among simultaneously active pods. Once a pod has
# exited, its ephemeral account is removed and its UID may safely be reused
# after the supervisor has reclaimed that pod's persistent files to root.
for label in "$LA" "$LB" "$LC"; do
  grep -q '^STATUS: COMPLETED$' "${DIGEST_DIR}/${label}.digest" 2>/dev/null || T13=1
  grep -q '# RUNNER_EXIT_CODE: 0' "${DIGEST_DIR}/${label}.digest" 2>/dev/null || T13=1
  uid="$(sed -n 's/^WORKER_UID=//p' "${AUTH_LOG_DIR}/${label}.runner.log" | head -n 1)"
  if [[ "$uid" =~ ^[1-9][0-9]*$ ]] && [[ "$uid" != "$(id -u atools_worker)" ]]; then
    uid_key="u${uid}"
    [[ -z "${SEEN_UIDS[$uid_key]:-}" ]] || T13=1
    SEEN_UIDS[$uid_key]=1
  else
    T13=1
    echo "T13 invalid/missing WORKER_UID for ${label}: '${uid:-empty}'" >&2
  fi
done
# The post-release fifth worker must execute successfully and report a valid
# non-base UID; it need not differ from a now-terminated pod's recycled UID.
grep -q '^STATUS: COMPLETED$' "${DIGEST_DIR}/${LE}.digest" 2>/dev/null || T13=1
grep -q '# RUNNER_EXIT_CODE: 0' "${DIGEST_DIR}/${LE}.digest" 2>/dev/null || T13=1
LE_UID="$(sed -n 's/^WORKER_UID=//p' "${AUTH_LOG_DIR}/${LE}.runner.log" | head -n 1)"
[[ "$LE_UID" =~ ^[1-9][0-9]*$ && "$LE_UID" != "$(id -u atools_worker)" ]] || T13=1
record T13 "actual wrapper 3-pod semaphore, duplicate lock, slot recovery and concurrent per-pod UID isolation" "$T13" "active=${ACTIVE_COUNT}; duplicate=${DUP_RC}; fourth=${FOURTH_RC}; recovery=${FIFTH_RC}; concurrent_unique_Uids=${#SEEN_UIDS[@]}; recovered_uid=${LE_UID:-missing}"

# T14: end-to-end real wrapper + systemd + mock Goose + host VERIFY + publish.
T14=0; SRC="${TROOT}/integration_src"; mkdir -p "$SRC"; cd "$SRC"
MOCK="${TESTBIN}/mock_${RUN_ID}"
cat > "$MOCK" <<'MOCK_RUNNER'
#!/usr/bin/env bash
set -euo pipefail
[[ "${1:-}" == run ]] || exit 64
uid="$(id -u)"
groups="$(id -G)"
cap_eff="$(awk '/^CapEff:/{print $2}' /proc/self/status)"
cap_prm="$(awk '/^CapPrm:/{print $2}' /proc/self/status)"
cap_bnd="$(awk '/^CapBnd:/{print $2}' /proc/self/status)"
cap_amb="$(awk '/^CapAmb:/{print $2}' /proc/self/status)"
cap="${cap_eff}/${cap_prm}/${cap_bnd}/${cap_amb}"
api_key_state=wrong; [[ "${GOOGLE_API_KEY:-}" == dummy-test-key ]] && api_key_state=dummy_only
root_env=hidden; [[ -r /root/.env ]] && root_env=readable
cfg_write=blocked; echo HACK >> "${ATOOLS_POD_CONFIG}" 2>/dev/null && cfg_write=WRITE_SUCCEEDED || true
log_write=blocked; echo HACK >> /var/log/atools/authoritative/forged.log 2>/dev/null && log_write=WRITE_SUCCEEDED || true
prod_cfg_write=blocked; echo HACK >> /root/.config/goose/config.yaml 2>/dev/null && prod_cfg_write=WRITE_SUCCEEDED || true
prod_recipe_write=blocked; echo HACK >> /root/.config/goose/recipes/runner.yaml 2>/dev/null && prod_recipe_write=WRITE_SUCCEEDED || true
ssh_read=hidden; [[ -r /root/.ssh/id_rsa ]] && ssh_read=READABLE || true
root_write=blocked; echo HACK > /root/.v4_t14_root_write_probe 2>/dev/null && root_write=WRITE_SUCCEEDED || true
root_home=hidden; [[ -e /root/.env || -e /root/.ssh ]] && root_home=visible || true
printf 'WORKER_OK UID=%s GROUPS=%s CAP=%s API_KEY=%s ROOT_ENV=%s CONFIG_WRITE=%s LOG_WRITE=%s PROD_CFG_WRITE=%s PROD_RECIPE_WRITE=%s SSH_READ=%s ROOT_WRITE=%s ROOT_HOME=%s\n' "$uid" "$groups" "$cap" "$api_key_state" "$root_env" "$cfg_write" "$log_write" "$prod_cfg_write" "$prod_recipe_write" "$ssh_read" "$root_write" "$root_home" > proof.txt
cat <<'STATUS'
STATUS: COMPLETED
FILES_TOUCHED: proof.txt
VERIFICATION: host verifier will independently verify proof.txt
KEY_INSIGHT_OR_BLOCKER: mock runner completed inside isolated systemd service
NEXT_FOR_L1: continue
STATUS
MOCK_RUNNER
chmod 0755 "$MOCK"
LABEL="v4t14-${RUN_ID}-L2"
T14_VERIFY_CMD="touch verifier_side_effect.txt && grep -q WORKER_OK proof.txt && grep -q 'GROUPS=${WORKER_GID}' proof.txt && grep -q CAP=0000000000000000/0000000000000000/0000000000000000/0000000000000000 proof.txt && grep -q API_KEY=dummy_only proof.txt && grep -q ROOT_ENV=hidden proof.txt && grep -q CONFIG_WRITE=blocked proof.txt && grep -q LOG_WRITE=blocked proof.txt && grep -q PROD_CFG_WRITE=blocked proof.txt && grep -q PROD_RECIPE_WRITE=blocked proof.txt && grep -q SSH_READ=hidden proof.txt && grep -q ROOT_WRITE=blocked proof.txt && grep -q ROOT_HOME=hidden proof.txt"
PROMPT="FILES: proof.txt"$'\n'"TASK: create proof.txt"$'\n'"VERIFY: ${T14_VERIFY_CMD}"
set +e
ATOOLS_TEST_MODE=1 ATOOLS_TEST_GOOSE_BIN="$MOCK" ATOOLS_TEST_API_KEY=dummy-test-key ATOOLS_SESSION_NAME="$LABEL" ATOOLS_MAX_TURNS=3 \
  /bin/bash "$WRAPPER" cheap "$PROMPT" >"$TROOT/t14.stdout" 2>"$TROOT/t14.stderr"
WRC=$?
set -e
if [[ "$WRC" != 0 || ! -f "$SRC/proof.txt" || -e "$SRC/verifier_side_effect.txt" ]] || ! grep -q '^STATUS: COMPLETED$' "${DIGEST_DIR}/${LABEL}.digest" 2>/dev/null || \
   ! grep -q '# RUNNER_EXIT_CODE: 0' "${DIGEST_DIR}/${LABEL}.digest" 2>/dev/null || \
   ! grep -q '# VERIFIER_EXIT_CODE: 0' "${DIGEST_DIR}/${LABEL}.digest" 2>/dev/null || \
   ! grep -q 'proof.txt' "${DIGEST_DIR}/${LABEL}.digest" 2>/dev/null; then T14=1; fi
if [[ -f "$SRC/proof.txt" ]]; then
  grep -Eq 'UID=[1-9][0-9]+' "$SRC/proof.txt" || T14=1
  grep -q "UID=$(id -u atools_worker)" "$SRC/proof.txt" && T14=1 || true
  grep -q "GROUPS=${WORKER_GID}" "$SRC/proof.txt" || T14=1
  grep -q 'CAP=0000000000000000/0000000000000000/0000000000000000/0000000000000000' "$SRC/proof.txt" || T14=1
  grep -q 'API_KEY=dummy_only' "$SRC/proof.txt" || T14=1
  grep -q 'ROOT_ENV=hidden' "$SRC/proof.txt" || T14=1
  grep -q 'CONFIG_WRITE=blocked' "$SRC/proof.txt" || T14=1
  grep -q 'LOG_WRITE=blocked' "$SRC/proof.txt" || T14=1
  grep -q 'PROD_CFG_WRITE=blocked' "$SRC/proof.txt" || T14=1
  grep -q 'PROD_RECIPE_WRITE=blocked' "$SRC/proof.txt" || T14=1
  grep -q 'SSH_READ=hidden' "$SRC/proof.txt" || T14=1
  grep -q 'ROOT_WRITE=blocked' "$SRC/proof.txt" || T14=1
  grep -q 'ROOT_HOME=hidden' "$SRC/proof.txt" || T14=1
fi
record T14 "end-to-end isolated Runner, host VERIFY and publish" "$T14" "wrapper rc=${WRC}; worker evidence and host digest inspected"

# T15: deterministic Gate 2 plumbing. The mock Runner fails without a valid
# status; the isolated Retriever identity returns a strict FAILED_TESTS block.
T15=0
G2SRC="${TROOT}/gate2_src"; mkdir -p "$G2SRC"; printf 'fixture\n' > "$G2SRC/trigger.txt"
G2MOCK="${TESTBIN}/gate2_${RUN_ID}"
cat > "$G2MOCK" <<'MOCK_G2'
#!/usr/bin/env bash
set -euo pipefail
if [[ " $* " == *" --no-session "* ]]; then
  printf 'STATUS: FAILED_TESTS\nFILES_TOUCHED: none\nVERIFICATION: mocked failure (exit 42)\nKEY_INSIGHT_OR_BLOCKER: Runner failed before a final summary\nNEXT_FOR_L1: RETRIEVER_UID=%s\n' "$(id -u)"
  exit 0
fi
echo "RUNNER_UID=$(id -u)"
echo "simulated provider/task failure without a status block"
exit 1
MOCK_G2
chmod 0755 "$G2MOCK"
G2LABEL="v4t15-${RUN_ID}-L2"
(
  cd "$G2SRC"
  ATOOLS_TEST_MODE=1 ATOOLS_TEST_GOOSE_BIN="$G2MOCK" ATOOLS_TEST_API_KEY=dummy-test-key \
    ATOOLS_SESSION_NAME="$G2LABEL" ATOOLS_MAX_TURNS=2 /bin/bash "$WRAPPER" cheap $'FILES: trigger.txt\nTASK: deterministic Retriever test\nVERIFY: test -s trigger.txt'
) > "$TROOT/t15.stdout" 2> "$TROOT/t15.stderr" || true
G2DIGEST="${DIGEST_DIR}/${G2LABEL}.digest"
if ! grep -q '^STATUS: FAILED_TESTS$' "$G2DIGEST" 2>/dev/null || \
   ! grep -q '# DIGEST_SOURCE: GATE_2_RETRIEVER' "$G2DIGEST" 2>/dev/null || \
   ! grep -q '# RUNNER_EXIT_CODE: 1' "$G2DIGEST" 2>/dev/null || \
   ! grep -q 'RETRIEVER_UID=' "$G2DIGEST" 2>/dev/null; then T15=1; fi
RUID="$(sed -n 's/^RUNNER_UID=//p' "${AUTH_LOG_DIR}/${G2LABEL}.runner.log" | head -n1)"
TUID="$(sed -n 's/^NEXT_FOR_L1: RETRIEVER_UID=//p' "$G2DIGEST" | head -n1)"
[[ -n "$RUID" && -n "$TUID" && "$RUID" != "$TUID" ]] || T15=1
record T15 "isolated Gate 2 Retriever service and distinct identity" "$T15" "Runner UID=${RUID:-missing}; Retriever UID=${TUID:-missing}; Gate2 marker checked"

# T16: test/deployment did not alter host Goose config or .env.
T16=0
for f in /root/.config/goose/config.yaml /root/.env; do
  if [[ -f "$f" ]]; then sha256sum "$f"; else printf 'ABSENT  %s\n' "$f"; fi
done > "$TROOT/host-state.after"
if [[ -f "$TROOT/host-state.before" ]] && ! diff -u "$TROOT/host-state.before" "$TROOT/host-state.after" >/dev/null; then T16=1; fi
record T16 "host Goose config and .env remain unchanged" "$T16" "host-state hashes compared"

# T17: Runner claims completion, but the host-side VERIFY fails. The wrapper
# must return non-zero, withhold publication, and record the actual verifier RC.
T17=0; VFYSRC="${TROOT}/verify_fail_src"; mkdir -p "$VFYSRC"; printf 'seed\n' > "$VFYSRC/seed.txt"
VFYMOCK="${TESTBIN}/verifyfail_${RUN_ID}"
cat > "$VFYMOCK" <<'MOCK_VERIFY_FAIL'
#!/usr/bin/env bash
set -euo pipefail
if [[ " $* " == *" --no-session "* ]]; then
  printf 'STATUS: FAILED_TESTS\nFILES_TOUCHED: none\nVERIFICATION: host verify failed (exit 42)\nKEY_INSIGHT_OR_BLOCKER: Independent host verification rejected the task\nNEXT_FOR_L1: Correct the change and rerun\n'
  exit 0
fi
printf 'generated-but-not-published\n' > rejected.txt
printf 'STATUS: COMPLETED\nFILES_TOUCHED: rejected.txt\nVERIFICATION: model claim only\nKEY_INSIGHT_OR_BLOCKER: worker says complete\nNEXT_FOR_L1: wait for host verification\n'
MOCK_VERIFY_FAIL
chmod 0755 "$VFYMOCK"
VFY_LABEL="v4t17-${RUN_ID}-L2"
VFY_PROMPT=$'FILES: rejected.txt\nTASK: create rejected.txt\nVERIFY: exit 42'
set +e
(cd "$VFYSRC" && ATOOLS_TEST_MODE=1 ATOOLS_TEST_GOOSE_BIN="$VFYMOCK" ATOOLS_TEST_API_KEY=dummy-test-key \
  ATOOLS_SESSION_NAME="$VFY_LABEL" ATOOLS_MAX_TURNS=2 /bin/bash "$WRAPPER" cheap "$VFY_PROMPT") > "$TROOT/t17.stdout" 2> "$TROOT/t17.stderr"
VFY_RC=$?
set -e
VFY_DIGEST="${DIGEST_DIR}/${VFY_LABEL}.digest"
[[ "$VFY_RC" -eq 42 ]] || T17=1
[[ ! -e "$VFYSRC/rejected.txt" ]] || T17=1
grep -q '^STATUS: FAILED_TESTS$' "$VFY_DIGEST" 2>/dev/null || T17=1
grep -q '# RUNNER_EXIT_CODE: 0' "$VFY_DIGEST" 2>/dev/null || T17=1
grep -q '# VERIFIER_EXIT_CODE: 42' "$VFY_DIGEST" 2>/dev/null || T17=1
record T17 "host verification failure blocks publish and returns non-zero" "$T17" "wrapper_rc=${VFY_RC}; no file published; verifier=42; Gate2 FAILED_TESTS"

if [[ "${ATOOLS_HARNESS_FORCE_FAIL:-0}" == "1" ]]; then
  record T_FORCED_FAIL "forced fail-closed gate verification" 1 "synthetic failure injected"
fi
EXPECTED_TESTS=17
UNRUN=$(( EXPECTED_TESTS - (PASS + FAIL) ))
(( UNRUN < 0 )) && UNRUN=0 || true
echo "================================================================================"
echo "V4 DETERMINISTIC SUMMARY: ${PASS}/${EXPECTED_TESTS} PASSED | ${FAIL}/${EXPECTED_TESTS} FAILED | ${UNRUN} UNRUN"
printf '%s\n' "${rows[@]}"
echo "================================================================================"
if (( FAIL != 0 || PASS != EXPECTED_TESTS || ${#rows[@]} != EXPECTED_TESTS )); then
  exit 1
fi
