# qctl qctl v3.1

Control plane for the qctl three-plane scheduler. `scheduler.py` admits workloads, batches a wave, and dispatches the pinned `launchkit/`. This page is the v3.1 contract for lanes, priority, auto-approval, validation, and clean-repo handling.

## Non-Root Drop-In Quickstart (Bot Agents)

1. Stage a bundle directory under `/tmp/<id>.bundle/` (never stage temp dirs inside `inbox/`) containing `workload.json`, `prompts/<WI-ID>.md` (must include `{{TAG}}`), and optional `checks/<WI-ID>.sh` (required for `rust-w7`; must include `# abash-class: read-only` within the first 12 lines and zero `# lint-allow:` lines):
```json
{
  "schema_version": 3,
  "action": "submit",
  "workload_id": "wl_demo_1",
  "repo": "/root/atools",
  "base_ref": "wip/train-demo",
  "profile": "python-actl",
  "auto_merge_staging": true,
  "submitted_by": {"provider": "google", "session": "my_sess", "symbol": "tbd"},
  "env_overrides": {"RUNNER_WAIT": "3600", "MAXRERUN": "2"},
  "tasks": [{"id": "WI-DEMO-ONE", "slug": "demo-one", "priority": 2, "est_sec": 1200,
    "allowed_paths": ["src/demo.py"], "verify": "pytest -q test/test_demo.py",
    "prompt": "prompts/WI-DEMO-ONE.md", "check": "checks/WI-DEMO-ONE.sh", "depends_on": []}]
}
```
   - Omit `RUNNER_MODEL` to inherit `qctl config` tiers; `repo` defaults automatically when a single `allowed_repos` entry is configured; `allowed_paths` accepts a space-separated string or `list[str]`.
2. Validate locally (lockless, <0.1s, zero inbox side effects) and drop atomically:
```bash
qctl validate /tmp/<id>.bundle   # optional dry-run check (when MANIFEST.sha256 exists)
qctl submit /tmp/<id>.bundle     # writes MANIFEST.sha256 last, validates in-process, stages into inbox/
```
3. Monitor with `qctl status` (lockless non-root view) and `/home/syncer/Sync/qctl/outbox/*_RESULT.json`. Tasks targeting `wip/train-*` auto-approve and auto-merge with zero root SSH.

## 3-plane architecture

| Plane | Path | Role |
| :--- | :--- | :--- |
| Code | `QCTL_CODE_ROOT` (default: this directory) | `scheduler.py`, `foreman_lint.py`, hash-pinned `launchkit/` |
| Runtime | `QCTL_VAR_DIR` (default `/var/lib/qctl`) | `pool.jsonl`, `history.jsonl`, `limits.json`, `.state/`, `campaigns/` |
| Bridge | `QCTL_SYNC_DIR` (default `/home/syncer/Sync/qctl`) | `inbox/*.workload.json`, `inbox/*.cancel.json`, `outbox/status.json`, `<wave_id>_RESULT.json`, `<wave_id>_BUNDLE.md`, merge plans, and `outbox/alerts/` |

`QCTL_ROOT` maps all three roots onto one sandbox directory for `qctl selftest`. `QCTL_OWNER_KEY` is the Owner HMAC key (default `/root/.config/qctl/qctl_owner.key`). `QCTL_ABASH_ROOT` is the only tree allowed for admission callbacks.

## workload.json (schema v3.1)

```json
{
  "schema_version": 3,
  "action": "submit",
  "workload_id": "wl_example_1",
  "submitted_by": {"provider": "gemini", "session": "sess", "symbol": "tbd"},
  "source_dir": "/var/lib/qctl/campaigns/camp1",
  "repo": "/root/atools",
  "base_ref": "main",
  "profile": "python-actl",
  "pin_base_sha": false,
  "callback_path": "/home/syncer/Sync/abash/events.jsonl",
  "cancel_token_sha256": "",
  "env_overrides": {"RUNNER_WAIT": "3600", "MAXRERUN": "2"},
  "tasks": [
    {
      "id": "WI-EXAMPLE-ONE",
      "slug": "one",
      "priority": 2,
      "lane": "standard",
      "slots": 1,
      "est_sec": 600,
      "mode": "default",
      "allowed_paths": "src/example.py",
      "prompt": "prompts/WI-EXAMPLE-ONE.md",
      "check": "checks/WI-EXAMPLE-ONE.sh",
      "verify": "true",
      "depends_on": [],
      "pin_base_sha": false
    }
  ]
}
```

Rules enforced at admission:

- `schema_version` is `3` and `action` is `submit`. `stage_merge: true` is rejected.
- `workload_id` matches `[A-Za-z0-9_.-]{3,128}` and is not reused.
- `repo` is a real directory on `limits.json` `allowed_repos`. `base_ref` resolves to a commit, OR if missing and matching `^wip/train-[a-z0-9]+(?:-[a-z0-9]+)*$` (max 16 active `wip/train-*` branches, optional `bootstrap_from: "main"` only), is atomically CAS-created from `main` via `git update-ref` and fast-forward mirrored to root-owned `/srv/git/atools.git`.
- `source_dir` is a real directory under `<var>/campaigns/`. Prompt files contain `{{TAG}}` and stay inside `source_dir`.
- `profile` is in `allowed_profiles` and has `launchkit/profiles/<profile>.sh`.
- `env_overrides` may only set `RUNNER_WAIT` (60..14400), `MAXRERUN` (0..3), `RUNNER_MODEL` (must match `limits.json` `allowed_runner_models`, failing closed if unset/empty), and `RUNNER_THINKING` (`low|medium|high|xhigh`). `GATE_PROOFS`, `RUNNER_ENGINE`, `PROFILE`, and all `ATOOLS_*` keys remain forbidden.
- `callback_path`, when set, stays under `QCTL_ABASH_ROOT`.
- Task `id` matches `WI-...`. `slug` is `[a-z0-9-]{1,64}`. `slots` must be `1`. `est_sec` is 10..86400. `mode` is `default` or `refactor`.
- `allowed_paths` entries reject leading `/`, `* ? [`, control characters, `.git`, empty segments (`//`), `.` segments (`./`, `/./`, trailing `/.`), and `..` segments. `python-actl` rejects directory entries; `rust-w7` allows a trailing slash.
- A check script whose first 12 lines contain `# abash-class:` is passed through `foreman_lint.lint()`.
- `depends_on` must name known tasks and must be acyclic.
- The task digest (`hash_version` 3) binds `lane` plus prompt and check bytes. `priority` is not in the digest, so `qctl reprioritize` keeps the Owner HMAC valid. Changing `lane` invalidates approval.

## Lane and priority

`lane` is `express`, `standard`, or `strict`. Omitted lane means `standard`. Any other value is rejected. The admitted task stores both `requested_lane` and the effective `lane`.

- **P0 clamp.** Submitted `priority: 0` is stored as `1`. The `ADMITTED` event records `priority_clamped_from: 0`. P0 is Owner-only via `qctl reprioritize <TAG> 0`.
- **Sensitive scope forces `strict`.** Path-component prefixes in `DEFAULT_REQUIRE_OWNER_PATHS` (`hooks/`, `audit/`, `proof/`, `bin/qctl`, `src/qctl/`, `install.sh`, `systemd/`, `engines/`), merged with `limits.json` `require_owner_paths`, force `lane: strict` even when the task asked for `express` or `standard`.
- **Express downgrade.** A non-sensitive `express` task stays express only when all of these hold: at most 3 scope entries, no directory entry (no path ending in `/`), `mode` is not `refactor`, and `est_sec <= 600`. Otherwise the effective lane becomes `standard` and `lane_downgrade_reason` is stored on the task and on the `ADMITTED` event.
- **One lane per wave.** Batching requires the same `(repo, base_ref, profile, env_overrides, lane)`. `strict` tasks never share a wave with another lane. The wave metadata `lane` is exported as `WAVE_LANE`. The manifest stays 6 columns: id, slug, paths, prompt, verify, mode.

## auto_approve (limits.json)

Default, and the shape merged when `limits.json` omits the key:

```json
{
  "auto_approve": {
    "enabled": false,
    "max_backlog_sec": 1800,
    "max_est_sec": 2700,
    "max_runner_wait_sec": 3600,
    "max_reruns": 2,
    "daily_budget_tasks": 12
  }
}
```

Auto-approval runs only inside real admission, never during `qctl validate`. When `enabled` is true, a task is auto-approved only if every rule holds:

1. Effective lane is not `strict` and the scope does not touch a sensitive prefix.
2. Workload `MAXRERUN` (default 2) is `<= max_reruns`, `RUNNER_WAIT` (default 3600) is `<= max_runner_wait_sec`, and `est_sec <= max_est_sec`.
3. Today's UTC `AUTO_APPROVED` count is `< daily_budget_tasks`.
4. Queue backlog is `0` or `<= max_backlog_sec`. Backlog is the remaining seconds of a running wave (`max(0, started + est_sec + gate_overhead - now)`) plus `est_sec + gate_overhead` for every queued task.

On success the Owner key is created if needed, `owner_ok/<id>.sha256` is signed, state becomes `queued`, an `AUTO_APPROVED` event is written, and both the daily count and the backlog grow by this task before the next task in the same workload is considered.

## qctl validate

```text
qctl validate path/to/workload.json
```

Exit `0` prints `VALID N task(s)` and one line per task: `id`, `priority`, `lane`, `requested_lane`, and `downgrade=...` when an express request was downgraded. Exit `1` prints `INVALID: ...`.

The command does not create runtime directories, take the queue lock, write `pool.jsonl`, `history.jsonl`, or the Owner key, and it does not unlink the workload file. Check scripts that declare `# abash-class:` are linted.

## qctl status

`qctl status` prints the live status dashboard and never writes `outbox/STATUS.md` (any stale `STATUS.md` is unlinked). On every root tick and state mutation, `outbox_telemetry.py` publishes a symlink-proof (`dir_fd` + `O_NOFOLLOW` + `O_EXCL`, mode `0644`) `outbox/status.json` snapshot (debounced by state digest with 300s heartbeat). When run as non-root (`bot`), `qctl status` reads `outbox/status.json` locklessly without touching `QueueLock`.

On every wave exit (`0`, `2`, `10`, `12`, `13`, or signal death), `import_gate.py` exports scrubbed `<wave_id>_RESULT.json` and `<wave_id>_BUNDLE.md` (synthesized from `REPORT.txt`/failure logs when `campaign.sh` aborted before `bundle.sh`, capped at 256 KB; `EXIT 13` tamper waves emit only a root-authored notice with zero worker text) alongside `*_MERGE_PLAN.sh` and `outbox/alerts/`.

Running waves are grouped by `wave_id`. Each wave header reads that wave's `output/<wave>/phase.json` and `REPORT.txt`:

```text
base=<ref> | MAXPAR=<n> | phase=<phase> | last_activity=<age>s ago: "<last milestone>"
```

`phase` comes from `phase.json` (`phase`, `updated_epoch`, and `items[<task>]["phase"]`). `last_activity` is the age in seconds of the newest `REPORT.txt` or `run/*/WI-*.log` mtime. The milestone is the last non-empty ANSI-stripped line of `REPORT.txt`, clipped to 100 characters. Each running row names the scratch branch and the live item phase:

```text
P<prio> [<lane>] <id> (base=<ref> -> wip/qctl-<id>-<slug> | auto-merge-><ref>|manual-merge) — phase=<item>, started <ts>, ETA <ts>
```

Each queued runway row names the same branch and an inline interlock, checked in order: `PAUSED (<reason>)`, `SCOPED_HOLD (<reason>, <rem>s left)`, `SHA256SUMS FAIL`, `waiting_task(...)` / `waiting_merge(...)`, `<repo> DIRTY (<first two porcelain lines>)`, wave busy on that repo, `RAM <have>MB < <min>MB`, `/var/tmp <have>MB < <min>MB`. Example:

```text
1. P2 [standard] WI-EXAMPLE (python-actl | base=main -> wip/qctl-WI-EXAMPLE-one | manual-merge) — ETA <start> -> <finish> [BLOCKED: atools-rust DIRTY (?? bench/)]
```

When `state.json` `hold_expires_at` is set, the header `State: PAUSED (...)` line includes `hold_expires_at=<seconds>s`.

## qctl live

```text
qctl live [wave_id] [--once]
```

`qctl live --once`, and any non-TTY stdout, prints `qctl status` plus the last 25 lines of each active wave's `REPORT.txt` and exits 0. On an interactive TTY without `--once`, it refreshes the status and the last 15 lines of `REPORT.txt` every 2 seconds in the alt-screen buffer until Ctrl+C; on exit it restores the main buffer (`\033[?1049l`) and immediately prints the final rendered frame into terminal scrollback (`tui.py`). Ctrl+C exits 0 and does not abort the wave. Pass `wave_id` to limit the report tail to that wave.

## Stall alerts and stale pause

On each `qctl tick`, a queued task whose dependencies are `READY`, whose target repo has no running wave, and which is held by a hard interlock (`PAUSED`, `DIRTY`, `SHA256SUMS`, `LOW_MEM`, `LOW_DISK`) starts `stall_tracker.json`. After `limits.json` `stall_alert_sec` (default 120) the scheduler writes one `outbox/alerts/QUEUE_STALLED.md`, appends a `QUEUE_STALLED` history event, and sends one `#General` Telegram message (`general_group=bench_alert`). The same blocker fingerprint does not alert again. When a wave dispatches or the queue no longer matches, both the tracker and `QUEUE_STALLED.md` are removed.

A queue that stays `PAUSED` for `stale_pause_alert_sec` (default 600) with at least one queued task writes `outbox/alerts/STALE_PAUSED.md` and a `STALE_PAUSED` event. The alert names the pause reason, pause age, `pause_owner` or `hold_owner` when `state.json` has them, and the remaining `hold_expires_at` TTL. Dedup uses the pause mtime, reason, owner, and the fixed expiration epoch, so a ticking TTL does not re-alert. `qctl resume` removes `STALE_PAUSED.md`.

Telegram is skipped when `ATOOLS_NOTIFY_DISABLE=1` or when `QCTL_ROOT` selects a sandbox. `run_tick` calls `qctl.hold_admin.tick_maintenance(ctx)` when that module is installed, so lease expiry and `qctl defer --after-wave` callbacks run on the daemon tick. If the module is absent, the tick continues.

`state.json` `scoped_holds` maps `<canonical-repo>::<ref>` or `<canonical-repo>::*` to `{"expires_at", "reason", "owner"}`. An unexpired hold blocks dispatch of that pair only. Other repos and other refs on the same repo still dispatch.

## auto_merge_refs

`limits.json` may set `"auto_merge_refs": ["wip/*"]`. The default in `load_limits()` is `[]`, so auto-merge stays opt-in for tests. A wave auto-merges back to its base when every task has `auto_merge_staging: true` or when `base_ref` matches a pattern. `main`, `master`, and `release*` never auto-merge, even if a pattern names them. `auto_merge_staging: true` on a workload is still rejected unless `base_ref` starts with `wip/`.

## 3-rule Clean-Repo and Foreign Crumbs policy

1. **Clean tree to dispatch.** A queued task whose dependencies are ready is staged only when `git status --porcelain=v1 --untracked-files=normal` for its repo is empty. A dirty tree leaves the task queued.
2. **One loud dirty alert.** While a dirty repo is blocking at least one queued ready task, `qctl tick` keeps a single `outbox/alerts/DIRTY_<repo-basename>.md`. The file is rewritten only when the sha256 of the porcelain text changes. When the repo is clean again, that alert is removed.
3. **No foreign campaign crumbs.** Admission rejects a task when `wip/qctl-<id>-*` still has a branch or `<repo>-wt-qctl-<id>` still exists. `qctl abort --cleanup` prints the Owner commands to remove them. `foreman_lint` campaign-write allows `refs/qctl-archive/`, `refs/archive/qctl/`, `wip/qctl-`, and `-wt-qctl-`.
## Worker Isolation Architecture & Accepted v1 Residual Risks (`WI-QCTL_ISO-1..5`)

When `limits.json` sets `"worker_user": "qrunner"`, wave execution drops out of `root` before invoking `launchkit/campaign.sh`:

- **Privilege & Namespace Boundary:** `sandbox_exec.py` launches each wave via `systemd-run` as unprivileged `qrunner` (`NoNewPrivileges=yes`, `CapabilityBoundingSet=`, `AmbientCapabilities=`, `ProtectSystem=strict`, `PrivateTmp=yes`, `ProtectProc=invisible`, `MemoryHigh=2000M`, `MemoryMax=2400M`, `TasksMax=1024`, `EnvironmentFile=-/etc/qctl/qrunner.env`, `OOMScoreAdjust=200`), with `/home`, `/root/atools/.git`, `/var/lib/qctl`, `/var/log/atools`, `/var/log/abash`, and `/srv/git` masked via `InaccessiblePaths` and `/root` replaced by `TemporaryFileSystem=/root:ro` (bind-mounting only `/root/atools` code read-only). `ATOOLS_SESSION_DIR` is never injected so runners register canonical `<cid>/meta.json` under `/var/lib/qctl-worker/sessions`; stale 24h terminal sessions are pruned inside `worker_run.sh` as `qrunner` only when `QCTL_PRUNE_IDLE=1`.
- **Root-Owned Wave Envelope:** `/var/lib/qctl-worker/waves/<wave_id>/`, `camp/`, `prompts/`, `checks/`, and `worker_run.sh` remain root-owned and read-only to `qrunner`; `qrunner` operates only on a remote-scrubbed `--no-hardlinks` clone under `work/repo` (plus sibling task worktrees under `work/`) and exports per-task Git bundles to `export/<TASK_ID>.bundle`.
- **Fail-Closed Root Import Gate & Bundle Ingress:** `bundle.py` validates `bot`-submitted `.bundle` directories (`MANIFEST.sha256` readiness sentinel, `O_NOFOLLOW` regular-file copy, size caps, strict scope checks, and automatic `lane="strict"` escalation on sensitive paths so Owner HMAC approval is required). `import_gate.py` copies logs via `O_NOFOLLOW` file descriptors, rejects NUL/non-UTF-8 artifacts, scrubs worker credentials, verifies each exported `.bundle` with `git bundle verify` and `fetch.fsckObjects=true`, and re-verifies single-parent `base_sha`, `100644`/`100755` file modes, `allowed_paths`, Owner HMAC markers on sensitive paths, and `hooks/commit-msg`.

### Accepted v1 Residual Risks (Owner Sign-Off)

1. **Root `git bundle verify` / `git fetch` C-Parser Surface:** Root parses worker-exported Git packfiles (`<= 32 MiB`, regular files opened via `O_NOFOLLOW`, validated with `git bundle verify` and `git -c fetch.fsckObjects=true fetch --no-tags` into `refs/qctl-import/<wave_id>/<task_id>`). Moving packfile parsing into an unprivileged scratch bare-repo helper is deferred to v2.
2. **Worker LLM API Credentials & Network Egress:** `qrunner` reads LLM provider credentials (`/etc/qctl/qrunner.env` mode `0440 root:qrunner` and `/var/lib/qctl-worker/.grok` mode `0600 qrunner:qrunner`) and retains outbound HTTPS egress to invoke forge/verifier models. Host control-plane secrets (`/root/.env`, `/root/.config/qctl/qctl_owner.key`, Telegram tokens, SSH keys) are never mounted into `qrunner`, `import_gate.py` scrubs worker credential strings from exported logs and rejects leaked secrets, and worker `RESULT.tsv` / candidate commits remain staging candidates only—never merge-to-`main` authority.

### Overnight `qctl` Queue Rules



1. **Minimal `depends_on` DAGs:** Only declare `depends_on: ["A"]` when B touches or imports code written by A. Avoid chaining disjoint-path tasks on the same `wip/*` train solely for ordering (`auto_merge_staging` already serializes branch merges, whereas `depends_on` halts B if A escalates).

2. **Check `awaiting_ok` before leaving unattended:** Run `qctl approve <id> || true` as needed—even `lane: "standard"` tasks can land in `awaiting_ok` when `max_backlog_sec` (host `limits.json`: `10800s`; code default: `1800s`) or `daily_budget_tasks` fills up. Verify `QUEUED` (not `awaiting_ok`) in `qctl status`.

3. **Copy-safe bash blocks:** Use `echo "--- step ---"` instead of `#` comment dividers inside root SSH blocks so web-UI newline stripping cannot comment-smash commands.

---

> **Sync Copy Note:** Deployed to `/home/syncer/Sync/qctl/README.md` via `docs/guide/deploy_coupling.json` (`abash drift --fix`).

## Role -> `arouter` Tier Routing (`qctl config`)

`arouter` is the single black-box authority for `tier -> model` (and thinking) mappings on the host (`arouter config` / `arouter --set <tier> <model>`). Before each wave, `qctl` syncs active tier mappings into the worker profile via the `arouter` CLI (`--show` / `--set`) with zero notification secrets.

`qctl` configures only which `<engine>:<tier>` each queue role uses:

- `qctl config` — display active `runner` and `verifier` `<engine>:<tier>` bindings and their live `arouter` model targets.
- `qctl config runner <engine>:<tier>` — set default worker role tier (default: `grok:smart`).
- `qctl config verifier <engine>:<tier>` — set default verifier role tier (default: `goose:balanced`).
