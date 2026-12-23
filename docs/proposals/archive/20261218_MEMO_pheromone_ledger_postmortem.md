# Postmortem Memo: WI-PREACTL_V36-PHEROMONE_LEDGER (Scrapped)

- **Date:** 2026-12-18
- **Decision:** Scrapped before merge into `main`; patch archived at `20261218_pheromone_ledger_928bf19.patch`
- **Commit / Branch:** `928bf19` on `wip/qctl-WI-PREACTL_V36-PHEROMONE_LEDGER-pheromone-ledger`
- **Scope:** `src/pre_actl/lessons.py` (+629 LOC), `src/pre_actl/cli.py` (+20 LOC), `test/actl/test_qctl_lessons.py` (+351 LOC)

## 1. Stigmergic Rationale Worth Preserving

- **Stigmergy for stateless runners:** Parallel, stateless LLM runners do not share memory across waves. Leaving lightweight environmental traces (stigmergic markers) from recent failures lets subsequent runners avoid repeating the same traps without human micromanagement or centralized orchestration prose.
- **Evaporation prevents prompt rot:** Flat append-only `lessons.md` files never decay; stale warnings linger long after the underlying bug is fixed, bloating runner briefs and diluting attention. A stigmergic decay model (`hits / span * decay**age`) naturally amplifies active recurring failure modes and evaporates obsolete ones.
- **Profile-scoped signaling:** Separating `*`, `python-actl`, and `rust-w7` scopes ensures stigmergic signals stay relevant to the active toolchain instead of leaking Rust constraints into Python briefs or vice versa.

## 2. Why This Implementation Was Scrapped

1. **Disproportionate complexity (997 LOC for 6 static regexes):** Built a full locked JSON ledger, schema versioning, wave sequence counter, eviction policy, and CLI (`lessons.py` alone was 629 LOC, immediately exceeding the 600-LOC target) to classify six hardcoded error regexes (`_HEADER_RE`, `_SECTION_RE`, `_SCOPE_RE`, `_OOM_RE`, `_RC124_RE`, `_INTEG_RE`).
2. **Compensating for fixable deterministic bugs:** Most of the 6 harvested signatures (subject-format drift, `INTEG=FAIL` collisions, lock re-entry) are better eliminated once in code/hooks than managed via probabilistic stigmergic prompt reminders.
3. **Solo test failure & CLI coupling:** Failed pytest solo on wave `991d` (`1 failed, 1732 passed` in both orders) while replacing `autopilot.cmd_lessons` in `cli.py`.
4. **Freeze priority:** Added permanent control-plane surface area right before the `qctl` stabilization freeze with zero direct alpha-user unlock.

## 3. Recovery Criteria (If Re-Opened Later)

- Re-open only after `qctl` has run 20+ real product waves and a flat curated prompt/lessons list is measurably failing due to stale-rule bloat.
- If re-implemented, preserve the stigmergic recurrence/evaporation rationale in <=150 LOC by scoring directly from existing `history.jsonl` failure signatures (no separate JSON ledger, no custom lock file, no new `cli.py` dispatch overrides).
