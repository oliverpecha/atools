# Atools maintenance lane: Owner approval (D-52)

Date: 2026-10-31. Work items: WI-S0-PROOF (P-S0-02), WI-DOCS (decision and spec text), WI-TOOLS (the first change that uses the lane).

## Owner decision
The Owner approved the maintenance lane on 2026-10-31 ("maintance lane is sound" and the wish to upgrade gcode to atools and commit it without altering the locked scope; the Owner also ruled that parking the asessions branch is not an option).

## Problem
P-S0-02 applies the Stage 0 rule "existing files are modified only where named" (D-6, S0-R2.1) to every branch against the Stage 0 pin. wip/asessions-name-time modifies src/sessions/{cli,reader,storage}.py and proof/run_suite_exit_code.sh and failed P-S0-02 with four findings. Its negative self-check used a bin/arouter modification as canary, so tooling had no lawful lane.

## Decision (D-52)
- Lane paths: bin/arouter and bin/asessions (exact files); src/router/*, src/sessions/*, src/core/*, engines/* (nested paths included). src/core holds shared helpers of the atools CLIs (config paths, terminal colors and wrapping). Import check, a git grep run on the branch tip and repeated in the integration report: src/core is imported from src/router src/sessions ; there is no match in src/actl or bin/actl (a text search; dynamic imports are not covered).
- Inside the lane, in integration mode, files may be modified, deleted, or renamed away. A rename's destination counts as an added file (not gated, D-41); renaming a file into the lane from outside it is still rejected through its source path, unless the source is an existing deletion exception.
- Outside the lane nothing changes. audit/, hooks/, rules/, skills, install.sh, proof/, test/actl, fixtures, tools/ and src/actl are not in the lane, and the PB-2 frozen-path loop applies as before. For a modified frozen path P-S0-02 checks the exact path:blob pin; deleting or renaming a frozen path is rejected unless an existing deletion exception applies; added files are not gated in integration mode (D-41). The Owner's approval, the WI tag and the delta review that D-28 requires are process steps this script does not check. P-S0-02.sh keeps its existing exemption from the blob pin check; changes to it stay under the D-28 process.
- bin/gated*, bin/gcode*, src/gated/* and src/gcode/* are not in the lane; they can enter it only through a later decision (a governance rule that P-S0-02 does not enforce). Adding the files themselves is not gated by P-S0-02 (D-41).
- Control for the lane (process, not enforced by P-S0-02): the PB-5 verification list on plain main and on the merge result, differences explained: P-S0-02, the engines, session-persistence, exit-code, commit-msg and Stage 0 suites, pytest with the failing test ids compared, the compliance audit and its self-test, the hook comparison, and a lane smoke check (parse, import, --help).
- Pinned file change in this set: proof/run_suite_exit_code.sh (S0-R16: the runner keeps the session json). Made consistent in the same set: the addendum S0-R16 items 1 and 2, its suite inventory row and its reference runner template, spec-S0.md S0-R16.1, S0-R16.2 and the P-S0-20 row, the suite's cleanup test, the stage0b runbook and the Guide.
- P-S0-02 self-check 1 tampers proof/run_suite_engines.sh (asserting first that it is tracked) instead of bin/arouter.

## Independence (PB-9)
Drafted and patched by the S2 author (Perplexity assistant, underlying model not disclosed). The asessions and arouter changes were written by a Cursor agent session. Delta review (D-28): GPT-6 (OpenAI), rounds 1 to 4 REJECT (glob mismatch; two wording blockers; S0-R16 contradiction and a coverage count; a stale suite-inventory row and a probe row), each corrected in this set; round 5 recorded in a separate signoff when the verdict is in.
