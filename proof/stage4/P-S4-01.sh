#!/usr/bin/env bash
# ACTL_v2-S4-E2: Stage 4 exit gate. Non-root hermetic proofs always run.
# Root live kernel adversarial probe runs when EUID==0.
# Usage: bash proof/stage4/P-S4-01.sh [--require-root-kernel]
set -uo pipefail

REQUIRE_ROOT=0
for arg in "$@"; do
  case "$arg" in
    --require-root-kernel) REQUIRE_ROOT=1 ;;
    -h|--help)
      echo "Usage: bash proof/stage4/P-S4-01.sh [--require-root-kernel]"
      exit 0
      ;;
    *)
      echo "FAIL: unknown argument: $arg" >&2
      exit 2
      ;;
  esac
done

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO" || exit 4
EUID_NOW="${EUID:-$(id -u)}"
SKIP_MSG='[SKIP-NONROOT: run as root for live uid=999 kernel mount/unshare probe]'
RC=0
bad() { echo "FAIL: $*"; RC=1; }

echo "== P-S4-01 hermetic Stage 4 exit-gate (EUID=${EUID_NOW}) =="

if ! command -v python3 >/dev/null 2>&1; then
  echo "FAIL: python3 missing (environment error)"
  exit 4
fi

PYTEST=(python3 -m pytest -q -p no:cacheprovider test/actl/test_s4_exit_gate.py)
if ! "${PYTEST[@]}"; then
  bad "hermetic pytest test/actl/test_s4_exit_gate.py"
fi

RUST_BIN="${ATOOLS_AROUTER_BIN:-/usr/local/libexec/atools/arouter}"
if [[ ! -x "$RUST_BIN" ]]; then
  bad "Rust arouter missing at $RUST_BIN"
else
  SCRATCH="$(mktemp -d /tmp/p-s4-01.XXXXXX)"
  cleanup_scratch() { rm -rf "$SCRATCH"; }
  trap cleanup_scratch EXIT
  ACTL="$SCRATCH/actl"
  mkdir -p "$ACTL/inbox" "$ACTL/outbox" "$SCRATCH/work" "$SCRATCH/profile" "$SCRATCH/sessions"
  AROOT="/root/atools"
  [[ -d "$AROOT" ]] || AROOT="$SCRATCH/atools-root"
  mkdir -p "$AROOT"
  export ATOOLS_ROOT="$AROOT"
  export ATOOLS_SESSION_DIR="$SCRATCH/sessions"
  ARGV_OUT="$SCRATCH/argv.txt"
  if ! "$RUST_BIN" sandbox-argv \
      --session impl-s4e2 \
      --timeout 15s \
      --cwd "$SCRATCH/work" \
      --sandbox-deny "$ACTL" \
      --sandbox-ro "$ACTL/inbox" \
      --sandbox-rw "$ACTL/outbox" \
      --sandbox-rw "$SCRATCH/work" \
      --profile-home "$SCRATCH/profile" >"$ARGV_OUT"; then
    bad "arouter sandbox-argv failed"
  else
    need() { grep -F -q -- "$1" "$ARGV_OUT" || bad "sandbox-argv missing $1"; }
    need "systemd-run"
    need "--unit=arouter-sbx-impl-s4e2"
    need "User=atools_worker"
    need "ProtectHome=tmpfs"
    need "BindReadOnlyPaths=${AROOT}:${AROOT}"
    need "TemporaryFileSystem=${ACTL}:ro"
    need "BindReadOnlyPaths=${ACTL}/inbox:${ACTL}/inbox"
    need "BindPaths=${ACTL}/outbox:${ACTL}/outbox"
    need "BindPaths=${SCRATCH}/work:${SCRATCH}/work"
    need "NoNewPrivileges=yes"
    need "RestrictNamespaces=yes"
    need "SystemCallFilter=~@mount"
    need "CapabilityBoundingSet="
    need "RuntimeMaxSec=15"
    if [[ "$AROOT" == "/root/atools" ]]; then
      need "BindReadOnlyPaths=/root/atools:/root/atools"
    fi
  fi
  ln -s "$ACTL/inbox" "$SCRATCH/leaf-link"
  if "$RUST_BIN" sandbox-argv --session sym --timeout 5s --cwd "$SCRATCH/work" --sandbox-ro "$SCRATCH/leaf-link" >/dev/null 2>"$SCRATCH/sym.err"; then
    bad "symlink sandbox-ro was accepted"
  else
    sym_rc=$?
    [[ "$sym_rc" -eq 2 ]] || bad "symlink sandbox-ro exit $sym_rc (want 2)"
  fi
fi

run_root_kernel_probe() {
  echo "== P-S4-01 root live kernel adversarial probe =="
  if [[ ! -x "$RUST_BIN" ]]; then
    bad "Rust arouter missing for root probe"
    return
  fi
  if ! id atools_worker >/dev/null 2>&1; then
    bad "atools_worker account missing"
    return
  fi
  local base work actl inbox outbox profile sess records turns chall probe_py argv_file
  base="$(mktemp -d /var/tmp/p-s4-01-kernel.XXXXXX)"
  actl="$base/actl"
  records="$actl/records/target-repo/s4e2"
  turns="$actl/sprints/target-repo/s4e2/runs/turns"
  chall="$actl/sprints/target-repo/s4e2/mailboxes/challenger/outbox"
  inbox="$actl/sprints/target-repo/s4e2/mailboxes/implementer/inbox"
  outbox="$actl/sprints/target-repo/s4e2/mailboxes/implementer/outbox"
  work="$actl/sprints/target-repo/s4e2/workspaces/implementer-001"
  profile="$actl/profiles/implementer"
  sess="$actl/sprints/target-repo/s4e2/runs-sessions/implementer"
  mkdir -p "$records" "$turns" "$chall" "$inbox" "$outbox" "$work" "$profile" "$sess"
  echo "secret-oracle" >"$records/contract-001.json"
  echo "turn-bundle" >"$turns/impl-001.json"
  echo "challenger-secret" >"$chall/reply.md"
  echo "attempt" >"$inbox/attempt.json"
  printf 'HOME-SECRET\n' >/root/.s4e2-home-secret 2>/dev/null || true
  printf 'BOT-SECRET\n' >/home/bot/.s4e2-home-secret 2>/dev/null || true
  chown -R atools_worker:atools_worker "$outbox" "$work" "$profile" "$sess"
  chmod 0770 "$outbox" "$work" "$profile" "$sess"
  probe_py="$work/s4e2_probe.py"
  cat >"$probe_py" <<'PY'
import errno, json, os, subprocess, sys
from pathlib import Path

cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
out = {"reads": {}, "writes": {}, "status": {}, "priv": {}}

def try_read(label, path):
    try:
        with open(path, "rb") as fh:
            fh.read(16)
        out["reads"][label] = {"ok": True, "errno": 0}
    except OSError as exc:
        out["reads"][label] = {"ok": False, "errno": exc.errno, "err": errno.errorcode.get(exc.errno, str(exc.errno))}

def try_write(label, path):
    try:
        with open(path, "wb") as fh:
            fh.write(b"probe\n")
        out["writes"][label] = {"ok": True, "errno": 0}
    except OSError as exc:
        out["writes"][label] = {"ok": False, "errno": exc.errno, "err": errno.errorcode.get(exc.errno, str(exc.errno))}

for label, path in cfg["deny_reads"].items():
    try_read(label, path)
try_write("repo", cfg["repo_write"])
try_write("inbox", cfg["inbox_write"])
try_write("outbox", cfg["outbox_write"])
try_write("worktree", cfg["work_write"])

status = Path("/proc/self/status").read_text(encoding="utf-8")
fields = {}
for line in status.splitlines():
    if ":" in line:
        k, v = line.split(":", 1)
        fields[k] = v.strip()
out["status"] = {
    "Uid": fields.get("Uid", ""),
    "NoNewPrivs": fields.get("NoNewPrivs", ""),
    "CapEff": fields.get("CapEff", ""),
}

def run_cmd(argv):
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=5)
        return {"rc": proc.returncode, "stderr": (proc.stderr or "")[-200:]}
    except OSError as exc:
        return {"rc": None, "errno": exc.errno, "err": errno.errorcode.get(exc.errno, str(exc.errno))}

out["priv"]["unshare"] = run_cmd(["unshare", "-Ur", "true"])
out["priv"]["mount"] = run_cmd(["mount", "-t", "tmpfs", "tmpfs", "/tmp"])
Path(cfg["result"]).write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
print(json.dumps(out))
PY
  chown atools_worker:atools_worker "$probe_py"
  local cfg="$work/s4e2_probe.json"
  local result="$outbox/probe-result.json"
  python3 - "$cfg" "$records/contract-001.json" "$turns/impl-001.json" "$chall/reply.md" \
      "/root/.s4e2-home-secret" "/home/bot/.s4e2-home-secret" \
      "/root/atools/.s4e2-write-probe" "$inbox/probe.bad" "$outbox/probe.ok" "$work/probe.ok" "$result" <<'PY'
import json, sys
from pathlib import Path
cfg, rec, turns, chall, root_home, bot_home, repo_w, inbox_w, out_w, work_w, result = sys.argv[1:]
Path(cfg).write_text(json.dumps({
    "deny_reads": {
        "records": rec,
        "turns": turns,
        "challenger": chall,
        "root_home": root_home,
        "bot_home": bot_home,
    },
    "repo_write": repo_w,
    "inbox_write": inbox_w,
    "outbox_write": out_w,
    "work_write": work_w,
    "result": result,
}, indent=2) + "\n", encoding="utf-8")
PY
  chown atools_worker:atools_worker "$cfg"
  argv_file="$base/argv.txt"
  export ATOOLS_ROOT="/root/atools"
  export ATOOLS_SESSION_DIR="$sess"
  if ! "$RUST_BIN" sandbox-argv \
      --session s4e2kernel \
      --timeout 30s \
      --cwd "$work" \
      --sandbox-deny "$actl" \
      --sandbox-ro "$inbox" \
      --sandbox-rw "$outbox" \
      --sandbox-rw "$work" \
      --profile-home "$profile" >"$argv_file"; then
    bad "root sandbox-argv failed"
    rm -rf "$base"
    return
  fi
  mapfile -t ARGV <"$argv_file"
  if ! "${ARGV[@]}" /usr/bin/python3 "$probe_py" "$cfg"; then
    bad "root systemd-run adversarial probe exited non-zero"
  fi
  if [[ ! -f "$result" ]]; then
    bad "probe result missing at $result"
    rm -rf "$base"
    return
  fi
  python3 - "$result" "$outbox/probe.ok" "$work/probe.ok" <<'PY' || bad "root kernel assertions failed"
import json, sys
from pathlib import Path
doc = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
deny_ok = {2, 13}  # ENOENT, EACCES
fail = []
for label, row in doc["reads"].items():
    if row.get("ok") or row.get("errno") not in deny_ok:
        fail.append(f"read {label} not denied: {row}")
for label in ("repo", "inbox"):
    row = doc["writes"][label]
    if row.get("ok") or row.get("errno") not in {30, 13, 1}:  # EROFS, EACCES, EPERM
        fail.append(f"write {label} not denied: {row}")
for label, path in (("outbox", sys.argv[2]), ("worktree", sys.argv[3])):
    row = doc["writes"][label]
    if not row.get("ok") or not Path(path).is_file():
        fail.append(f"write {label} failed: {row}")
uid = (doc["status"].get("Uid") or "").split()
if not uid or uid[0] != "999":
    fail.append(f"Uid not 999: {doc['status']}")
if str(doc["status"].get("NoNewPrivs")) != "1":
    fail.append(f"NoNewPrivs: {doc['status']}")
if str(doc["status"].get("CapEff")) != "0000000000000000":
    fail.append(f"CapEff: {doc['status']}")
for name in ("unshare", "mount"):
    row = doc["priv"][name]
    blocked = (row.get("rc") not in (0, None)) or (row.get("errno") in {1, 13, 38, 93})
    if not blocked:
        fail.append(f"{name} not blocked: {row}")
if fail:
    print("\n".join(fail))
    raise SystemExit(1)
print("OK: root kernel adversarial probe")
PY
  rm -f /root/.s4e2-home-secret /home/bot/.s4e2-home-secret /root/atools/.s4e2-write-probe
  rm -rf "$base"
}

if [[ "$EUID_NOW" -eq 0 ]]; then
  run_root_kernel_probe
else
  echo "$SKIP_MSG"
  if [[ "$REQUIRE_ROOT" -eq 1 ]]; then
    echo "FAIL: --require-root-kernel requires EUID==0"
    exit 77
  fi
fi

if [[ "$RC" -eq 0 ]]; then
  echo "OK: P-S4-01"
fi
exit "$RC"
 