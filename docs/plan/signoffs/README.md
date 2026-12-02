# Signoffs, Doc Hygiene & Campaign Backup Policy

Short operating contract for campaign closeouts, `docs/` upkeep, and off-repo backups. No scripts, hooks, or timers—follow this when you land here.

## 1. Repository `docs/` Retention
- **Keep permanently:** Normative specs, ADRs, closure approvals, Gate D verdicts, lessons learned (`docs/design/`, `docs/guide/`, `docs/plan/spec-*`, `docs/plan/signoffs/`).
- **Keep archived:** Pre-lock historical brainstorms (`docs/proposals/archive/`).
- **Delete from `HEAD` once completed:** Raw execution logs, bulk evidence dumps, and point-in-time agent handoffs or worker dispatch prompts (Git history preserves them; stale handoffs mislead future agents).

## 2. Off-Repo Campaign Backups
- **Location:** `/var/backups/atools/campaigns/<YYYYMMDD>_<campaign>_<id>/` (outside the Git tree and outside `Sync/`).
- **Required marker:** Exactly one plain-text `RETENTION.txt` inside each archive folder defining milestone-gated exit criteria:
  - **Tier 1 (heavy scratch, worktree tarballs, large manifests):** delete once the campaign closeout is pushed to `origin/main` AND the next integration milestone lands green on `main`.
  - **Tier 2 (entire archive folder including Git ref bundles and logs):** delete once the next campaign/stage reaches verified closeout on `origin/main` AND all retained branches from that campaign are merged or retired.
- **Repo record:** Commit only a small scrubbed closeout signoff in `docs/plan/signoffs/` citing the archive ID and `SHA256SUMS` digest—never commit tarballs, raw bundles, or host-local paths.

## 3. Stigmergic Cleanup (How It Runs Without Polling)
- Whenever you close a campaign or write a new folder under `/var/backups/atools/campaigns/`, list the directory, read each sibling `RETENTION.txt`, and delete any Tier 1 files or Tier 2 folders whose milestone gates are satisfied.
- Expiry is always tied to completed milestones, never to calendar timers.
