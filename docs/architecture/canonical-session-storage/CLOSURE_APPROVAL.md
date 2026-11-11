# Canonical Session Storage Authority

## Independent Engineering Closure Approval

**Disposition: ACCEPTED — Stage 1 / Gate D**
**Approval scope:** Canonical per-session storage architecture and its verified launch, resume, discovery, isolation, rollback, and compatibility behavior.
**Target environment:** MochiClaw, Ubuntu Linux, systemd-isolated sandbox.
**Binding specification:** `20261110T1858Z_CANONICAL_SESSION_STORAGE_SPEC.md` (dated 2026-11-09).
**Evidence basis:** The preserved implementation, execution, regression, rollback, forensic, pilot, and reader-ambiguity evidence supplied for independent review.
**Repository commit:** `3d0265d3846bec8290e0248412ea43ac3fe0b1e1` (`feat(sessions): consolidate canonical session storage authority (WI-TOOLS-45)`, branched from `bfc14d6a751590d74f3158eed1d5d0f463bd83bd`).

---

## 1. Approval statement

I independently reviewed the binding architectural specification and the supplied implementation/evidence chain for Canonical Session Storage Authority. The implementation and verification evidence support acceptance of Stage 1 Gate D.

The approved outcome establishes one canonical per-session storage authority across the supported arouter/asessions/engine launch and resume paths. New session writes are directed to canonical session directories; legacy stores remain read-only compatibility sources. Session identity is separated into canonical ID, human-readable label, engine-native ID, parent ID, and execution class. Resume and discovery paths are required to fail closed when identity cannot be resolved uniquely.

The evidence also demonstrates the required first-byte capture barrier, metadata-led discovery, L1/L2 Goose storage isolation, host publication of L2 evidence, transactional rollback, and regression/pilot verification. Later review work closed the residual read-side ambiguity in legacy history display matching.

**This is an approval of the specified Stage 1 scope. It is not approval to resume Wave 2, change production session data, or perform unrelated router/engine work.** The specification explicitly leaves Wave 2 paused.

## 2. Governing requirements and disposition

The binding specification is the authority for this approval. The following table summarizes the requirement groups and the evidence supporting closure.

| Specification area | Required behavior | Closure basis |
|---|---|---|
| Single storage authority | One shared storage API and configurable `ATOOLS_SESSIONS_ROOT`; no competing path authorities | Storage module and caller integration reviewed in the submitted source bundles and staged installation evidence |
| Canonical identity | Stable canonical ID is the directory key; label and engine-native ID remain separate; parent and execution class are explicit | Canonical metadata and L1/L2 identity mappings in contract and pilot evidence |
| Path safety | Reject traversal, null bytes and symlink substitution; enforce canonical-root containment | Contract security checks and integration harness path/symlink tests |
| Artifact/state contract | Universal metadata, console log and exit code; explicit transcript provenance; L2-only authoritative log and digest; consistent lifecycle states | Contract suite, lifecycle tests, L2 host publication proof, and pilot artifacts |
| Atomic writes | Explicit restrictive permissions and atomic metadata/exit publication using flush/fsync/replace semantics | Storage implementation review and source/evidence snapshots |
| Legacy compatibility | Legacy data remains readable, but all new writes remain canonical; no dual-writing | Legacy read checks and zero-legacy-write hash/metadata comparison |
| First-byte capture | Runner remains gated until tmux `pipe-pane` is attached and capture readiness is verified; failure aborts before engine execution | Capture marker and negative capture-failure tests; pilot capture evidence |
| Metadata-first discovery | Canonical metadata-only sessions are listed; duplicate stores map to one row; L2 native history can be exported with provenance | Canonical contract tests, CLI/history tests, and L2 transcript-export evidence |
| Deterministic resume | Canonical/native IDs resolve uniquely; L1 uses host DB; L2 uses only its own pod DB; no “recent session” guessing | Fail-closed contract tests and L1/L2 canonical-to-native resume proofs |
| Resume preview | Preview is delivered once inside the tmux pane after capture readiness, not printed prematurely in the outer shell | In-pane preview and capture-barrier proofs |
| Systemd isolation | Unprivileged, per-invocation identity; restricted filesystem/capabilities; trusted host verifier and host-owned evidence publication | 17-test integration harness, actual Runner identity probe, and L2 execution evidence |
| Rollback | Part 2 and outer runner preserve the shared rollback boundary and restore promoted files after failure | Independent local Part 2 (`rc=92`) and outer runner (`rc=91`) failure injections with hash/status verification |

## 3. Consolidated engineering improvements

The accepted implementation incorporates the following improvements over the initial non-compliant behavior described in the specification:

1. **Canonical storage authority.** Session creation, metadata updates, artifact registration and deterministic resolution are centralized rather than independently assembled by router and engine adapters.
2. **Canonical identity separation.** The stable directory ID, mutable label, native engine ID, parent ID and L1/L2 execution class are distinct values. Labels are not trusted as storage paths.
3. **Lifecycle and artifact correctness.** Metadata and terminal exit state are synchronized; universal artifacts are distinguished from L2-only host-published artifacts; transcript status and provenance are explicit rather than fabricated from terminal logs.
4. **Atomicity and filesystem security.** Path traversal and symlink cases are rejected, permissions are restrictive, and metadata/exit publication uses atomic replacement and durability handling.
5. **First-byte capture.** Startup ordering now gates engine execution until terminal capture is attached and verified; capture failure is fail-closed.
6. **Metadata-first history.** Canonical metadata-only sessions are discoverable, L1/L2 sessions are de-duplicated, and L2 native history can be exported as a standardized transcript with provenance.
7. **Strict resume identity.** Native database selection follows execution class; L1 and L2 stores are isolated; stale, unknown and ambiguous identities do not silently select a recent unrelated conversation.
8. **Correct preview delivery.** Resume preview is stored and delivered once inside the tmux pane after capture readiness, respecting tmux's separate display buffer.
9. **Hardened Goose/Pacer execution.** The wrapper has explicit mock-Goose support, per-invocation worker identity, systemd isolation, host-owned allowlist/verification/publish boundaries, and run-scoped cleanup rather than broad pod deletion.
10. **Fail-closed read-side matching.** Canonical transcript readers reject ambiguous IDs, prefixes, substrings, prompts and timestamp matches. Legacy history display matching was subsequently changed to collect candidates at each priority and raise `AmbiguousSessionError` at the highest ambiguous priority, without falling through.
11. **Transactional recovery.** Both local and outer rollback handlers were independently exercised; promoted modules were restored and hash/Git-state comparisons were recorded.
12. **Forensic and identity reconciliation.** The failed preflight record `6bb693da439b417ba266d85409de0f93` was corrected to distinguish a failed rehearsal from a user session; the old rehearsal pod database was not claimed preserved. Runtime identity was captured inside the actual systemd Runner unit rather than inferred from post-exit ownership.

## 4. Verification record

The following results are recorded in the supplied owner-run execution reports and evidence bundles. They are accepted as evidence for the approved source state; the closeout executor must preserve their raw outputs and hashes in the repository evidence archive.

| Verification | Recorded result |
|---|---:|
| Original resume unit suite (`test/router/test_resume.py`) | 26 passed |
| Canonical storage contract suite A–N plus reader additions | 19 passed (14 base + 5 V5) |
| Preview/process/notify-fleet regression suite | 120 passed (128 with router gap suite) |
| PRPreview systemd/isolation integration harness, T1–T17 | 17/17 passed |
| Targeted V4+V5 reader/history API regressions | 10 passed; 9 deselected |
| V5 original resume regression rerun | 26 passed |
| Local Part 2 rollback injection | `rc=92`; restoration and SHA verification passed |
| Outer transactional rollback injection | `rc=91`; restoration and Git-state verification passed |
| L1 Goose resume identity | Canonical ID mapped to requested native Goose ID |
| L2 Goose resume identity | Canonical ID mapped to requested pod-native Goose ID |
| Concurrent L1 sessions | Distinct canonical/native session mappings |
| Interrupted/recovered session | Interrupted state recorded and same session recovered |
| Legacy Cursor discovery/read | Existing legacy session readable without creating new legacy writes |
| Legacy-write check | Zero new legacy session-file writes reported |
| Real-world pilot | Six scenarios recorded: non-Goose, L1, L2, concurrent L1, interruption/recovery, legacy read |

The pilot was not repeated during the narrow history-display advisory cleanup; that cleanup did not change storage, process, CLI, or Goose implementation paths. No repeat is required for this closeout.

## 5. Findings and residual qualifications

### Forensic reconciliation

The record `6bb693da439b417ba266d85409de0f93` is supported as a failed automated rehearsal preflight in which Goose was not invoked, not as a completed user conversation. The reconciliation correctly limits the physical artifact inventory and does not claim a preserved transcript or old pod database. The V1 overwrite of a rehearsal pod database remains historical rehearsal data loss; the evidence does not establish loss of a real user session.

### Runtime identity

The prelaunch account was reported as `atools_worker` UID:GID `999:987`. The actual transient Runner user was `atools_job_8cd79faf4922` UID:GID `996:987`, group `atools_worker`. The identity and private directory modes were captured inside the live systemd Runner unit before cleanup. The previous `996:996` description is superseded.

### Execution provenance

Runtime entry 544 / short identifier `8454519` identifies the outer abash wrapper. The short identifier is generated by abash and is not the wrapper's SHA-256 prefix. The `1905Z` string is a static `SCRIPT_NAME` label embedded in that wrapper; it is not evidence that a separate payload file was executed at 19:05 UTC. The actual recorded wrapper start was 19:01:02Z. This distinction is documented and accepted for this advisory closeout; no separate payload execution is asserted.

### Upstream-plan boundary

The binding specification records that `plan.md` / `plan_2.md` were unavailable and directs the implementer not to invent their contents. This approval therefore covers the requirements expressly stated in the supplied binding specification and accepted owner replacement/override, not undocumented requirements from unavailable upstream documents.

### Evidence and execution qualification

Test and pilot results are owner-run outputs. The independent review inspected the submitted source/evidence snapshots and reconciliations; it did not execute the live VPS repository. The commit closeout must preserve exact source hashes, commands, exit codes and raw output so that the approved state remains reproducible.

## 6. Operational boundaries

The following exclusions are mandatory for repository consolidation:

- **Never commit or archive production session data** from `/var/log/atools/sessions`.
- Do not copy the entire `/tmp/pacer_rehearsal` tree. It contains test evidence mixed with databases, database sidecars, transcripts, LLM request payloads, copied home directories, model catalogs and configuration. Selectively preserve only reviewed reports, logs, manifests, exit records, forensic summaries and required source snapshots.
- Do not treat `/home/syncer/Sync` as the permanent record. It is an operational prompt/auto-run area. Important material must be selectively copied into `/root/atools/docs` after verification; do not write executable `.sh` files there.
- Do not include unrelated AReset or router-responsiveness changes in the canonical-storage commit.
- Keep Wave 2 paused unless separately authorized.

## 7. Final approval

**Stage 1 Gate D — ACCEPTED.**

The supplied evidence supports closure of the canonical session storage requirements in the binding specification. No remaining Stage 1 blocker is established by the reviewed implementation and verification evidence. The advisory work on ambiguous legacy history display matching is accepted as part of the final approved state.

The approval report is version-neutral by design. Iteration-specific bundles remain raw provenance inputs and should be retained as evidence, not narrated in this permanent decision record.

**Approved source commit SHA:** `3d0265d3846bec8290e0248412ea43ac3fe0b1e1`
**Approval report commit SHA:** recorded in `COMMIT_MANIFEST.md` and Git history of `wip/canonical-session-storage-finalize`.
