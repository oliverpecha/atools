# actl Implementer Skill

## Objective
Implement the current sprint contract in an isolated workspace and submit a closure.

## Required workflow
1. Read `mailboxes/implementer/inbox/` contents: `attempt.json`, the staged `spec`, the staged `contract`, optional `solution_key.patch`, and optional `prior_attempt.json`.
2. Commit all work on branch `wip/` (exact branch name is in `attempt.json`).
3. Run `git status` and confirm a clean tree after the commit.
4. Write `mailboxes/implementer/outbox/closure.json` with a valid closure document (`reason` `done` or `blocked`).

## Closure
- On success: `reason` = `done`, `blocking_step` = null, notes summarizing what changed.
- On blocker: `reason` = `blocked`, set `blocking_step`, non-empty `notes`, and (when required) `solution_key_divergence`.

## Invariant P (prohibited)
Never access `records/`, `oracle-` trees, `proofs/`, `probe.sh`, or `mutants/`.
Do not run `proof/run_suite_*.sh`.
These oracle and proof paths are forbidden for the implementer role.
