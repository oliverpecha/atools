# ABASH Developer Readme & Agent Extension Contract

This document specifies the internal architecture, filesystem layout, and maintenance rules for `abash` (`bin/abash` and `src/bash/abash.sh`).

> **MANDATORY DIRECTIVE FOR ALL AI AGENTS:**
> If you modify `abash` (`bin/abash` or `src/bash/abash.sh`), you **MUST** simultaneously keep `docs/guide/abash_readme.md` and `docs/guide/abash_guide.md` (and their runtime copies in `/var/log/abash/`) synchronized.

---

## 1. Filesystem Map

| Component | Path | Description |
|---|---|---|
| Canonical Binary | `/usr/local/bin/abash` -> `atools/bin/abash` | Primary CLI and background daemon entrypoint |
| Core Implementation | `atools/src/bash/abash.sh` + `src/bash/lib/*.sh` | Modular libraries: `helpers.sh`, `executor.sh`, `status.sh`, `commands.sh`, `paste.sh`, `stage.sh`, `merge.sh` |
- `src/bash/lib/deploy_drift.sh`: Checks `docs/guide/deploy_coupling.json`, powers `abash drift [--fix]`, and emits `[DRIFT]` banners in `abash merge` and `abash status`. Also performs G0.5 Rust binary drift/sync for `abench`, `acp-exec`, `afleet`, `arouter`, `astore` (`asessions`), and `atools-tmux` against `HEAD:rust` and `/usr/local/libexec/atools/.rust-tree-sha` (overrides: `ABASH_RUST_LIBEXEC_DIR`, `ABASH_RUST_STAMP_FILE`, `ABASH_CARGO_BUILD_CMD`, `ABASH_DRIFT_REPO`). `--fix` builds out-of-tree under `/tmp/abash-rust-target.*` and never leaves `rust/target/` in the repo.
- `src/bash/lib/drift_bot.sh`: Checks and heals the non-root `$ABASH_BOT_HOME` (default `/home/bot`) compliance profile used by `atools-compliance_audit.sh --cursor` (`pre-commit`, `git-safety.md`, skills, user bins, `cli-config.json`, `core.hooksPath`). Sourced from `commands.sh` and wrapped onto `abash drift [--fix]`. Overrides: `ABASH_BOT_HOME`, `ABASH_REPO_ROOT`.
| Symbol Registry | `atools/bin/abash-registry` + `src/bash/registry_pool.py` | B&W revolver symbol assignment (`_system/session_registry/registry.tsv`) with 24h MIA expiry and 48h cooldown |
| Sync Ingestion | `/home/syncer/Sync` | Ingestion directory (`gemini-code-*.sh` and `[0-9]*T*Z_*.sh`) |
| Executed Archive | `/home/syncer/Sync/abash/_system/run/` | Archive of executed scripts (legacy fallback: `abash/run/`; collision-safe `<stem>.<id>.sh`) |
| Flushed Archive | `/home/syncer/Sync/abash/_system/flushed/` | Archive of scripts bypassed via `abash flush` (legacy fallback: `abash/flushed/`) |
| Handoffs & Bundles | `/home/syncer/Sync/abash/handoffs/` | Unified user-facing drop-ins for thread handoffs, persistent artifacts, and >30m upload bundles |
| User Guide Mirror | `/home/syncer/Sync/abash/GUIDE.md` | Canonical Sync mirror of `docs/guide/abash_guide.md` and `/var/log/abash/guide.md` |
| Script Output Reports | `/home/syncer/Sync/abash/output/` | User-facing report files; entries older than 30m are auto-archived to `output/archived/` |
| Base Data Dir | `/var/log/abash/` (root) or `~/.abash/` | Runtime storage and logs directory |
| Execution Index | `/var/log/abash/history.log` | Tab-delimited record: `ID \t RUN_TS \t STATUS \t ARCHIVED_FILENAME` (`OK`, `FAIL`, `DETACHED`) |
| Output Logs | `/var/log/abash/outputs/<id>.log` | Combined stdout + stderr per execution (7-character run ID, both FG and detached) |
| Detached State | `/var/log/abash/detached/` | Metadata (`<id>.meta`), runner wrapper, and exit marker (`<id>.done`) for `# abash: detach` jobs |
| Execution Lock | `/var/log/abash/exec.lock` | `flock(1)` mutex serializing foreground executions (released immediately on `# abash: detach`) |
| Live Stream | `/var/log/abash/live.stream` | Real-time log buffer consumed by `abash live` |
| Active Job Info | `/var/log/abash/active.job` | Descriptor of currently executing foreground script |
| Active Job PID | `/var/log/abash/active.pid` | Process ID of running foreground child script |
| Hold Registry | `/var/log/abash/hold.list` | List of pending scripts held across daemon start/restart |
| State File | `/var/log/abash/state` | Current engine state: `LIVE` or `STOPPED` |
| Worker PID | `/var/log/abash/daemon.pid` | Process ID of background watcher |

---

## 2. Command Semantics & Active Execution Behavior

- **Run ID Derivation:** Each execution generates a 7-character lowercase hex identifier from `sha1sum("<filename>-<epoch_ns>")`. It is a unique per-run execution tracking identifier, **not** a content hash.
- **Detached Directive (`# abash: detach [id=<label>]`):** Scripts declaring `# abash: detach` in their first 5 lines launch in a detached `tmux` session on socket `abash` (`tmux -L abash`), log directly to `outputs/<id>.log`, release `exec.lock` immediately, and update `history.log` from `DETACHED` to `OK`/`FAIL` on exit.
- **180s Foreground Guard:** Foreground scripts exceeding 180s emit a `[WARN]` notice to `live.stream` and `outputs/<id>.log`.
- **Read-Only Purity:** `abash status` (non-TTY), `log`/`logs`, `std`, `<id>`, `cat`, `guide`, `readme`, and `--help` never create directories or mutate runtime state files.
- **Interactive Status Explorer (`abash status`):** On a TTY, uses an `asessions`-style Python `termios`/`select` loop (CSI + SS3 arrows, 1s refresh) showing **Running** (hidden when idle; includes last 10 lines of live output), **Pending**, and **Recent (Last 10)** with desired filename resolution (`▶ <name>.sh`) and `└─ src:` traceability under the highlighted row with 1-second live refresh and `asessions`-style keyboard actions (`↑`/`↓` navigation, `Enter`/`a` attach/stream from line 1, `o` full log, `r` run/retry, `k` kill, `q` quit).
- **Lifecycle Controls:**
  - `abash stop`: Sets engine state to `STOPPED` and terminates the background polling worker (`daemon.pid`). Active foreground or detached jobs continue running.
  - `abash kill [id]`: Terminates a specific detached `tmux` job `<id>`, or (with no ID) terminates the active foreground script (`active.pid`) and its descendant tree (or the sole active detached job).
  - `abash live [id]`: Streams a running job's output log from line 1 (`tail -n +1 -f`) so early output is always visible, or dumps the current `live.stream` buffer and tails live.
  - `abash restart`: Terminates the background polling worker and starts a fresh worker while preserving `hold.list` (`KEEP_HOLD`).
  - `abash retry [id]`: Re-executes the archived script from `run/` under the shared `exec.lock`.
  - `abash paste [-n|--no-wait] [label]`: Captures a script via terminal bracketed paste (`ESC[?2004h`/`ESC[201~`, with `Ctrl-D`/EOF fallback), strips web-UI copy noise, drops atomically into `Sync/` as `bot`, and prints `*_OK.txt`/`*_FAIL.txt` (or `[BLOCKED]` log) directly to stdout.
  - `abash stage [ref|--reset]` (`src/bash/lib/stage.sh`): Owner-gated systemd drop-in manager for testing `wip/*` branches in an isolated staging worktree without merging to `main`.
  - `abash merge <wip/*>` (`src/bash/lib/merge.sh`): Owner-gated merge helper with confirmation, `--no-ff` merge to `main`, local bare-repo push, automatic `stage --reset`, and optional GitHub push. If the only dirt is untracked `rust/target/`, merge deletes it instead of aborting; after push it keeps `${local_remote}/refs/heads/wip` present and auto-runs G0.5 `drift --fix` when `rust/` changed between pre-merge HEAD and the merge result.
  - `abash list|sessions` / `abash close <sym|session>`: Registry inspection and manual symbol release backed by `bin/abash-registry`.
- **Automatic `bot` Privilege Drop:** When invoked as `root` against `/var/log/abash`, mutating and execution subcommands (`start`, `stop`, `restart`, `kill`, `retry`, `run`, `replay`, `flush`, `clear`, `__worker`) automatically re-exec as `bot` via `runuser` with `ABASH_RUNTIME_DIR=/var/log/abash`, and `abash paste` stages files as `bot`.
- **Doc Coupling (`docs/guide/doc_coupling.json`):** Changes to `src/bash/abash.sh` or `src/bash/lib/*.sh` are checked by `test/test_doc_coupling.py` against `abash --help`, `docs/guide/abash_guide.md`, and `docs/guide/abash_readme.md`.

- **Provider Emoji Registry:** `/root/atools/config/abash_providers.conf` maps `# abash: provider=<name>` (first 5 lines) or `gemini-code*` to a status/log emoji column.
- **Output Exit Suffixing:** `.txt` reports created in `/home/syncer/Sync/abash/output/` are automatically renamed to `*_OK.txt` or `*_FAIL.txt` on exit.
- **External Tmux Discovery:** `ABASH_EXTRA_TMUX_SOCKETS` (default `ps52` on live host) surfaces external tmux sessions in `[● RUNNING]` with read-only log tailing via `/proc/<pid>/fd/1`.
