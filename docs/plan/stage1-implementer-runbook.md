<!-- Authored-by: PS5-1 supervising orchestrator (Perplexity assistant; Owner-attested 2026-11-01 as Claude Sonnet 5.5, not independently verified), model family: Claude -->
# Stage 1 Implementer Runbook (Verifier and Implementer Loop)

## 1. Goal
Implement Stage 1 so that the designated suite goes from 0 passed / 33 failed to 33 passed / 0 failed / 0 environment, and the four focused test files (21 failing tests at the start) pass.
Authority order: docs/plan/spec-S1.md, docs/plan/signoffs/stage-1-gate-d-verdict.md, docs/plan/actl_Build_Plan-Stages0to2_addendum.md section 6, src/actl/INTERFACES.md. Read spec-S1.md in full before writing code. If documents conflict, STOP (section 8). Do not choose a convenient reading.

## 2. Setup
Worktree /root/atools-wt-impl-s1, branch wip/s1-verifier, start commit @@START_SHA@@. Run every command from inside that worktree.

## 3. Files you may create or modify (exact list)
- src/actl/verify.py, src/actl/stage.py, src/actl/session.py
- src/actl/cmd_verify_impl.py, src/actl/cmd_dispatch_impl.py, src/actl/cmd_wait.py, src/actl/cmd_selftest.py
- src/actl/guards/*.py (files directly in that directory, one per guard G1 to G6, names per addendum 6.2 and INTERFACES.md)
- src/actl/next_rules/phase3.py
- config/forbidden.toml, config/secrets.toml
- skills/actl-implementer/SKILL.md (new top-level skills directory; must satisfy S1-R8 and proof P-S1-19)
- Existing files, minimal edits only: src/core/config.py and src/sessions/storage.py, solely to resolve the Cursor home from ATOOLS_CURSOR_HOME (default unchanged).
Proof P-S1-02 enforces this list exactly. Any other changed path fails it.

## 4. Frozen paths (never edit)
proof/, fixtures/, test/actl/, src/actl/INTERFACES.md, tools/, schemas/, config/graph.toml, every other file under src/actl/ (cli.py, next.py, layout.py, ids.py, seq.py, hashing.py, schemas.py, scope.py, sprint.py, doctor.py, errors.py, cmd_init.py, cmd_sprint.py, cmd_doctor.py, cmd_next.py), all Stage 2 files, docs/, install.sh, README.md, bin/, engines/, hooks/, rules/, audit/, src/router/, src/bash/, tests/bash/, .cursor/. The atools-repair skill is not modified.
After every run: git diff --name-only @@START_SHA@@..HEAD -- proof fixtures test/actl src/actl/INTERFACES.md tools must be empty.

## 5. Allowed and forbidden commands
Allowed: edit the files in section 3; git status, diff, log, add; git commit -F; bash -n; the commands in section 6.
Forbidden: git push; git commit --no-verify or -n; changing core.hooksPath; running any other suite (engines, session_persistence, exit_code, commit_msg, actl_s0, audit); install.sh; abash; touching HOME, /usr/local or /home/syncer; network access; new dependencies (standard library only); starting real agent sessions (proofs use fixtures/golden/stubs).

## 6. Designated checks
Commit first. P-S1-02 fails on a dirty tree. Never set ACTL_S1_AUTHORING_PIN.
Full suite: ACTL_S1_VALIDATE_MODE=implementation ACTL_S1_BASE_SHA=@@START_SHA@@ bash proof/run_suite_actl_s1.sh
Single proof: the same variables, then bash proof/stage1/P-S1-NN.sh
Focused tests: PYTHONPATH=src python3 -m pytest test/actl/test_guards_s1.py test/actl/test_next_phase3.py test/actl/test_session_s1.py test/actl/test_verify_s1.py -q -rf

## 7. Milestones
Order of work and done-criteria are in the handoff side file MILESTONES.md (operational, outside the repo). Work through them continuously and commit after each coherent unit. There is no per-round supervisor.

## 8. Stop rules
- Scope: a change outside section 3 seems necessary. STOP and report it.
- Test or spec defect: STOP on that issue. Report the test id, the exact command, the raw output tail, the spec clause, and why they contradict. Never edit tests, proofs, fixtures or INTERFACES.md.
- A command needs something forbidden in section 5. STOP.

## 9. Commits
Branch wip/s1-verifier only. Never main. Message file plus git commit -F. Header: <type>(<scope>): <summary> (WI-S1-R<k>), exactly one WI tag, k = the spec requirement number (lowest one if several). Body sections: Why: (bare commit SHAs), What changed: (- file: bullets), Result: (metrics).

## 10. Evidence to return
Run bash /root/atools-handoff/s1/status.sh final. It writes the report and states S3_GATE_READY. Your own claims are not evidence; the supervisor re-runs everything.

## 11. Model tracking
Implementer: Cursor agent through arouter, Grok family, model @@MODEL@@ (Owner-attested 2026-11-01). Disclosure: Grok-family agents authored the Stage 1 oracle remediation, so PB-9 author independence is not met; other families are unavailable. Controls: oracle immutability, supervisor reruns, mutation review on a fresh seed, review by Argon and GPT 6.1 Sol High.
