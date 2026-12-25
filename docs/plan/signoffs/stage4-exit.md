# ACTL_v2-S4-E2 Stage 4 Exit Gate Receipt

- **Node:** `ACTL_v2-S4-E2` (`docs/plan/Actl_dec22/Actl_control_graph_plan.md` §5.4)
- **Date (UTC):** `2026-12-25`
- **Worktree / branch:** `/home/bot/wt/atools/s4-e2-exit-gate` on `wip/s4-e2-exit-gate`
- **Base:** `wip/s4-e1b-pins` `47009eee9bca736baa1487bd1700c191ba30674f`
- **Executor:** unprivileged `bot` (`uid=1001`)
- **Allowed paths:** `test/actl/test_s4_exit_gate.py`, `proof/stage4/P-S4-01.sh`, `docs/plan/signoffs/stage4-exit.md`

---

## 1. Non-root hermetic receipts (`EUID=1001`)

| Command | Exit | Observed |
| :--- | :--- | :--- |
| `chmod +x proof/stage4/P-S4-01.sh && bash proof/stage4/P-S4-01.sh` | `0` | `12 passed`; printed `[SKIP-NONROOT: run as root for live uid=999 kernel mount/unshare probe]`; `OK: P-S4-01` |
| `bash proof/stage4/P-S4-01.sh --require-root-kernel` | `77` | Same skip notice, then `FAIL: --require-root-kernel requires EUID==0` |
| `pytest -q -p no:cacheprovider test/actl/test_s4_exit_gate.py test/actl/test_arouter_blackbox_contract.py` | `0` | `24 passed` |
| `flock -w 900 /tmp/atools-heavy.lock pytest -q -p no:cacheprovider -m "not slow_e2e" test/actl` | `0` | `1991 passed, 4 deselected` |
| `ACTL_REPO="$PWD" ACTL_P02_SELFTEST=1 bash proof/stage0/P-S0-02.sh` | `0` | `OK: P-S0-02 (integration)` |
| `ACTL_REPO="$PWD" bash proof/stage0/P-S0-02.sh` | `1` | `FAIL: S0-R2.4: compliance audit --cursor is red` (bot `$HOME=/home/bot`; same Owner-root audit constraint recorded at `S4-E1b`) |

Hermetic coverage in `test/actl/test_s4_exit_gate.py` and `P-S4-01.sh`:

- `arouter sandbox-argv` unit properties: `arouter-sbx-<session>`, `User=atools_worker`, `ProtectHome=tmpfs`, `BindReadOnlyPaths=/root/atools:/root/atools`, `TemporaryFileSystem=<ACTL_ROOT>:ro`, inbox RO bind, outbox/worktree RW binds, `NoNewPrivileges=yes`, `RestrictNamespaces=yes`, `SystemCallFilter=~@mount`, `CapabilityBoundingSet=`, `RuntimeMaxSec`
- Pre-canonicalization `lstat` symlink rejection (`exit 2`)
- `ATOOLS_USE_PY=1` sandbox parity via `bin/arouter`
- `blocked` claim rejected below `min_attempts_before_block` and accepted at threshold
- `update_scope` fast path: `epoch` increment, new contract mint, oracle artifacts preserved, `attempts.implementer` reset, sprint-lifetime `attempts.live` preserved (`DOC-22 #6`)
- `session_cap` (`124`/`137`): `hard_caps_tripped` increment and `legal_actions == ("grant_attempts", "escalate_owner")` (`DOC-22 #5`)
- `owner_review_triggers` hold without Owner countersign
- `DOC-22 #7` `actl sprint amend` rejection on `frozen` sprint
- `O-12` Option C: `0` `router.process` imports in `src/actl/`, `sessions.tsv` + `<session>.json` Invariant `F`, conservative `actl gc` retaining active sessions and deleting expired ones

---

## 2. Root live kernel probe (morning Owner)

Unprivileged overnight run cannot launch system-bus `systemd-run --unit=arouter-sbx-... -p User=atools_worker` (`uid=999`). Live kernel denials (`ENOENT`/`EACCES`/`EROFS`, `Uid: 999`, `NoNewPrivs: 1`, `CapEff: 0000000000000000`, blocked `unshare -Ur` / `mount`) are implemented in `proof/stage4/P-S4-01.sh` and execute automatically when `EUID==0`.

Morning Owner command (exact 1-line):

```bash
bash proof/stage4/P-S4-01.sh --require-root-kernel
```

Expected root outcome: hermetic proofs green, live adversarial probe as `uid=999` green, exit `0`. Non-root with `--require-root-kernel` exits `77`.

---

## 3. Path / length check

Each of the three new files is `< 600` lines. `git diff --name-only 47009eee9bca736baa1487bd1700c191ba30674f..HEAD` after this commit must contain only those three paths.
