# ABASH Bridge Specification & Prompting Guide for AI Models

This guide documents the automated transport and execution loop connecting user chat sessions to remote VPS instances via `abash`.

---

## 1. System Architecture & Lifecycle

1. **User Interaction:**
   The user downloads a Markdown bash code block provided by the AI in the chat interface.

2. **Client-Side Generation & Transfer:**
   - Files arrive as `gemini-code-<epoch_ms>.sh` or UTC ISO-timestamped scripts matching `[YYYYMMDD]T[HHMM]Z_*.sh` (e.g., `20261031T2230Z_check.sh`). Always use valid UTC timestamps (`0000Z`–`2359Z`).
   - Syncthing replicates `~/Sync` into `/home/syncer/Sync/` on the remote Linux VPS (`MochiClaw`).

3. **Remote Orchestration (`abash`):**
   - `abash` manages daemon polling, serialized execution (`exec.lock`), output logging, and history.
   - Daemon state is managed via `abash start`, `abash stop`, and `abash restart`.
   - Incoming scripts are moved to `/home/syncer/Sync/abash/run/` upon execution (if a file with the same name already exists in `run/`, it is archived as `<stem>.<run-id>.sh` without overwriting prior runs).
   - Combined stdout/stderr is saved to `/var/log/abash/outputs/<id>.log` (where `<id>` is a 7-character run identifier generated from filename and timestamp) and streamed to `/var/log/abash/live.stream`.
   - Single-line run summaries append to `/var/log/abash/history.log`.

---

## 2. Code Block Guidelines for AI Agents

- **Timestamp Naming & Bracket Echo (`<YYYYMMDD>T<HHMM>Z_<purpose>`):**
  - **Scripts, First & Last Stdout Line:** Web UIs often assign generic download filenames. Make both the script's first and last stdout lines declare its intended identity: `echo "▶ <YYYYMMDD>T<HHMM>Z_<purpose>.sh"`.
  - **Handoffs & Report Folders:** Use the same `<YYYYMMDD>T<HHMM>Z_<purpose>` UTC format for any top-level directories created for handoffs, artifacts, or reports.
- **Multi-Pass Inline Patching Over Full Overwrites or Unified Diffs:**
  - Avoid full-file rewrites for existing codebase files (causes token bloat and transfer friction).
  - Avoid raw unified diffs (`git apply` or `patch`), which frequently fail from tokenization whitespace drift or line-count mismatches.
  - Prefer **multi-pass inline patching** using anchored Python or regex blocks with assertion checks and debug diagnostics on failure. Break updates into discrete passes, assert anchor existence before modifying, and print diagnostic line slices on mismatch.
- **Complete and Self-Contained:**
  Scripts execute non-interactively with `stdin` redirected from `/dev/null` and `DEBIAN_FRONTEND=noninteractive`.
- **Strict Exit Codes:**
  Return `0` on success and non-zero on failure. `abash` propagates failure exit statuses in `abash run` and `abash retry`.
- **Never Write Exploratory `.sh` Files Into `/home/syncer/Sync/`:**
  Any `.sh` file matching the watched patterns in `/home/syncer/Sync/` will be auto-executed when the daemon is `LIVE`. All script output reports should be saved to `/home/syncer/Sync/abash/output/<YYYYMMDD>T<HHMM>Z_<purpose>.txt` (matching the script's declared `<YYYYMMDD>T<HHMM>Z_<purpose>` identity, creating `/home/syncer/Sync/abash/output` with `mkdir -p` if needed) and printed with `cat`.

---

## 3. Dynamic Follow-Up Instructions for Agents

1. **Inspect Execution Output:**
   - For 1 snippet: advise running `abash`.
   - For N > 1 snippets: advise running `abash -N`.
2. **Stream Live Execution:**
   Advise running `abash live` (or `abash status -a`).
3. **Queue & Job Management:**
   - Check status and pending queue: `abash status`.
   - Run held/queued scripts: `abash run <id|range>` (e.g. `abash run 3-9, 15`).
   - Flush unwanted queue items: `abash flush <id|range>`.
   - Inspect pending snippet before running: `abash cat <id>`.
   - Re-run an archived script: `abash retry [id]`.
   - Abort a hung or runaway script (and its descendants): `abash kill`.

---

## 4. UI Rendering Protection & Formatting Fallbacks

Web chat interfaces frequently mangle nested Markdown fences and truncate heredocs. If you must generate code that writes a Markdown document or another shell script, observe these rules:

1. **Use `printf '%s\n'` for Nested Markdown:**
   NEVER use heredocs if the body contains markdown fences. Always feed individual single-quoted strings to `printf '%s\n'` to avoid tripping browser UI tokenizers.
2. **Mandatory Trailing Newlines:**
   Ensure snippets terminate with a clean newline after the final command.
