# Canonical Session Storage — Consolidation Commit & Remediation Manifest

## 1. Branch & Commit Identity

- **Consolidation Worktree:** `/root/atools-canonical-finalize`
- **Consolidation Branch:** `wip/canonical-session-storage-finalize`
- **Base Commit SHA:** `bfc14d6a751590d74f3158eed1d5d0f463bd83bd` (`WI-TOOLS-42`)
- **Commit 1 (Source & Executable Tests — WI-TOOLS-45):** `3d0265d3846bec8290e0248412ea43ac3fe0b1e1`
- **Preserved Mixed Branch (`/root/atools`):** `wip/arouter-responsiveness` at `589da1be2b4a6a07ed332a7c5ce828806c0d7fe8` (untouched)
- **Isolated AReset Worktree (`/root/atools-areset`):** `wip/areset-establish` at `985ccd21ad146b0c2510d49f26e61785803aa528` (untouched)
- **Evidence Archive `SHA256SUMS.txt` Digest:** `52d293bdd38cc45ef9ccb9c8839e92b375773b5eb11c68052693c529b104fd5a`

## 2. Root-Cause Remediation of `589da1b`

Commit `589da1be2b4a6a07ed332a7c5ce828806c0d7fe8` (`WI-TOOLS-43`) on `wip/arouter-responsiveness` committed an incomplete working-tree merge rather than the byte-verified V4/V5 stage files from `/tmp/pacer_rehearsal`, introducing regressions across `cli.py`, `reader.py`, `process.py`, and `goose.sh`:

1. **`src/sessions/cli.py` (Line 211 — `IndentationError: unexpected indent`):** Corrupted indentation around `if not str(fpath).endswith(".jsonl"):` broke module import.
2. **`src/sessions/reader.py` (Line 502 — `SyntaxError: 'continue' not properly in loop`):** In `_resolve_session_transcript()`, the outer `if prompt_needle: for fpath in files:` loop header was deleted while leaving the inner `with open(fpath, ...):` and `except Exception: continue` block orphaned.
3. **`src/router/process.py` (Lines 41, 399, 1386, 1783 — `NameError`):** Calls to canonical storage helpers (`is_legacy_flat_test_mode`, `ensure_sessions_root`, `get_sessions_root`, `parse_utc_to_epoch`, `atomic_write_json`, `atomic_write_text`, `get_or_create_canonical_session_for_spawn`, `read_canonical_metadata`, `record_canonical_exit`, `resolve_for_resume`, `StorageContractError`, `AmbiguousSessionError`, `_canonical_dir_for`, `_SESSION_CANONICAL_MAP`) were added without the top-of-file imports and helper definitions present in `/tmp/pacer_rehearsal/install_20261110T190102Z_2766215/stage/repo/process.py`.
4. **`engines/goose.sh`:** Truncated at line 555 in `589da1b`; restored full 45,817-byte verified V4/V5 rehearsal stage copy.

The full unified diff between `589da1b` and the recovered rehearsal files is archived at `evidence/execution_reports/589da1b_vs_verified_rehearsal.diff.txt`.

## 3. Commit 1 Staged File Manifest (`WI-TOOLS-45`)

| Repository Path | Bytes | SHA-256 | Provenance |
|---|---:|---|---|
| `src/sessions/storage.py` | 75695 | `fe08addef5c73e2544a93f2199de9a9f7e9b9e345b637346abe1cc9a0d6d714e` | Recovered verified V4/V5 stage (`install_20261110T190102Z_2766215/stage/repo/storage.py`) |
| `src/router/process.py` | 71868 | `d71389d6277c7fafd96b0d89b4a8537be192d23c056cfe849b8bb2ac3d94646a` | Recovered verified V4/V5 stage (`install_20261110T190102Z_2766215/stage/repo/process.py`) — restores missing top-of-file imports & helpers omitted in `589da1b` |
| `src/sessions/cli.py` | 83478 | `9ac5170625a947808de3d30e941fab1866df1d1c6597dff08e6f1520c7679927` | Recovered verified V4/V5 stage (`install_20261110T190102Z_2766215/stage/repo/cli.py`) — resolves line 211 `IndentationError` present in `589da1b` |
| `src/sessions/reader.py` | 46843 | `bbaf35be9b6f4ee9c530183ab4e28c8a30c94eb4ab9fc8c2886aa2aedc33fb31` | Recovered verified V5 (`reader.py.v4` + `patch_v5.py`) — resolves line 502 `SyntaxError: 'continue' not properly in loop` present in `589da1b` |
| `engines/goose.sh` | 45817 | `a5eb126e86601a7793a4c516d1e4a7d49760c4771c0448e83ba016a591a1ac3e` | Recovered verified V4/V5 stage (`install_20261110T190102Z_2766215/stage/repo/goose.sh`) — restores complete L1/L2 systemd wrapper omitted in `589da1b` |
| `engines/libexec/pod_fs.py` | 18873 | `55631992e51b324df5f84e6d75e4a1c162c18c6462daf0ab1621ae9e55469c98` | Validated helper from `589da1b` |
| `test/router/test_canonical_contracts.py` | 34313 | `f50edf4f9ae7162c42697e1f4b3580482468ce5c3f471f081aa4951092b08a7e` | Validated 19-test V5 suite from `589da1b` (EOF newline normalized) |
| `test/integration/canonical_session_storage/07_test_harness.sh` | 36707 | `5488ea7634b889df28a1eee711a72a53a40240ff5f9b3a62a6376fca6a250305` | Maintained repository port of `07_test_harness.sh` with isolated `ATOOLS_SESSIONS_ROOT` |

## 4. Explicit Exclusions

- **Unrelated Concurrent Changes in `589da1b` Excluded:** `src/bash/abash.sh`, `docs/guide/abash_guide.md`, and `src/router/tg_daemon.py` were verified as concurrent responsiveness/Telegram/abash work and excluded from the canonical-storage consolidation branch.
- **AReset Worktree Excluded:** `bin/areset`, `src/areset/__init__.py`, and `src/areset/core.py` (`985ccd2`) remain isolated in `/root/atools-areset`.
- **Sensitive & Runtime Data Excluded:** Zero files from `/var/log/atools/sessions`, zero SQLite databases (`*.db`, `-wal`, `-shm`), zero live/rehearsal `transcript.jsonl` or `console.log` payloads, zero `llm_request*` payloads, and zero home directories or credentials were staged.

## 5. Verification Summary

- `test/router/test_resume.py`: **26/26 passed** (unchanged file SHA-256 `62b570280f630c302d855a9799345e8220cff9dbc8eff4db913ef4829f6a29a2`)
- `test/router/test_canonical_contracts.py`: **19/19 passed** (14 base contracts A–N + 5 V5 ambiguity contracts)
- `test/router/test_canonical_contracts.py -k 'test_v4_ or test_v5_'`: **10 passed, 9 deselected**
- `test/router/test_resume_preview.py` (13) + `test/actl/test_s0_gap3_process.py` (19) + `test/actl/test_notify_fleet.py` (88): **120/120 passed** (128/128 including `test/actl/test_s0_gap2_router.py`)
- `test/integration/canonical_session_storage/07_test_harness.sh`: **17/17 passed (T1–T17)** (original SHA-256 `50b2a63a9cdec420a3697a44ce6abf431879f902cd2fd9a247e1452c7f72dbba`, maintained SHA-256 `5488ea7634b889df28a1eee711a72a53a40240ff5f9b3a62a6376fca6a250305`)
