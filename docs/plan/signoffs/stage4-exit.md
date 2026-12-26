# ACTL_v2-S4-E2 Stage 4 Exit Gate Receipt

- **Node:** `ACTL_v2-S4-E2` (`docs/plan/Actl_dec22/Actl_control_graph_plan.md` §5.4)
- **Date (UTC):** `2026-12-26`
- **Worktree / branch:** `/home/bot/wt/atools/s4-signoff-closeout` on `wip/s4-signoff-closeout`
- **Base:** `main @ 6e00fbfb39d5d119c73a69f8f023c8a914539747`
- **S4-E2 feature / merge:** `a5f2e354490622833537341e427dac767c8bb3b7` / `fa8205ee5a8fd2c9e5de37880384b0ef4dd10b2d`
- **PB-4 signoff:** `docs/plan/signoffs/stage4-pb4-approval.md` (`47009eee9bca736baa1487bd1700c191ba30674f`)
- **Executor (this closeout):** unprivileged `bot` (`uid=1001`); Owner root kernel probe recorded on `main @ 6e00fbf`

---

## 1. Non-root hermetic receipts (`EUID=1001`)

Overnight `S4-E2` receipts on `wip/s4-e2-exit-gate` (base `47009ee`):

| Command | Exit | Observed |
| :--- | :--- | :--- |
| `chmod +x proof/stage4/P-S4-01.sh && bash proof/stage4/P-S4-01.sh` | `0` | `12 passed`; `[SKIP-NONROOT: run as root for live uid=999 kernel mount/unshare probe]`; `OK: P-S4-01` |
| `bash proof/stage4/P-S4-01.sh --require-root-kernel` | `77` | Same skip notice, then `FAIL: --require-root-kernel requires EUID==0` |
| `pytest -q -p no:cacheprovider test/actl/test_s4_exit_gate.py test/actl/test_arouter_blackbox_contract.py` | `0` | `24 passed` |
| `flock -w 900 /tmp/atools-heavy.lock pytest -q -p no:cacheprovider -m "not slow_e2e" test/actl` | `0` | `1991 passed, 4 deselected` |
| `ACTL_REPO="$PWD" ACTL_P02_SELFTEST=1 bash proof/stage0/P-S0-02.sh` | `0` | `OK: P-S0-02 (integration)` |

Hermetic coverage remains in `test/actl/test_s4_exit_gate.py` and `proof/stage4/P-S4-01.sh`: `sandbox-argv` unit properties, `lstat` symlink rejection, `ATOOLS_USE_PY=1` sandbox parity, blocked-claim threshold, `update_scope` fast path, `session_cap` legal actions, owner-review hold, frozen-sprint `amend` rejection, and Option C `actl gc`.

---

## 2. Verified Owner root live kernel adversarial probe

Executed on `main @ 6e00fbfb39d5d119c73a69f8f023c8a914539747` as root (`EUID==0`) via `bash proof/stage4/P-S4-01.sh --require-root-kernel`.

| Probe | Observed |
| :--- | :--- |
| Unit | `arouter-sbx-s4e2kernel.service` |
| Identity / privilege | `Uid: 999`, `NoNewPrivs: 1`, `CapEff: 0000000000000000` |
| Denied reads (`records`, `turns`, `challenger`, `root_home`, `bot_home`) | `errno: 2 ENOENT` |
| Denied writes (`repo`, `inbox`) | `errno: 30 EROFS` |
| Allowed writes (`outbox`, `worktree`) | `ok: true` |
| Blocked privilege syscalls | `unshare -Ur`: `rc=1 Operation not permitted`; `mount`: `rc=-31 SIGSYS` |
| Gate lines | `OK: root kernel adversarial probe`; `OK: P-S4-01`; `OK: P-S0-02 (integration)`; `run_suite_commit_msg.sh` `17/17 PASS` |

---

## 3. Live `actl dispatch-impl` + Option C smoke (`EUID=1001`)

Scratch `$ACTL_ROOT` from `mktemp -d /tmp/s4e2-dispatch-smoke.XXXXXX`, golden sprint `2026-10-16_public-profiles` installed, `profiles/implementer` present so `dispatch-impl` attaches `--sandbox-*` / `--profile-home`. `--engine` omitted. `ATOOLS_USE_PY` unset. Fast `ATOOLS_GROK_BIN` shim (no external LLM). Scratch tree removed after capture.

| Check | Observed |
| :--- | :--- |
| Rust resolver | `bin/arouter` traces `rust_bin=/usr/local/libexec/atools/arouter`; SHA-256 `13d1ddb48fa9842fb416dc29800603091a7b0dbace75af1e2bbbd4f7381dcca3` |
| Command | `actl --repo target-repo dispatch-impl --sprint 2026-10-16_public-profiles --mode foreground --tier cheap --json` |
| Session | `impl-public-profiles-e7fe-006`; workspace `workspaces/implementer-006` |
| Option C ledger | `$ACTL_ROOT/sprints/target-repo/2026-10-16_public-profiles/runs-sessions/implementer/impl-public-profiles-e7fe-006.json` |
| `D-61` fields | `resolved_engine=grok`, `resolved_model=default`, `resolved_family=xai`, `execution_class=L1` |
| `.exit` liveness | Ledger `.json` present with no `.exit` while the session ran; then `<session>.exit` = `1`; `verify_impl` archived `runs/logs/impl-006.exit` = `1` and unlinked the ledger `.exit` |
| `dispatch-impl` exit | `1` (`verification-007` red: shim wrote no closure; session ledger still complete) |
| Sandbox argv (Rust) | `arouter sandbox-argv --session impl-public-profiles-e7fe-006 ...` prints `systemd-run --unit=arouter-sbx-impl-public-profiles-e7fe-006` with `User=atools_worker`, `ProtectHome=tmpfs`, `TemporaryFileSystem=<ACTL_ROOT>:ro`, inbox RO bind, worktree/outbox RW binds, `NoNewPrivs`, `RestrictNamespaces`, `SystemCallFilter=~@mount` |
| Non-root note | Live `uid=999` `systemd-run` already passed as root on `main @ 6e00fbf` (§2). This smoke ran as `bot` (`owner_uid=1001`) |
| `actl gc --dry-run --json --sprint 2026-10-16_public-profiles` | exit `0`; `{"deleted": 0, "dry_run": true, "ok": true, "older_than": 30, "retained": 2}`; retained Option C `.../runs-sessions/implementer/impl-public-profiles-e7fe-006.json` and `runs/logs/impl-006.exit` with `reason: sprint_running` |

`D-29` on this worktree: `bash proof/stage0/selfcheck_mutations.sh` exit `0` (`control green, all 23 planted defects detected`).

---

## 4. Stage 4 Exit Gate

**Stage 4 Exit Gate: CLOSED / GO FOR STAGE 5**

Owner root kernel probe, `P-S4-01`, `P-S0-02`, `D-29`, live `dispatch-impl` Option C `.json` (`D-61`) + `.exit`, and `actl gc --dry-run` are recorded. `ACTL_v2-S5-L1` and `ACTL_v2-S5-L2` are ready for Wave 5A on Owner Stage 5 Go after merge of `wip/s4-signoff-closeout`.

---

## 5. Path / length check

Closeout files: `docs/plan/signoffs/stage4-pb4-approval.md`, `docs/plan/signoffs/stage4-exit.md`, `docs/plan/Actl_dec22/Stage_graph.md`, `docs/guide/actl_Guide.md`. Each is `< 600` lines (`stage4-exit.md` `< 180`, `stage4-pb4-approval.md` `< 150`). `git diff --name-only 6e00fbfb39d5d119c73a69f8f023c8a914539747..HEAD` after this commit must contain only those four paths.
