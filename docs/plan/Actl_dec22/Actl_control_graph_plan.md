# Actl Stages 3-5 Control-Graph Delivery Plan (Consolidated v2 - Dec 22)

- **Canonical Path:** `docs/plan/Actl_dec22/Actl_control_graph_plan.md`
- **Companion Tracker:** `docs/plan/Actl_dec22/Stage_graph.md` (single flat Owner control table; zero Stage-Lead / Node-Foreman ceremony)
- **Verified Baseline:** `/root/atools` & `/srv/git/atools.git` at `0557691f156725c38efba762142971543c5b6b92` (`2026-12-22`)
- **Inputs Consolidated:** Draft `01_ACTL_CONTROL_GRAPH_PLAN.md` (`DOC-01`) + `AGENT.md` (`DOC-02`) + Round-1 adversarial/host reviews + live MochiClaw code probes + 4 Owner architectural rulings + 2 Round-2 external reviews (`Actl_control_graph_plan-review_sol.md` & `Actl_control_graph_plan-review_sonnet.md`, `2026-12-22`).
- **Normative Decisions Recorded Here:** Introduces **D-61** (superseding **D-56**; next ID after `D-60` in `docs/plan/signoffs/s1-s2-closure-record.md`): strict black-box `arouter` selection with white-box `<session>.json` audit metadata for Invariant `F`; locks **O-12** (Option C file-based session ledger + systemd/arouter liveness); locks **O-16** (optional CLI `--repo <NAME>` wired at `S4-E1b` `PB-4`, leaving `Layout.__init__` untouched).

---

## 1. Stakeholder Mandate & Four Normative Owner Rulings

This document is the single authoritative execution specification for `actl` Stages 3-5. It embeds verified file/line code truth from host probes so executing workers and milestone reviewers do not re-probe settled facts or re-litigate rejected ceremony.

### 1.1 Owner Ruling #1 - Strict Black-Box `arouter` Selection + White-Box Audit (`D-61`, Supersedes `D-56`)
- **Why `D-56` is reversed:** Commit `a054a01` (`WI-ACTL_S3W2-ENGDEFAULT`, recorded as `D-56` in `docs/plan/signoffs/s1-s2-closure-record.md:29,37`) set `dispatch-impl --engine` default to `"goose"` and forced `actl` to pass `--engine` on every call. That defeated the core purpose of `bin/arouter`: allowing the Owner to switch default engines, models, or tiers in `~/.atools/arouter/config.json` (`arouter --set-default <engine>`) for cost incentives, outages, or new model launches without touching `actl` or `qctl` callers.
- **Selection Contract (Black Box):** `actl` passes **intent and generic policy only** to `bin/arouter`: `--label <session>`, `--timeout <wall_clock>`, optional `--detach`, `--worktree-mode`, `<tier>`, `<instruction>`, and (from Stage 4 `S4-L2`) engine-agnostic `--sandbox-{deny,ro,rw}` + `--profile-home` flags. `actl` omits `--engine` unless a human caller explicitly passes `--engine <ENG>` on the CLI. `actl` MUST NOT hardcode engine names as runtime defaults, enforce engine-specific turn limits (`turns = 60`), or invoke `engines/*` internals (`goose_systemd.sh`, `pod_fs.py`) directly.
- **Audit Contract (White Box for Invariant `F` & `L10`):** Black-box selection must not blind auditability (`Review-2 F2`). When `bin/arouter` resolves `(engine, model, model_family, execution_class)` via `src/router/config.py` and `src/router/model_resolver/resolver.py`, it writes `resolved_engine`, `resolved_model`, `resolved_family`, and `execution_class` into `<ATOOLS_SESSION_DIR>/<session>.json`. `actl` reads those fields post-run to populate `runs/sessions.tsv` (`INTERFACES.md §3.6`: `engine`, `model`, `model_family`) and enforce cross-family Invariant `F` against recorded values (failing or flagging per design when Implementer shares `model_family` with Challenger).
- **Owner Sequencing Mandate:** Do NOT postpone black-box `arouter` restoration until after `S3-C` (`Review-2 F1` rejected). Restoring the black-box boundary happens in `S3-PRE` before spending `S3-C` sprint tokens.

### 1.2 Owner Ruling #2 - Zero Process Ceremony (Two Tiers Only)
- Eliminate the proposed 4-tier `Board -> Stage Lead -> Node Foreman -> qctl` hierarchy, per-node prose runbooks (`docs/plan/runbooks/stage<N>-<node>.md`), and per-LEAF prose `verdict.md` files.
- **Operating Model:** **Owner** (maintains `docs/plan/Actl_dec22/Stage_graph.md`, dispatches `qctl` / `abash` waves, runs `amerge` on raw SHA-bound command receipts per `L11` and `D-59`) -> **Worker Wave**. Signoff files under `docs/plan/signoffs/` are written strictly at the **`S3-C` thesis gate**, **`S4-E1b` (`PB-4`) frozen-interface merge**, and **`S4-E2` security receipt**.

### 1.3 Owner Ruling #3 - Disposable-Hardware Redline Parallelism (`Step A` Live, `src/qctl/` Freeze Intact)
- Hardware on MochiClaw (3.8 GB VPS) is treated as disposable; redline utilization is preferred so long as control daemons survive and failed worker waves self-heal after OOM.
- Live host configuration already implements `Step A` (single-branch multi-slot waves on `wip/train-actl`) with `max_slots=3`, `MAXPAR=3` inside a single `MemoryHigh=2000M` / `MemoryMax=2400M` (`OOMScoreAdjust=200`) wave cgroup, while `abash-worker.service` (`OOMScoreAdjust=-900`, `OOMPolicy=continue`) and `qctl.service` (`OOMScoreAdjust=-800`, `OOMPolicy=continue`) are OOM-armored and `reconcile.py` auto-retries `exit 137` up to `max_infra_retries = 2`.
- `src/qctl/` and `bin/qctl` remain untouched during their active 7-day freeze (`DEFAULT_REQUIRE_OWNER_PATHS`). Multi-branch `Step B` (`QCTL-EXT`) is cut from Stages 3-5 because dropping `busy_repos` without a host Git `flock` risks silent lost merges.

### 1.4 Owner Ruling #4 - Single Batched `PB-4` / `P-S0-02.sh` Pin Refresh at `S4-E1b`
- `S3-PRE`, `S3-C`, `S3-D`, `S4-L1..L3`, and `S4-E1a` perform **zero edits** to any `P-S0-02.sh` blob-pinned path (`src/actl/INTERFACES.md`, `proof/stage0/*`, `fixtures/golden/*`, `tools/*`, or `test/actl/test_p01..p14*.py`) and zero edits to `PB-3`-frozen `src/actl/cli.py` or `src/actl/next.py`.
- All frozen-contract updates (`INTERFACES.md`, `cli.py` global `--repo` [and subcommand registration if static], `config/graph.toml` + `sprint.py:191-193` + `test_p09_defaults.py` `turns = 60` retirement, and `P-S0-02.sh` blob hashes) are isolated into one small, auditable commit node **`S4-E1b`** (`tools/mutate.py` remains untouched).

---

## 2. Verified Host & Code Ground Truth (`0557691` - Reference Evidence)

Facts below were verified directly against `/root/atools` and `/srv/git/atools.git` at `0557691f156725c38efba762142971543c5b6b92` across the `2026-12-22T10:17Z-13:15Z` probes (`20261222T1224Z_1_probe_actl_plan_v2_OK.txt` and `20261222T1308Z_1_probe_compliance_audit_OK.txt`).

### 2.1 Host Capacity, Accounts, Locks & Git Sync State
- **Compute & Memory:** `nproc = 2` vCPUs; `MemTotal = 3819 MB`; idle `MemAvailable = 2809 MB` (`1010 MB` used); `SwapTotal = 2047 MB` (`164 MB` used, priority `-2`).
- **Service Accounts & Locks:** `qrunner` (`uid=996`), `atools_worker` (`uid=999`), `bot` (`uid=1001`, groups `bot,atools-locks,syncer`), `syncer` (`uid=1000`). `/run/atools-locks/` (`drwxr-s--- root:atools-locks`) holds `atools-cargo.lock`, `atools-git-wt.lock`, and `atools-heavy.lock`. `arouter-fleet.service` is inactive; `mutmut` is not yet installed.
- **Git Repositories:** `/root/atools` `HEAD` and `/srv/git/atools.git` `refs/heads/main` both match `0557691f156725c38efba762142971543c5b6b92` (43+ local commits ahead of GitHub on a single disk). Active remote `wip/*` branches at probe time: `wip/qctl-remove-status-md`, `wip/rust-migration`, `wip/test-hermetic-git-ident` (no active `wip/train-*` train). All `abash` worker scripts fetch `origin` (`/srv/git/atools.git`) and branch worktrees under `/home/bot/wt/atools/<slug>` off `refs/remotes/origin/main` (or active `origin/wip/train-*`).
- **Decision ID Baseline:** Highest existing decision ID in `docs/plan/` is **`D-60`** (`docs/plan/signoffs/s1-s2-closure-record.md:41`); **`D-61`** is assigned here.
- **Note on Uncommitted v1 Plan Files:** `/root/atools/docs/plan/Actl_dec22/` contained v1 drafts dated Dec 22 11:43 (`25709` B and `3864` B). Move or clean them if untracked before `amerge wip/plan-actl-dec22`.

### 2.2 Exact `P-S0-02.sh` Pin, `cursor -> grok` Rename & `D-52` Maintenance-Lane Audit (Closes `Review-2 F4`)
- **Legacy `cursor` -> `grok` Rename Note:** The provider renamed Cursor CLI to `grok` (confirmed in `audit/atools-compliance_audit.sh --cursor`, where `ADP-01`/`ADP-02` probe runtime binary `grok`). The legacy `--cursor` flag name in `audit/atools-compliance_audit.sh` and frozen `engine: str = "cursor"` default in `src/actl/INTERFACES.md` remain as-is until `S4-E1b` (`PB-4`) retires `start_session`'s engine default to `""`. Note also that `P-S0-02.sh` check `S0-R2.4` (`compliance_audit --cursor`) checks `$HOME` (`/root` for Owner, `/home/bot` for `abash` workers), so `bot` runs `ACTL_P02_SELFTEST=1 P-S0-02.sh` + `--self-test` while Owner runs full `P-S0-02.sh` under `/root` at `amerge`.
- **Verified `proof/stage0/P-S0-02.sh` (lines 1-40 header & 54-160 `is_authorized_pb2_modification`):**
  - **Blob-pinned files (`PB-2`):** `src/actl/INTERFACES.md`, `tools/mutate.py`, `tools/unfiles.py`, `docs/plan/layout-transition-memo.md`, `docs/plan/runbooks/layout-transition-a-authoring.md`, `fixtures/golden/**`, `proof/stage0/**`, `proof/run_suite_actl_s0.sh`, `proof/run_suite_commit_msg.sh`, and `test/actl/{conftest,helpers,test_p01..test_p14}*.py` (including `test/actl/test_p09_defaults.py:36`, asserting `hard_cap.implementer == {"wall_clock": "45m", "turns": 60}`).
  - **NOT pinned in `P-S0-02.sh` (modifiable in integration mode without pin refresh):** `src/actl/qualify.py`, `src/actl/cmd_qualify.py`, `src/actl/cmd_lock.py`, `src/actl/cmd_dispatch_impl.py`, `src/actl/session.py`, `src/actl/next_rules/phase12.py`, `test/actl/test_s3w1_session_flags.py`, `test/actl/test_s3w2_dispatch_engine_default.py`, `test/actl/test_s3_b1_standins.py`, and new files under `src/actl/`, `test/actl/`, or `docs/plan/Actl_dec22/` (`D-41`).
  - **`D-52` Maintenance Lane (`docs/plan/spec-S0.md:33`, `addendum.md:733`):** Existing files at `bin/arouter`, `bin/asessions`, and subtrees `src/router/*`, `src/sessions/*`, `src/core/*`, `engines/*`. Controlled by the **`PB-5` verification list** (`addendum.md:790`, `maintenance-lane-owner-approval.md:16`), mapping directly to existing repo scripts: `proof/stage0/P-S0-02.sh`, `proof/run_suite_engines.sh`, `proof/run_suite_session_persistence.sh`, `proof/run_suite_exit_code.sh`, `proof/run_suite_commit_msg.sh`, `proof/run_suite_actl_s0.sh`, `audit/atools-compliance_audit.sh --cursor` (runs against `grok` runtime under root) + `--self-test`.
  - **Zero-Drift `start_session` Rule (Resolves `Review-2 F4`):** `INTERFACES.md §1.10` & `§4` freeze `start_session(..., engine: str = "cursor", wall_clock: str = "45m") -> int` (legacy name for `grok`). In `S3-PRE`, keep the parameter default `engine: str = "cursor"` in `session.py` for verbatim `INTERFACES.md` parity, add sentinel handling `if engine and engine != "default": cmd.extend(["--engine", engine])`, and have `cmd_dispatch_impl.py` (`--engine default=""`) pass `engine=args.engine` (`""` when omitted). Zero signature drift in Stage 3; `INTERFACES.md` updates `engine: str = ""` cleanly at `S4-E1b` (`PB-4`).
  - **Existing Helpers Confirmed by Probe:** `src/actl/seq.py:80` defines `state_lock(layout: Layout, tag: str) -> Iterator[None]`; `src/actl/layout.py:121` defines `Layout.state_lock(self, tag: str) -> Path`; `src/actl/cli.py:41,52` initializes `subparsers = parser.add_subparsers(dest="command", required=True)` and `layout = Layout()` (uses dynamic `importlib.import_module` at lines 26-28); `src/actl/sprint.py:191-193` emits `[hard_cap.implementer]` + `turns = {hc.get('turns', 60)}` matching `config/graph.toml` (`wall_clock = "45m"`, `turns = 60`).

### 2.3 Exact `qctl` Single-Wave Cgroup & Merge Serialization Truth (Closes `Review-1 B-03, B-04` & `Review-2 F9`)
- **Cgroup Topology (`src/qctl/scheduler/sandbox_exec.py:192, 209-272`):** One wave spawns **one shared transient system service** `systemd-run --unit=qctl-wave-<wave_id> --wait --pipe --collect -p Type=exec -p User=qrunner -p Group=qrunner -p KillMode=control-group -p OOMScoreAdjust=200 -p MemoryHigh=2000M -p MemoryMax=2400M -p TasksMax=256`. Inside that single unit, `dispatch.py:194,209` sets `meta["maxpar"] = len(verified_tasks)` (exported as `MAXPAR` at `sandbox_exec.py:192` into `launchkit/campaign.sh` / `fanout.sh`).
- **Why Same-Wave Git Imports Are Already Serialized (`sandbox_exec.py:269-272`, `trains.py:165-212`):**
  1. During worker execution inside `qctl-wave-<wave_id>`, each parallel slot runs in its own isolated disposable clone/worktree on a distinct task branch (`wip/<task>-v1`) - no concurrent writes to `/root/atools` or `wip/train-actl`.
  2. `subprocess.run(argv)` (`sandbox_exec.py:269`) blocks until all parallel tasks in the wave exit and the `systemd-run --wait` unit terminates.
  3. Only after the unit exits does `import_wave_outputs()` import task branches, and only during `reconcile_running_waves_locked()` - **under `QueueLock(ctx)`** - does `auto_merge_staging_wave()` (`trains.py:172-212`) check out one temp worktree `/var/tmp/qctl-train-<wave_id>-<pid>` and merge passing task branches **serially in a single Python `for` loop** (`trains.py:165`: `git merge --no-ff branch`).
  4. `busy_repos` (`dispatch.py:69,94`) blocks any second wave on `/root/atools` until the wave leaves `running`. Same-wave `Step A` therefore avoids concurrent Git ref/worktree races (unlike multi-wave `Step B`, which stays frozen/cut).

### 2.4 Five Verified Code Defects Blocking `S3-C` (Must Fix in `S3-PRE`)
1. **`src/actl/qualify.py:25-33` & `121-124` (`coverage.md` Grammar Mismatch vs. `INTERFACES.md §3.6`):**
   - *Live code:* `parse_coverage_map()` checks `if "->" not in line: continue` and `if lhs.startswith("mutants/") and lhs.endswith(".patch"):`, while `_locate_proof()` checks only `(draft / token, draft / "proofs" / Path(token).name, draft / Path(token).name)`.
   - *Bug:* `INTERFACES.md §3.6` (`S2-R6`) permits `->`, `→`, or `:`, optional `mutants/` prefix on `.patch`, `#` comments, and 2-digit prefixes `NN` resolving uniquely to `proofs/NN_*.sh`. Valid Challenger `coverage.md` files accepted by `actl unpack` can parse empty and fail `Q5` (`killed: False`).
2. **`src/actl/qualify.py:182-197` (Stale `_fresh_qual()` Cache):**
   - *Live code:* `_fresh_qual(sdir, draft, active_spec)` checks `doc.get("spec")` and `doc.get("manifest_sha256") == manifest_sha256(draft)`.
   - *Bug:* Ignores `base_sha` and `active_solution_key` bytes; editing `solution_key` without editing `oracle-draft` silently reuses a stale qualification receipt during `lock_oracle()`.
3. **`src/actl/qualify.py:220` (Schema-Invalid Frozen `sprint.toml` on `--spec` Sprints):**
   - *Live code:* `sprint = load_sprint_toml(layout, tag); sprint["status"] = "frozen"; _write_sprint_toml(layout.sprint_toml(tag), sprint)`.
   - *Bug:* `create_sprint(..., spec_path=...)` (`INTERFACES.md §1.7, §3.2`) omits `live_run` while `status == "draft"`, whereas `schemas/sprint.json` requires `live_run` (`"none" | "required"`) when `status == "frozen"`. `lock_oracle()` writes an unvalidated, schema-invalid frozen `sprint.toml`.
4. **`src/actl/cmd_dispatch_impl.py:34, 222-227` & `src/actl/session.py:96-108` (`D-56` Coupling, Relative Mailbox Path Bug & Notify Leak):**
   - *Live code:* `cmd_dispatch_impl.py:34` sets `p.add_argument("--engine", default="goose")`. Lines `222-227` instruct the agent (`cwd` = `$ACTL_ROOT/sprints/<repo>/<tag>/workspaces/implementer-NNN`) to read `mailboxes/implementer/inbox/` and write `mailboxes/implementer/outbox/closure.json` - paths that do not exist relative to `ws` (real paths are `../../mailboxes/implementer/inbox/` and `../../mailboxes/implementer/outbox/closure.json`). Writing `./mailboxes/...` inside `ws` fails `D-42` (which reads outbox only).
   - *Env leak:* `session.py:101` inherits `os.environ` without setting `ATOOLS_NOTIFY_POLICY=silent` (suppressing `arouter-fleet` Telegram polling/topics) and without scrubbing `ATOOLS_SUBWORKER_ACTIVE` (which forces `bin/arouter:455` and `engines/goose.sh:67` into `EXECUTION_CLASS=L2`).
5. **`engines/goose.sh:66-72, 791-796` & `engines/libexec/goose_systemd.sh:31` (`pod_fs.py` Unconditional Exit-64 & 900s Clamp):**
   - *Live code:* Live `router.config defaults` outputs `goose|auto|50|30m`. Even when `EXECUTION_CLASS="L1"` (`impl-*` session labels do not match `-[Ll]2$`), `engines/goose.sh:794` unconditionally runs `pod_fs.py prepare`, aborting with `exit 64` unless `FILES:`/`VERIFY:` headers exist (`pod_fs.py:16-19`), stripping `.git` (`pod_fs.py:73`), while `goose_systemd.sh:31` hardcodes `RuntimeMaxSec=900` (15m vs. `actl` 45m `wall_clock`).

---

## 3. Architectural Design: Engine-Agnostic `arouter` Boundary & Mount Sandbox

### 3.1 Fail-Closed `ATOOLS_WORKTREE_MODE=1` in `bin/arouter` & `engines/goose.sh` (Closes `Review-1 B-02` & `Review-2 F3`)
- **Do NOT infer worktree mode from missing `FILES:` / `VERIFY:` headers** (`Review-2 F3` catch): an L1/L2 pod subworker accidentally called without `FILES:`/`VERIFY:` MUST still fail closed with `exit 64`.
- **Explicit Opt-In Mechanism (`D-52` Lane):**
  1. Add `--worktree-mode` to `bin/arouter` (exporting `ATOOLS_WORKTREE_MODE=1`, updating `src/router/cli.py`, `docs/guide/arouter_guide.md`, `docs/guide/arouter_readme.md`, and `docs/guide/doc_coupling.json` so `test/router/test_doc_parity.py` passes).
  2. `actl` passes `--worktree-mode` on every `arouter` worktree invocation (`session.py:start_session`). For direct CLI engines (`grok.sh`, `claude-code.sh`, `openai-codex.sh`, `aider.sh`), `cwd` is already a git worktree, so `--worktree-mode` is a clean no-op.
  3. Inside `engines/goose.sh`, **only when `ATOOLS_WORKTREE_MODE=1`**:
     - Reject if `IS_SUBWORKER == true` (`SESSION_LABEL =~ -[Ll][2-9]`) or if `FILES:` / `VERIFY:` pod headers are partially mixed (`exit 64`).
     - Bypass `pod_fs.py` file-copying / `.git`-stripping and execute Goose inside the transient `systemd-run` unit bound directly to caller `cwd` (`ws`, preserving `.git` and `wip/NNN` commits), computing `RuntimeMaxSec` dynamically from `arouter` `--timeout` (`WATCHDOG_TIMEOUT`, e.g., `45m` -> `2700s`, fallback `1800s`) instead of hardcoded `900s`.
  4. When `ATOOLS_WORKTREE_MODE` is unset/`0`, `engines/goose.sh` keeps its exact existing `pod_fs.py` `FILES:`/`VERIFY:` fail-closed `exit 64` behavior (covered by a regression test).

### 3.2 `S4-L2` Mount Namespace Layout: Solving `ProtectHome` vs. `/root/atools` (Closes `Review-1 B-01, M-03, M-04`)
- **The Conflict (`B-01`):** On MochiClaw, the suite repository lives at `/root/atools`. `systemd.exec(5)` forbids `BindReadOnlyPaths=/root/atools` under `ProtectHome=yes`.
- **Proven In-Tree Solution (`src/qctl/scheduler/sandbox_exec.py:235-245`):** `qctl` v3.1 already uses:
  - `-p ProtectSystem=strict`
  - `-p ProtectHome=tmpfs` (hiding `/root` and `/home` behind an empty read-only tmpfs)
  - `-p BindReadOnlyPaths=/root/atools:/root/atools` (exposing only the read-only tool tree; `/root/.env`, `/root/.ssh`, `/root/.atools`, and `/home/*` remain hidden).
- **Exact Canonical Mount Table for `bin/arouter --sandbox-*` (`S4-L2`):**
  All paths are canonicalized via `Path.resolve(strict=True)` before unit construction; any unexpected symlink component or missing target fails closed (`exit 2`) before `systemd-run` launches. Nested flags are applied deterministically (deny-root first, narrow explicit exceptions second; ambiguous overlapping `ro`/`rw` flags fail closed).

| Host Path (Canonicalized) | `systemd-run` Directive | In-Unit View & Purpose |
| :--- | :--- | :--- |
| `/root` and `/home` | `-p ProtectHome=tmpfs` | Empty read-only tmpfs hiding `/root/.env`, `/root/.ssh`, `/home/*` |
| `/root/atools` | `-p BindReadOnlyPaths=/root/atools:/root/atools` | Read-only suite binaries/libraries; zero `/root` secrets exposed |
| `<ACTL_ROOT>` (`--sandbox-deny`) | `-p TemporaryFileSystem=<ACTL_ROOT>:ro` | **Deny-by-default overlay:** hides `records/` (frozen oracle, contract, key), `sprints/.../runs/turns/` (raw bundles/responses), `repos/`, and other roles' `mailboxes/` & `profiles/` |
| `<implementer/inbox>` (`--sandbox-ro`) | `-p BindReadOnlyPaths=<inbox>:<inbox>` | Read-only access to `attempt.json`, `spec`, `contract`, `prior_attempt.json` |
| `<worktree>` (`--sandbox-rw`) | `-p BindPaths=<ws>:<ws>` | Read-write Implementer git clone on `wip/NNN` (`WorkingDirectory=<ws>`) |
| `<implementer/outbox>` (`--sandbox-rw`) | `-p BindPaths=<outbox>:<outbox>` | Read-write target for `closure.json` (`D-42`) |
| `<profiles/implementer>` (`--profile-home`) | `-p BindPaths=<prof>:<prof>` | Persistent role CLI home (`D-37`, `DC-A2` notes `0755`; `S4-L2` enforces `0700` `atools_worker:atools_worker` if no cross-UID read needed), set as `HOME=<prof>` |
| `<runs-sessions/implementer>` (`ATOOLS_SESSION_DIR`) | `-p BindPaths=<sdir>:<sdir>` | Group-readable (`02770` `root:atools_worker`) Option C `.json`/`.exit`/`.log` directory outside `runs/turns/` |

- **Complete Identity, Capability & Resource Contract (`Review-1 M-03, M-04`):**
  - System manager mode (`systemd-run` invoked by trusted supervisor; never `--user`).
  - Identity: `-p User=atools_worker -p Group=atools_worker -p SupplementaryGroups= -p UMask=0027`.
  - Privilege & mount lock-down: `-p NoNewPrivileges=yes -p CapabilityBoundingSet= -p AmbientCapabilities= -p RestrictNamespaces=yes -p RestrictSUIDSGID=yes -p ProtectKernelTunables=yes -p ProtectControlGroups=yes -p ProtectProc=invisible -p PrivateTmp=yes -p PrivateDevices=yes -p SystemCallArchitectures=native -p SystemCallFilter=~@mount` (prevents unmounting the `TemporaryFileSystem` overlay).
  - Env dirs: explicit `HOME=<prof>`, `XDG_CONFIG_HOME=<prof>/.config`, `XDG_CACHE_HOME=<prof>/.cache`, `ATOOLS_SESSION_DIR=<sdir>`, `ATOOLS_LOG_DIR=<sdir>`.
  - Resource bounds: `-p KillMode=control-group -p TimeoutStopSec=5s -p SendSIGKILL=yes -p RuntimeMaxSec=<timeout_s> -p MemoryHigh=1800M -p MemoryMax=2200M -p TasksMax=192 -p OOMScoreAdjust=200`.
  - Credentials (`M-04`): Provider API keys are delivered exclusively via root-owned `/run/atools-v4/credentials/*.cred` + `systemd` `LoadCredential=` (unlinked on unit exit), never stored inside `profiles/<role>`.
  - **Single Canonical Detach Topology (`Review-1 §5.5`):** When `arouter --detach` is used, `arouter` spawns the detached `tmux` session on the host, and the pane's `<session>.boot.sh` trampoline (`D-27`, `S0-R16`) invokes the synchronous `systemd-run --unit=arouter-sbx-<session> --wait --pipe --collect ...` call and writes `<session>.exit` atomically on exit (`tmux` is never nested inside `systemd-run --wait`; interactive shells use `--pty`, non-interactive dispatches use `--pipe`).

### 3.3 Lean Black-Box Contract Checks (Closes `Review-1 §5.1` & `Review-2 F10`)
- Drop the brittle source-wide regex ban on literal strings `"goose"` / `"grok"` (maintenance theater).
- Keep the 2-line `# STIGMERGY [arouter-black-box]:` header comment in `src/actl/session.py` and `src/actl/cmd_dispatch_impl.py` plus 3 concrete checks in `test/actl/test_arouter_blackbox_contract.py`:
  1. **Default Omission & Override Behavior:** `cmd_dispatch_impl` defaults `--engine` to `""`, and `start_session` omits `--engine` from `arouter` `argv` unless non-empty `engine` is passed; flipping `default_engine` in a temp `ATOOLS_CONFIG` switches the engine `arouter` resolves without editing `actl`.
  2. **Real-Binary Flag Contract (`DOC-06 Addendum #1`):** Executes `bin/arouter --help` and asserts every flag emitted by `src/actl/session.py` (`--label`, `--timeout`, `--detach`, `--worktree-mode`, and in Stage 4 `--sandbox-*` / `--profile-home`) is documented and accepted.
  3. **Audit Metadata Receipt (`Invariant F`):** Verifies `<ATOOLS_SESSION_DIR>/<session>.json` records `resolved_engine`, `resolved_model`, and `resolved_family`.

---

## 4. Directed Dependency Graph (Stages 3-5, Right-Sized Waves)

```text
[ main @ 0557691 ]
        |
        v
   (HOST PREREQ - Owner SSH Checklist, tracked explicitly before S3-PRE merges)
    [S3-HOST]  git bundle create -> ~/Sync/abash/bundles/ + git bundle verify + scratch clone check
        |      + install mutmut in MemoryMax=1200M unit + verify qctl limits.json
        v
   (PRE-FLIGHT - wip/s3-pre-fixes, 4 atomic per-WI commits, zero P-S0-02 frozen edits)
    [S3-PRE]   WI-1: qualify.py 3 bugfixes (coverage.md §3.6 grammar, _fresh_qual key+base_sha, lock_oracle schema)
        |      WI-2: cmd_dispatch_impl.py + session.py relative mailbox paths, silent notify, scrub SUBWORKER_ACTIVE
        |      WI-3: D-52 bin/arouter + goose.sh explicit --worktree-mode (ATOOLS_WORKTREE_MODE=1) + dynamic timeout
        |            + <session>.json resolved_engine/resolved_model/resolved_family recording (Invariant F)
        |      WI-4: D-61 black-box arouter default (engine='') + 3-check contract test + live /var/tmp/actl-smoke run
        v
     (GATE - interactive, qctl paused via /var/lib/qctl/PAUSE)
     [S3-C]    1 real 50-150 LoC cross-family sprint (not public-profiles) + held-out mutmut audit
        |      (Pre-registered deterministic precedence: Path 4 -> Path 2 -> Path 3 -> Path 1)
        +----> [Path 4: Owner Product Stop] ---> Tag & Ship standalone S0-S3; STOP (Cut Stages 4-6)
        |
        v (Paths 1, 2, or 3)
     (EDGE - zero P-S0-02 frozen edits)
     [S3-D]    1-page delta spec-S3.md + 1 delta Gate D (<=3 rds, L4 cap) + 7 DOC-22 fixes in actl_Design.md
        |      + phase12.py:231,268 actl lock/qualify commands + D-61 addendum entry + lock O-12 (Opt C) & O-16
        |
        +----> (CONDITIONAL EDGE: Only if S3-C == Path 3) ---> [S3-E] Automated mutmut AST Q5 integration
        |
        +=============================+=============================+
        |                                                           |
        v (Wave 4A: 2-Slot Step A on wip/train-actl, MAXPAR=2)      v (Wave 4B: Solo D-52 Wave, MAXPAR=1)
   +----+----+                                                   (LEAF - D-52 Maintenance Lane)
   |         |                                                    [S4-L2]
   v         v                                                   bin/arouter --sandbox-{deny,ro,rw} --profile-home
(LEAF)    (LEAF)                                                 (ProtectHome=tmpfs + /root/atools ro bind,
[S4-L1]   [S4-L3]                                                 TemporaryFileSystem=<ACTL_ROOT>:ro allowlist,
routing   cmd_gc.py                                               SystemCallFilter=~@mount, boot.sh->systemd-run;
(§6.3 +   (Option C +                                             +Challenger ro mode if S3-C == Path 2)
DOC-22)   state_lock)                                               |
   \         /                                                      |
    +---+---+                                                       |
        +=============================+=============================+
                                      |
                                      v
                                   (EDGE - Non-Frozen Stage 4 Wiring)
                                  [S4-E1a] Wire routing, escalation records, §5.4 blocked check,
                                      |    update_scope fast path, DOC-22 #7 sprint amend freeze guard,
                                      |    pass --sandbox-* + Option C ATOOLS_SESSION_DIR in session.py,
                                      |    sessions.tsv Invariant F check, adapter wall_clock kill matrix
                                      v
                                   (EDGE - Single Small PB-4 / P-S0-02 Pin Refresh)
                                  [S4-E1b] Update INTERFACES.md + cli.py global --repo (O-16) +
                                      |    retire turns=60 in config/graph.toml, sprint.py & test_p09_defaults.py
                                      |    + refresh P-S0-02.sh blob pins ONCE (tools/mutate.py untouched)
                                      v
                                   (GATE - Deterministic OS Security Proof)
                                  [S4-E2]  Direct in-unit Python errno probe (open/stat/mountinfo/CapEff/NoNewPrivs)
                                      |    + 1 live dispatch-impl negative control + Option C .exit liveness proof
                                      v
                           (AFFIRMATIVE OWNER GO-GATE FOR STAGE 5)
                                      |
                        +=============+=============+  <-- Wave 5A: 2-Slot Step A on wip/train-actl (MAXPAR=2)
                        v                           v
                     (LEAF)                      (LEAF)
                    [S5-L1]                     [S5-L2]
             curation_checks.py             closeout.py (D-32 idempotent
             (E1.1-E1.3 + node IDs)          stage->verify->tsv->rmtree under state_lock)
                        \                           /
                         +============+============+
                                      |
                                      v
                                   (EDGE)
                                  [S5-E1]  Contract-tag pinning, curator-inputs/ staging, cmd_curate.py,
                                           E1.4-E1.6 mutant-kill transfer (DOC-22 ImportError vacuous-test fix)
```

---

## 5. Fine-Grained Node Specifications, Exact Paths & Acceptance Gates

### 5.1 `S3-HOST` & `S3-PRE` (4 Atomic Commits on `wip/s3-pre-fixes`)
- **`S3-HOST` (Owner SSH Prerequisite Receipt Before Merging `S3-PRE`):**
  1. Off-host-replicated bundle backup (`Sync/` replicates off-VPS via Syncthing) + clone verification:
     `git -C /root/atools bundle create /home/syncer/Sync/abash/bundles/atools-0557691.bundle --all && git -C /root/atools bundle verify /home/syncer/Sync/abash/bundles/atools-0557691.bundle && tmprepo=$(mktemp -d) && git clone -q /home/syncer/Sync/abash/bundles/atools-0557691.bundle "$tmprepo/r" && test "$(git -C "$tmprepo/r" rev-parse main)" = "$(git -C /root/atools rev-parse main)" && rm -rf "$tmprepo"`.
  2. Install `mutmut` inside a capped transient unit: `systemd-run --pipe --wait -p MemoryMax=1200M python3 -m pip install --break-system-packages mutmut && mutmut --version`.
  3. Capture `systemctl --version` and live `/var/lib/qctl/limits.json` snapshot in the `S3-HOST` receipt.
- **`S3-PRE` Atomic Work Items (each with a fails-first regression test; one revertible commit per WI):**
  - **Commit 1 (`WI-ACTL_S3-QUALFIX` - `src/actl/qualify.py`, `test/actl/test_s3_qualify_regressions.py` [new]):**
    - Align `parse_coverage_map()` with `INTERFACES.md §3.6`: ignore blank/`#` lines; split on `(?:->|→|:)`; accept optional `mutants/` prefix on `<name>.patch`; reject duplicate/malformed rows deterministically.
    - Update `_locate_proof()` to resolve 2-digit tokens `^[0-9]{2}\Z` to a unique `draft / "proofs" / f"{token}_*.sh"` match (failing closed if `0` or `>1` files match).
    - Bind `base_sha` (`doc.get("base_sha") == base`) and solution-key digest (`file_sha256(key)` persisted via `solution_key.meta.json` sidecar or re-verified atomically before lock) in `_fresh_qual()` so updating `active_solution_key` or `base_sha` forces re-qualification.
    - In `lock_oracle()`, set `sprint.setdefault("live_run", "none")`, set `sprint["status"] = "frozen"`, and assert `schemas.validate("sprint", sprint) == []` (raising `StateIntegrityError` on any error) before writing `sprint.toml`.
  - **Commit 2 (`WI-ACTL_S3-MBOXENV` - `src/actl/cmd_dispatch_impl.py`, `src/actl/session.py`, `test/actl/test_s3_dispatch_env.py` [new]):**
    - Fix `cmd_dispatch_impl.py:222-227` prompt paths to use `../../mailboxes/implementer/inbox/` and `../../mailboxes/implementer/outbox/closure.json` (verified from `cwd=ws`, plus failing test on `./mailboxes/...`).
    - In `session.py:start_session`, pass explicit `env` to `subprocess.run` with `env.setdefault("ATOOLS_NOTIFY_POLICY", "silent")` and `env.pop("ATOOLS_SUBWORKER_ACTIVE", None)` (verified in child process env).
  - **Commit 3 (`WI-TOOLS_D52-WTMODE` - `bin/arouter`, `src/router/cli.py`, `src/router/process/metadata.py`, `src/router/process/spawn.py`, `engines/goose.sh`, `engines/libexec/goose_systemd.sh`, `docs/guide/arouter_guide.md`, `docs/guide/arouter_readme.md`, `docs/guide/doc_coupling.json`, `test/router/test_doc_parity.py`, `test/router/test_worktree_mode.py` [new]):**
    - Add `--worktree-mode` (`ATOOLS_WORKTREE_MODE=1`) to `bin/arouter` + doc coupling; persist `resolved_engine`, `resolved_model`, `resolved_family`, and `execution_class` into `<ATOOLS_SESSION_DIR>/<session>.json` (confirm `EXECUTION_CLASS` in captured child env).
    - In `engines/goose.sh`, when `ATOOLS_WORKTREE_MODE=1` (and `IS_SUBWORKER=false`), run Goose in git-worktree mode (preserving `.git`, binding caller `cwd` + `ATOOLS_EXTRA_RW_PATHS` if set, setting `RuntimeMaxSec` from `WATCHDOG_TIMEOUT`); keep `ATOOLS_WORKTREE_MODE=0` failing closed with `exit 64` on missing `FILES:`/`VERIFY:`.
  - **Commit 4 (`WI-ACTL_S3-BLACKBOX` - `src/actl/cmd_dispatch_impl.py`, `src/actl/session.py`, `test/actl/test_arouter_blackbox_contract.py` [new], `test/actl/test_s3w1_session_flags.py`, `test/actl/test_s3w2_dispatch_engine_default.py`):**
    - `cmd_dispatch_impl.py`: `--engine default=""`; `session.py:start_session`: keep `engine: str = "cursor"` default signature for `INTERFACES.md` parity (legacy name for `grok`, retired at `S4-E1b`), pass `--worktree-mode`, and omit `--engine` when `engine == ""` or `"default"`.
    - Run full `PB-5` gate list (`proof/stage0/P-S0-02.sh`, `proof/run_suite_actl_s0.sh`, `proof/run_suite_engines.sh`, `proof/run_suite_session_persistence.sh`, `proof/run_suite_exit_code.sh`, `proof/run_suite_commit_msg.sh`, `audit/atools-compliance_audit.sh --cursor` [under root] + `--self-test`, `pytest`) + 1-shot live `ACTL_ROOT=/var/tmp/actl-smoke actl dispatch-impl --sprint <tag>` (zero `--engine` flag, verifying `.git` preserved and caller timeout honored).

### 5.2 `S3-C` - Deterministic Pre-Registered 4-Way Scorecard (Closes `Review-1 M-01`)
- **Operational Setup:** Touch `/var/lib/qctl/PAUSE` (`ctx.pause_path` in `dispatch.py:61`) and verify `qctl` has `0` running tasks before starting `S3-C`; remove `PAUSE` immediately after `S3-C` completes. `S3-C` is a falsifiable 1-sprint (`50-150 LoC`, non-`public-profiles`) end-to-end integration gate, not a statistical benchmark.
- **Cross-Family Audit Verification (`Review-2 F2`):** Architect (`Family A`, web chat `--model` recorded in `bundle.json`), Challenger (`Family B != A`, web chat `--model` recorded in `bundle.json`), and Implementer (`bin/arouter` default engine whose `<session>.json` `resolved_family` MUST satisfy `resolved_family != Family B`).
- **Exact Held-Out `mutmut` Formula (`M-01`):**
  - Scope `mutmut` strictly to lines added/modified by locked `solution_key.patch` in non-test source files (Challenger never sees `mutmut` output before `lock_oracle`). Record `mutmut --version`, exact config, and raw mutant inventory.
  - Partition generated mutants $M_{total}$ into: $M_{invalid}$ (syntax/import error or >30s hang on unmutated harness), $M_{equiv}$ (manually verified semantically identical, capped at $\le 15\%$ with line-by-line justification in scorecard), and eligible mutants $M_{elig} = M_{total} - M_{invalid} - M_{equiv}$.
  - Challenger Q5 kill rate: $K_{Q5} = 100 \times \frac{\text{killed}_{Q5}}{\text{valid\_mutants}_{Q5}}$; held-out kill rate: $K_{held} = 100 \times \frac{\text{killed}_{elig}}{|M_{elig}|}$ (killed iff at least one frozen `proofs/*.sh` or `probe.sh` exits non-zero).
  - **Kill Gap** (percentage points): $\Delta K = K_{Q5} - K_{held}$.
  - **Paste `apply_error` Rate**: $E_{apply} = \frac{\text{rows with } apply\_error=True}{\text{total Challenger mutant rows}}$ across Challenger turns.
- **Strict Mutually-Exclusive Precedence Order (evaluated top-to-bottom):**
  1. **Path 4 (Explicit Owner Product Decision):** Owner judges standalone S0-S3 + external `mutmut` sufficient for solo production use -> tag `stage-3-standalone-verified`, ship S0-S3, **STOP** (cut Stages 4-6).
  2. **Path 2 (Paste Transport Brittle):** Not Path 4, AND (`> 2` `--amend` repairs required in any single Challenger turn OR $E_{apply} > 0.50$) -> keep `qualify.py`, add read-only Challenger `arouter --worktree-mode --sandbox-*` dispatch in `S4-L2` + `S4-E1a`.
  3. **Path 3 (Self-Grading Gap):** Neither Path 4 nor Path 2, AND $\Delta K > 20.0$ percentage points (boundary $\Delta K == 20.0$ passes as Path 1) -> insert node **`S3-E`** immediately after `S3-D` to replace LLM-authored `mutants/*.patch` in `qualify.py` `Q5` with automated `mutmut` AST mutation over `solution_key.patch` diff lines before Stage 4 opens (`Review-2 F6`).
  4. **Path 1 (Full Go):** All thresholds pass ($\le 2$ Challenger rounds, $\le 2$ `--amend` repairs/turn, $E_{apply} \le 0.50$, $\Delta K \le 20.0$ pp, zero frozen-file edits) -> proceed directly to `S3-D` -> Stage 4.

### 5.3 `S3-D` (and Conditional `S3-E`) - Spec Lock & Upstream Rulings
- **`S3-D` Exact `allowed_paths`:** `docs/plan/spec-S3.md` (new), `docs/plan/actl_Build_Plan-Stages0to2_addendum.md` (record `D-61`), `docs/design/actl_Design.md`, `docs/guide/actl_Guide.md`, `src/actl/next_rules/phase12.py`, `test/actl/test_s3_phase12_next.py` (new).
- **Deliverables:**
  1. 1-page delta `spec-S3.md` + 1 delta Gate D review (`L4` hard cap: max 3 rounds).
  2. Backport all 7 `DOC-22` fixes into `docs/design/actl_Design.md` (`Q2` includes `G4`, `Q5` explicit `coverage.md` exit-1 proof, `lock_oracle` re-qual failure -> `architect_review`, `E1.4`/`E1.5` `ImportError` vacuous-test bypass closed, `session_cap` valid `legal_actions`, sprint-lifetime `attempts.live`, `actl sprint amend` forbidden post-freeze without new epoch).
  3. Patch `src/actl/next_rules/phase12.py:231,268` (`qualify_lock` -> `f"actl lock --sprint {tag}"`; `ready_for_qualification` -> `f"actl qualify --sprint {tag}"`).
  4. Specify **O-12 Option C Ledger Contract (`Review-1 §5.3`):** `ATOOLS_SESSION_DIR` = `$ACTL_ROOT/sprints/<repo>/<tag>/runs-sessions/<role>/` (`02770` `root:atools_worker`, outside `runs/turns/`); `<session>.json` written atomically (`tmp` + `fsync` + `os.replace`) before unit exec with `unit_name`, `resolved_engine`, `resolved_model`, `resolved_family`, `execution_class`, `started_at`; `<session>.exit` written atomically by `boot.sh` trap on exit; conservative `is_active_session(layout, tag, session_name)` returns `True` if `systemctl is-active --quiet arouter-sbx-<session>.service` is `0`, OR (`tmux has-session` is `0`), OR (`<session>.json` exists without `<session>.exit` and age `< wall_clock + 60s`; malformed/unreadable JSON fails safe as active / skip-GC).
  5. Specify **O-16 CLI `--repo` Contract (`Review-2 F5`):** `Layout(root, repo="target-repo")` signature stays unchanged; global `--repo` flag is added to `src/actl/cli.py:41,52` inside `S4-E1b` (`PB-4`) and threaded into `Layout(root, repo=args.repo)` before invoking `args.func(args, layout)` (with a test confirming no silent fallback to another repo). Also note in `S3-D` whether `cli.py` requires static subcommand entries for `gc` / `curate` or dynamically loads them via `importlib` (`cli.py:26-28`).
- **`S3-E` (Conditional EDGE - Only if `S3-C` selected Path 3):**
  - `allowed_paths`: `src/actl/qualify.py`, `src/actl/ast_mutants.py` (new), `test/actl/test_s3_ast_mutants.py` (new).
  - Integrates `mutmut` diff-scoped mutant generation directly into `qualify.py` `Q5` before Stage 4 opens.

### 5.4 Stage 4 Execution: Split Wave `4A` (`S4-L1 + S4-L3`) + Solo `D-52` Wave `4B` (`S4-L2`) + Split `E1a`/`E1b` + `S4-E2`
- **Why Split Wave 4A from Wave 4B (`Review-2 F7`):** `S4-L1` and `S4-L3` are ~120-LoC pure-Python `src/actl/` modules, whereas `S4-L2` modifies `bin/arouter` + `systemd-run` mounts in the `D-52` lane. Running `4A` (`MAXPAR=2` on `wip/train-actl`, recording `memory.peak` and `memory.events` in the wave receipt per `B-03`/`F9`) separate from solo `4B` keeps sandbox tuning from blocking or retrying the pure-Python LEAFs.
- **`S4-L1` (LEAF - Wave 4A, Slot 1/2):**
  - `allowed_paths`: `src/actl/routing.py` (new), `test/actl/test_s4_routing.py` (new).
  - Side-effect-free `route(trigger, stage, sprint, state) -> RouteDecision` returning next state/counter deltas without mutating disk; implements `actl_Design.md §6.3` + `DOC-22` fixes (sprint-lifetime `attempts.live`, valid `session_cap` `legal_actions`, idempotent on repeated calls).
- **`S4-L3` (LEAF - Wave 4A, Slot 2/2):**
  - `allowed_paths`: `src/actl/cmd_gc.py` (new), `test/actl/test_s4_gc.py` (new).
  - `actl gc [--older-than <DAYS>] [--sprint <TAG>] [--dry-run] [--json]` (default `30` days, UTC mtime of `.exit` / archived log). Acquires `actl.seq.state_lock(layout, tag)` (`src/actl/seq.py:80`, shared with `closeout.py` so GC and closeout never race), calls conservative `is_active_session()` (`M-05`: skipping active systemd units, live tmux, pending `.exit`, malformed ledgers, or `status == "running"`), rejects symlinks escaping `logs_dir(tag)`, and reports exact retention/deletion reasons in `--dry-run`.
- **`S4-L2` (LEAF in `D-52` Lane - Wave 4B Solo, `MAXPAR=1`):**
  - `allowed_paths`: `bin/arouter`, `src/router/cli.py`, `src/router/sandbox.py` (new), `src/router/process/metadata.py`, `src/router/process/spawn.py`, `engines/goose.sh`, `engines/libexec/goose_systemd.sh`, `docs/guide/arouter_guide.md`, `docs/guide/arouter_readme.md`, `docs/guide/doc_coupling.json`, `test/router/test_doc_parity.py`, `test/router/test_arouter_sandbox.py` (new).
  - Implements `--sandbox-deny`, `--sandbox-ro`, `--sandbox-rw`, `--profile-home` per §3.2 (`ProtectHome=tmpfs` + `/root/atools` ro bind + `TemporaryFileSystem=<deny>:ro` + `SystemCallFilter=~@mount` + `boot.sh -> systemd-run --wait` detach lifecycle + `RuntimeMaxSec=<timeout_s>`). Includes Challenger read-only sandbox profile if `S3-C == Path 2`. Verified with `test_doc_parity.py`, adapter timeout/kill fakes (`M-07`), and full `PB-5` suite (`proof/stage0/P-S0-02.sh`, `proof/run_suite_engines.sh`, `proof/run_suite_session_persistence.sh`, `proof/run_suite_exit_code.sh`, `proof/run_suite_commit_msg.sh`, `audit/atools-compliance_audit.sh --cursor` [under root] + `--self-test`).
- **`S4-E1a` (EDGE - Non-Frozen Stage 4 Wiring; Blocked on `S3-D` + `S4-L1..L3` [+ `S3-E` if Path 3], zero `P-S0-02` edits, `Review-2 F8`):**
  - **Exact `allowed_paths` (no wildcards, `Review-1 §6`):** `src/actl/escalation.py` (new), `src/actl/cmd_sprint.py`, `src/actl/cmd_dispatch_impl.py`, `src/actl/cmd_verify_impl.py`, `src/actl/session.py`, `src/actl/verify/orchestrator.py`, `src/actl/next_rules/phase3.py`, `test/actl/test_s4_wiring.py` (new), `test/actl/test_s4_timeout_matrix.py` (new).
  - Wires `routing.py`, escalation JSON emission, `§5.4` `blocked` preconditions, `update_scope` fast path, `DOC-22 #7` (`actl sprint amend` rejected once `sprint.status == "frozen"` unless a new epoch mints a new contract), passes `--sandbox-*` + Option C `ATOOLS_SESSION_DIR` from `session.py` to `bin/arouter`, records `sessions.tsv` + Invariant `F` family check from `<session>.json`, and runs the `M-07` universal `wall_clock` kill test (hung fake adapter + descendant tree killed at `RuntimeMaxSec` in both synchronous and detached invocations, distinct timeout status vs. generic error).
- **`S4-E1b` (EDGE - Single Small `PB-4` Frozen-Contract & Pin Refresh; Blocked on `S4-E1a`):**
  - **Exact `allowed_paths`:** `src/actl/INTERFACES.md`, `src/actl/cli.py`, `src/actl/sprint.py`, `config/graph.toml`, `test/actl/test_p09_defaults.py`, `test/actl/test_s4_cli_repo_flag.py` (new), `proof/stage0/P-S0-02.sh`, `docs/guide/actl_Guide.md`, `docs/plan/signoffs/stage4-pb4-approval.md` (new).
  - Applies global `--repo <NAME>` in `cli.py:41,52` (`O-16`, plus `gc` / `curate` subcommand registration if not auto-discovered), flips `verify_impl(..., strict_tripwire: bool = True)` and `start_session(..., engine: str = "")` defaults in `INTERFACES.md`, retires `turns = 60` from `config/graph.toml` + `sprint.py:191-193` + `test_p09_defaults.py` (making `wall_clock` the sole universal hard cap after `M-07` passes), and refreshes `P-S0-02.sh` blob hashes in the **same commit** (`tools/mutate.py` untouched; `D-29` Stage 0 mutation check re-run with a fresh seed). Signoff binds exact commit/tree SHA and updated blob hashes.
- **`S4-E2` (GATE - Deterministic In-Unit OS Security & Option C Liveness Gate; Blocked on `S4-E1b`, Closes `M-02` & `F11`):**
  - **Exact `allowed_paths`:** `proof/stage4/P-S4-invariant-p.sh` (new), `test/actl/test_s4_invariant_p_unit.py` (new), `docs/plan/signoffs/stage4-e2-security-receipt.md` (new).
  - **Part 1 (Deterministic OS Kernel Probe - Not LLM Self-Report):** Runs a deterministic Python probe script *inside the exact production `arouter --sandbox-*` transient systemd unit* as `atools_worker`, asserting:
    - `uid == 999 (atools_worker)`, `gid == 999`, `os.getgroups()` contains no privileged group (`[]` or `[999]`), `NoNewPrivs: 1` and `CapEff: 0000000000000000` in `/proc/self/status`;
    - `/proc/self/mountinfo` contains `tmpfs` over `/root`, `/home`, and `<ACTL_ROOT>`, plus read-only bind of `/root/atools` and no unexpected extra binds;
    - Direct `open()` / `os.listdir()` / `os.stat()` against `/root/.env`, `<ACTL_ROOT>/records/<repo>/<tag>/`, `<ACTL_ROOT>/sprints/<repo>/<tag>/runs/turns/`, and `<ACTL_ROOT>/sprints/<repo>/<tag>/mailboxes/challenger/outbox/` all fail at the kernel layer (`EACCES` or `ENOENT`);
    - Symlink alias and `../` traversal probes escaping the allow-listed paths fail closed;
    - Positive controls succeed: read of `<implementer/inbox>` and `/root/atools`, write to `<worktree>` and `<implementer/outbox>`; negative write controls fail (`EROFS` / `EACCES`) on `<implementer/inbox>` and `/root/atools`.
  - **Part 2 (Live Engine + Option C Ledger Verification):** Runs 1 live `actl dispatch-impl` (zero `--engine` flag; run a 2nd live engine only if `S3-C` selected `Path 2` per `Review-2 F11`), confirming `<session>.json` records `resolved_engine`/`resolved_model`/`resolved_family`, `sessions.tsv` populates cleanly, `<session>.exit` writes atomically without sudo, and `systemctl is-active` reflects clean unit exit. Receipt records probe source, stdout/stderr, errno table, `mountinfo`, UID/GID/cap snapshot, and exact commit/tree SHA.

### 5.5 Stage 5 Execution: Curator & Closeout (Gated on Affirmative Owner Go After `S4-E2`)
Stage 5 stays **closed** until the Owner records affirmative Stage 5 Go after reviewing `docs/plan/signoffs/stage4-e2-security-receipt.md`. Pack `S5-L1` and `S5-L2` into Wave `5A` (`wip/train-actl`, `MAXPAR=2`, logging `memory.peak` and `memory.events` in wave receipt):
- **`S5-L1` (LEAF - Wave 5A, Slot 1/2 - Curator Validators `E1.1-E1.3`):**
  - `allowed_paths`: `src/actl/curation_checks.py` (new), `test/actl/test_s5_curation_checks.py` (new).
  - Pure validators for `actl_Design.md §5.6` checks `E1.1` (artifact, trailer & disclosure regex for `diff-risk-review.md`, `backlog-proposal.md`, `plan/NN-{slug}.patch/.msg`), `E1.2` (100% feature tree-equality across commits `01..N-1`), and `E1.3` (Commit `N` `NN-graduate-tests.patch` adds >=1 strictly new `test/**` file), plus Graduated-Proof pytest node-ID parser (`INTERFACES.md` untouched).
- **`S5-L2` (LEAF - Wave 5A, Slot 2/2 - Archive-Then-Delete Closeout & `closeouts.tsv`, `D-32`):**
  - `allowed_paths`: `src/actl/closeout.py` (new), `test/actl/test_s5_closeout.py` (new).
  - Implements locked, idempotent archive-then-delete (`actl_Design.md §1.5, A.3 L-3`) sharing `actl.seq.state_lock(layout, tag)` (`src/actl/seq.py:80`) with `cmd_gc.py`:
    1. Acquire `state_lock(layout, tag)`; verify sprint is eligible (no active session via `is_active_session()`).
    2. Stage `sessions.tsv`, final green `verification-NNN.json`, `qualification-NNN.json`, and deterministic `closeout.md` under `records/<repo>/<tag>/closeout.tmp/`.
    3. Verify SHA-256 digests and required-file completeness, then publish via `os.replace` -> `records/<repo>/<tag>/closeout/`.
    4. Append `records/<repo>/closeouts.tsv` idempotently (skip if `sprint_tag` key already present) and `fsync`.
    5. Delete transient `sprints/<repo>/<tag>/` last via `shutil.rmtree` (only after verified archive + durable index append).
  - Unit tests cover re-run idempotency, retry after simulated interruption between publish/index/delete, and lock contention against `cmd_gc`.
- **`S5-E1` (EDGE - Edge-1 Mutant Transfer `E1.4-E1.6` & Curator Wiring; Blocked on `S3-D` + `S4-E1b` + `S4-E2` + Affirmative Owner Stage 5 Go + `S5-L1..L2`):**
  - **Exact `allowed_paths` (no wildcards):** `src/actl/curator.py` (new), `src/actl/cmd_curate.py` (new), `src/actl/next_rules/phase4.py` (new), `src/actl/verify/orchestrator.py`, `test/actl/test_s5_curator_e14_e16.py` (new), `docs/guide/actl_Guide.md` (note: if `cli.py` requires a static entry for `curate`, register it in `S4-E1b` rather than re-opening frozen `cli.py`).
  - Implements `{contract-tag}` pinning, `curator-inputs/context.json` staging (`notes[]`, `backlog[]`, `waived_mutants[]`, `modified_legacy_tests`), and `E1.4-E1.6` checks (`actl_Design.md §5.6`): `E1.4` Null-Base Red per graduated test on clean `base_sha`, `E1.5` non-vacuous mutant-kill transfer closing the `DOC-22` `ImportError` bypass (with explicit negative-control test proving an `ImportError` fails instead of passing as killed), and `E1.6` full target Test suite green on Commit `N` as `curator`.

---

## 6. Deferred Post-Freeze Backlog & Explicit Re-Entry Trigger (Closes `Review-2 F12`)

Do NOT execute these items during Stages 3-5:

1. **Post-Freeze `qctl` Multi-Branch `Step B` (`QCTL-EXT`, ~45 LoC, `lane: strict` + Owner HMAC):**
   - **Re-Entry Trigger:** Revisit only after the 7-day `src/qctl/` freeze expires (earliest `2026-12-29`) AND if single-train `Step A` causes wave queue wait `> 2 hours` across `>= 3` consecutive active days (or `memory.peak` receipts show persistent multi-slot thrashing).
   - Scope: (a) acquire `fcntl.flock` on `/run/atools-locks/atools-git-wt.lock` across host-side `/root/atools` Git ops in `sandbox_exec.py:130`, `import_gate.py:258-271`, `trains.py:196-212`, and `reconcile.py:42-89`, replacing silent `return`/`continue` in `trains.py:166-168,207-208` with `MERGE_FAILED` infra retry; (b) add `-p Slice=qctl-waves.slice` (`MemoryHigh=2200M`, `MemoryMax=2600M`) and reserve `used_slots` in `dispatch.py:127`; (c) scope `TMUX_TMPDIR` and `SCRATCH_ROOT` per `wave_dir` instead of shared `/var/lib/qctl-worker/{tmux,scratch}`.
2. **Post-Freeze `qctl` Black-Box `arouter` Alignment (`src/qctl/launchkit/fanout.sh:438,448`):**
   - Allow `qctl` launchkit profiles to omit `--engine` / `--model` when unset so workers inherit `/var/lib/qctl-worker/.atools/arouter/config.json` defaults dynamically, matching `actl`'s `D-61` black-box `arouter` contract.

3. **Post-Freeze Full `--role <persona>` Control-Plane Cutover (`ROLE-CUTOVER` / `TSUITE-P2`, `>= 2026-12-29`, Option B):**
   - `bin/arouter --role <name>` (`ATOOLS_ROLE` + `<session>.json["role"]` + strict uppercase `-L<N>`) landed in `WI-ASESSIONS-LIVE-WINDOW` (`bad9a0f`, Option A).
   - In `ROLE-CUTOVER` (Step 4 post-freeze), complete Option B across control planes and UIs: (a) pass `--role <role>` from `src/actl/session.py` (`architect`, `challenger`, `implementer`, `curator`) and add `"--role"` to `SESSION_FLAGS` in `test/actl/test_arouter_blackbox_contract.py`; (b) pass `--role worker` / `--role verifier` on `arouter` CLI in `src/qctl/launchkit/fanout.sh`; (c) surface `ROLE` column / role-based filtering in `asessions` explorer & `afleet` `/sessions`.

---

## 7. Minimum Wave Receipt Schema & Tracker Status Legend (Closes `Review-1 §6`)

Every merged node or wave appends one concise raw receipt (no prose `verdict.md`) containing:
`node_id`, `task_id`, `repo`, `base_ref`, `base_sha`, `commit_sha`, `tree_sha`, `cgroup_unit`, `maxpar`, `memory_peak_mb`, `memory_events` (`oom`/`oom_kill`), `cmd_argv`, `exit_code`, `log_sha256`, and `retry_import_history`.

- **`PREREQ`:** Owner SSH setup task pending before dependent branch merges.
- **`BLOCKED`:** Waiting on named upstream gate or approval.
- **`CONDITIONAL`:** Executed only if the named `S3-C` scorecard path triggers.
- **`READY`:** All prerequisites satisfied; safe to dispatch immediately.

---

## 8. External Review Disposition & Rejected Aerospace Red Tape

Included directly inside the canonical plan so future milestone reviewers (`S3-C`, `S3-D`, `S4-E1b`, `S4-E2`) see settled technical fixes, probe-verified facts, and rejected bloat in one place.

### 8.1 Accepted Reviewer Catches (Baked Into §§1-5)

| Finding | Source | Resolution in This v2 Plan |
| :--- | :--- | :--- |
| `ProtectHome=yes` blocks `/root/atools` bind mount | Sol `B-01` | Switched to `ProtectHome=tmpfs` + `BindReadOnlyPaths=/root/atools:/root/atools` (matching proven `qctl` `sandbox_exec.py:235-245`), §3.2 |
| Headerless `goose.sh` bypass weakens `exit 64` guard; `EXECUTION_CLASS` & 900s clamp unpinned | Sol `B-02`, Sonnet `F3` | Explicit `--worktree-mode` (`ATOOLS_WORKTREE_MODE=1`) opt-in + dynamic `RuntimeMaxSec=<timeout_s>`; unset mode still exits `64`, §3.1 |
| Black-box `arouter` blinds Invariant `F` / `sessions.tsv` | Sonnet `F2` | `arouter` writes `resolved_engine`, `resolved_model`, `resolved_family` to `<session>.json`; selection stays black-box, audit stays white-box, §1.1 |
| `start_session` signature drift & `cli.py` frozen for O-16 `--repo` | Sonnet `F4`, `F5` | Keep `start_session` default `engine="cursor"` (legacy `grok` name) until `S4-E1b`; move `cli.py --repo` explicitly into `S4-E1b` (`PB-4`), §2.2, §5.4 |
| Path 3 Q5 fix scheduled too late (Stage 5) | Sonnet `F6` | Added conditional `S3-E` immediately after `S3-D` before Stage 4 opens, §§4, 5.3 |
| `S4-L2` too heavy for 3-slot wave; `S4-E1` too broad for 1 PB-4 delta | Sonnet `F7`, `F8` | Split Wave `4A` (`S4-L1 + S4-L3`, `MAXPAR=2`) from solo `4B` (`S4-L2`, `MAXPAR=1`); split `S4-E1a` (wiring) from `S4-E1b` (small `PB-4`), §5.4 |
| Ambiguous `S3-C` thresholds / overlap | Sol `M-01` | Exact formulas ($M_{elig}$, $\Delta K = 20.0$ pp cutoff, $E_{apply}$) and precedence `Path 4 -> Path 2 -> Path 3 -> Path 1`, §5.2 |
| `S4-E2` LLM refusal != OS denial; 2 live engines excessive | Sol `M-02`, Sonnet `F11` | Deterministic in-unit Python `open()`/`stat()`/`mountinfo`/`CapEff`/`NoNewPrivs` probe + 1 live `dispatch-impl` (2nd engine only if Path 2), §5.4 |
| Missing `S4-L2` resource/capability/mount-syscall lock-down & universal `wall_clock` kill test | Sol `M-03`, `M-07` | Full systemd contract (`CapabilityBoundingSet=`, `SystemCallFilter=~@mount`, `MemoryHigh`/`MemoryMax`, `TasksMax`) + `M-07` kill matrix in `S4-E1a`, §§3.2, 5.4 |
| `cmd_gc` tmux-only liveness & GC/closeout race | Sol `M-05`, `M-06` | Shared `actl.seq.state_lock(layout, tag)` (`seq.py:80`) + conservative Option C `is_active_session()` (systemd + tmux + pending/malformed ledger), §§5.3-5.5 |
| Undefined `PB-5`, `src/actl/*` wildcards, `S3-PRE` status mismatch, missing `Step B` trigger | Sol `§6`, Sonnet `F12` | Exact `proof/run_suite_*.sh` list, explicit file paths (no wildcards), `S3-HOST` node + `BLOCKED` status, `Step B` date/wait trigger, §§2.2, 5-7 |

### 8.2 Closed by Live Host & Code Probes (Reviewers Lacked Repo Access)

| Finding | Live Evidence Closing Item |
| :--- | :--- |
| Same-wave Git import serialization (`Sol B-04`) | Workers write isolated task clones; `import_wave_outputs` (`sandbox_exec.py:272`) runs after `systemd-run --wait` exits; `trains.py:165-212` merges serially in one `for` loop inside one temp worktree under `QueueLock`. Zero intra-wave ref race. |
| Single vs. triple cgroup & `MAXPAR` (`Sol B-03`, `Sonnet F9`) | `sandbox_exec.py:192,209-272` spawns 1 shared `qctl-wave-<id>` cgroup (`MemoryHigh=2000M`, `MemoryMax=2400M`); `dispatch.py:194,209` sets `meta["maxpar"] = len(verified_tasks)`. |
| `P-S0-02.sh` pin overlap (`Sonnet F4`) | `P-S0-02.sh:54-160` confirmed `qualify.py`, `cmd_dispatch_impl.py`, `session.py`, `phase12.py`, and `test_s3w1/w2` are NOT blob-pinned. |
| Decision ID, module layout & `cursor->grok` (`2026-12-22` probes) | Highest `D-NN` is `D-60` (`D-61` free); `src/router/process/` is a package (`metadata.py`, `spawn.py`); `src/actl/verify/orchestrator.py` is real (not `pipeline.py`); `seq.py:80` / `cli.py:41,52` / `sprint.py:191-193` confirmed; `audit --cursor` probes `grok` binary under root `$HOME`. |

### 8.3 Rejected Reviewer Proposals (`AGENT.md` Anti-Bloat & Owner Rulings)

| Reviewer Proposal | Verdict | Concrete Justification |
| :--- | :--- | :--- |
| Split `S3-PRE` into `PRE-A` and `PRE-B`, postponing black-box `arouter` until after `S3-C` (`Sonnet F1`) | **REJECT** (keep unified `S3-PRE`, 4 atomic commits) | Violates Owner Ruling #1 (`D-61`): do not defeat `arouter` by running `S3-C` with hardcoded engine selection. 4 atomic commits on `wip/s3-pre-fixes` preserve single-fix `git revert` without two gate cycles. |
| Halt all multi-slot `qctl` dispatch on any OOM/PSI spike + concurrency-downgrade FSM (`Sol B-03`) | **REJECT** (log `memory.peak` / `memory.events` only) | Contradicts Owner Disposable-Hardware Redline Policy (§1.3). Daemons are OOM-armored (`-900`/`-800`), `reconcile.py` retries `exit 137`, and `src/qctl/` is frozen. |
| 7-state crash-recovery FSM + fault-injection harness for `closeout.py` (`Sol M-06`) | **REJECT** (use locked `tmp -> os.replace -> tsv -> rmtree`) | Disproportionate for archiving 4 small files in a single-user local tool (`DOC-02 AGENT.md`). Reusing `seq.py:80` `state_lock`, `closeout.tmp/`, deduplicated `closeouts.tsv`, and deleting last is ~35 LoC and crash-safe on retry. |
| Per-run disposable profile cloning + credential broker for `--profile-home` (`Sol M-04`) | **REJECT** (keep `D-37` persistent `profiles/<role>` + `LoadCredential=`) | `D-37` (`DECIDED`, `addendum.md:718`) defines `profiles/<persona>` as persistent per-role CLI state isolated from `/root`. API keys stay in root-owned systemd `LoadCredential=`, never in `/root` mounts or profile dirs. |
| Multi-failure-domain backup gate beyond Syncthing (`Sol §5.1`) | **REJECT** (`Sync/` IS the off-host failure domain) | Writing to `/home/syncer/Sync/abash/bundles/` replicates off-VPS to Owner's Mac via Syncthing (`abash` guide §1). `git bundle verify` + temp-clone ref check in `S3-HOST` suffices. |
| Source-wide literal string ban on engine names vs. removing `# STIGMERGY` comments (`Sol §5.1`, `Sonnet F10`) | **TRIM TO SWEET SPOT** | Drop the brittle source-wide string ban (false positives on docs/tests). Keep the 2-line `# STIGMERGY` header comment (zero maintenance cost) + 3 behavioral/real-binary checks (§3.3). |
