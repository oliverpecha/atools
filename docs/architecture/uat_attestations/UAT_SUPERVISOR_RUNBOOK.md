# UAT Supervisor Runbook (Zero-Context Agent Handoff)

## Purpose
This runbook lets any fresh agent or operator launch, supervise, resume, and verify the 12-branch pre-merge Live UAT campaign (`UAT_decompose_pre_merge_v2`) without prior conversation history.

## 1. Launching a Candidate Qualification Run
Run **outside abash** in an interactive terminal:
```bash
bash /root/atools/test/uat_attestations/attest_playbook.sh --candidate-merge
```
- Creates a disposable 12-branch candidate worktree at `/tmp/atools-candidate-attest`.
- Applies a temporary systemd user drop-in pointing `arouter-fleet.service` at the candidate worktree with `ATOOLS_TELEGRAM_AUDIT_LOG` enabled.
- Snapshots `/root/.atools/arouter/config.json` and restores both the config and production `arouter-fleet.service` on exit.

## 2. Resuming or Carrying Forward
- Resume an interrupted run in place:
```bash
bash /root/atools/test/uat_attestations/attest_playbook.sh --candidate-merge --resume <RUN_DIR>
```
- Carry forward prior PASS items into a new candidate SHA (`SKIP` items always reset to `PENDING` and re-prompt):
```bash
bash /root/atools/test/uat_attestations/attest_playbook.sh --candidate-merge --carry-forward <RUN_DIR>/<RUN_ID>.yaml
```
- Ad-hoc subset debugging (not valid for release qualification):
```bash
bash /root/atools/test/uat_attestations/attest_playbook.sh --candidate-merge --only seed,delivery --allow-partial
```

## 3. Interactive Controls
- **Block heads-up:** `Enter` starts the block; `s` skips all remaining `PENDING` items in that block (never overwrites `PASS`/`FAIL`/`OBSERVED`); `q` saves and exits cleanly.
- **Per-item decision:** `p` (`PASS`), `f` (`FAIL`), `o` (`OBSERVED`), `s` (`SKIP`), `q` (`QUIT`).
- **Multiline notes:** Press `Enter` on an empty first line to skip; otherwise type or paste multiple lines and press `Enter` on a blank line (or `Ctrl+D`) to submit.
- **Ctrl+C:** Caught cleanly (exit `130`); YAML/report are saved, fleet logs are sliced, reconciliation runs, and production `arouter-fleet.service` is restored.

## 4. Output Contract (3 Files)
After cleanup completes, the launcher prints:
1. `<RUN_DIR>/<RUN_ID>_REPORT.md` — Human-readable verdict, failed/observed notes, wiretap/daemon reconciliation table, and SHA-256 checksums.
2. `<RUN_DIR>/<RUN_ID>.yaml` — Machine-readable slug-keyed attestation state + embedded reconciliation + per-item `duration_s`.
3. `docs/architecture/uat_attestations/UAT_SUPERVISOR_RUNBOOK.md` — This runbook.

Timing history is appended to `/home/syncer/Sync/abash/uat_attestations/persistent_history/uat_timing_history.jsonl` (excluding `SKIP` items).

## 5. Block 1 (`cli`) Automated CI Migration Plan
Block 1 (`cli.*`) tests CLI single-shot, `--show`/`--set`, and model resolution. These are deterministic CLI contracts that can be promoted into automated CI (`test/router/`) while remaining skippable in Live UAT via the Block 1 heads-up prompt (`s`).

## 6. Cross-Run Files & Post-Exit Health Check
- **Shared cross-run files** live under `/home/syncer/Sync/abash/uat_attestations/persistent_history/` and do **not** need to be attached per run:
  - `rehearsals_ledger.jsonl` — append-only qualification audit log across all UAT campaigns.
  - `uat_timing_history.jsonl` — append-only per-item duration log powering `(~Xm Ys avg)` ETA hints.
- **Post-exit health check:** After `attest_playbook.sh` finishes, verify production service restoration:
  - `systemctl --user show -p WorkingDirectory --value arouter-fleet.service` returns `/root/atools`.
  - `/root/.config/systemd/user/arouter-fleet.service.d/99-atools-rehearsal-override.conf` is absent.

## 7. Remediation, Carry-Forward & Merge Loop
1. Fix each gap on its owning `wip/*` worktree with offline regression tests.
2. Run a disposable 12-branch dry-run merge + full integrated pytest suite.
3. Re-qualify failed/observed items via:
   `bash /root/atools/test/uat_attestations/attest_playbook.sh --candidate-merge --carry-forward <prev_run>/<prev_run>.yaml`
4. Once strict reconciliation passes, merge all candidate `wip/*` branches into `main` and verify `arouter-fleet.service`.

## 8. Multi-Agent Handoff Protocol
For clean transitions across agent sessions, follow `abash` Guide Section 7 (`00_NEXT_AGENT_PROMPT.md` + `tier1_handoff_core.md` under `/home/syncer/Sync/abash/handoffs/`).
