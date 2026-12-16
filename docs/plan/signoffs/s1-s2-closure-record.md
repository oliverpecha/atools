# S1-S2 closure record

Recorded: 2026-12-16. Prepared by the assistant, approved by the Owner. Nothing here has been pushed.

## 1. State at closure

| Item | Value |
|---|---|
| `main` | `7b16b47`, 33 commits ahead of `origin/main` (local; nothing pushed to `origin`) |
| Tests | 1630 passed in default and reversed order at the `WI-ACTL_S3W1-FLAGS` gate; 1661 passed (default order) at the `WI-PS0PROOF-MATRIX` gate, after the engine-default and matrix merges |
| Hooks | `pre-commit`, `commit-msg`, `pre-push`, `reference-transaction` identical in repo and installed copy; `atools.guardMain` is true |
| Audit | 49 passed, 0 failed, 18 skipped, 2 warnings |
| Tags present | `layout-transition-verified`, `stage-0-verified`, `stage-1-authoring-verified`, `stage-1-authoring-verified-r2`, `stage-2-authoring-verified` |
| Kit | pre-actl `launchkit` v2.1, single canonical root `/home/syncer/Sync/pre-actl/` |

## 2. Work items closed

| Tag | What | Evidence |
|---|---|---|
| `WI-ACTL_S3W0-CLOSURE-2` | G2 requirement-ID boundary matching | `670f28f`, merge `19c331f` |
| `WI-ACTL_S3W0-STAGE-3` | oracle staging fails closed | `464dde7`, merge `c234837` |
| `WI-ACTL_S3W0-FORBID` | G6 F002 matches only the eight explicit `os.exec*` names | `adca4e5`, merge `4bec1bc`; integration gate 1609 passed in both orders |
| `WI-6` / `WI-TOOLS-177` | pre-push gate | merge `fd60858` |
| `WI-TOOLS-178` | protected-branch hook unification, `reference-transaction` tracked | `8ec3823`, `0b891eb`, merge `3ffce1a` |
| `WI-ACTL_S3W1-FLAGS` (WI-7) | actl calls `arouter` with long flags only and always passes `--engine` | `3539820`, merge `e49b841` |
| `WI-TEST-ALIGN-1` to `-9` | test and proof alignment after package decomposition | merged |
| `WI-TEST-ALIGN-10` | closed as not reproducible: later full runs passed (2,107 tests) | closed |
| `WI-S0-PROOF-1` | `P-S0-02` SIGPIPE race removed: 8 `printf | grep -qx` tests replaced by the literal helper `has_line` | `6c324a5`. Gate receipt: original proof failed 6 of 12 runs by the race, fixed proof passed 12 of 12; 1630 tests passed. Cross-family delta review (D-28): APPROVE after an evidence rework (dotted-path near-miss controls, fixture controls on real additions, raw gate receipt), 2026-12-16 |
| `WI-ACTL_S3W2-ENGDEFAULT` | `dispatch-impl --engine` defaults to `goose` (D-56); actl already always passes the engine | `a054a01`. Gate: new tests fail against the old source, 1633 passed in default order |
| `WI-PS0PROOF-MATRIX` | Regression matrix for the `P-S0-02` membership logic: 28 tests (near-miss paths, both integration alternatives, auto-detection, exit status, guard against the old pipeline shape), drafted by a separate runner and hardened here | `4bf84a6`, merged as `7b16b47`. Gate: the matrix fails when the pre-deflake proof is swapped in; `P-S0-02` passed 3 of 3 without retry; 1661 tests passed. A frozen copy of the pre-deflake proof is the negative-control fixture |
| `WI-4` | empty or whitespace `repo_test_cmd` rejected | already on `main` (`validate_o2_cmd`, landed with the Stage 1 verifier in `8a70703`; mutation tests exist); no change needed. Source: S3w0 bundle, census 4 |
| `WI-5` | OSC52 writer in `src/actl/bundle.py` writes to `/dev/tty` only when `sys.stderr` is unredirected | accepted as is (`c07ad85`, `WI-TEST-ALIGN-3`); S3w0 handoff state records "WI-5 closed" |

## 3. Decisions since D-54

- **D-55** `P-S2-18` is historical: keep the file, mark it historical, drop it from the kit's gate list (kit v2.1+ thread). Its diff base equals `HEAD` in the gate clone, so it checks nothing there.
- **D-56** The default engine is `goose`. actl always passes `--engine` explicitly; only the default value changes. Done for the `dispatch-impl` CLI default (`WI-ACTL_S3W2-ENGDEFAULT`). The library default of `start_session` and its line in the frozen `src/actl/INTERFACES.md` change together with the engine-name scrub, which needs the Owner's PB-4 approval and a pin refresh. A command to change `arouter`'s own default is a side quest.
- **D-57** The legacy engine name is retired in favour of `grok`. No new mentions are written; the census and scrub of existing ones is a backlog item. Historical records stay unchanged.
- **D-58** Stage 3 is launched only in a new thread.
- **D-59** Merges into local `main` are made by approval-gated scripts: gated in a scratch clone, merged with the Owner key, merged tree equal to the gated tree, rollback ref saved, no push.
- **D-60** Recorded from the S3w0 handoff state of 2026-12-15: `src/sessions/storage` is de-scoped from actl; no size-slimming round before the Stage 3 baseline closes; `P-S1-02` is a historical authoring-pin gate not run on `main`; the deferred proofs `P-S1-12`, `-20`, `-21`, `-22`, `-25`, `-26` were fixed in closure Batch 1.

## 4. Open-item register (addendum section 9.2)

| ID | Status |
|---|---|
| O-1, O-2, O-3, O-8 | Closed (D-25, D-26, D-49, INTERFACES section 6) |
| O-4 | Deferred to Stage 4: G4 ignores non-Python test files in Stage 1 |
| O-5 | Ratified 2026-12-16 as implemented (`config/forbidden.toml`, F001-F008), with F002 as narrowed by `adca4e5` |
| O-6 | Ratified 2026-12-16 as implemented (`config/secrets.toml`, S001-S007) |
| O-17 | Closed 2026-12-16: keep D-24 (kickoff v3 ruling 5, applied as S1A-4) |
| O-12, O-16 | Stage 4 by design |
| O-9, O-13, O-14, O-15 | Open |

## 5. Open at the time of writing, carried to the next phase

- Library default of `start_session` and its line in `src/actl/INTERFACES.md` (D-56): amend with the engine-name scrub; needs PB-4 approval and a pin refresh.
- Kit identity item (runner author and committer, per-worktree config) and kit-side removal of `P-S2-18` (kit v2.1+ thread).
- Side quests, each forked into its own thread: `arouter` default-engine command with help and guide fixes and a real-binary contract test; the legacy engine-name census and scrub; mechanical enforcement of docs updates (coupling manifest, parity test, `Docs:` trailer).
- Push decision; files over 600 lines (slimming deferred, D-60).
