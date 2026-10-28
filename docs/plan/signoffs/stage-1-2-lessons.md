# Stage 1-2 lessons

Author: Cursor-S1 (Grok 4.6), model family Grok / xAI.
Date: 2026-10-28. Docs only. O-numbers are assigned at Stage 3 authoring;
this file does not edit the addendum.

## Lessons

| ID | Lesson |
|---|---|
| L1 | Owner-run reproduction before fixing any runtime-behavior blocker. Gate D B1 (assign f.write on open wb) was Owner-refuted in one minute on VPS CPython 3.12.3. |
| L2 | Challenger diff base = last commit that challenger reviewed. The challenger re-verifies its own blockers. Do not put preflight opinions in the challenger prompt. |
| L3 | Pre-register before the round: blocker definition; materiality rule (honest but sloppy implementer; oracle-mimicking variants are ADVISORY); frozen advisories; scope = files changed since the last reviewed commit; evidence standard (concrete counterexample, quoted lines). |
| L4 | Saturation rule: three rounds of only same-oracle variants means change method or waive with a signoff. P-S1-24 took rounds 7 to 15 and grew from 283 to 1087 lines. |
| L5 | Observe I/O ordering via strace, not patched Python functions. |
| L6 | Authors self-sweep the four defect classes before Gate D. |
| L7 | Classify by the last FAIL: line. Keep ASSERT / IMPORT / SETUP / ENV separate. Record the expected class per stand-in. |
| L8 | Never print an unconditional OK. Require raw git diff --stat in the evidence. |
| L9 | Integrate authoring branches by --no-ff on an integration branch and re-run the S0 suite, the per-stage allowlist proof, and the audit on the merge result. |
| L10 | Record the challenger model as it self-reports. Do not substitute a UI label. |
| L11 | Agent reports are not evidence. Only raw command output is evidence. |

## Backlog (B-1..B-5)

| ID | Item |
|---|---|
| B-1 | Stage 3 qualification stand-in matrix (empty, always-pass, always-fail, conforming stubs). Deterministic. Can gate. |
| B-2 | Scheduled adversarial review step via bridge/arouter after qualification. Non-deterministic, advisory, round cap, materiality and saturation rules, Owner ruling. |
| B-3 | Shared strace observation helper for ordering / durability proofs. |
| B-4 | Shared last-FAIL classifier library for suite runners. |
| B-5 | Scripted merge-gate for the manual merge checks (S0, per-stage allowlist proof, audit). |
