#!/usr/bin/env python3
# Gate-local deflake of a proof copy inside a scratch clone: printf '%s\n' "${arr[@]:-}" | grep -qx 'x'
# false-fails under `set -o pipefail` when grep -q exits early and printf dies of SIGPIPE.
# Replaces each such pipeline with a pipe-free membership test. Semantics are identical.
import re, sys
p = sys.argv[1]; s = open(p).read()
SQ, DQ = chr(39), chr(34)
pat = re.compile("printf " + SQ + "%s\\\\n" + SQ + " " + DQ + r"\$\{(\w+)\[@\]:-\}" + DQ + r" \| grep -qx " + SQ + "([^" + SQ + "]*)" + SQ)
new, n = pat.subn(lambda m: "has_line " + SQ + m.group(2) + SQ + " " + DQ + "${" + m.group(1) + "[@]:-}" + DQ, s)
if n == 0:
    print("deflake: nothing to do (no SIGPIPE-prone pattern found)"); sys.exit(0)
anchor = 'rc=0; bad() { echo "FAIL: $*"; rc=1; }'
if new.count(anchor) != 1:
    print("deflake: helper anchor not found; proof left unmodified"); sys.exit(3)
helper = 'has_line() { local x="$1" e; shift; for e in "$@"; do [[ "$e" == "$x" ]] && return 0; done; return 1; }  # gate-local, replaces printf|grep -qx (SIGPIPE under pipefail)'
new = new.replace(anchor, anchor + "\n" + helper)
open(p, "w").write(new); print(f"deflake: replaced {n} printf|grep -qx patterns in {p}")
