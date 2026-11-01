# ABASH Developer Readme & Agent Extension Contract

This document specifies the internal architecture, filesystem layout, and maintenance rules for `abash` (`bin/abash` and `src/bash/abash.sh`).

> **MANDATORY DIRECTIVE FOR ALL AI AGENTS:**
> If you modify `abash` (`bin/abash` or `src/bash/abash.sh`), you **MUST** simultaneously keep `docs/guide/abash_readme.md` and `docs/guide/abash_guide.md` (and their runtime copies in `/var/log/abash/`) synchronized.

---

## 1. Filesystem Map

| Component | Path | Description |
|---|---|---|
| Canonical Binary | `/usr/local/bin/abash` -> `atools/bin/abash` | Primary CLI and background daemon entrypoint |
| Core Implementation | `atools/src/bash/abash.sh` | Execution lock, FIFO logger, process-tree control, queue & history logic |
| Sync Ingestion | `/home/syncer/Sync` | Ingestion directory (`gemini-code-*.sh` and `[0-9]*T*Z_*.sh`) |
| Executed Archive | `/home/syncer/Sync/abash/run/` | Archive of executed scripts (collision-safe naming `<stem>.<id>.sh` on duplicate arrival) |
| Flushed Archive | `/home/syncer/Sync/abash/flushed/` | Archive of scripts bypassed via `abash flush` |
| Base Data Dir | `/var/log/abash/` (root) or `~/.abash/` | Runtime storage and logs directory |
| Execution Index | `/var/log/abash/history.log` | Tab-delimited record: `ID \t RUN_TS \t STATUS \t ARCHIVED_FILENAME` |
| Output Logs | `/var/log/abash/outputs/<id>.log` | Combined stdout + stderr per execution (7-character run ID) |
| Execution Lock | `/var/log/abash/exec.lock` | `flock(1)` mutex serializing daemon, manual `run`/`replay`, and `retry` executions |
| Live Stream | `/var/log/abash/live.stream` | Real-time log consumed by `abash live` |
| Active Job Info | `/var/log/abash/active.job` | Descriptor of currently executing script |
| Active Job PID | `/var/log/abash/active.pid` | Process ID of running child script |
| Hold Registry | `/var/log/abash/hold.list` | List of pending scripts held across daemon start/restart |
| State File | `/var/log/abash/state` | Current engine state: `LIVE` or `STOPPED` |
| Worker PID | `/var/log/abash/daemon.pid` | Process ID of background watcher |

---

## 2. Command Semantics & Active Execution Behavior

- **Run ID Derivation:** Each execution generates a 7-character lowercase hex identifier from `sha1sum("<filename>-<epoch_ns>")`. It is a unique per-run execution tracking identifier, **not** a content hash.
- **Read-Only Purity:** `abash status`, `log`/`logs`, `std`, `<id>`, `cat`, `guide`, `readme`, and `--help` never create directories or mutate runtime state files.
- **Lifecycle Controls on Active Executions:**
  - `abash stop`: Sets engine state to `STOPPED` and terminates the background polling worker (`daemon.pid`). If a child script is currently executing, `stop` does **not** kill the active child script; use `abash kill` to abort an in-flight script.
  - `abash kill`: Recursively terminates the active child script (`active.pid`) and all of its descendant processes (`SIGTERM` followed by `SIGKILL`), closes the execution FIFO so `tee` exits cleanly without orphan processes, and records `[FAIL]` in `history.log`.
  - `abash restart`: Terminates the background polling worker and starts a fresh worker while preserving `hold.list` (`KEEP_HOLD`). It does not re-hold newly arrived scripts or kill an in-flight job.
  - `abash retry [id]`: Re-executes the archived script from `run/` under the shared `exec.lock`. If another script is currently executing, `retry` refuses to run concurrently (exit code `75`).
