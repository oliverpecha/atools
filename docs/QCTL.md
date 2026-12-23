# qctl (`qctl` + `launchkit`) — 3-Plane Operator & Agent Guide

## 1. 3-Plane Architecture

| Plane | Path | Tracked / Synced | Role |
| :--- | :--- | :--- | :--- |
| **1. Code & Binaries** | `/root/atools/` (`bin/qctl`, `src/qctl/`) | Git-tracked | `scheduler.py`, `daemon.sh`, `foreman_lint.py`, hash-pinned `launchkit/`, `templates/qctl/`, `systemd/qctl.service`. |
| **2. Local Runtime Storage** | `/var/lib/qctl/` + `/root/.config/qctl/qctl_owner.key` | Local only | `pool.jsonl`, `history.jsonl`, `limits.json`, `.state/`, `campaigns/`, `archive/`. |
| **3. Human/Agent Bridge** | `/home/syncer/Sync/qctl/` | Syncthing-synced | `inbox/` (`*.workload.json`, `*.cancel.json`), `outbox/` (`<wave_id>_BUNDLE.md`, `*_MERGE_PLAN.sh`, `alerts/`), `README.md`. |

## 2. Environment Contract

- `QCTL_CODE_ROOT` (default `/root/atools/src/qctl`): locates `launchkit/` (`SHA256SUMS`, `campaign.sh`, `profiles/`) and `foreman_lint.py`.
- `QCTL_VAR_DIR` (default `/var/lib/qctl`): stores runtime queue state, audit ledger, limits, and campaign artifacts.
- `QCTL_SYNC_DIR` (default `/home/syncer/Sync/qctl`): reads `inbox/` and writes `<wave_id>_BUNDLE.md`, merge plans, and alerts.
- `QCTL_ROOT` (sandbox override): maps all three roots under one temporary directory for `qctl selftest` and unit tests.

## 3. Daily Operations

- **Service:** `systemctl status qctl.service` (unit tracked at `/root/atools/systemd/qctl.service`).
- **Status:** `qctl status` (alt-screen live TUI on TTY; use `--once` or `--md` for non-TTY/agents).
- **Approve:** `qctl approve <WI-TAG> | --p0 | --workload <wid> | --all`.
- **Safe Merge Window:** `qctl hold` -> execute `outbox/<wave_id>_MERGE_PLAN.sh` -> `qctl resume`.
- **Self-Service Cancel:** drop `*.cancel.json` into `/home/syncer/Sync/qctl/inbox/` matching `submitted_by.session` (and `cancel_token` if configured).
- **Selftest:** `qctl selftest` or `pytest -q test/actl/test_qctl_scheduler.py`.


## 4. Express UAT Pattern

When running a live `express` lane UAT workload, include **two tiny files** in the task scope:
1. **One tiny non-test file** (e.g., a small helper or doc/module touch) — prevents `mode=refactor` or test-only heuristics from downgrading the wave to `standard`.
2. **One tiny test file** (passing on the new change, not failing on `base_ref`) — prevents the preflight `red-on-base` gate from aborting the wave before runner dispatch.
