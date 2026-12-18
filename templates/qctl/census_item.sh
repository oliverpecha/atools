#!/usr/bin/env bash
# Census helper: bash census_item.sh <campaign dir> "<item title>" '<file name glob, e.g. g2_closure.py>' '<grep -E pattern for the relevant lines>'
# Read-only. Appends to <campaign dir>/census.txt and prints. Repo: /root/atools (override with R=).
set -u; C=${1:?campaign dir}; T=${2:?title}; G=${3:?file glob}; P=${4:?pattern}; R=${R:-/root/atools}
cd "$R" || exit 1
{
echo; echo "################ $T"
files=$(git ls-files | grep -E "(^|/)$(printf '%s' "$G" | sed 's/\./\\./g')$" | grep -v '^test/')
[ -n "$files" ] || echo "NO FILE MATCHES $G (try: git ls-files | grep -i <word>)"
for f in $files; do
  echo "-- $f ($(wc -l < "$f")L)  recent commits:"; git log --oneline -3 -- "$f" | sed 's/^/     /'
  echo "-- matching lines:"; grep -nE "$P" "$f" | cut -c1-170 | head -60
  b=$(basename "$f" .py)
  echo "-- tests mentioning $b:"; grep -rlE "$b" test --include='*.py' | head -10 | sed 's/^/     /'
done
echo "-- already done? check the matching lines and the tests above before writing a prompt."
} 2>&1 | tee -a "$C/census.txt"
