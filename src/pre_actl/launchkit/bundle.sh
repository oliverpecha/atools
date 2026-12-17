#!/usr/bin/env bash
# pre-actl campaign bundle: one RAG-friendly Markdown file per campaign run.
# Usage: bundle.sh <campaign dir> [<output dir>]    (output dir defaults to the newest campaign output/<stamp>)
# Writes <campaign dir>/bundles/<stamp>_<campaign>_BUNDLE.md (the only file visible there); older bundles move to bundles/archives/. Read-only on the repo.
set -u
C=${1:?campaign dir}; O=${2:-$(ls -dt "$C"/output/*/ 2>/dev/null | head -1)}; O=${O%/}
[ -d "$O" ] || { echo "no output dir under $C"; exit 1; }
PYTHONDONTWRITEBYTECODE=1 C="$C" O="$O" REPO="${REPO:-/root/atools}" BASE_REF="${BASE_REF:-}" BASE_SHA="${BASE_SHA:-}" python3 - <<'PY'
import os, re, subprocess, datetime, glob
C, O, R = os.environ["C"], os.environ["O"], os.environ["REPO"]
base_ref = os.environ.get("BASE_REF") or "main"
base_sha = os.environ.get("BASE_SHA") or ""
if not base_sha and os.path.exists(f"{O}/KIT_PINS.txt"):
    for ln in open(f"{O}/KIT_PINS.txt", errors="replace"):
        m = re.search(r"BASE_SHA=([0-9a-f]{40})", ln)
        if m: base_sha = m.group(1)
        mr = re.search(r"BASE_REF=(\S+)", ln)
        if mr and not os.environ.get("BASE_REF"): base_ref = mr.group(1)
base_expr = base_sha or base_ref
name = os.path.basename(C.rstrip("/")); now = datetime.datetime.now(datetime.timezone.utc)
stamp = now.strftime("%Y%m%dT%H%MZ"); ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")
def clean(t): return ANSI.sub("", t).replace("\r", "")
def sh(cmd):
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True, cwd=R)
    return clean(r.stdout + r.stderr)
def rd(p, cap=None, tail=None):
    try: t = clean(open(p, errors="replace").read())
    except Exception as e: return f"(unreadable: {e})"
    if tail: t = "\n".join(t.splitlines()[-tail:])
    if cap and len(t) > cap: t = t[:cap] + f"\n... (truncated, {len(t)} bytes total)"
    return t
docs = []
def doc(title, role, summary, entities, parts):
    docs.append((title, role, summary, entities, [(n, t) for n, t in parts if t and t.strip()]))
def fence(did, title, sub, text):
    out, lines = ["~~~~text"], text.rstrip("\n").splitlines()
    for i, l in enumerate(lines):
        if i % 50 == 0: out.append(f"[{did} | {title} | {sub} | L{i}]")
        out.append(l.replace("~~~~", "~ ~ ~ ~"))
    out.append("~~~~"); return "\n".join(out)
tsv = rd(f"{O}/RESULT.tsv"); tags = [l.split("\t")[0] for l in tsv.splitlines()[1:] if l.startswith("WI-")]
branches = [l.split("\t")[4] for l in tsv.splitlines()[1:] if l.startswith("WI-") and len(l.split("\t")) > 4 and l.split("\t")[4] not in ("-", "")]
exitc = rd(f"{O}/EXIT_CODE").strip()
reason_parts = []
run_dirs = sorted(glob.glob(f"{C}/run/*/"))
if run_dirs:
    latest = run_dirs[-1]
    for p in sorted(glob.glob(latest + "WI-*/reason.txt")):
        reason_parts.append((os.path.relpath(p, C), rd(p, cap=4500)))
doc("RESULT", "Campaign outcome and report tail", f"exit={exitc or 'n/a'}; items: {len(tags)}", ", ".join(tags),
    reason_parts + [("EXIT_CODE", exitc), ("RESULT.tsv", tsv), ("REPORT.txt (tail 120)", rd(f"{O}/REPORT.txt", tail=120))])
doc("DIAGNOSIS", "Census and diagnosis notes written during the campaign", "census.txt and diagnosis.txt if present", name,
    [(os.path.basename(p), rd(p, cap=30000)) for p in (f"{C}/census.txt", f"{C}/diagnosis.txt", f"{C}/census2.txt", f"{C}/census3.txt", f"{C}/census4.txt") if os.path.exists(p)])
parts = [("manifest.tsv", rd(f"{C}/manifest.tsv")), ("KIT_PINS.txt", rd(f"{O}/KIT_PINS.txt"))]
parts += [("prompts/" + os.path.basename(p), rd(p, cap=8000)) for p in sorted(glob.glob(f"{C}/prompts/*.md"))]
parts += [("checks/" + os.path.basename(p), rd(p, cap=4000)) for p in sorted(glob.glob(f"{C}/checks/*.sh"))]
doc("INPUTS", "Campaign inputs: manifest, prompts, checks, tool hashes", "what was asked and with which tool versions", ", ".join(tags), parts)
parts = []
for p in sorted(glob.glob(f"{O}/gate_*.txt")): parts.append((os.path.basename(p), rd(p, cap=6000)))
for p in sorted(glob.glob(f"{O}/check_*.txt")) + sorted(glob.glob(f"{O}/verify_*.txt")): parts.append((os.path.basename(p), rd(p, tail=40)))
doc("GATES", "Independent gate results per item and attempt", "scope, format, merge simulation, item verify, item checks", ", ".join(tags), parts)
parts = []
for rundir in sorted(glob.glob(f"{C}/run/*/")):
    rn = os.path.basename(rundir.rstrip("/"))
    parts.append((f"{rn}/SUMMARY.tsv", rd(rundir + "SUMMARY.tsv")))
    for lg in sorted(glob.glob(rundir + "*.log")): parts.append((f"{rn}/{os.path.basename(lg)}", "\n".join(l[:240] for l in rd(lg).splitlines()[-45:])))
    for f in sorted(glob.glob(rundir + "WI-*/reason.txt")):
        parts.append((f"{rn}/{os.path.relpath(f, rundir)}", rd(f, cap=4500)))
    for f in sorted(glob.glob(rundir + "WI-*/v*/*")):
        b = os.path.basename(f)
        if b in ("feedback.txt", "STOP_REPORT.md", "verdict.clean.txt"): parts.append((f"{rn}/{os.path.relpath(f, rundir)}", rd(f, cap=3500)))
        elif b == "console.tail.txt": parts.append((f"{rn}/{os.path.relpath(f, rundir)}", rd(f, cap=4500)))
doc("FANOUT", "Fan-out run data: summaries, item logs, feedback, stop reports, verdicts", "runner and verifier loop evidence", ", ".join(tags), parts)
parts = [(f"{base_ref} and status", sh(f"git rev-parse {base_expr}; git status -sb | head -5; git worktree list")),
         ("wip branches and archive refs", sh("git for-each-ref --format='%(refname) %(objectname:short) %(subject)' refs/heads/wip refs/qctl-archive refs/s3-archive refs/archive 2>/dev/null | head -60"))]
for b in branches: parts.append((f"{b} commits and stat", sh(f"git log --format='%h %an %s' {base_expr}..{b} | head -20; git diff --stat {base_expr}..{b} | tail -15")))
doc("REPO", "Repository state and branch summaries", "refs, worktrees, per-branch subjects and diff stats", ", ".join(branches), parts)
parts = []
for b in branches: parts.append((f"diff {b}", sh(f"git diff {base_expr}..{b}")[:90000]))
doc("DIFFS", "Full diffs of each campaign branch (bulk)", "code and tests as authored", ", ".join(branches), parts)
parts = []
for p in sorted(glob.glob(f"{O}/suite_*.txt")) + sorted(glob.glob(f"{O}/proof_*.txt")): parts.append((os.path.basename(p), rd(p, tail=6)))
doc("SUITES", "Suite and proof tails per gate (bulk)", "pass counts and proof verdicts", ", ".join(tags), parts)
out = [f"# BUNDLE: {name}", f"BUNDLE: pre-actl campaign {name} | run {os.path.basename(O)} | built {stamp}", "Docs: " + " | ".join(f"DOC-{i+1:02d} {d[0]}" for i, d in enumerate(docs)), ""]
for i, (title, role, summary, ent, parts) in enumerate(docs, 1):
    did = f"DOC-{i:02d}"
    out += [f"# {did}: {title}", f"ROLE: {role}", f"DATE: {now.strftime('%Y-%m-%d')}", f"ENTITIES: {ent[:300]}", f"SUMMARY: {summary}", ""]
    for sub, text in parts: out += [f"### [{did} | {title} | {sub}]", fence(did, title, sub, text), ""]
text = "\n".join(out) + "\n"
import shutil
bd = f"{C}/bundles"; ar = f"{bd}/archives"; os.makedirs(ar, exist_ok=True)
for f in glob.glob(f"{bd}/*.md"):
    t = os.path.join(ar, os.path.basename(f)); k = 1
    while os.path.exists(t): t = os.path.join(ar, os.path.basename(f) + f".dup{k}"); k += 1
    shutil.move(f, t)
dst = f"{bd}/{stamp}_{name}_BUNDLE.md"; open(dst, "w").write(text)
print(f"BUNDLE {len(text)/1024:.0f} KB -> {dst}")
PY
