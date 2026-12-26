# 3-Track Convergence Dependency Graph (`ACTL_v2-*` | `RUST-*` | `TSUITE-*`)

- **Generated UTC:** `2026-12-23T18:25:01Z`
- **Authoritative Ruling:** `CONVERGENCE_3TRACK-Rust_port-actl_v2-test_suite-RULING.md` (`APPROVED WITH MANDATORY AMENDMENTS`)
- **Companion Tracker:** `Stage_graph.md` (promoted to `CONVERGENCE_3TRACK/Stage_graph.md`)
- **Strict Priority Weighting:** `1. ACTL_v2-*` > `2. RUST-*` > `3. TSUITE-*`
- **Baseline at Ruling:** `/root/atools` `main @ a8a2a7d` | `/root/atools-rust` `wip/rust-migration @ fea7584` (`RUST-A`, `STAGE B: GO`)
- **Architecture Boundary:** `actl` stays 100% Python (`py`) invoking certified Rust binaries (`arouter`, `asessions`, `afleet`, `abench`, `atools-tmux`) strictly across CLI + `<session>.json` boundaries.

---

## 1. Directed Convergence Dependency Graph

```text
  [ main @ a8a2a7d ]  +  [ wip/rust-migration @ fea7584 (RUST-A, STAGE B: GO) ]
                                       |
         ==============================v==============================
         STEP 0: SERIAL OWNER ROOT SSH UNBLOCK (~25m)
         =============================================================
                                       |
                                       v
                         +---------------------------+
                         |     [ACTL_v2-S3-HOST]     |
                         |  git bundle (a8a2+fea758) |
                         |  + verify + scratch clone |
                         |  + install mutmut (1.2G)  |
                         +-------------+-------------+
                                       |
                                       v
                         +---------------------------+
                         |         [RUST-B]          |
                         |  FF main -> fea7584       |
                         |  + flip bin/* & goose.sh  |
                         |    to default Rust        |
                         |    (ATOOLS_USE_PY=1 hot,  |
                         |     BG-08 TTY py kept,    |
                         |     llm_proxy.py kept)    |
                         |  + push main, rm worktree |
                         |  + reset /home/bot/atools |
                         |  + fix limits.json (B2)   |
                         +-------------+-------------+
                                       |
         ==============================v==============================
         STEP 1-PRE: PINNED-SAFE TEST HYGIENE (abash -> amerge, ~15m)
         =============================================================
                                       |
                                       v
                         +---------------------------+
                         |        [TSUITE-P1]        |
                         |  wip/tsuite-p1-hygiene    |
                         |  - root pytest.ini        |
                         |  - root test/conftest.py  |
                         |    (notify_fleet + dyn    |
                         |     slow_e2e on p01_doc)  |
                         |  - fix 2 non-root tests   |
                         |  - refresh Stage_graph.md |
                         |  - prove P-S0-02.sh (A2)  |
                         +------+-------------+------+
                                |             |
         =======================v=============v=======================
         STEP 1A || STEP 1B: 100% FILE-DISJOINT PARALLEL FAN-OUT
         =============================================================
                  |                                         |
   (qctl python-actl, MAXPAR=2,                   (abash solo D-52, MAXPAR=1,
    wip/train-actl, src/actl/ only)                wip/s3-pre-d52, Cargo in
                  |                                MemoryMax=1200M + flock)
          +-------+-------+                                 |
          v               v                                 v
 +----------------+ +--------------------+    +----------------------------+
 | ACTL_v2-S3-PRE | |   ACTL_v2-S3-PRE   |    |       ACTL_v2-S3-PRE       |
 |     [WI-1]     | |       [WI-2]       |    |           [WI-3]           |
 | qualify.py     | | cmd_dispatch_impl  |    | bin/arouter + goose.sh     |
 | 3 bugfixes     | | ../../mailboxes/   |    | --worktree-mode + timeout  |
 |                | | + session.py env   |    | + 4 D-61 fields (Rust+Py,  |
 |                | | + ATOOLS_SESSION_  |    |   detach+fg, prefix-strip  |
 |                | |   DIR export (B4)  |    |   resolved_family)         |
 +-------+--------+ +---------+----------+    +--------------+-------------+
         |                    |                              |
         +---------+----------+                              |
                   |                                         |
         ==========v=========================================v========
         STEP 1C: SERIAL OWNER MERGES (A5, B5) + ROOT G0.5 INSTALL
         =============================================================
                   |  1. amerge wip/train-actl -> main       |
                   |  2. amerge wip/s3-pre-d52 -> main       |
                   |     + root G0.5 rebuild/install arouter |
                   +--------------------+--------------------+
                                        |
                                        +--------------------------------------+
                                        v                                      |
                         +-----------------------------+                       |
                         |    ACTL_v2-S3-PRE [WI-4]    |                       |
                         |  cmd_dispatch --engine=""   |                       |
                         |  + 10-pt black-box ratchet  |                       |
                         |  + SKILL.md 2-line rule     |                       |
                         |  + full PB-5 + actl-smoke   |                       |
                         +--------------+--------------+                       |
                                        |                                      |
         ===============================v=============================         |
         STEP 2: THESIS GATE (Interactive, PAUSE trap, USE_PY unset)           |
         =============================================================         |
                                        |                                      |
                                        v                                      |
                         +-----------------------------+                       |
                         |       [ACTL_v2-S3-C]        |                       |
                         |  50-150 LoC cross-family    |                       |
                         |  sprint on live Rust arouter|                       |
                         |  + mutmut audit (|M_elig|>0)|                       |
                         +------+---------------+------+                       |
                                |               |                              |
                  (Path 4)      |               |  (Path 1 / 2 / 3)            |
                  +-------------+               v                              |
                  v              +-----------------------------+               |
       [SHIP S0-S3 & STOP]       |       [ACTL_v2-S3-D]        |               |
       (Cut Stages 4-5)          |  spec-S3.md + 7 DOC-22 fix  |               |
                                 |  + phase12.py + lock O-12,16|               |
                                 +------+---------------+------+               |
                                        |               |                      |
                                        |    (Path 3)   v                      |
                                        |    +---------------------+           |
                                        |    |  [ACTL_v2-S3-E]     |           |
                                        |    |  (CONDITIONAL:      |           |
                                        |    |   mutmut AST Q5)    |           |
                                        |    +----------+----------+           |
                                        |               |                      |
         ===============================v===============|=============         |
         STEP 3A: STAGE 4 PARALLEL WAVES                |                      |
         ===============================================|=============         |
                 |                        |             |                      |
      (Wave 4A: qctl MAXPAR=2,    (Wave 4B: abash solo  |                      |
       wip/train-actl)             D-52, MAXPAR=1 +     |                      |
          +------+------+          root G0.5 install)   |                      |
          v             v                 v             |                      |
  +--------------+ +-----------+ +------------------+   |                      |
  |ACTL_v2-S4-L1 | |ACTL_v2-   | |  ACTL_v2-S4-L2   |   |                      |
  |routing.py    | |S4-L3      | |  Rust sandbox.rs |   |                      |
  |              | |cmd_gc.py  | |  + sandbox-argv  |   |                      |
  |              | |(state_lock| |  + lstat check   |   |                      |
  |              | | + Opt C)  | |  + USE_PY parity |   |                      |
  +------+-------+ +-----+-----+ +--------+---------+   |                      |
         |               |                |             |                      |
         +---------------+-------+--------+-------------+                      |
                                 v                                             |
                  +-----------------------------+                              |
                  |       [ACTL_v2-S4-E1a]      |                              |
                  |  Non-frozen wiring + Opt C  |                              |
                  |  + M-07 kill matrix         |                              |
                  |  ** actl ratchet 6 -> 0 **  |-------------------+          |
                  +--------------+--------------+                   |          |
                                 |                                  |          |
                                 v                                  |          |
                  +-----------------------------+                   |          |
                  |   [ACTL_v2-S4-E1b] (PB-4)   |                   |          |
                  |  Single batched pin refresh |                   |          |
                  |  INTERFACES.md, cli --repo, |                   |          |
                  |  retire turns=60, P-S0-02   |                   |          |
                  +--------------+--------------+                   |          |
                                 |                                  |          |
                                 v                                  |          |
                  +-----------------------------+                   |          |
                  |       [ACTL_v2-S4-E2]       |                   |          |
                  |  In-unit OS kernel probe    |                   |          |
                  |  (mountinfo/CapEff/symlinks)|                   |          |
                  |  + 1 live dispatch-impl     |                   |          |
                  +--------------+--------------+                   |          |
                                 |                                  |          |
                    (Affirmative Owner Stage 5 Go)                  |          |
                                 |                                  |          |
         ========================v====================    ==========|==========v======
         STEP 3B: STAGE 5 (Independent of RUST-C)         STEP 4: POST-FREEZE TRACK
         =============================================    (Calendar >= 2026-12-29)
                                 |                        ============================
                 (Wave 5A: qctl MAXPAR=2)                           |          |
                     +-----------+-----------+                      |          |
                     v                       v                      |          v
             +---------------+       +---------------+              |  +--------------------+
             | ACTL_v2-S5-L1 |       | ACTL_v2-S5-L2 |              |  |    [TSUITE-P2]     |
             | curation_     |       | closeout.py   |              |  | (>= 2026-12-29 +   |
             | checks.py     |       | (state_lock)  |              |  |  WI-3 resolved_*)  |
             +-------+-------+       +-------+-------+              |  | - python-actl.sh   |
                     |                       |                      |  |   -m not slow_e2e  |
                     +-----------+-----------+                      |  | - fanout.sh D-61   |
                                 v                                  |  |   + .exit neg test |
                     +-----------------------+                      |  | - qctl notify      |
                     |    [ACTL_v2-S5-E1]    |                      |  |   ** 3 -> 0 **     |
                     |  curator.py, cmd_     |                      |  | - re-pin SHA256    |
                     |  curate, E1.4-E1.6    |                      |  | - atest/Makefile   |
                     +-----------------------+                      |  +---------+----------+
                        (STAGES 0-5 CLOSED!)                        |            |
                                                                    |            v
                                                                    |  +--------------------+
                                                                    |  |   [ROLE-CUTOVER]   |
                                                                    |  | (Option B --role:  |
                                                                    |  | - actl/session.py  |
                                                                    |  | - qctl/fanout.sh   |
                                                                    |  | - SESSION_FLAGS    |
                                                                    |  | - asessions/afleet |
                                                                    |  |   ROLE col/filter) |
                                                                    |  +---------+----------+
                                                                    |            |
                                                                    +-----+------+
                                                                          |
                                                 (+ standalone llm_proxy.py preserved
                                                  + Owner ATOOLS_USE_PY=1 sunset sign-off)
                                                                          v
                                                               +--------------------+
                                                               |      [RUST-C]      |
                                                               | tag v0.1.8-py-arch |
                                                               | rm ATOOLS_USE_PY=1 |
                                                               | del src/{router,   |
                                                               | fleet,sessions,    |
                                                               | bench} + 56 tests  |
                                                               +--------------------+
```

---

## 2. Critical Cross-Track Join Edges

| Join Edge | Blocking Condition | Why It Matters |
| :--- | :--- | :--- |
| `ACTL_v2-S3-HOST` -> `RUST-B` -> `TSUITE-P1` -> `Step 1A/1B` | Pre-cutover bundle backup + default-Rust flip on `main` + `limits.json` `B2` fix + non-root `test/actl` `B3` fix | Eliminates 382 lines of `bin/arouter` + `engines/goose.sh` branch drift and ensures `qctl` `python-actl` waves pass on first run. |
| `ACTL_v2-S3-PRE [WI-1, WI-2]` + `[WI-3]` -> `[WI-4]` | Serial `amerge` of `wip/train-actl`, then `amerge` of `wip/s3-pre-d52` + root `G0.5` install of `arouter` | Prevents `WI-2`/`WI-4` collision on `src/actl/cmd_dispatch_impl.py` (`B5`) and guarantees `WI-4` tests live Rust + Python `D-61` `<session>.json`. |
| `WI-ASESSIONS-LIVE-WINDOW` (`bad9a0f`) + `TSUITE-P2` -> `ROLE-CUTOVER` (`>= 2026-12-29`) | `bin/arouter --role <name>` live on `main` (`bad9a0f`) + `src/qctl/` freeze expires | Wires explicit `--role <persona>` across `actl/session.py`, `qctl/fanout.sh`, `SESSION_FLAGS`, and `asessions`/`afleet` role UI, retiring fragile label-suffix role hacks. |
| `ACTL_v2-S3-PRE [WI-3]` -> `TSUITE-P2` (`>= 2026-12-29`) | `<session>.json` `resolved_engine` / `resolved_model` / `resolved_family` live on `main` + `src/qctl/` freeze expires | Lets `fanout.sh` drop hardcoded `--engine`/`--model` and grok env injections while preserving `GIT_AUTHOR_NAME` verification. |
| `ACTL_v2-S4-E1a` + `TSUITE-P2` -> `RUST-C` | `src/actl/` ratchet allowlist `6 -> 0` (Option C file ledger) AND `src/qctl/` ratchet allowlist `3 -> 0` (`send_telegram` decoupled) + `llm_proxy.py` retained (`13c65ff`) + Owner `ATOOLS_USE_PY=1` sunset | Prevents `RUST-C` Python deletion from breaking `actl`, `qctl`, or `atools-llm-proxy.service`. `ACTL_v2-S5` runs independently after `ACTL_v2-S4-E2` + Owner Go. |

---

## 3. Execution Order & Lane Summary

| Step | Node ID(s) | Track | Execution Lane / Concurrency | Hard Gate / Exit Evidence |
| :--- | :--- | :--- | :--- | :--- |
| **Step 0** | `ACTL_v2-S3-HOST`, `RUST-B` | `ACTL_v2` + `RUST` | Owner Root SSH (serial) | Bundle verified + scratch clone, `mutmut` installed, `main` flipped to default Rust (`ATOOLS_USE_PY=1` hot), `SHA256SUMS` OK, `limits.json` `B2` fixed, `/home/bot/atools` reset (`B7`) |
| **Step 1-PRE** | `TSUITE-P1` | `TSUITE` | `abash` (`wip/tsuite-p1-hygiene`) -> `amerge` | `pytest.ini`, root `test/conftest.py` (`test_notify_fleet.py` + dynamic `slow_e2e` on `test_p01_doctor.py`), 2 non-root launchkit tests fixed (`B3`), `Stage_graph.md` refreshed (`B6`), `P-S0-02.sh` + `--self-test` PASS (`A2`) |
| **Step 1A \|\| 1B** | `ACTL_v2-S3-PRE` (`WI-1`, `WI-2` \|\| `WI-3`) | `ACTL_v2` + `D-52` | `qctl` `MAXPAR=2` (`wip/train-actl`) \|\| `abash` solo (`wip/s3-pre-d52`, Cargo in `1200M` cgroup) | `WI-1` `qualify.py`, `WI-2` mailbox paths + `ATOOLS_SESSION_DIR` (`B4`), `WI-3` `--worktree-mode` + 4 `D-61` fields in Rust+Py & detach+fg (`A1`, `B4`) |
| **Step 1C** | `ACTL_v2-S3-PRE` (`WI-4`) | `ACTL_v2` | Serial `amerge` + root `G0.5` `arouter` install -> `WI-4` | `--engine=""` default, 10-point black-box ratchet, `SKILL.md` 2-line rule, full `PB-5`, live `/var/tmp/actl-smoke` receipt |
| **Step 2** | `ACTL_v2-S3-C` | `ACTL_v2` | Interactive (`PAUSE` trap, `ATOOLS_USE_PY` unset) | 50-150 LoC cross-family sprint on Rust `arouter` + `mutmut` (`\|M_elig\| > 0`) -> `Path 4 -> 2 -> 3 -> 1` scorecard |
| **Step 3A** | `ACTL_v2-S3-D` (+ `S3-E`) -> `Wave 4A/4B` -> `S4-E1a` -> `S4-E1b` -> `S4-E2` | `ACTL_v2` + `D-52` | `qctl` `MAXPAR=2` (`S4-L1/L3`), `abash` solo (`S4-L2` Rust `sandbox.rs` + `sandbox-argv`) | `S4-E1a` `actl` ratchet `6 -> 0`; `S4-E1b` single `PB-4` pin refresh; `S4-E2` in-unit kernel security receipt |
| **Step 3B** *(DONE)* | `ACTL_v2-S5-L1` (`ad56256`), `S5-L2` (`3e80131`) -> `S5-E1` (`ef4250b`) | `ACTL_v2` | Wave 5A (`88269ca`) -> `S5-E1` (`ef4250b`) | Full S0-S5 green (2036 passed) + `DOC-22` `ImportError` negative control (`CLOSED`) |
| **Step 4** | `TSUITE-P2` -> `ROLE-CUTOVER` *(Option B)* -> `RUST-C` | `TSUITE` + `AROUTER` + `RUST` | Post-freeze (`>= 2026-12-29`) -> Owner `RUST-C` tag | `python-actl.sh -m "not slow_e2e"`, `fanout.sh` D-61, `ROLE-CUTOVER` (`actl`+`qctl` `--role` + `asessions`/`afleet` role UI), `qctl` ratchet `3 -> 0`, `llm_proxy.py` kept, `v0.1.8-py-archive` + Python deletion |
