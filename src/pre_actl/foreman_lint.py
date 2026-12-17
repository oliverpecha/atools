#!/usr/bin/env python3
"""foreman_lint.py: refuse Foreman-delivered abash scripts that act on the main repo beyond their declared class.
Header (first 12 lines):  # abash-class: read-only | kit-write | campaign-write | owner-action
  read-only       writes only under /tmp, /var/tmp and its abash receipt; no git writes on the main repo
  kit-write       read-only + writes under /home/syncer/Sync/pre-actl/, /var/lib/pre-actl/, and /root/atools/src/pre_actl/
  campaign-write  kit-write + campaign namespace in the main repo: refs/qctl-archive/*, refs/s3-archive/*, refs/archive/qctl/*, refs/archive/s3/*, wip/qctl-* and wip/s3-* branches, *-wt-qctl-* and *-wt-s3-* worktrees
  owner-action    anything, but only if the script checks an Owner marker pre-created for its exact sha256 (owner_ok + sha256sum)
Here-document bodies are data and skipped, unless fed to bash, sh or source.
A line ending in `# lint-allow: <reason>` is skipped and counted in the receipt.
Git commands aimed at a scratch clone ($D, $D1, $D2, $W/..., /tmp, /var/tmp) are ignored.
Heuristic text lint: a speed bump against accidents, not a sandbox. Exit 0 clean, 1 violations, 2 usage."""
import re, shlex, sys
SCR = re.compile(r'(\$\{?D[0-9]?\}?\b|\$\{?W\}?\b|\$\{?SCRATCH\w*\}?|/var/tmp/|/tmp/|\$\{?wt\}?\b)')
ALWAYS = {'merge','push','reset','commit','rebase','cherry-pick','apply','am','stash','clean','checkout','switch','restore','gc','prune','pull','revert','filter-branch','replace','notes','fetch','init','clone-into'}
def cls_of(L):
    for l in L[:12]:
        m = re.match(r'#\s*abash-class:\s*([a-z-]+)', l)
        if m: return m.group(1)
def git_calls(s):
    for m in re.finditer(r'\bgit\b([^|;&\n]*)', s):
        try: toks = shlex.split(m.group(1), posix=True)
        except ValueError: toks = m.group(1).split()
        toks = [t.strip('"\'`()') for t in toks]
        opts = []; i = 0; target = ''
        while i < len(toks) and toks[i].startswith('-'):
            if toks[i] == '-C' and i + 1 < len(toks): target = toks[i + 1]; i += 2; continue
            if toks[i] == '-c' and i + 1 < len(toks): opts.append(toks[i + 1]); i += 2; continue
            i += 1
        if i < len(toks): yield target, toks[i], toks[i + 1:], opts, m.group(0)
def allowed_campaign(sub, args, raw):
    a = ' '.join(args)
    archive = r'(^|\s)(-d\s+)?refs/(qctl-archive/|s3-archive/|archive/(qctl|s3)/)'
    if sub == 'update-ref': return bool(re.search(archive, a)) and 'refs/heads' not in a
    if sub == 'branch':
        if re.search(r'(^|\s)(-D|-d|--delete)\b', a) or not a.startswith('-'):
            return ('wip/qctl-' in a or 'wip/s3-' in a) and 'main' not in a.split()
    if sub == 'worktree':
        if args[:1] == ['prune']: return True
        if args[:1] in (['remove'], ['add']):
            return '-wt-qctl-' in a or '-wt-s3-' in a or '$wt' in a
    return False
ALLOWED_LINES = []
def lint(path, force=None):
    L = open(path, errors='replace').read().split('\n'); cls = force or cls_of(L); bad = []
    if cls not in ('read-only', 'kit-write', 'campaign-write', 'owner-action'): return [(0, 'missing or unknown "# abash-class:" header')]
    text = '\n'.join(L)
    if cls == 'owner-action':
        if not (re.search(r'owner_ok', text) and re.search(r'sha256sum', text)): bad.append((0, 'owner-action must check an owner_ok marker equal to its own sha256'))
        return bad
    skip = None
    for i, l in enumerate(L, 1):
        s = l.strip()
        if skip is not None:
            if s == skip: skip = None
            continue
        m = re.search(r'<<-?\s*[\'"]?(\w+)[\'"]?', s)
        if m and not re.search(r'(^|[;&|(\s])(bash|sh|source)\s+(-\S+\s+)*(-\s+)?<<', s):
            skip = m.group(1)
        if not s or s.startswith('#'): continue
        if re.search(r'#\s*lint-allow:\s*\S', s): ALLOWED_LINES.append((i, s[:70])); continue
        if re.search(r'ATOOLS_ALLOW_(PUSH|MAIN)\s*=', s) or re.search(r'export\s+ATOOLS_ALLOW', s): bad.append((i, 'sets ATOOLS_ALLOW_* outside owner-action'))
        if '--no-verify' in s and not s.lstrip().startswith(('echo', 'printf', 'grep')): bad.append((i, '--no-verify'))
        for target, sub, args, opts, raw in git_calls(s):
            if SCR.search(target) or (not target and SCR.search(raw)): continue
            if any(o.startswith('core.hooksPath') for o in opts) and not any('/dev/null' in o for o in opts): bad.append((i, 'core.hooksPath override on the main repo'))
            a = ' '.join(args)
            if sub in ALWAYS: bad.append((i, 'git %s on the main repo: %s' % (sub, s[:80]))); continue
            if sub == 'tag' and not re.search(r'(^|\s)(-l|--list)\b', a) and a: bad.append((i, 'git tag write on the main repo')); continue
            if sub in ('update-ref', 'symbolic-ref', 'remote'):
                if not (cls == 'campaign-write' and allowed_campaign(sub, args, raw)): bad.append((i, 'git %s on the main repo: %s' % (sub, s[:80])))
            elif sub == 'branch':
                is_read = (not args) or re.search(r'(^|\s)(--list|-l|--show-current|-a|-r|-v|-vv|--contains|--merged|--no-merged)\b', a)
                if not is_read and not (cls == 'campaign-write' and allowed_campaign(sub, args, raw)): bad.append((i, 'git branch write on the main repo: %s' % s[:80]))
            elif sub == 'worktree':
                if args[:1] != ['list'] and not (cls == 'campaign-write' and allowed_campaign(sub, args, raw)): bad.append((i, 'git worktree write on the main repo: %s' % s[:80]))
            elif sub == 'config':
                if re.search(r'(--global|--local|--add|--unset|--replace-all|--system)', a) or (len([x for x in args if not x.startswith('-')]) >= 2 and not re.search(r'--get', a)): bad.append((i, 'git config write: %s' % s[:80]))
        if cls == 'read-only' and re.search(r'(^|[;&|{(]\s*)(rm|mv|cp|tee|sed\s+-i|chmod|chown|ln|mkdir|touch)\s', s) and not re.search(r'(/tmp/|/var/tmp/|\$OUT\b|\$\{?OUTDIR|abash/output|\$\{?D[0-9]?\}?|/dev/null)', s): bad.append((i, 'filesystem write in a read-only script: %s' % s[:80]))
    return bad
if __name__ == '__main__':
    args = sys.argv[1:]; force = None
    if args[:1] == ['--class'] and len(args) >= 3: force = args[1]; args = args[2:]
    if not args: print(__doc__); sys.exit(2)
    rc = 0
    for p in args:
        v = lint(p, force)
        if v:
            rc = 1; print('LINT FAIL ' + p)
            for n, m in v: print('  line %s: %s' % (n, m))
        else: print('LINT OK   ' + p + ('' if force is None else '  (class forced: %s)' % force) + ('' if not ALLOWED_LINES else '  [%d line(s) with lint-allow]' % len(ALLOWED_LINES)))
    sys.exit(rc)
