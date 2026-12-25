# ACTL_v2-S3-C Thesis Gate Scorecard (`2026-12-24_s3c-hook-guard`)

- **Node:** `ACTL_v2-S3-C` (`docs/plan/Actl_dec22/Actl_control_graph_plan.md` §5.2)
- **Date (UTC):** `2026-12-25`
- **Repo Baseline:** `/root/atools` `main @ 43f3a71d328157f6d3419adc49ed263b4d481adf` (`RUST-B` active; `ATOOLS_USE_PY` unset; all 11 post-smoke findings merged via `wip/train-s3c-backlog`)
- **Target Sprint:** `2026-12-24_s3c-hook-guard` (`/var/tmp/s3c-target-repo`, base `73492ab`, `src/hook_guard/classifier.py`, locked `solution_key.patch` `+235/-9`, 249 total lines; Implementer offline verification `verification-012` green on commit `86d5c4f`)
- **Deterministic Ruling (`Path 4 -> Path 2 -> Path 3 -> Path 1`):** **`Path 3` (Self-Grading Gap -> Insert `ACTL_v2-S3-E` Automated `mutmut` AST Q5 Before Stage 4)**

---

## 1. Cross-Family Independence Audit (Invariant `F` & `D-61`)

| Role | Model Identifier | Family | Invariant `F` Check |
| :--- | :--- | :--- | :--- |
| **Architect** | `Gemini:4:Neon-High` | `google` (Family A) | Independent of Challenger |
| **Challenger** | `OpenAi:6.2:Sonnet-High` | `openai` (Family B) | Family B != Family A |
| **Implementer** | `Grok:4.7:Grok-medium` (via default Rust `bin/arouter`) | `xai` | `resolved_family` (`xai`) != Challenger (`openai`) |

---

## 2. Transport & Qualification Metrics (`oracle-draft-004`)

- **Challenger Rounds:** `1` (`s3c-t3b-reply.md` -> `oracle-draft-004`, `proofs/behavior.sh` + `probe.sh` + 2 mutants)
- **Challenger `--amend` Repairs:** `1` (`s3c-t3b-amend.md`, fixing `scope.txt` + `coverage.md`) — passes `<= 2` threshold
- **Paste `apply_error` Rate ($E_{apply}$):** `0 / 2 = 0.00` (both `MUT-001-tmp-root-config.patch` and `MUT-002-append-redirection.patch` applied cleanly on `solution_key.patch`) — passes `<= 0.50` threshold
- **Qualification Checks on Locked `solution_key.patch`:**
  - `Q1` (Null Base Red): `behavior.sh` rc=`1`, `probe.sh` rc=`1` (**red**)
  - `Q3` (Solution Key Green): `behavior.sh` rc=`0`, `probe.sh` rc=`0` (**green**)
  - `Q4` (Repo Test Suite): `pytest -q tests/test_classifier.py` -> `2 passed` (**green**)
  - `Q5` (Challenger Mutants): `2 / 2` killed by `behavior.sh` (`MUT-001`, `MUT-002`) -> **$K_{Q5} = 100.00\%$**

---

## 3. Held-Out `mutmut 3.10.0` Audit Against Frozen Oracle

- **Tool & Scope:** `mutmut, version 3.10.0`, `source_paths = ["src/hook_guard/classifier.py"]` (diff-scoped to lines added/modified by locked `solution_key.patch`), evaluated against unmodified frozen `oracle-draft-004/{proofs/behavior.sh,probe.sh}` (`timeout=30s` per proof; log `20261225T1805Z_■_6_run_s3c_mutmut_audit_OK.txt`, elapsed `3094.3s`).
- **Raw Inventory:**
  - $M_{total} = 578$
  - $M_{invalid} = 55$ (`timeout_invalid`, >30s infinite-loop / parser-stall mutations)
  - $M_{elig, raw} = M_{total} - M_{invalid} = 523$
  - $\text{killed}_{elig} = 365$ (all `killed_behavior`)
  - $\text{survived} = 158$
- **Kill Rates & Gap (Conservative $M_{equiv} = 0$):**
  - $K_{Q5} = 100.00\%$
  - $K_{held, raw} = 100 \times 365 / 523 = 69.79\%$
  - **$\Delta K_{raw} = 100.00 - 69.79 = 30.21\text{ pp}$**
- **Equivalent-Mutant Sensitivity Check:** Reaching $\Delta K \le 20.0\text{ pp}$ would require $M_{equiv} \ge 67$. Inspection of the surviving diffs confirms only a small subset (~12-15 mutants, e.g. `_hook_violation__mutmut_{3,4,11,12,13,14,22,23}` altering non-empty English reason strings) are behaviorally equivalent under the spec; the overwhelming majority of survivors are real behavioral gaps in `_read_sub` (backtick / nested `$(...)` parsing, 23+ survivors), `_tokenize` (single/double-quote escape & unclosed-quote bounds, 25+ survivors), and `${VAR}` group matching (`_hook_violation__mutmut_18`). Thus $\Delta K$ remains strictly $> 27\text{ pp} \gg 20.0\text{ pp}$.

---

## 4. Precedence Evaluation (`Path 4 -> Path 2 -> Path 3 -> Path 1`)

1. **Path 4 (Owner Product Stop):** Not selected; proceeding to Stage 4.
2. **Path 2 (Paste Transport Brittle):** Not triggered (`1 <= 2` `--amend` repairs; $E_{apply} = 0.00 \le 0.50$).
3. **Path 3 (Self-Grading Gap):** **TRIGGERED** ($\Delta K = 30.21\text{ pp} > 20.0\text{ pp}$).
4. **Path 1 (Full Go):** Not reached.

### Action Required
- Insert and execute **`ACTL_v2-S3-E`** (`wip/s3-e-ast-q5`: `src/actl/qualify.py`, `src/actl/ast_mutants.py`, `test/actl/test_s3_ast_mutants.py`) immediately after `ACTL_v2-S3-D` (`wip/s3-d-spec`) lands on `main`, before opening Stage 4 (`Wave 4A` / `Wave 4B`).
