> **[ARCHIVED — SUPERSEDED BY UAT PROTOCOL v1]**  
> Legacy `R1`–`R9` pod mechanics are now automated in CI (`test/router/test_rehearsal_contracts.py`).  
> For active release qualification, see `docs/architecture/uat_attestations/E2E_REHEARSAL_PLAYBOOK.md` (`uat-v1.0-int12`).

# L1/L2 Orchestration Rehearsals Inventory (Rehearsals 1–9)

## 1. Overview & Architectural Purpose

This archive records the nine end-to-end L1/L2 orchestration rehearsals executed on `wip/arouter_v2` (2026-11-11 to 2026-11-12) and maps every bug uncovered during live orchestration to the commits that fixed them (`f46fd88` / `WI-TOOLS-48` and `21cab55` / `WI-TOOLS-49`) and the deterministic regression contracts in `test/router/test_rehearsal_contracts.py` and `07_test_harness.sh`.

## 2. Complete 9-Rehearsal Ledger

| Rehearsal | Session Labels | Scenario Summary | Issues Exposed & Remediated | Contract Test Coverage |
|---|---|---|---|---|
| **R1** | `rehearsal-pacer-L1` -> `limiter-fix-L2` | Two-wave sliding-window `RateLimiter` (`allow` in Wave 1; `remaining` and `reset` in Wave 2 via `--resume`). | (1) `arouter -e goose resume -l <label>` fell through to new-session spawn. (2) Goose SQLite chat history replay on L2 `--resume` caused token bloat (`WI-TOOLS-48`, `f46fd88`). | `test_r1_r2_arouter_resume_flag_routing_and_warm_workspace`, `07_test_harness.sh` (T14, T17) |
| **R2** | `r1-parser-L2` | Wave 1 hit `ATOOLS_MAX_TURNS=1` (`STATUS: HIT_MAX_TURNS`, Gate 2) after editing `parser.py` in pod. Wave 2 resumed warm pod workspace (`ATOOLS_MAX_TURNS=15`), edited `validator.py`, and published both via Gate 1. | Verified warm workspace continuation (`--name <canonical_id>`) without replaying prior SQLite chat turns unless `--history` is passed (`WI-TOOLS-48`, `f46fd88`). | `test_r1_r2_arouter_resume_flag_routing_and_warm_workspace` |
| **R3** | `r2-lock-L2`, `r2-false-complete-L2` | (a) Active flock on `<label>.lock` rejects duplicate dispatch with exit `73`. (b) Host verifier failure (`VERIFIER_EXIT_CODE != 0`) triggers Gate 2 Retriever fallback. | Verified deterministic exit `73` lock protection and Gate 1 -> Gate 2 trust boundary downgrade. | `test_r3_duplicate_label_lock_and_slot_contention_73_75`, `07_test_harness.sh` (T4, T11) |
| **R4** | `rehearsal-auto-pacer-L1` -> `r3-calc-L2` | Autonomous detached L1 Pacer dispatched `r3-calc-L2` and waited in a single blocking shell loop (`1` turn, `4,970` tokens, `$0.0046`, `30.16s`). | Child L2 inherited parent L1 `ATOOLS_CANONICAL_ID`; fixed `src/sessions/storage.py` to record `parent_id` and mint a fresh child UUID (`WI-TOOLS-48`, `f46fd88`). | `test_r4_parent_child_canonical_id_provenance` |
| **R5** | `r2-details-L2` | `ATOOLS_MAX_TURNS=1` run observed 2 pytest failures (`test_negative_pct_raises`, `test_over_100_pct_raises`) and emitted multi-line `DETAILS:` bullets. | Implemented `25%` head + `75%` tail token-budgeted windowing in `digest_tool.py redact` and multi-line `DETAILS:` support in `validate` and `replace_touched_field` (`WI-TOOLS-48`, `WI-TOOLS-49`). | `test_r5_r6_digest_tool_head_tail_slicing_details_and_concatenated_status`, `07_test_harness.sh` (T8) |
| **R6** | `s1-auth-L2`, `s1-rate-L2`, `s1-serial-L2`, `s1-router-L2` | 3-pod parallel fan-out across `pod_slot_{1..3}.lock`, 4th-pod slot saturation (`exit 75`), slot recycling, and 4-module host verification. | Fixed concatenated `EXIT_CODE:0STATUS: COMPLETED` split regex in `digest_tool.py validate` so Gate 1 does not falsely downgrade to Gate 2 (`WI-TOOLS-48`, `f46fd88`). | `test_r3_duplicate_label_lock_and_slot_contention_73_75`, `test_r5_r6_digest_tool_head_tail_slicing_details_and_concatenated_status` |
| **R7** | `s2-lexer-L2`, `s2-ast-L2`, `s2-eval-L2` | Asymmetric parallel wave (2 Gate 1 passes + 1 Gate 2 turn exhaustion on `s2-eval-L2` -> selective warm resume of `s2-eval-L2`). | Hardened `src/router/process.py` to export `ATOOLS_MAX_TURNS`, `ATOOLS_MAX_ACTIONS`, `ATOOLS_MAX_CONCURRENT_PODS`, and `ATOOLS_MODEL` in generated runner scripts (`WI-TOOLS-49`, `21cab55`). | `test_r7_process_runner_script_forwards_orchestrator_env_vars` |
| **R8** | `s3-drift-L2` | Mid-flight host modification to `shared_config.py` (`TIMEOUT_SEC = 999`) after `pod_fs.py prepare` wrote `snapshot.json`. | Verified `pod_fs.py publish` detects SHA-256 baseline drift against `snapshot.json`, exits non-zero, and blocks Gate 1 overwrite. | `test_r8_pod_fs_midflight_host_drift_blocks_publish`, `07_test_harness.sh` (T6) |
| **R9** | `s4-flood-L2` | 250 KB (`~62,500` tokens) log flood + canary `GOOGLE_API_KEY` + `ROOT_CAUSE_MARKER_ALPHA`/`OMEGA` + orphaned `setsid sleep 300`. | Added `POD_RUNTIME_BIN/python3` tee shim in `engines/goose.sh`, hardened secret scrubbing in `digest_tool.py` and `storage.py`, and verified systemd cgroup teardown (`WI-TOOLS-49`, `21cab55`). | `test_r5_r6_digest_tool_head_tail_slicing_details_and_concatenated_status`, `test_r9_canonical_storage_scrubs_secrets_on_publish_and_transcript_export` |

## 3. Evidence Manifest & Verification

All sanitized rehearsal artifacts reside under `docs/architecture/l1-l2-orchestration-rehearsals/evidence/` and are attested by `SHA256SUMS.txt`:

- `r1_limiter_allowlist.txt`: Pod allowlist for `limiter-fix-L2`.
- `r1_limiter.py`: Final verified sliding-window `RateLimiter` implementation from Wave 2.
- `r1_limiter_fix_L2.digest.txt`: Host-verified Gate 1 digest for `limiter-fix-L2`.
- `r1_limiter_fix_L2_meta.json`: Canonical L2 session metadata (`8596bc2657cf42cda5a2b83e48d9ceab`).
- `r1_limiter_fix_L2_authoritative.log`: Sanitized authoritative Runner + Verifier log showing `EXIT_CODE: 0STATUS: COMPLETED`.
- `r2_to_r9_sanitized_transcripts.txt`: Consolidated sanitized execution records for Rehearsals 2–9.

### Verification Commands

```bash
PYTHONPATH=src pytest -q test/router/
(cd docs/architecture/l1-l2-orchestration-rehearsals/evidence && sha256sum -c SHA256SUMS.txt)
test/uat_attestations/run_live_rehearsals.sh
