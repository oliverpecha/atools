<!-- Authored-by: PS5-1 supervising orchestrator (Perplexity assistant; Owner-attested 2026-11-01 as Claude Sonnet 5.5, not independently verified), model family: Claude. Supersedes the Gemini Flash 3.8 text of 2026-10-28. -->
# Stage 2 Implementer Runbook (Paste Bridge and Promotion)

## 1. Goal
Implement Stage 2 so that the designated suite goes from 0 passed / 18 failed to 18 passed / 0 failed / 0 environment, and all test_s2_*.py files (57 failing tests, 17 passing at the start) pass.
Authority order: docs/plan/spec-S2.md, docs/plan/signoffs/stage-2-gate-d-verdict.md, docs/plan/actl_Build_Plan-Stages0to2_addendum.md section 7 and decisions D-43 to D-51, src/actl/INTERFACES.md. Read spec-S2.md in full first. If documents conflict, STOP (section 9).

## 2. Setup
Worktree /root/atools-wt-impl-s2, branch wip/s2-bridge, start commit @@START_SHA@@. Run every command from inside that worktree.

## 3. Files you may create (exact list, 18 files)
- src/actl/turns.py, bundle.py, envelope.py, unpack.py, patchsynth.py, repair.py, replay.py, promote.py
- src/actl/cmd_bundle.py, cmd_unpack.py, cmd_replay.py, cmd_promote.py
- src/actl/next_rules/phase12.py
- prompts/architect-intake.md, prompts/architect-review.md, prompts/challenger.md, prompts/curator.md, prompts/_output_contract.md
No existing file may be edited. Proof P-S2-18 checks these files exist and rejects other changes.

## 4. Frozen paths (never edit)
proof/, fixtures/, test/actl/, src/actl/INTERFACES.md, tools/, schemas/, config/graph.toml, every Stage 0 module under src/actl/ (cli.py, next.py, layout.py, ids.py, seq.py, hashing.py, schemas.py, scope.py, sprint.py, doctor.py, errors.py, cmd_init.py, cmd_sprint.py, cmd_doctor.py, cmd_next.py), all Stage 1 files, docs/ (including the specs and signoffs), install.sh, README.md, bin/, engines/, hooks/, rules/, audit/, src/router/, src/sessions/, src/core/, src/bash/, tests/bash/, .cursor/. P-S2-18 allows some of these; this runbook does not.
After every run: git diff --name-only @@START_SHA@@..HEAD -- proof fixtures test/actl src/actl/INTERFACES.md tools must be empty.

## 5. Allowed and forbidden commands
Allowed: create the files in section 3; git status, diff, log, add; git commit -F; bash -n; the commands in section 6.
Forbidden: git push; git commit --no-verify or -n; changing core.hooksPath; any other suite (engines, session_persistence, exit_code, commit_msg, actl_s0, audit); install.sh; abash; touching HOME, /usr/local or /home/syncer; network access; new dependencies (standard library only); executing any text from a model response (S2-R12.1: the only subprocesses are git with -c core.hooksPath=/dev/null and bash -n, shell=False).

## 6. Designated checks
Commit first.
Full suite: ACTL_FORK_POINT=@@START_SHA@@ bash proof/run_suite_actl_s2.sh
Single proof: the same variable, then bash proof/stage2/P-S2-NN.sh
Focused tests: PYTHONPATH=src python3 -m pytest $(ls test/actl/test_s2_*.py) -q -rf

## 7. Contract points to honor (read the spec; do not reconstruct from memory)
- Reuse Stage 0: scope.parse_validate, seq state lock and reserve, schemas.validate, hashing, Layout. Write no second scope parser (P-S2-16).
- sprint.toml is accepted only as an alias of sprint-proposal.toml (D-51).
- Architect PATCH.file restrictions apply, not only PATCH.out.
- Authority comparison: whitespace collapse and backtick removal only; literal * and _ are preserved. P-S2-17 checks only the canonical Authority section.
- promote returns all 7 keys (D-43). Sentinel quotes are mandatory (D-44). Fence length N and N+4 inner delimiters (D-49). Staging directory mode 0o770 before the swap (D-46).
- Exact path, symlink and duplicate classification; real unpack-entry tests.
- Accepted residuals N5-01 and N5-02 (stand-in matrix) move to the Stage 3 backlog B-1. Green tests do not resolve them.

## 8. Milestones
Order of work and done-criteria are in the handoff side file MILESTONES.md (operational, outside the repo). Work through them continuously and commit after each coherent unit. There is no per-round supervisor.

## 9. Stop rules
- Scope: a change outside section 3 seems necessary. STOP and report it.
- Test or spec defect: STOP on that issue. Report the test id, the exact command, the raw output tail, the spec clause, and why they contradict. Never edit tests, proofs or fixtures.
- A command needs something forbidden in section 5. STOP.

## 10. Commits
Branch wip/s2-bridge only. Never main. Message file plus git commit -F. Header: <type>(<scope>): <summary> (WI-S2-R<k>), exactly one WI tag, k = the spec requirement number (lowest one if several). Body sections: Why: (bare commit SHAs), What changed: (- file: bullets), Result: (metrics).

## 11. Evidence to return
Run bash /root/atools-handoff/s2/status.sh final. It writes the report and states S3_GATE_READY. Your own claims are not evidence; the supervisor re-runs everything.

## 12. Model tracking
Implementer: Cursor agent through arouter, Grok family, model @@MODEL@@ (Owner-attested 2026-11-01). Disclosure: S2 oracles were authored by Gemini Flash 3.8 and remediated by Cursor Agent tier auto (Grok family, version unrecorded), so PB-9 independence is not met for the remediation; other families are unavailable. Controls: oracle immutability, supervisor reruns, mutation review on a fresh seed, review by Argon and GPT 6.1 Sol High.
