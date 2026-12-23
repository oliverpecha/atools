# R12 Campaign Closeout and Local Cleanup Record

- **Date (UTC):** 2026-12-02
- **Status:** Closed locally (no remote push performed; `origin/main` remains at `93a28a7`)
- **Durable Archive ID:** `20261201_r12_closeout_gp6skh3y` (stored off-repo, outside `Sync/`)

## 1. Verified Commits (Kept Distinct)

| Milestone | Commit SHA | Scope & Verification Result |
| :--- | :--- | :--- |
| R12 campaign verification (`origin/main`) | `93a28a70a996db6dbaedeceef50de2d863c1b097` | Tree `98852386495618be59f7d815a7e1ff48838a1a23`; `src/` diff vs `10a15494` empty; 1,456 passed in default order (220.64s) and reversed file order (219.54s) with `PYTHONPATH` unset and no controlling terminal. |
| Post-docs-merge local `main` (cleanup base) | `23ff3016559eb259419cd5c6d3d6f0dc2f7fc367` | `--no-ff` merges of `wip/impl-runbooks` (`d4fe5f7`, `WI-DOCS-64`) and `wip/lessons-s12b` (`eaf1583`, `WI-DOCS-65`); 4 files under `docs/plan/` (+191 / -70); `src/` diff vs `10a15494` empty; re-verified 1,456 passed in default order (234.60s) and reversed file order (230.90s) under identical no-TTY / `PYTHONPATH`-unset conditions. |

### Pinned Proof Notes at `23ff301`
- `proof/stage2/P-S2-18.sh`: PASS (`OK: P-S2-18`, rc=0).
- `proof/stage0/P-S0-02.sh`: all 4 doc changes fall within allowed `docs/plan/*` paths; host compliance check flagged `SYNC-01` only because the live host rules file tracks `wip/arouter_v2` (`WI-RULES-4`) rather than `main`.
- `proof/stage1/P-S1-02.sh`: validator self-tests PASS; Stage 1 implementation allowlist mode rejects `93a28a7..23ff301` docs-only merges on `main` by design.

## 2. Approved Local Cleanup & Restore Proof

- **Approved Manifest SHA-256:** `66162abdf0e2a8ee77ed2e8755076fc8d2b8957b0dd2d8ff4f272b90d53c5370`
- **Cleanup Base:** `23ff3016559eb259419cd5c6d3d6f0dc2f7fc367`
- **Removed (R12 batch):** 21 local branches, 30 worktrees, 5 scratch directories.
- **Separately Retired (prior to batch):** `backup/pre-wi-renumber` (`ceb58a6`, 0 patch-unique commits vs `wip/arouter_v2`), `wip/impl-runbooks` (`d4fe5f7`, merged into `main`), `wip/lessons-s12b` (`eaf1583`, merged into `main`).
- **Isolated Restore Verification:** 55 Git refs verified from `atools_r12_all_refs.bundle` (including recreation of the 3 separately retired branches under original names); temporary recovery refs removed from the live repo.
- **Durable Archive Checksums:** `sha256sum -c SHA256SUMS` passed 100% at the off-`Sync/` durable destination.
  - `SHA256(SHA256SUMS)`: `639ed52fdd5f017539db73748958c6823d864250790e6d569e400de6518062a8`
  - `SHA256(CLEANUP_FINAL_REPORT.md)`: `f54dd9081676051494605ad8cf4c05b0ab050016c2f770191e04612f626e502f`
- **Retention Policy:** Milestone-gated (`RETENTION.txt` stored with archive; see `docs/plan/signoffs/README.md`). Tier 1 heavy scratch/worktree dumps expire once closeout is pushed and `wip/arouter_v2` + `wip/areset-establish` are integrated or retired; Tier 2 full archive expires once the next campaign/stage closes on `origin/main` and all Owner-retained post-R12 branches are resolved.

## 3. Owner-Retained Post-Campaign Branches

The following branches are intentionally retained by the Owner for staged integration under their own verification workflows (not R12 deletion targets; `wip/d29-verify` is also captured in the R12 ref bundle at `46fdd82`):
- `wip/arouter_v2` (`46cc839`)
- `wip/areset-establish` (`985ccd2`)
- `wip/d29-verify` (`46fdd82`)

Raw bundles, tarballs, full manifests, and host-local recovery instructions remain exclusively with durable archive `20261201_r12_closeout_gp6skh3y`.
