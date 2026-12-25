# spec-S3.md - Stage 3 (Oracle Qualification, Lock & Delta Rulings) Specification

Date: 2026-12-25. Baseline: `main @ 43f3a71`. Inputs: `Actl_control_graph_plan.md` v2, `CONVERGENCE_3TRACK` Ruling (`2026-12-23`), `actl_Design.md`, `actl_Build_Plan-Stages0to2_addendum.md`, `spec-S2.md`, rulings `D-1..D-61`.

## 1. Stage 3 Delta Clauses (`S3-R1..S3-R4`)

* **S3-R1 Qualification (`actl qualify --sprint <TAG>`):** Runs `Q1` (null base red), `Q2` (`solution_key.patch` passes closure guards `G3`, `G4`, `G5`, `G6`), `Q3` (key passes `proofs/` + `probe.sh` 3/3), `Q4` (key passes repo test suite), and `Q5` (mutants gated on `Q2` and `Q3`; `killed: true` iff `git apply` succeeds on `base_sha + solution_key.patch` and at least one proof or `probe.sh` mapped to that mutant in `coverage.md` exits `1`). Freshness check `_fresh_qual()` binds `base_sha` and `active_solution_key` digest.
* **S3-R2 Lock & Contract Minting (`actl lock --sprint <TAG>`):** Freezes `oracle-{seq}/`, sets `sprint.status = "frozen"` with `live_run` defaulting to `"none"`, validates `sprint` schema before write, and mints `contract-{seq}.json`. If a `lock_oracle` re-qualification fails, route to `architect_review` (never silent lock and never spending a Challenger attempt).
* **S3-R3 `phase12.py` Action Commands:** `ready_for_qualification` emits `actl qualify --sprint {tag}` and `qualify_lock` emits `actl lock --sprint {tag}` (superseding empty command strings from Stage 2 handoff stubs).
* **S3-R4 Black-Box `arouter` Audit (`D-61`, supersedes `D-56`):** Control planes pass intent and generic flags only to `bin/arouter` (omitting `--engine` unless explicitly supplied by a human caller). `bin/arouter` records `resolved_engine`, `resolved_model`, `resolved_family`, and `execution_class` in `<ATOOLS_SESSION_DIR>/<session>.json` for `sessions.tsv` and cross-family Invariant `F`.

## 2. Locked Decisions (`O-12`, `O-16`)

* **O-12 (Option C File-Based Session Ledger):** `ATOOLS_SESSION_DIR = $ACTL_ROOT/sprints/<repo>/<tag>/runs-sessions/<role>/` (`02770`, outside `runs/turns/`). `<session>.json` is written atomically (`tmp` + `fsync` + `os.replace`) before unit execution with `unit_name`, `resolved_engine`, `resolved_model`, `resolved_family`, `execution_class`, and `started_at`. `<session>.exit` is written atomically on exit. Conservative `is_active_session(layout, tag, session_name)` returns `True` if `systemctl is-active --quiet arouter-sbx-<session>.service` exits `0`, OR `tmux has-session -t "=<session>"` exits `0`, OR `<session>.json` exists without `<session>.exit` and `(now_utc - started_at) < (wall_clock_s + 60s)` (where `wall_clock_s` is the role's configured `hard_cap.<role>.wall_clock` duration in seconds; clock skew / negative age or malformed/unreadable JSON fails safe as active / skip-GC).
* **O-16 (CLI `--repo <NAME>` Flag & Dynamic Discovery):** `Layout(root, repo="target-repo")` signature remains unchanged. `src/actl/cli.py` already auto-discovers all `cmd_*.py` subcommands via `importlib` (`discover_commands`, lines 14-33), so future `cmd_gc.py` and `cmd_curate.py` require zero static registration. Global `--repo <NAME>` is wired into `cli.py:main()` inside `ACTL_v2-S4-E1b` (`PB-4`) and threaded into `Layout(root, repo=args.repo)` with no silent fallback to another repo.

## 3. Backported `DOC-22` Design Fixes (Applied to `docs/design/actl_Design.md`)

1. `Q2` includes `G4` alongside `G3`, `G5`, `G6`.
2. `Q5` requires a proof/probe mapped in `coverage.md` to exit `1`.
3. `lock_oracle` re-qualification failure routes to `architect_review` (before counting exhaustion).
4. `E1.4`/`E1.5` close the `ImportError` / vacuous-test bypass (collection/import errors fail rather than counting as killed).
5. `session_cap` `legal_actions` restricted to `["grant_attempts", "escalate_owner"]`.
6. `attempts.live` is sprint-lifetime (does not reset on unrelated epoch changes).
7. `actl sprint amend` is forbidden once `sprint.status == "frozen"` unless a new epoch mints a new contract.

## 4. `S3-C` Gate Reference & Stage 4 Handoff

* End-to-end sprint `2026-12-24_s3c-hook-guard` passed green (`verification-012`, `86d5c4f`), with 11 smoke-run findings merged on `main @ 43f3a71`. `docs/plan/signoffs/stage3-c-scorecard.md` ruled **`Path 3`** (`Delta_K = 30.21pp > 20.0pp`), inserting `ACTL_v2-S3-E` before Stage 4 opens.
* Zero `P-S0-02.sh` blob-pinned paths are modified in `S3-D`. Frozen contract updates (`INTERFACES.md`, `cli.py --repo`, `turns = 60` retirement) are batched into `ACTL_v2-S4-E1b` (`PB-4`).
