# D-52 maintenance lane: D-28 delta review

Date: 2026-10-31.
Reviewed integration HEAD: a5fde5d33dec33e916f0cf735453e6a165d66d35.
Baseline main: ff2c187ab0ccd36162df81ded70b10a46a348e3a.

## Authors and reviewer

- Maintenance-lane amendment and documentation reconciliation:
  Perplexity assistant; underlying model not disclosed.
- Original asessions/arouter feature: Cursor Agent session.
- Independent reviewer: self-reported GPT-6, underlying GPT-6,
  family OpenAI.
- Review source: d28_round5_review_response.md, supplied to the
  supervising assistant; the original response was not found under
  that filename in Sync when this record was prepared.
- This document paraphrases the review; it is not the original response.

## Verdict

Round 5: ACCEPT, zero blockers.
Earlier rounds 1 through 4 were REJECT; the final reviewer closed
R4-01, R4-02 and NEW-04 and identified no new blocker.

## Accepted scope

- Maintenance lane: exact files bin/arouter and bin/asessions;
  recursive subtrees src/router/, src/sessions/, src/core/, engines/.
- Integration-mode lane modifications, deletions and rename-source handling.
- Exact blob authorization for proof/run_suite_exit_code.sh:
  8fd8b34de533a6640ee5ce99242a331cd551b3ed.
- Replacement tracked-file canary in P-S0-02.
- S0-R16 JSON-retention reconciliation across the addendum, reference
  runner template, Stage 0 specification, runbook and Guide.
- Existing P-S0-02 self-exemption remains disclosed and unchanged.
- gated and gcode are not admitted to this lane.

## Reported verification

Plain main and the integration result had matching outcomes:
- P-S0-02: exit 0.
- Engines: 5 passed, 0 failed.
- Persistence: 6 passed, 0 failed.
- Exit-code: 10 passed, 0 failed.
- Commit-message: 16 passed, 0 failed.
- Stage 0: 19 passed, 0 failed, 0 environment.
- Pytest: 78 failed, 907 passed; sorted failing IDs identical.
- Audit: 49 passed, 0 failed, 18 skipped, 2 warnings.
- Audit self-test: passed.
- Installed hook comparisons: no differences.
- Smoke: 14 Python parses, 6 engine syntax checks, 8 imports,
  and both CLI help checks succeeded.
- Path probes: 20 rows matched their expected results.

These are supplied execution results, not reviewer-executed tests.

## Remaining advisories and limitations

- Addendum F5 remains historical measured text describing the
  implementation before S0-R16, not a current requirement.
- The 78 existing pytest failures and two audit warnings remain
  baseline limitations; this review does not resolve them.
- The reviewer did not execute the repository or independently
  recompute object hashes or authenticate the execution logs.
- PB-5 and D-28 approvals remain process controls; P-S0-02 does not
  automatically enforce those process steps.

## Commit sequence reviewed

- 69359f8: maintenance lane, exit-code pin and tracked canary.
- 846157d: D-52, S0-R2.6 and Owner approval.
- b7fb6cd: asessions-name-time integration merge.
- a5fde5d: S0-R16 documentation reconciliation.
