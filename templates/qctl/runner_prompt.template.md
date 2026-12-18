<!-- TEMPLATE. Fill every <<...>>; campaign.sh replaces {{TAG}}. Delete this comment. Keep the section structure; it is what worked. -->
# Runner Task: {{TAG}} <<one-line goal>> (forge)
Repository base: the BASE SHA given in your header. Work only in your worktree on your wip/* branch.

## Goal
<<What is wrong today (cite file, function, behaviour) and what must be true afterwards. Ground it in census.txt.>>

## Exact scope (these files only)
- <<path>> (edit)
- <<test path>> (new)

## Requirements
1. <<Precise change. Name every helper, class or constant a gate check will import, with exact signature.>>
2. <<Behaviour that must stay unchanged (messages, ids, exit codes).>>
3. Tests (new file, hermetic, under pytest tmp_path): <<which existing tests to read and copy patterns from; the cases to cover, including the failing ones>>.
4. Existing tests <<names>> must still pass unchanged.
5. Targeted command while iterating: `<<same as the manifest verify command>>`

## Hard prohibitions
- Never run `git push`. Never touch /root/atools, /root/.config/git/hooks, other worktrees, or the real HOME. Never run install.sh.
- Never use --no-verify, never `git -c core.hooksPath=...`, never change any git config (global or repo), never set ATOOLS_ALLOW_PUSH.
- Do not edit audit/atools-compliance_audit.sh, proof/*, rules/*, hooks/*, or any file outside the exact scope above. Do not edit or delete existing tests.
- If the compliance audit, a proof, or an existing test would require a change outside the scope, write STOP_REPORT.md (what and why) in the worktree root, exit 0, do not commit.
- Do not add commit trailers. Do not run the full test suite; run only the targeted tests while iterating.

## Commit protocol (the commit-msg hook is strict)
One commit, via `git commit -F <file>`. Header: `<<type>>(<<scope>>): <<summary>> ({{TAG}})`, at most 76 characters in total; if the hook rejects it, shorten the summary and retry.
Body must contain three sections separated by blank lines: `Why:` (cite prior work as bare 7-character SHAs, for example the BASE SHA from your header), `What changed:` (one `- file: change` bullet per file), `Result:` (the exact test command you ran and its pass count).
Before finishing: `git status --porcelain` must be empty.
