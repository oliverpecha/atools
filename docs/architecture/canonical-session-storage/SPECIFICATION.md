# UNIFIED ARCHITECTURAL SPECIFICATION & IMPLEMENTATION DIRECTIVE: CANONICAL SESSION STORAGE CONSOLIDATION

**Date:** 2026-11-09
**Target Audience:** AI Agent / Systems Engineer / Verification Agent (arouter, asessions, engines/goose.sh)
**Status:** BINDING IMPLEMENTATION DIRECTIVE — STAGE 1 GATE D CLOSED / WAVE 2 PAUSED

---

## 0. AUTHORITY, PRECEDENCE, AND OPERATIONAL MANDATE

### 0.1 Objective & Precedence
This specification consolidates the architectural discoveries of the original Session Storage Handoff with the binding Implementation Override. The Implementation Override is the authoritative source of truth. Where earlier implementation claims, shortcuts, or legacy code patterns conflict with this document, this specification governs.

The core objective is to implement and prove one canonical per-session storage authority across every supported launch and resume path (arouter, acheap, asmart, asessions, and engine adapters). Every new session and every resumed session, regardless of entry point or engine, must resolve to exactly one canonical session directory. New writes must never be split between canonical and legacy stores.

### 0.2 Missing Upstream Plan Notification
In the original handoff, plan.md / plan_2.md was recorded as missing. Per override rules, the implementer must explicitly report if plan.md / plan_2.md remain unavailable and request the authoritative plan or written owner replacement. Do not invent unknown upstream requirements; this document governs all canonical storage corrections and verification criteria stated herein.

### 0.3 Hard Operational & Abash Constraints
All work must strictly obey the following operational and abash transport rules:
- No Git Mutation: Do NOT use Git (no commit, checkout, reset, or history modification).
- Isolated Rehearsal Workspace: Use /tmp/pacer_rehearsal for all test runs and isolated proof executions. Never write test/proof artifacts into the production /var/log/atools/sessions root during testing.
- Abash Transport & Sync Safety:
  - Never write exploratory or executable .sh files into /home/syncer/Sync/ (triggers auto-execution when abash daemon is LIVE).
  - Write all output reports, inventories, and verification bundles as .txt files in /home/syncer/Sync/ and print them with cat.
  - Any abash script snippets generated must use UTC ISO timestamps (<YYYYMMDD>T<HHMM>Z_<purpose>.sh), echo the identifier on both the first and last stdout lines, run non-interactively (DEBIAN_FRONTEND=noninteractive), return strict exit codes, and use multi-pass inline patching with assertion checks.
- Regression Preservation: Preserve the required 26 unit tests (test/router/test_resume.py) and 17 integration tests (/home/syncer/Sync/PRPreview/07_test_harness.sh) with 0 regressions. Do not weaken, skip, or redefine existing tests.
- Wave Gate: All Wave 2 operational work remains PAUSED and Stage 1 Gate D remains NOT CLOSED until the complete evidence package is reviewed and explicitly approved.

---

## 1. ARCHITECTURAL CONTEXT & ROOT-CAUSE AUDIT

### 1.1 Legacy Path Non-Compliance on Disk
Prior claims of storage consolidation were invalidated by disk inspection across three primary components:
- src/router/process.py: Still resolves LOG_DIR to /root/.atools/logs (or ~/.cursor/logs) and METADATA_DIR to ~/.cursor/sessions. Spawned sessions drop log files into legacy paths and metadata into ~/.cursor/sessions, bypassing the canonical directory tree. Furthermore, spawn_detached_session starts tmux new-session before attaching tmux pipe-pane, creating a race condition where initial output bytes can be lost before capture begins.
- src/sessions/cli.py & src/sessions/storage.py: get_all_history_records() enumerates only get_all_engine_session_files() (which only checks /var/log/atools/sessions/*/transcript.jsonl, Cursor transcripts, and host root Goose sessions.db). Consequently, canonical directories containing meta.json without transcript.jsonl—as well as L2 subworker pods stored under /var/lib/atools/pods/<label>/home/.local/share/goose/sessions/sessions.db—are invisible in asessions -l and the interactive explorer. Additionally, _session_meta_dir() in storage.py still defaults to ~/.atools/sessions.
- engines/goose.sh: Maintains separate metadata writers that duplicate path logic and dual-write to legacy paths. On L2 resume, RESOLVE_POD_SID includes an unsafe fallback that silently resumes an unrelated recent conversation if the requested session ID/label is missing.

### 1.2 Goose Session Resume, --history, and TUI/Memory Decoupling
Architectural investigation into Goose session lifecycle established three permanent design invariants:
- Discovery A — --history Grammar in goose session vs goose run:
  - In L1 interactive mode (goose session), --history is strictly a boolean flag with no parameter. Passing a turn count (e.g., --history 3) causes Goose CLI parser to interpret 3 as an unrecognized subcommand, terminating the process immediately. When enabled, --history dumps the entire conversation transcript unconditionally into terminal scrollback.
  - In L2 headless subworker mode (goose run), the CLI does not support --history at all.
- Discovery B — Decoupling of Frontend TUI Rendering vs. Backend SQLite Memory:
  - Visual terminal display (--history) and backend LLM memory are independent subsystems. Irrespective of --history, Goose queries its SQLite database and loads prior turns into context upon --resume --session-id <id>.
  - Terminology Correction: A database row count proves messages are stored in Goose SQLite history. Operator telemetry must use accurate wording such as stored in Goose history rather than claiming unverified active-context delivery.
- Discovery C — Outer Shell vs. Tmux Buffer Isolation & In-Pane Trampoline:
  - Printing preview turns in the outer shell before calling tmux attach-session fails because tmux switches the terminal into its own buffer, hiding outer shell output.
  - asessions suppresses outer-shell printing during resume and instead generates a formatted preview of the last N turns (default 3), which the gated tmux runner prints and consumes once inside the tmux pane after pipe-pane capture is verified and before the interactive prompt launches.
- Tmux Scrollback & Navigation Tuning:
  - Live sessions enforce mouse on, history-limit 50000, mode-keys vi, alternate-screen off, unbind MouseDragEnd1Pane in copy-mode to prevent snap-to-bottom on mouse release, and bind PageUp to copy-mode -u.

---

## 2. CANONICAL DATA & IDENTITY CONTRACT

### 2.1 Canonical Directory Layout
All session state and artifacts must reside under a single configurable root (ATOOLS_SESSIONS_ROOT, defaulting to /var/log/atools/sessions):

/var/log/atools/sessions/<canonical_session_id>/
├── meta.json          # Authoritative, versioned session descriptor
├── console.log        # Live headless tmux pipe-pane stream (captured from byte 1)
├── exit.code          # Final execution exit code (written atomically for all terminal states)
├── transcript.jsonl   # Standardized dialogue transcript (or provenance link)
├── authoritative.log  # [L2 ONLY] Host-combined Runner & Verifier execution log
└── digest.txt         # [L2 ONLY] Host-verified completion/blocker digest

### 2.2 Identity Separation & Path Security
- Canonical Session ID (id): Directory key under ATOOLS_SESSIONS_ROOT. Must be a stable, immutable identifier (UUID4 hex or canonical UUID).
- Human-Readable Label (label): Mutable/searchable alias and display field. A label is never the storage directory key. Never derive a filesystem path directly from an unvalidated user-supplied label.
- Engine Native Session ID (engine_session_id): Native identifier used by underlying engine (Cursor chat UUID, Goose YYYYMMDD_N ID). Stored explicitly in meta.json (null until resolved).
- Parent Session ID (parent_id): Canonical ID of parent session (for L2 subworkers or forked tasks) or null.
- Execution Class (execution_class): Explicitly L1 (interactive/standard runner) or L2 (sandboxed subworker pod).
- Validation & Containment: Reject path traversal (.., /), null bytes, and symlink substitution. Verify that every resolved session directory path has ATOOLS_SESSIONS_ROOT as strict realpath parent.

### 2.3 Artifact Rules by Execution Class
- Universal Artifacts (meta.json, console.log, exit.code): Required for every session across all engines and execution classes.
- Standardized Transcript (transcript.jsonl):
  - Exported or linked standardized dialogue transcript with explicit provenance and native-source identity in meta.json.
  - Strict Prohibition: Never fabricate a structured transcript.jsonl from raw terminal output (console.log or authoritative.log).
  - If an engine cannot produce a structured transcript or export is delayed/unavailable, record explicit state (transcript_status: unavailable or not_exported) and authoritative native source location in meta.json.
- L2-Only Artifacts (authoritative.log, digest.txt):
  - Must be published by the trusted root supervisor on the host into the canonical session directory for L2 sessions.
  - Strict Prohibition: Do not create empty or placeholder authoritative.log or digest.txt files for L1 sessions.

### 2.4 Canonical meta.json Schema & State Machine
Every meta.json must use strict JSON serialization and preserve canonical fields: schema_version, id, label, parent_id, execution_class, engine, engine_session_id, tier, model, status, created_at, updated_at, start_time, original_start_time, cwd, prompt, followup, resumed_from, watchdog, kill_grace, exit_code, runner_exit, verifier_exit, artifacts, and provenance.

Status State Machine & Consistency Contract:
- starting -> Initial directory and meta.json created before tmux/service launch (exit_code: null).
- running -> Capture barrier verified and engine process executing (exit_code: null).
- startup_failed -> Tmux spawn, pipe-pane handshake, or L2 sandbox preflight failed prior to engine execution (exit_code: non-zero int, matching exit.code).
- completed -> Normal termination with exit code 0 (and for L2, verifier_exit == 0 and valid COMPLETED digest) (exit_code: 0).
- failed -> Non-zero process/verifier termination (exit_code: non-zero int).
- timed_out -> Watchdog timeout triggered (exit_code: 124 or 137).
- interrupted -> Terminated via signal TERM/INT/HUP or manual arouter kill (exit_code: 143, 130, or 129).
- When a session is resumed, status transitions back to running and exit_code resets to null, preserving id and created_at while updating updated_at.

---

## 3. PHASED IMPLEMENTATION PLAN

### PHASE A: Establish the Single Source-of-Truth Storage API
1. Designate Shared Storage Module: Extend src/sessions/storage.py as single storage authority. Remove competing path resolution functions from src/router/process.py and src/sessions/storage.py.
2. Centralized Responsibilities: Resolve ATOOLS_SESSIONS_ROOT (default /var/log/atools/sessions). Validate canonical IDs and labels. Create canonical session directories with explicit permissions (0700 directories, 0600 files). Perform atomic writes with flush, fsync, os.replace. Synchronize meta.json and exit.code. Provide deterministic lookup helpers.
3. CLI Helper Bridge for Shell: Provide a lightweight Python CLI entry point (python3 -m sessions.storage ...) for engines/goose.sh to perform metadata updates and registrations without shell string interpolation.
4. Fail-Closed Error Handling: Do not swallow exceptions during directory creation, metadata writes, log setup, or exit recording.

### PHASE B: Route All Session Lifecycle Writes Through the API & Enforce First-Byte Capture
1. Eliminate Legacy Writes: Ensure zero new writes occur in ~/.atools/logs, ~/.cursor/logs, ~/.cursor/sessions, ~/.atools/sessions, or ~/.atools/arouter/sessions.
2. Preserve Canonical Identity Across Resume: When resuming an existing session, reuse the same canonical directory /var/log/atools/sessions/<id>/. Never allocate a new canonical directory for a resume.
3. Mandatory First-Byte Console Capture Handshake: Replace spawn_detached_session ordering with a startup gate. Create directory, meta.json, and empty console.log. Start runner blocked on gate. Attach pipe-pane and verify #{pane_pipe} == 1. Release gate to emit preview and start engine. Fail closed on capture failure.

### PHASE C: Metadata-First Discovery & De-Duplication (asessions)
1. Metadata-Led Enumeration: Scan /var/log/atools/sessions/*/meta.json first. Valid meta.json must appear in listings even if transcript.jsonl is absent or delayed.
2. Enrichment & L2 Pod Transcript Export: Enrich token/turn metrics from transcript or native store. For L2 Goose sessions, provide a read-only validated exporter from pod SQLite DB to canonical transcript.jsonl upon completion. Never fabricate dialogue turns from raw logs.
3. Strict De-Duplication: Index sessions by canonical id and cross-reference engine_session_id and label so that a session visible across multiple stores produces exactly one row.
4. Read-Only Legacy Compatibility: Retain read-only fallback discovery for pre-existing historical sessions without writing new files back to legacy locations.

### PHASE D: Deterministic, Fail-Closed Resume Identity
1. Explicit Mapping & Resolution: Persist id, label, and engine_session_id separately. Bind native Goose session ID upon spawn.
2. Database Isolation: L1 Goose resume queries only host DB. L2 Goose resume queries only that specific pod DB.
3. Eliminate Fallback Guessing: Remove recent-session SQLite fallbacks. If 0 sessions match, fail closed. If ambiguous label/prefix, fail closed. If engine_session_id missing or stale, fail closed. Never silently resume an unrelated conversation.
4. CLI Flag Enforcement: L1 Goose resume passes goose session --resume --history --session-id <id> (boolean history only). L2 Goose resume passes goose run --resume --session-id <id> (no history flag).

### PHASE E: In-Pane Resume Preview Trampoline & Wording Accuracy
1. Canonical Preview Storage & Gated Delivery: Write preview to /var/log/atools/sessions/<id>/resume.preview. Suppress outer-shell printing. Runner atomically prints and unlinks resume.preview inside tmux pane after capture barrier releases.
2. Accurate Assurance Wording: Use stored in Goose history instead of active in context in header audit lines.

---

## 4. MIGRATION & COMPATIBILITY RULES

1. No Destructive Bulk Migration on Cutover: Keep legacy locations strictly read-only; do not move or delete existing files during initial deployment.
2. No Dual-Writing: Eliminate all secondary writes to legacy directories.
3. No Undocumented Symlink Ownership: Do not use symlinks to fake canonical directory contents.

---

## 5. VERIFICATION & EVIDENCE PROTOCOL

### 5.1 Existing Regression Suites (Must Pass Unchanged)
- Unit Suite: pytest -q /root/atools/test/router/test_resume.py (26/26 passing).
- Integration Harness: /home/syncer/Sync/PRPreview/07_test_harness.sh (17/17 passing).

### 5.2 Mandatory New Contract Tests (A through N)
All tests execute against isolated rehearsal root (ATOOLS_SESSIONS_ROOT=/tmp/pacer_rehearsal/sessions):
- A. Multi-Engine Canonical Layout: All engines write meta.json, console.log, exit.code inside canonical dir.
- B. L1 & L2 ID Mapping: Both persist distinct canonical id, label, and engine_session_id.
- C. L2 Host Evidence Publication: Host publishes authoritative.log and digest.txt to canonical dir; L1 has no placeholder files.
- D. Metadata-Only Discovery: Directory with meta.json and console.log appears in asessions.
- E. Transcript Provenance: Transcripts reflect real engine turns; raw logs are never fabricated into JSONL.
- F. First-Byte Capture & Gate Failure: Byte 0 marker present; simulated capture failure aborts before engine run.
- G. Lifecycle Terminal States: Success, error, timeout, interrupt, and startup failure leave consistent metadata and exit.code.
- H. Label Reuse Without Collision: Duplicate labels create distinct canonical UUID directories.
- I. Fail-Closed Resume: Unknown ID, stale ID, and ambiguous labels fail closed; unrelated SQLite sessions never selected.
- J. L1/L2 Database Isolation: L1 queries host DB only; L2 queries pod DB only.
- K. Resume Identity Preservation: Resume reuses canonical ID and directory in-place; 1 de-duplicated record shown.
- L. In-Pane Preview Trampoline: Preview appears inside tmux pane once after capture starts; absent from outer shell.
- M. Legacy Read / Zero Legacy Write: Legacy sessions readable; zero new files written to legacy directories.
- N. Security & Atomicity Guards: Symlinks and traversals rejected; corrupt metadata fails closed; atomic replacement safe.

### 5.3 Required Evidence Package & Deliverables
Compile verification report to /home/syncer/Sync/<YYYYMMDD>T<HHMM>Z_canonical_storage_verification.txt containing:
1. Architecture & Change Summary
2. Schema & State Machine Documentation
3. Exact Execution Transcript
4. Raw Test Outputs (26 unit, 17 integration, Contract Tests A-N)
5. Proof Session Inventories (stat, size, permissions, zero legacy writes)
6. Resume & First-Byte Proofs (L1/L2 trace, byte-0 marker, negative capture failure)
7. SHA-256 Manifest of all raw evidence files
8. Blocker / Non-Blocking Register & Compliance Attestation

---

## 6. APPROVAL GATE CHECKLIST

Stage 1 Gate D remains NOT CLOSED and Wave 2 remains PAUSED until approved:
- [ ] Shared canonical storage API implemented and used by every write path.
- [ ] Zero new writes occur in legacy directories.
- [ ] Canonical id, label, parent_id, and engine_session_id explicitly separated and mapped.
- [ ] Startup barrier guarantees console.log capture from byte 1; fails closed on failure.
- [ ] All required artifacts and lifecycle states accurate on disk.
- [ ] Metadata-first discovery lists and resolves sessions without duplicates.
- [ ] L1 and L2 resume restore exact requested conversations; fail closed on ambiguity.
- [ ] In-pane preview trampoline prints once inside tmux pane after capture ready.
- [ ] Original 26 unit tests and 17 integration tests pass unchanged.
- [ ] New positive and negative contract tests (A-N) pass in /tmp/pacer_rehearsal.
- [ ] Complete evidence package and SHA-256 manifest written to .txt in /home/syncer/Sync/.
- [ ] Missing upstream plan documents supplied or formally resolved.
