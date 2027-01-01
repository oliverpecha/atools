# qctl (`qctl` + `launchkit`) — 3-Plane Operator & Agent Guide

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

## 1. 3-Plane Architecture

| Plane | Path | Tracked / Synced | Role |
| :--- | :--- | :--- | :--- |
| **1. Code & Binaries** | `/root/atools/` (`bin/qctl`, `src/qctl/`) | Git-tracked | `scheduler/` (`admit.py`, `dispatch.py`, `import_gate.py`, `outbox_telemetry.py`, `sandbox_exec.py`, `status.py`), `trains.py`, `tui.py`, `foreman_lint.py`, hash-pinned `launchkit/`, `systemd/qctl.service`. |
| **2. Local Runtime Storage** | `/var/lib/qctl/` + `/root/.config/qctl/qctl_owner.key` | Local only | `pool.jsonl`, `history.jsonl`, `limits.json`, `.state/`, `campaigns/`, `archive/`. |
| **3. Human/Agent Bridge** | `/home/syncer/Sync/qctl/` | Syncthing-synced | `inbox/` (`*.workload.json`, `*.cancel.json`), `outbox/` (`status.json`, `<wave_id>_RESULT.json`, `<wave_id>_BUNDLE.md`, `*_MERGE_PLAN.sh`, `alerts/`), `README.md` (mirrored from `src/qctl/README.md` via `abash drift --fix`). |

## 2. Environment Contract

- `QCTL_CODE_ROOT` (default `/root/atools/src/qctl`): locates `launchkit/` (`SHA256SUMS`, `campaign.sh`, `profiles/`) and `foreman_lint.py`.
- `QCTL_VAR_DIR` (default `/var/lib/qctl`): stores runtime queue state, audit ledger, limits, and campaign artifacts (`0700 root:root`).
- `QCTL_SYNC_DIR` (default `/home/syncer/Sync/qctl`): reads `inbox/` and writes `outbox/status.json`, `<wave_id>_RESULT.json`, `<wave_id>_BUNDLE.md`, merge plans, and alerts.
- `QCTL_ROOT` (sandbox override): maps all three roots under one temporary directory for `qctl selftest` and unit tests.
- Worker sandbox (`sandbox_exec.py`): runs as unprivileged `qrunner` with `TasksMax=1024`, `EnvironmentFile=-/etc/qctl/qrunner.env`, no `ATOOLS_SESSION_DIR` override (per-session `<cid>/meta.json`), and clean temp `HOME` in `python-actl.sh` (`-m "not slow_e2e"`, `GATE_PROOFS=none` sentinel).

## 3. Daily Operations

- **Service:** `systemctl status qctl.service` (unit tracked at `/root/atools/systemd/qctl.service`).
- **Status (Root & Non-Root `bot`):** `qctl status` prints the live dashboard (or reads `outbox/status.json` locklessly when run as non-root `bot`). Use `qctl live [wave_id] [--once]` for interactive alt-screen tailing (Ctrl+C restores scrollback with the final frame persisted) or single-shot report tails.
- **Approve:** `qctl approve <WI-TAG> | --p0 | --workload <wid> | --all`.
- **Train Auto-Bootstrap:** Workloads targeting a missing `wip/train-[a-z0-9-]+` ref atomically CAS-create it from `main` (cap 16) and fast-forward mirror it to `/srv/git/atools.git`.
- **Workload Overrides:** `env_overrides` permits `RUNNER_WAIT`, `MAXRERUN`, `RUNNER_MODEL` (allowlisted in `limits.json` `allowed_runner_models`), and `RUNNER_THINKING` (`low|medium|high|xhigh`).
- **Safe Merge Window:** `qctl hold` -> run `abash merge <wip/*>` (or execute `outbox/<wave_id>_MERGE_PLAN.sh`) -> `qctl resume`.
- **Self-Service Cancel:** drop `*.cancel.json` into `/home/syncer/Sync/qctl/inbox/` matching `submitted_by.session` (and `cancel_token` if configured).
- **Selftest:** `qctl selftest` or `pytest -q test/qctl test/actl/test_qctl_scheduler.py`.

## 4. Express UAT Pattern

When running a live `express` lane UAT workload, include **two tiny files** in the task scope:
1. **One tiny non-test file** (e.g., a small helper or doc/module touch) — prevents `mode=refactor` or test-only heuristics from downgrading the wave to `standard`.
2. **One tiny test file** (passing on the new change, not failing on `base_ref`) — prevents the preflight `red-on-base` gate from aborting the wave before runner dispatch.

## Role -> `arouter` Tier Routing (`qctl config`)

`arouter` is the single black-box authority for `tier -> model` (and thinking) mappings on the host (`arouter config` / `arouter --set <tier> <model>`). Before each wave, `qctl` syncs active tier mappings into the worker profile via the `arouter` CLI (`--show` / `--set`) with zero notification secrets.

`qctl` configures only which `<engine>:<tier>` each queue role uses:

- `qctl config` — display active `runner` and `verifier` `<engine>:<tier>` bindings and their live `arouter` model targets.
- `qctl config runner <engine>:<tier>` — set default worker role tier (default: `grok:smart`).
- `qctl config verifier <engine>:<tier>` — set default verifier role tier (default: `goose:balanced`).
