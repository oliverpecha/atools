# qctl campaign kit: how to run a campaign

Audience: an agent or human who must run or prepare a campaign. Read it fully before touching anything.

## Authority and safety (read first)
- You may read, write inside your own campaign folder, and run the DRY RUN (`campaign.sh <dir>` without `GO=1`).
- Only the Owner authorizes `GO=1`. Never launch, merge, push, or edit /root/atools, the hooks dir, or the launchkit files (they are hash-pinned).
- The kit never merges and never pushes. `MERGE_PLAN.sh` is generated, not executed.
- While a campaign runs, nobody commits, merges or pushes in /root/atools.

## Layout (root: /home/syncer/Sync/qctl/)
- `launchkit/`: static tool. `campaign.sh` (orchestrator), `fanout.sh` (runner/verifier loop), `selftest_tamper.sh`, `SHA256SUMS`, this README, `VERSION`.
- `templates/`: static inputs to copy from: `runner_prompt.template.md`, `manifest.tsv.example`.
- `campaigns/<UTC stamp>_<name>/`: one folder per campaign.
  - You write: `manifest.tsv`, `prompts/<TAG>.md`, `checks/<TAG>.sh`, optional `census.txt`, `handoff/`.
  - Generated: `output/<stamp>/` (report, results, logs) and `run/` (fan-out data).

## Tags
`WI-<CAMPAIGN>-<AREA>[-<n>]`, uppercase letters, digits, `_`, `-`. Example: `WI-ACTL_S3W0-CLOSURE`. AREA names the concern. Add `-2` only for rework in the same area. A tag already present in any commit subject fails preflight. Commit header: `<type>(<scope>): <summary> (<TAG>)`, scope = subsystem (`actl`), at most 76 characters.

## Workflow
1. Owner fixes policy and the item list.
2. Census (read-only): find the code, existing tests and current behaviour for each item.
3. Create `campaigns/<stamp>_<name>/` and write the manifest, prompts and checks.
4. Dry run: `bash launchkit/campaign.sh <campaign dir>`. Preflight must print `PREFLIGHT OK`.
5. Owner freezes /root/atools and launches: `GO=1 bash launchkit/campaign.sh <campaign dir>` (detached tmux session `s3-camp-<folder name>`).
6. Per item, one at a time (`MAXPAR=1`): the runner works in its own worktree on `wip/qctl-<TAG>-<slug>`.
7. Deterministic checks: the item's verify command, red-on-base (new tests must fail on the base), tamper detection after each phase.
8. A tool-free verifier reads the diff and test output; deterministic checks outrank it. Failures become feedback and the runner retries (`MAXRERUN`).
9. Each APPROVE goes through the campaign gate in a throwaway clone: scope, commit format and tag, merge simulation, item verify, `test/actl` with `-m "not slow_e2e"` in both orders (inside an isolated temp `HOME` via `_python_actl_clean_exec`), `GATE_PROOFS` (default `proof/stage0/P-S0-02.sh`, or skipped when `GATE_PROOFS=none`), then `checks/<TAG>.sh`.
10. Gate failure: the branch is archived to `refs/qctl-archive/`, the runner is relaunched once with the failure text (`GATE_RETRIES`).
11. If two or more items pass, an integration gate merges them all in one clone and repeats the checks.
12. Final tamper check: `main` unchanged, hooks dir unchanged, remote-tracking refs unchanged, checkout clean.
13. Outputs in `output/<stamp>/`: `REPORT.txt`, `RESULT.tsv`, `KIT_PINS.txt`, `EXIT_CODE`, `MERGE_PLAN.sh`, gate/suite/proof logs.
14. Reviewer (PS5-1) reads every diff and test and judges what the gate cannot (semantics).
15. Owner merges locally (`--no-ff`), verifies `main` (suite in both orders, proofs). A push needs the Owner: `ATOOLS_ALLOW_PUSH=1 git push ...` for that one command.
16. Cleanup: remove merged worktrees and branches, keep archive refs, update docs and the handoff, record the campaign.

## Census (required before any prompt is written)
A prompt must be grounded in what the code does today. For each item record in `census.txt`: the file path, the exact function and line range, the current behaviour, the existing tests that exercise it (with names), and whether the item is already done (two items in the first campaign were already fixed in the code). Use `templates/census_item.sh`. If the census shows the work is already done, drop the item instead of writing a prompt.

## Review (required before any merge)
The gate proves mechanical properties: scope, format, merge simulation, full suites, proofs, red-without-fix. It does not prove the change is right. The Foreman reads each diff and its tests against the prompt's requirements and checks: semantics (does the boundary rule match the stated rule), test strength (does it fail without the fix), unintended behaviour changes, anything touching security or fail-closed paths. The Foreman writes `output/<stamp>/REVIEW.md` with one verdict per tag (APPROVE or REJECT plus reasons). The Owner merges only APPROVE verdicts.

## Roles
- Owner: policy, item list, `GO=1`, merges, pushes.
- Foreman (PS5-1): census, manifest, prompts, checks, dry run, and the diff review (step 14). May also author commits (committed by the Owner with `--author`).
- Runner (grok): implements one prompt in its own worktree and makes one commit.
- Verifier (gemini): single-shot, tool-free judgment from the brief.
- Gate: the independent checks in a throwaway clone (`campaign.sh`).
- Automation (`campaign.sh`, `fanout.sh`): steps 6 to 13.

## manifest.tsv (tab-separated, `#` lines ignored)
`tag  slug  allowed paths  prompt file  verify command`
- slug: lowercase letters, digits, `-`.
- allowed paths: space separated; a trailing `/` means a directory prefix. Any changed file outside the list fails the gate.
- prompt file: relative to the campaign folder; must contain the literal `{{TAG}}`.
- verify command: runs in the worktree (runner checks) and in the merged clone (gate). Include the new test file and the existing tests that cover the touched code.

## Prompts
Start from `templates/runner_prompt.template.md`. Keep its structure: Goal, Exact scope, numbered Requirements, Hard prohibitions (never push, never touch real HOME or other worktrees, no `--no-verify`, no config changes, STOP_REPORT.md instead of out-of-scope edits), Commit protocol (one commit via `git commit -F`, `Why:` with bare 7-char SHAs, `What changed:`, `Result:`). Name any helper function or class the check will import. Do not ask for trailers yet.

## checks/<TAG>.sh
Executable. Runs inside the merged clone with `CLONE`, `BR`, `BASE` in the environment. Exit 0 = pass. Source `_red_without_fix.sh` first: it reverts the source change and requires the new tests to fail. Then probe behaviour with `PYTHONPATH=src python3 - <<'PY' ... PY` using the names the prompt fixed.

## Knobs (environment)
`GO`, `DETACH`, `RUNNER_WAIT` (7200), `RUNNER_TURNS` (200), `MAXRERUN` (2), `MAXPAR` (1), `GATE_RETRIES` (1), `GATE_SUITE` (full|quick), `GATE_TEST_DIRS`, `GATE_PROOFS`, `MIN_MEM_MB`, `MIN_DISK_MB`, `KEEP_CLONES`, `REPO`, `FANOUT`.

## Exit codes
0 all approved and gated | 2 preflight failed | 10 item escalated | 11 item missing | 12 gate red | 13 tamper | 130 aborted.

## After editing a tool file
`(cd src/qctl/launchkit && sha256sum campaign.sh fanout.sh common.sh selftest_tamper.sh bundle.sh deflake_proof.py rust_revert_prod.py profiles/python-actl.sh profiles/rust-w7.sh > SHA256SUMS && sha256sum -c SHA256SUMS)` and update `pinned_kit_sha256sums` in `/var/lib/qctl/limits.json`. Re-run `FANOUT=$PWD/fanout.sh bash selftest_tamper.sh` if `fanout.sh` changed (expect `RESULT: PASS`).

## Known limits
One item at a time (about 1.4 GB free memory, full swap). Internal names still carry `s3` (branches, tmux, lock). No commit trailers or area vocabulary yet (see the memo). The kit needs tmux for detached launch.

## Bundle (single attachment for review)
At the end of a launched campaign `campaign.sh` runs `bundle.sh`. It writes ONE Markdown file to `campaigns/<name>/bundles/<stamp>_<name>_BUNDLE.md`; older bundles move to `bundles/archives/`, so the only visible file is the newest. Layout: DOC-01 result, DOC-02 census/diagnosis, DOC-03 inputs, DOC-04 gates, DOC-05 fan-out evidence, DOC-06 repo state, DOC-07 diffs, DOC-08 suite tails. Attach that file for review. Manual: `bash launchkit/bundle.sh <campaign dir> [<output dir>]`. `output/` stays machine and log data.

## Fan-out run data
`campaign.sh` sets `RUN` for `fanout.sh`, so run data lands in `<campaign>/run/<stamp>-p<pid>-n<k>/`.

## Re-gating without new runners
List `tag<TAB>ref` lines in `<campaign>/regate.tsv` and launch with `REGATE=1`: those refs are gated as they are (no runner), items not listed run normally. Use it when a gate or proof problem, not the item, caused a failure. Gate-local: the scratch clone's copy of `P-S0-02.sh` is deflaked by `deflake_proof.py` (its `printf | grep -qx` tests false-fail under pipefail when the list is large). The repo file is unchanged and needs a governed WI-S0-PROOF fix.

## launchkit_v2 Notes & Archive Namespaces

- **Archive namespaces (both excluded from `snap_refs` tamper snapshots):**
  - `refs/archive/s3/<run_tag>/<id>-v<n>` — written by `fanout.sh` before resetting a worktree for a rerun attempt (`v2+`).
  - `refs/qctl-archive/<id>-<ts>` — written by `campaign.sh` (`retry_item`) before archiving and deleting a branch that failed the independent gate.
- **Profiles & defaults:** `PROFILE=python-actl` is the default (`ALLOW_DIR_SCOPE=0`, exact file scopes, `test/actl` with `-m "not slow_e2e"` in default + reversed orders under isolated temp `HOME` scrubbing `ATOOLS_*`, `GATE_PROOFS=proof/stage0/P-S0-02.sh` or `GATE_PROOFS=none` explicit skip sentinel). Non-Python workloads select a pinned profile (e.g. `PROFILE=rust-w7`).
- **Clone-based campaigns (`REPO=<clone>`):** Set `REPO=/path/to/local-clone` (with `core.hooksPath` pointing to the hooks dir) to run campaigns without freezing `/root/atools`; fetch the passing `wip/qctl-*` branch back into `/root/atools` for Owner merge.
- **Hook-modifying campaigns:** Campaigns that modify git hooks under `hooks/` will hit the installed host hooks during gating unless gated with a dedicated `HOME` (`S3_HOME=<tmp_home>`) where the candidate hooks are installed.
- **Bytecode hygiene:** All kit entrypoints export `PYTHONDONTWRITEBYTECODE=1` so `launchkit` stays free of `__pycache__` drift against `SHA256SUMS`.
- **Calm Telegram batch policy:** Workers spawn with `ATOOLS_NOTIFY_DISABLE=1 ATOOLS_NOTIFY_POLICY=rollup`; `campaign.sh` posts a single `#General` summary card on `GO=1` completion (`CAMPAIGN_NOTIFY=summary|silent`).

## Calm Telegram Batch Policy (Phase A)

_Effective: 2026-12-15 UTC · Authored by agent clef (𝄞)_

### What Changed for `qctl-next` Operators & Agents
1. **Zero Per-Worker Telegram Forum Topic / Bark / Push Spam:**
   - `launchkit_v2/fanout.sh` now spawns `forge` (`grok`) and `anchor` (`goose`) with:
     `ATOOLS_NOTIFY_DISABLE=1 ATOOLS_NOTIFY_POLICY=rollup ATOOLS_GROUP_ID="s3-${RUN_TAG}" ATOOLS_ROLE=worker|verifier`
   - `/root/atools` (`main`) and `arouter-fleet.service` now persist `notify_disabled` + `notify_policy` into canonical `meta.json`, gating Telegram topics, Bark, Push, and background watcher `capture_pane` polling.
   - Workers are **NOT** tagged with fake `-L2` labels, so any live or stalled `grok`/`goose` worker remains 1-tap attachable on demand via `/sessions` (`manual_attach=True`).
2. **1-Card Campaign Completion Summary (`CAMPAIGN_NOTIFY=summary|silent`):**
   - `launchkit_v2/campaign.sh` defaults to `CAMPAIGN_NOTIFY=summary`: on `GO=1` completion, posts **one** compact summary card to `#General` (`general_group=bench_alert`, pre-48h auto-consolidated).
   - Set `CAMPAIGN_NOTIFY=silent` for completely silent runs (`selftest_tamper.sh` defaults to `silent`).
3. **Preflight & `SHA256SUMS` Updated:**
   - `launchkit_v2/SHA256SUMS` has been re-hashed and verified (`sha256sum -c SHA256SUMS`).
   - Any new custom harness spawning `arouter --detach` must declare explicit notify intent (`ATOOLS_NOTIFY_DISABLE=1` or `ATOOLS_NOTIFY_POLICY=silent|rollup|topic`).
4. **Wave 7 Rust Parity Note (`w7-3b` / `arouter` + `afleet`):**
   - Ensure Rust `arouter` persists `ATOOLS_NOTIFY_DISABLE=1` / `ATOOLS_NOTIFY_POLICY` into `meta.json` and `afleet` gates Bark/Push/watcher polling on `telegram_transmit_allowed()`.
