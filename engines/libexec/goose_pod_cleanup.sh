#!/usr/bin/env bash
# Pod identity and wrapper cleanup helpers (sourced by engines/goose.sh)
# shellcheck shell=bash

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
