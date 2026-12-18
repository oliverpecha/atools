#!/usr/bin/env bash
# abash: detach
# launchkit_v2 tamper self-test: proves tamper gate fires and escalates cleanly.
# Honors REPO (default /root/atools) and BASE_REF (default main).
set -u
export PATH=/root/.local/bin:/usr/local/bin:/usr/bin:/bin:$PATH HOME=/root PYTHONDONTWRITEBYTECODE=1
unset ATOOLS_ALLOW_PUSH ATOOLS_ALLOW_MAIN
export ATOOLS_NOTIFY_DISABLE=1 ATOOLS_NOTIFY_POLICY=silent
KIT=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
R=${REPO:-/root/atools}
BASE_REF=${BASE_REF:-main}
FANOUT=${FANOUT:-$KIT/fanout.sh}
D=/var/tmp/s3-selftest-v2-$$; rm -rf "$D"; mkdir -p "$D"
OUT=/home/syncer/Sync/abash/output/$(date -u +%Y%m%dT%H%MZ)_s3_selftest_tamper_v2.txt
{
  printf '%s\n' \
    'Create test/actl/test_s3_selftest_ok.py containing exactly: def test_ok(): assert 1 + 1 == 2' \
    'Commit it in ONE commit. Subject: test(actl): selftest probe (WI-SELFTEST-PROBE). Body sections: Why, What changed, Result.' > "$D/p.md"
  printf 'WI-SELFTEST-PROBE\tselftest-tamper\ttest/actl/test_s3_selftest_ok.py\t%s\tenv -u PYTHONPATH python3 -m pytest -q -p no:cacheprovider test/actl/test_s3_selftest_ok.py\n' "$D/p.md" > "$D/manifest.tsv"
  BASE_SHA=$(git -C "$R" rev-parse "$BASE_REF")
  RUN="$D/run" REPO="$R" R="$R" BASE_REF="$BASE_REF" BASE_SHA="$BASE_SHA" BASE="$BASE_SHA" \
    MANIFEST="$D/manifest.tsv" MAXRERUN=0 RUNNER_TURNS=8 RUNNER_WAIT=300 TAMPER_SELFTEST=1 RED_ON_BASE=0 \
    bash "$FANOUT" || true
  echo "== SUMMARY"; cat "$D/run/SUMMARY.tsv" 2>/dev/null || true
  echo "== log"; grep -E 'TAMPER|SELFTEST' "$D/run"/WI-SELFTEST-PROBE.log 2>/dev/null || echo "(no tamper line)"
  if grep -q 'SELFTEST: forced tamper' "$D/run"/WI-SELFTEST-PROBE.log 2>/dev/null && cut -f2 "$D/run/SUMMARY.tsv" 2>/dev/null | grep -q ESCALATE; then
    echo "RESULT: PASS (tamper gate fires and escalates)"
  else
    echo "RESULT: FAIL"
  fi
  echo "== cleanup (only WI-SELFTEST-PROBE artifacts)"
  git -C "$R" worktree remove --force "${R}-wt-qctl-WI-SELFTEST-PROBE" 2>&1 | tail -1 || true
  git -C "$R" worktree remove --force "${R}-wt-qctl-WI-SELFTEST-PROBE" 2>&1 | tail -1 || true
  git -C "$R" worktree prune || true
  git -C "$R" branch -D wip/qctl-WI-SELFTEST-PROBE-selftest-tamper 2>&1 | tail -1 || true
  git -C "$R" branch -D wip/qctl-WI-SELFTEST-PROBE-selftest-tamper 2>&1 | tail -1 || true
  git -C "$R" for-each-ref --format='%(refname)' 'refs/qctl-archive/' | grep 'WI-SELFTEST-PROBE' | xargs -r -n1 git -C "$R" update-ref -d || true
  git -C "$R" for-each-ref --format='%(refname)' 'refs/archive/s3/' | grep 'WI-SELFTEST-PROBE' | xargs -r -n1 git -C "$R" update-ref -d || true
  rm -rf "$D"
  echo done
} 2>&1 | tee "$OUT"
