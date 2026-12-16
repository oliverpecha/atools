# pre-actl (`qctl` + `launchkit`) — 3-Plane Operator & Agent Guide

## 1. 3-Plane Architecture

| Plane | Path | Tracked / Synced | Role |
| :--- | :--- | :--- | :--- |
| **1. Code & Binaries** | `/root/atools/` (`bin/qctl`, `src/pre_actl/`) | Git-tracked | `scheduler.py`, `daemon.sh`, `foreman_lint.py`, hash-pinned `launchkit/`, `templates/pre-actl/`, `systemd/qctl.service`. |
| **2. Local Runtime Storage** | `/var/lib/pre-actl/` + `/root/.config/pre-actl/qctl_owner.key` | Local only | `pool.jsonl`, `history.jsonl`, `limits.json`, `.state/`, `campaigns/`, `archive/`. |
| **3. Human/Agent Bridge** | `/home/syncer/Sync/pre-actl/` | Syncthing-synced | `inbox/` (`*.workload.json`, `*.cancel.json`), `outbox/` (`STATUS.md`, `<wave_id>_BUNDLE.md`, `*_MERGE_PLAN.sh`, `alerts/`), `README.md`. |

## 2. Environment Contract

- `QCTL_CODE_ROOT` (default `/root/atools/src/pre_actl`): locates `launchkit/` (`SHA256SUMS`, `campaign.sh`, `profiles/`) and `foreman_lint.py`.
- `QCTL_VAR_DIR` (default `/var/lib/pre-actl`): stores runtime queue state, audit ledger, limits, and campaign artifacts.
- `QCTL_SYNC_DIR` (default `/home/syncer/Sync/pre-actl`): reads `inbox/` and writes `outbox/STATUS.md`, `<wave_id>_BUNDLE.md`, merge plans, and alerts.
- `QCTL_ROOT` (sandbox override): maps all three roots under one temporary directory for `qctl selftest` and unit tests.

## 3. Daily Operations

- **Service:** `systemctl status qctl.service` (unit tracked at `/root/atools/systemd/qctl.service`).
- **Status:** `qctl status` or read `/home/syncer/Sync/pre-actl/outbox/STATUS.md`.
- **Approve:** `qctl approve <WI-TAG> | --p0 | --workload <wid> | --all`.
- **Safe Merge Window:** `qctl hold` -> execute `outbox/<wave_id>_MERGE_PLAN.sh` -> `qctl resume`.
- **Self-Service Cancel:** drop `*.cancel.json` into `/home/syncer/Sync/pre-actl/inbox/` matching `submitted_by.session` (and `cancel_token` if configured).
- **Selftest:** `qctl selftest` or `pytest -q test/actl/test_qctl_scheduler.py`.
