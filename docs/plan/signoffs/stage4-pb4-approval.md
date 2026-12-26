# ACTL_v2-S4-E1b Stage 4 PB-4 Approval

- **Node:** `ACTL_v2-S4-E1b` (`PB-4`)
- **Date (UTC):** `2026-12-26`
- **Feature commit:** `47009eee9bca736baa1487bd1700c191ba30674f` (`WI-ACTL_S4-E1b`)
- **Merged onto:** `main @ 6e00fbfb39d5d119c73a69f8f023c8a914539747`
- **Worktree / branch:** `/home/bot/wt/atools/s4-signoff-closeout` on `wip/s4-signoff-closeout`
- **Executor:** unprivileged `bot` (`uid=1001`); Owner root `P-S0-02.sh` recorded on `main @ 6e00fbf`

---

## 1. Frozen blob SHAs (`P-S0-02.sh` pin refresh)

| Path | Blob SHA |
| :--- | :--- |
| `src/actl/INTERFACES.md` | `9d19275fdeee34aa3adc1eec80289ff95bff9718` |
| `test/actl/test_p09_defaults.py` | `c2baef1ef51d87ce295405a1af5e845895792356` |
| `hooks/pre-commit` | `51a614c5d0d5092e15146b3c3173cfb378e1ed0b` |

`git hash-object` on this worktree matches the three pins above. `INTERFACES.md` carries the `2026-12-25` Stage 4 `PB-4` revision note and `approved by Owner (PB-4)`.

---

## 2. Contract summary

- **`O-16` global `--repo <NAME>`:** `actl [--repo <NAME>] <command> ...` selects `Layout.repo`. Default remains `target-repo` when the flag is omitted. `cli.py` still auto-discovers `cmd_*.py`.
- **Retired `turns = 60`:** `config/graph.toml` `[hard_cap.implementer]` is solely `wall_clock = "45m"`. `wall_clock` is the universal hard cap (`INTERFACES.md` §3.2).
- **Stage 4 schema additions:** `schemas/common.json` documents `wall_clock` and `profile_home`; `schemas/sprint.json` adds optional `sandbox` (`deny` / `ro` / `rw`) and `profile_home`; `schemas/state.json` adds optional `oracle_review`, `failing_checks`, and `resolution`.
- **Option C / sandbox freeze (`INTERFACES.md` §1.12, §2):** ledger files live under `runs-sessions/<role>/`; `start_session` passes `--sandbox-deny`, `--sandbox-ro`, `--sandbox-rw`, and `--profile-home` for layout workspaces; `actl gc [--older-than <DAYS>] [--sprint <TAG>] [--dry-run] [--json]` is the Stage 4 collector.
- **`start_session` / `verify_impl` defaults:** Python signatures remain `engine: str = "cursor"` and `strict_tripwire: bool = False`; empty / `default` engine omits `--engine` so Rust `arouter` resolves `D-61` fields.

---

## 3. Owner root `P-S0-02.sh` and `D-29` receipts

Verified Owner root run on `main @ 6e00fbfb39d5d119c73a69f8f023c8a914539747`:

```text
OK: P-S0-02 (integration)
```

Fresh-seed / Stage 0 mutation self-check on this worktree (`HEAD 6e00fbfb39d5d119c73a69f8f023c8a914539747`):

| Command | Exit | Observed |
| :--- | :--- | :--- |
| `ACTL_REPO="$PWD" ACTL_P02_SELFTEST=1 bash proof/stage0/P-S0-02.sh` | `0` | `OK: P-S0-02 (integration)` |
| `bash proof/stage0/selfcheck_mutations.sh` | `0` | `ok: control green`; `M01`–`M23` detected; `selfcheck_mutations: control green, all 23 planted defects detected` |

`D-29` (`S4-E1b` gate): control fixture green, every planted golden defect detected, zero pinned-file drift under `ACTL_P02_SELFTEST=1`.

---

## 4. Decision

**PB-4 APPROVED** for `ACTL_v2-S4-E1b` at `47009eee9bca736baa1487bd1700c191ba30674f`, merged onto `main @ 6e00fbfb39d5d119c73a69f8f023c8a914539747`. Stage 4 interface freeze, `--repo` (`O-16`), retired `turns = 60`, schema additions, and `P-S0-02.sh` pin refresh stand. Stage 4 exit evidence continues in `docs/plan/signoffs/stage4-exit.md`.
