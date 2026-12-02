# PRD: Autonomous Python-to-Rust Migration for `atools` (WI-RUST-1)

- **Status:** Complete v1.1 (Adversarial Review Revisions Integrated)
- **Date:** 2026-12-02
- **Target Worktree & Branch:** `/root/atools-rust` on `wip/rust-migration`
- **Pinned Parity Baseline Commit:** `46cc839` (`wip/arouter_v2`: `feat(bench): support headless multi-turn agentic suites and xc47 NIM manifest (WI-TOOLS-160)`)
- **Live Reference Checkout:** `/root/atools` (remains untouched on `wip/arouter_v2` as the stable Python oracle)

---

## 1. Executive Summary, Scope & Non-Goals

### 1.1 Objective
Migrate the stable Python CLI and daemon subsystems of `atools` (`core`, `sessions`, `bench`, `router`, `fleet` — ~29,948 LOC of zero-external-dependency Python 3.12) to a single pure-Rust Cargo workspace (`rust/`). Use differential CLI testing against the pinned `46cc839` Python implementation and `arouter` multi-tier orchestration (strong planners + low-cost L2/single-shot workers + cross-vendor adversarial review) to achieve behavioral parity without disrupting active `MochiClaw` operations.

### 1.2 Explicit Non-Goals & Deferrals
- **Defer `actl` (~2,315 LOC) until spec freeze:** `actl` is undergoing active Stage 2/3 specification and proof development. Porting it before freeze causes double-spend churn; `actl` is scheduled last (Wave 5, post-freeze only).
- **No PyO3 / `maturin` hybrid FFI:** `atools` has zero Python packaging (`pyproject.toml`/`setup.py`) and communicates across process, filesystem, SQLite, and `tmux` boundaries. Subsystems swap cleanly at the `bin/<tool>` wrapper seam.
- **No AST transpilers (`paiml/depyler` dropped):** Deterministic Python-to-Rust transpilers target numerical/typed Python (`numpy`/`sklearn`), require an expensive `cargo install` build on a disk-constrained host, and emit unidiomatic Rust on subprocess/SQLite/`tmux` glue. Functions are ported directly against the Python oracle.
- **Preserve `src/bash/abash.sh` and `tools/mutate.py`:** `abash` is the host execution bridge running our migration jobs, and `tools/mutate.py` operates specifically on Python `ast`.

---

## 2. External References, Provenance & Non-Reinvention Rules

Every external reference is tagged with its verification status (`[VERIFIED]`, `[ADAPTED]`, or `[LOCAL-CONVENTION]`) so operators and agents distinguish battle-tested crates from prompt conventions:

| Reference / Tool | Status | Role in Migration |
| :--- | :--- | :--- |
| **`trycmd` (`snapbox`)** | `[VERIFIED]` | Cargo-team CLI snapshot harness. Runs `<bin>-rs` against golden `.toml`/`.trycmd` transcripts captured from Python `<bin>` (stdout, stderr, exit code). |
| **`proof/run_suite_*.sh`** | `[VERIFIED]` | Existing repo black-box integration suites (`session_persistence`, `exit_code`, `engines`, `commit_msg`). Primary acceptance oracle. |
| **Differential CLI Shadowing** | `[ADAPTED]` | Adapted from production service shadowing (e.g., Anthropic Nov 2026 Messages API port summary, secondary-source verified): run Python oracle and `<bin>-rs` on identical isolated fixtures and diff stdout, stderr, exit codes, and SQLite/filesystem side effects. |
| **`jlevy/rust-porting-playbook`** | `[ADAPTED]` | Small (~38-star) prompt playbook. Used strictly as distilled 1-page prompt guidance (leaf-first DAG order, golden I/O capture before Rust edits), never as an installed dependency. |
| **`rust/PORT_MEMORY.md`** | `[LOCAL-CONVENTION]` | Repo-local lessons log (`atools` convention). Records discovered parity quirks (e.g., emoji display width, flock semantics) so stateless L2 workers do not repeat solved mistakes. |
| **`apt` `mold` linker** | `[VERIFIED]` | Installed strictly via Ubuntu `apt-get install mold` (never compiled from source, as `mold` 3.x requires Rust >=1.95 to build). Lowers linker RAM peak vs GNU `ld`. |

### Anti-Reinvention Rules for Agents
1. **Zero custom test frameworks:** Never write bespoke Python/Bash test runners when `cargo test` + `trycmd` + existing `proof/run_suite_*.sh` cover unit and CLI parity.
2. **Zero custom orchestrator daemons:** Use GNU `make` (`/usr/bin/make` 4.3) + existing `arouter` (`--single-shot` and `-L2` pods) rather than writing a new migration supervisor.
3. **No premature crate sprawl:** Every dependency in `Cargo.toml` requires a 1-line justification tied to an actual Python stdlib module being replaced.

---

## 3. `MochiClaw` Hardware, Sandbox & Worktree Constraints

### 3.1 Measured Host Baseline (2026-12-02 Probe)
- **CPU / Kernel:** 2 vCPU (`x86_64`, Linux `6.8.0-107-generic`, Ubuntu 24.04 toolchain `gcc 13.3.0`).
- **Memory:** `3.7 GiB` total RAM (`~2.2 GiB` available), `2.0 GiB` swap (`100%` allocated — zero swap slack).
- **Disk:** `/dev/sda1` `38 GiB` total, **`8.6 GiB` free** (`77%` used), `1.65M` free inodes.
- **`-L2` systemd Pod Limits (`engines/goose.sh`):** `MemoryMax=2G`, `TasksMax=128`, `RuntimeMaxSec=900`, `ProtectSystem=strict` (mounts `/usr` read-only), `ProtectHome=yes` (hides `/root`), and `PrivateNetwork=yes` + `RestrictAddressFamilies=AF_UNIX` during `VERIFY:`.

### 3.2 Mandatory Build & Sandbox Design Consequences
1. **System-Wide Read-Only Toolchain & Vendor Store (`/usr/local/`):** Because `-L2` pods hide `/root` (`ProtectHome=yes`) and disable networking in `VERIFY:` (`PrivateNetwork=yes`), `rustup` and `cargo` MUST install under `RUSTUP_HOME=/usr/local/rustup` and `CARGO_HOME=/usr/local/cargo` (`0755`), with crates vendored once on the host to `/usr/local/share/atools-cargo-vendor`.
2. **Keep `vendor/` and `target/` OUT of `pod_fs.py` `FILES:`:** `engines/libexec/pod_fs.py` copies and SHA-256 hashes every file in `FILES:` during `prepare`, `verify-copy`, and `publish`, and aborts with exit `2` if untracked build files appear inside `$POD_WORKSPACE`. Therefore, `-L2` `FILES:` lists ONLY `rust/Cargo.toml`, `rust/Cargo.lock`, `rust/.cargo/config.toml`, and the target crate `rust/crates/<crate>` (~50–200 KB). `VERIFY:` MUST run with `CARGO_TARGET_DIR="$TMPDIR/target"` (`$POD_TMP`, outside `$POD_WORKSPACE`) and `--offline`.
3. **Low-RAM / Low-Disk Cargo Profile (`[TO BE MEASURED]` Day-1 Gate):** Set `CARGO_BUILD_JOBS=1` (prevents 2x parallel `rustc` OOM inside `MemoryMax=2G`), `debug = 0` in `[profile.dev]` and `[profile.test]` (avoids multi-GB DWARF bloat on an `8.6 GiB` disk), and link dynamically against system `/usr/lib/x86_64-linux-gnu/libsqlite3.so` (`apt-get install -y libsqlite3-dev mold`) rather than recompiling `rusqlite` `bundled` C sources per pod.
4. **Day-1 Empirical Measurement Gate:** Peak RSS (`maxresident` via `/usr/bin/time -v`) and `target/` disk usage are `[TO BE MEASURED]` on Day 1 by running an actual offline `cargo test` inside the `atools-verify-*` systemd unit before launching Wave 1 workers. Hard stop if `VERIFY` RSS exceeds `1.5 GiB` or host disk free drops below `5.0 GiB`.
5. **Hardcoded `/root/atools` Path Guard across Worktrees:** `engines/goose.sh` exports `PYTHONPATH="/root/atools/src"`. Every parity harness and `Makefile` check in `/root/atools-rust` MUST explicitly log `which`/`realpath` of both the Python oracle (`PYTHONPATH=/root/atools-rust/src`) and `<bin>-rs` binary under test so tests never silently execute `/root/atools` code.

---

## 4. Target Cargo Workspace & Justified Crate Allowlist

### 4.1 Workspace Layout (`/root/atools-rust/rust/`)
- `rust/Cargo.toml` — Workspace root (`#[forbid(unsafe_code)]` via `[workspace.lints.rust] unsafe_code = "forbid"`).
- `rust/.cargo/config.toml` — Points `crates-io` to `/usr/local/share/atools-cargo-vendor`, sets `jobs = 1`, and configures `-C link-arg=-fuse-ld=mold`.
- `rust/PORT_MEMORY.md` — Concise (<150 lines) parity lessons file included in worker context.
- `rust/crates/atools-core` — Port of `src/core/` (`config`, `docs`, `duration`, `labels`, `terminal`).
- `rust/crates/asessions` — Binary `asessions` (Wave 1: `src/sessions/`).
- `rust/crates/abench` — Binary `abench` (Wave 2: `src/bench/`).
- `rust/crates/atools-tmux` — Shared internal library breaking the Python `router <-> fleet` circular lazy-import (`pane.py`, `tmux_io.py`).
- `rust/crates/arouter` — Binary `arouter` (Wave 3: `src/router/`).
- `rust/crates/afleet` — Binary `afleet` (Wave 4: `src/fleet/`).

### 4.2 Wave-Scoped Dependency Allowlist (Strict 1-Line Justification)
Agents MAY NOT add crates outside this table without an explicit L1 PRD amendment and host re-vendor:

| Crate | Wave Introduced | Replaces in Python | 1-Line Justification |
| :--- | :---: | :--- | :--- |
| `regex` | W0 (`core`) | `re` | Compiles linear-time ANSI CSI/OSC, duration, and chrome-line regexes in `core/terminal.py` & `duration.py`. |
| `unicode-width` | W0 (`core`) | `unicodedata.east_asian_width` | Provides UAX #11 East-Asian and combining character width lookup to match `_char_display_width` + emoji overrides. |
| `textwrap` | W0 (`core`) | `textwrap.TextWrapper` | Matches `wrap_indent` (`initial_indent`, `subsequent_indent`, `break_on_hyphens=false`) without custom word-wrappers. |
| `clap` (`derive`) | W1 (`asessions`) | `argparse` / `sys.argv` | Standard CLI flag parsing configured to emit deterministic exit code `2` on usage errors. |
| `serde` + `serde_json` | W1 (`asessions`) | `json` | Parses/emits `meta.json`, `transcript.jsonl`, and `arouter-config.json` without hand-rolled string builders. |
| `rusqlite` (`system`) | W1 (`asessions`) | `sqlite3` | Reads/polls Goose `sessions.db` and Cursor SQLite state using host `libsqlite3-dev` (fast link, small `target/`). |
| `tempfile` | W1 (`asessions`) | `tempfile.mkstemp` | Safe atomic temp-file write + persist (`os.replace`) for canonical session metadata. |
| `sha2` | W2 (`abench`) | `hashlib.sha256` | Computes deterministic `sha256_file` suite/manifest digests in `bench/schema.py`. |
| `serde_yaml` (or `serde_yml`) | W2 (`abench`) | YAML suite loader | Parses `suites/*.yaml` (`r12_zero_trust_audit.yaml`, `xc47_nim_toolcall.yaml`). |
| `fs4` | W3 (`arouter`) | `fcntl.flock` | Safe rustix-backed advisory file locks without violating `unsafe_code = "forbid"`. |
| `strsim` | W3 (`arouter`) | `difflib.get_close_matches` | Fuzzy model-name matching in `router/model_resolver.py` (~300 LOC zero-dep crate). |
| `trycmd` (dev-dep) | W0–W4 | Custom diff scripts | Runs golden CLI stdout/stderr/exit-code transcripts via `cargo test` with zero custom harness glue. |

> **HTTP Client Gate (Wave 2 / Wave 4):** Before adding `ureq` for `direct_openai_sse.py` or Telegram/Bark webhooks, Wave 2 L1 will measure whether shelling out to `/usr/bin/curl` (already installed, `8.5.0`) or vendoring `ureq` (`no-default-features` + `tls`/`json`) has lower compile/disk cost inside `-L2` pods.

---

## 5. Binary Cutover Lifecycle & `atools-compliance_audit.sh` Safety

### 5.1 Three-Stage Binary Transition (`<name>-rs` -> `<name>` + `bin/legacy/<name>-py`)
1. **Stage A — Transient Candidate (`bin/<name>-rs`):** Cargo outputs `rust/target/release/<name>`, symlinked or copied to `bin/<name>-rs` inside `/root/atools-rust`. Existing `bin/<name>` continues running Python by default unless `ATOOLS_RUST_<UPPER>=1` is set (`ATOOLS_RUST_ASESSIONS=1`, `ATOOLS_RUST_ABENCH=1`, `ATOOLS_RUST_AROUTER=1`).
2. **Stage B — Default Flip + Legacy Preservation:** After passing 100% of unit, `trycmd` differential, `proof/run_suite_*.sh`, and GPT/Claude adversarial review gates, `bin/<name>` dispatches `exec "$REPO_DIR/rust/target/release/<name>" "$@"` by default, while `ATOOLS_USE_PY=1` delegates to preserved `bin/legacy/<name>-py` (`bin/` stays clean of `-py` clutter in `PATH`).
3. **Stage C — Archive & Sunset:** After 7 days of zero-regression production operation on `MochiClaw`, tag `v0.1.8-py-archive` in git and remove `bin/legacy/<name>-py` and superseded `src/<subsystem>/*.py`.

### 5.2 Hard Invariants from `audit/atools-compliance_audit.sh`
Inspection of `audit/atools-compliance_audit.sh` reveals literal static `grep` checks against installed wrappers (`$SYS_BIN/arouter`, `$SYS_BIN/acheap`, etc.) that a raw ELF binary in `/usr/local/bin/arouter` would FAIL:
- `INST-05`: greps `/usr/local/bin/arouter` for `router\.config resolve`.
- `ADP-FLAG-auto-review` & `ADP-FLAG-trust`: greps `/usr/local/bin/arouter` for `--auto-review` and `--trust`.
- `INST-WRAPD-{acheap,abalanced,asmart}`: greps tier wrappers for `exec .*arouter`.
- `SYNC-01..03`: `diff -q` checks `rules/git-safety.md`, `hooks/pre-commit`, and `.cursor/skills/atools-repair/SKILL.md` against `/root/.cursor/` and `/root/.config/git/hooks/`.

**Rule:** `bin/arouter` and `/usr/local/bin/arouter` MUST remain UTF-8 Bash wrapper scripts preserving those exact compliance anchor strings and `exec`-ing the compiled Rust binary underneath; never overwrite `/usr/local/bin/arouter` directly with a stripped ELF binary.

---

## 6. Differential Verification Architecture (Oracle-First)

Every wave follows a strict 3-tier verification pyramid before any commit is accepted on `wip/rust-migration`:

1. **Tier 1 — Golden Function Vectors (JSON):** A tiny host capture script runs Python `/root/atools-rust/src/<mod>.py` across edge-case inputs (e.g., ANSI sequences, East-Asian/emoji widths 📝, duration strings, malformed JSONL lines) to emit `rust/crates/<crate>/tests/fixtures/*.json`. `cargo test` asserts 100% match.
2. **Tier 2 — `trycmd` Differential CLI Snapshots:** On synthetic session/benchmark fixtures (`ATOOLS_SESSIONS_ROOT=$(mktemp -d)`), capture exact stdout, stderr, and exit code (`0`, `2`, `64`, `73`, `75`) from `ATOOLS_USE_PY=1 bin/<tool>` into `.trycmd` files, then verify `ATOOLS_RUST_<UPPER>=1 bin/<tool>` matches byte-for-byte.
3. **Tier 3 — Unmodified Repo Proof & Audit Gates:** Run existing `proof/run_suite_*.sh` (NEVER edit or `chmod` proof files, enforcing `SKILL-06` and `SKILL-10`) with `ATOOLS_RUST_<UPPER>=1`, followed by `bash audit/atools-compliance_audit.sh --cursor --repo /root/atools-rust`.

<!-- PRD_PART_1_COMPLETE -->

---

## 7. Multi-Model Orchestration & Adversarial Review Topology

Rather than relying on a single vendor model for planning, coding, and sign-off, the migration maps each phase to the lowest-cost capable tier in arouter and enforces cross-vendor adversarial review before any binary cutover:

| Role | Target Model Class | Execution Mode in arouter | Responsibility |
| :--- | :--- | :--- | :--- |
| **L1 Planner & Escalation** | Strong reasoning tier (e.g., Gemini Neon / Carbon) | Host L1 session or interactive review | Splits wave into leaf units (<450 Python LOC), authors golden fixture capture scripts, resolves >=2x failed L2 borrow-checker/lifetime blockers. |
| **Single-Shot Drafter** | Workhorse low-cost tier (e.g., Mistral Large 4 / Grok Auto) | arouter --engine goose cheap --single-shot --instructions <spec> | Generates initial Rust module translation in 1 tool-free turn (up to 4 MB prompt, 0.0 compaction, zero multi-turn context accumulation). |
| **L2 Compile & Parity Worker** | Workhorse low-cost tier (e.g., Mistral Large 4 / Grok Auto) | arouter --engine goose cheap --label port-<mod>-L2 --actions 15 --detach | Iterates inside isolated ephemeral-UID systemd pod until offline cargo clippy + cargo test + trycmd exit 0; stops immediately on green VERIFY. |
| **Adversarial Challenger** | Cross-vendor frontier (Claude / GPT) | Single-shot diff + spec review before Stage B flip | Audits Python-vs-Rust diff for silent semantic drift, error-code mismatches, lock/atomic-write regressions, and compliance-audit hazards. |

### Escalation & Retry Cap Policy
1. Each leaf module gets **1 single-shot draft** + at most **2 L2 pod repair dispatches** (15 actions max per pod, up to 3 concurrent pods across independent files).
2. If the second L2 pod exits non-zero (FAILED_TESTS or HIT_MAX_TURNS in the 5-line digest), L1 escalates to a single **strong tier (Neon/Carbon)** host repair pass rather than looping cheap pods.
3. Every non-obvious parity bug resolved during escalation is appended (3 lines max) to rust/PORT_MEMORY.md.

---

## 8. Minimal Makefile + arouter Workflow (Zero Custom Daemon)

No custom Python/Bash migration daemon is permitted. Orchestration uses /usr/bin/make (/root/atools-rust/rust/Makefile) calling standard Cargo and arouter primitives:

- **make preflight** — Verifies branch is wip/rust-migration, logs realpath of Python oracle (/root/atools-rust/src) and Rust binary (/root/atools-rust/rust/target/release), checks free disk >= 5.0 GiB, and runs offline cargo check.
- **make measure-pod** — Day-1 gate: runs /usr/bin/time -v cargo test --offline inside the exact L2 systemd resource envelope (MemoryMax=2G, PrivateNetwork=yes, CARGO_TARGET_DIR=$TMPDIR/target) and records actual peak RSS (MB) and target directory size (MB) into rust/PORT_MEMORY.md.
- **make golden-<wave>** — Executes Python oracle against deterministic fixtures to refresh tests/fixtures/*.json and *.trycmd snapshots.
- **make verify-<wave>** — Runs cargo clippy --offline -- -D warnings, cargo test --offline, unmodified proof/run_suite_*.sh with ATOOLS_RUST_<UPPER>=1, and audit/atools-compliance_audit.sh --cursor --repo /root/atools-rust.

### Mandatory L2 Pod Prompt Template
Every L2 worker dispatch from /root/atools-rust MUST follow pod_fs.py allowlist rules (no globs, no symlinks, no vendor/ or target/ paths):

    FILES: rust/Cargo.toml, rust/Cargo.lock, rust/.cargo/config.toml, rust/PORT_MEMORY.md, rust/crates/<crate>
    TASK: Fix compiler, clippy, and unit/trycmd parity failures in rust/crates/<crate> to match the frozen Python oracle fixtures without adding dependencies or unsafe blocks.
    VERIFY: env CARGO_HOME=/usr/local/cargo RUSTUP_HOME=/usr/local/rustup CARGO_TARGET_DIR="$TMPDIR/target" CARGO_BUILD_JOBS=1 /usr/local/cargo/bin/cargo test --manifest-path rust/Cargo.toml -p <crate> --offline

---

## 9. Wave-by-Wave Specifications & Acceptance Gates

### Wave 0: Toolchain Bootstrap & atools-core (461 Python LOC)
- **Source Scope:** src/core/config.py, docs.py, duration.py, labels.py, terminal.py.
- **Deliverables:** System-wide Rust install (/usr/local/rustup, /usr/local/cargo), apt packages (mold, libsqlite3-dev), /usr/local/share/atools-cargo-vendor, workspace rust/Cargo.toml, and atools-core library crate.
- **Acceptance Gate:** Day-1 make measure-pod empirical RSS/disk sign-off + 100% unit vector parity on parse_duration, format_two_col_duration, label_depth_level, visible_width (including emoji 0x1F300+ and variation selectors 0xFE00..0xFE0F), clip_visible, split_incomplete_ansi, and SimpleStreamFilter.

### Wave 1: asessions CLI & Storage Engine (6,488 Python LOC)
- **Source Scope:** src/sessions/storage.py (2,033 LOC), reader.py (1,702 LOC), audit.py (808 LOC), explorer.py (741 LOC), history.py (368 LOC), cli.py (316 LOC), resume.py (266 LOC), delete.py (158 LOC), renderers.py (48 LOC).
- **Critical Contracts:** engines/goose.sh invokes python3 -m sessions.storage subcommands (init-session, record-exit, poll-l1-native-id, verify-native-bound, record-binding-incomplete, resolve-pod-sid, publish-l2). Stage A ports bin/asessions (asessions-rs) first while preserving sessions/storage.py for internal python3 -m callers until Wave 3.
- **Acceptance Gate:** trycmd byte-parity on --list, --label, --audit (including 📝 Plan milestone headings from 7fdebee), --delete, and AmbiguousSessionError exit codes + green test/sessions/test_live_cursor_transcript.py + adversarial Claude/GPT diff sign-off.

### Wave 2: abench Standalone Runner (2,588 Python LOC)
- **Source Scope:** src/bench/schema.py, validators.py, indexer.py, probe.py, runner.py, notify.py, cli.py, and adapters/ (arouter_goose, cursor_cli, direct_openai_sse, litellm_adapter).
- **Design Gate:** Evaluate /usr/bin/curl -sS -N subprocess streaming vs vendored ureq for direct_openai_sse.py against measured pod compile time and disk delta. Preserve Python importlib.util custom validator fallback via thin python3 -c JSON bridge when external .py validator paths are configured.
- **Acceptance Gate:** Dry-run & smoke parity on suites/rehearsal_r46_smoke.yaml and suites/xc47_nim_toolcall.yaml + test/bench parity.

### Wave 3: atools-tmux + arouter (6,368 Python LOC)
- **Source Scope:** Extract router/engines/pane.py (1,184 LOC) and tmux_io.py (514 LOC) into atools-tmux (eliminating fleet/engines/* lazy-import shims), then port config.py, discovery.py, model_resolver.py, empty_turn_guard.py, hooks.py, menu.py, process.py (2,369 LOC), and cli.py (739 LOC).
- **Critical Contracts:** Preserve bin/arouter UTF-8 Bash wrapper anchors (--auto-review, --trust, router.config resolve, deleted-CWD exit 2 guard). Match deterministic exit codes (0, 2, 73 duplicate label, 75 pod semaphore full).
- **Acceptance Gate:** Unmodified proof/run_suite_exit_code.sh (E1..E10 in isolated TMUX_TMPDIR), proof/run_suite_session_persistence.sh, proof/run_suite_engines.sh, and audit/atools-compliance_audit.sh --cursor.

### Wave 4: afleet Daemon & Telegram Transports (14,043 Python LOC)
- **Source Scope:** src/fleet/ (cards.py, formatting.py, timeouts.py, state.py, debrief.py, supervisor.py, daemon.py, notify.py, notifiers/, core/contracts.py, reconciler.py, watcher.py, commands.py, and transports/telegram/*).
- **Critical Contracts:** Advisory file locks (fs4) on topic_store.py, topics.py, and wiretap.py MUST preserve lock-file paths and non-blocking semantics; pacer Pivot/max-turns milestone normalization (78ee726, 76b123e) verified against captured Telegram wiretap fixtures.
- **Acceptance Gate:** Full test/fleet + test/rehearsals behavioral replay against mock Telegram HTTP server + 48h shadow/canary soak before Stage B promotion.

### Wave 5 (Deferred Post-Freeze): actl (~2,315+ Python LOC)
- **Entry Criterion:** Explicit owner sign-off that actl Stage 2/3 Python design and proof/run_suite_actl_s0..s2.sh are frozen.
- **Acceptance Gate:** Byte-exact fixtures/golden/vectors/hashing.json SHA-256 parity + 100% green run_suite_actl_s0.sh, s1.sh, and s2.sh.

---

## 10. Known Python-to-Rust Semantic Traps in atools

1. **Custom Terminal Display Width (core/terminal.py):** _char_display_width forces ord(ch) >= 0x1F300 to width 2 and 0x200B..0x200D, 0xFEFF, 0xFE00..0xFE0F to width 0. Standard unicode_width::UnicodeWidthChar::width differs on several astral emojis; atools-core MUST replicate the exact codepoint guards before falling back to unicode-width.
2. **ANSI-Preserving Truncation (clip_visible):** clip_visible keeps intermediate CSI/OSC sequences while counting visible columns and appends \x1b[0m only when USE_COLOR is active and reset is not already in the last 8 chars.
3. **Malformed UTF-8 & Truncated JSONL Lines (sessions/reader.py):** Python open(..., errors="replace") tolerates non-UTF-8 bytes in raw agent console logs; Rust readers MUST use String::from_utf8_lossy (never .unwrap() on BufRead::lines()).
4. **SQLite Busy/Lock Handling (sessions/storage.py & reader.py):** Goose writes concurrently to sessions.db; Rust rusqlite::Connection MUST set busy_timeout and read-only flags where appropriate to avoid SQLITE_BUSY regressions.
5. **Subprocess & Environment Hygiene (engines/goose.sh callers):** goose.sh invokes python3 -m sessions.storage ... and python3 -c "from router.engines.pane import ...". Do NOT delete those Python modules in Stage B until engines/goose.sh is explicitly updated in Stage C.

---

## 11. Resource, Telemetry & Cost Framework ([TO BE MEASURED])

All build resource figures and LLM token budgets below are initial engineering estimates [TO BE MEASURED] against Day-1 (make measure-pod) and Wave-1 (asessions telemetry) actuals before scaling to Waves 2–4:

| Metric | Planning Estimate ([TO BE MEASURED]) | Hard Safety Ceiling (Stop Gate) | Measurement Source |
| :--- | :--- | :--- | :--- |
| Host Toolchain + Vendor Size | ~350 – 550 MB in /usr/local/ | <= 1.0 GiB (keep >= 6.5 GiB free on /) | du -sh /usr/local/rustup /usr/local/cargo /usr/local/share/atools-cargo-vendor |
| Workspace target/ (debug=0) | ~300 – 800 MB | <= 1.5 GiB (clean between waves if needed) | du -sh /root/atools-rust/rust/target |
| L2 VERIFY Peak RSS | ~600 – 1,200 MB (jobs=1, mold) | <= 1,600 MB (systemd kills at MemoryMax=2G) | /usr/bin/time -v inside make measure-pod |
| Waves 0–4 Inference Cost | ~$10 – $22 (tiered single-shot + L2 + reviews) | <= $35 total across Waves 0–4 | asessions --audit / provider billing logs |
| Waves 0–4 Wall-Clock | ~3.5 – 5.0 hours active execution | N/A (resumable per wave) | arouter canonical meta.json durations |

---

## 12. Day-1 Bootstrap & Execution Checklist

1. **Approve PRD & Baseline (WI-RUST-1):** Confirm /root/atools-rust on wip/rust-migration pinned at 46cc839 passes GPT/Claude adversarial PRD review.
2. **Host Toolchain & Apt Bootstrap (WI-RUST-2, detached abash):** Install mold and libsqlite3-dev via apt-get, install stable minimal rustup profile into /usr/local/{rustup,cargo}, scaffold rust/Cargo.toml (Wave 0 deps only: regex, unicode-width, textwrap, trycmd), and vendor to /usr/local/share/atools-cargo-vendor.
3. **Run Day-1 Measurement Gate (make measure-pod):** Record real offline compile time, peak RSS, and target/ size inside a MemoryMax=2G, PrivateNetwork=yes transient systemd unit; update Section 11 table with measured actuals.
4. **Execute Wave 0 (atools-core, WI-RUST-3):** Capture Python src/core golden JSON vectors, dispatch single-shot + L2 pod port, verify 100% parity, and commit.
5. **Proceed to Wave 1 (asessions, WI-RUST-4+):** Capture asessions CLI .trycmd snapshots on synthetic fixtures, port leaf-to-CLI modules via tiered workers, run adversarial Claude/GPT diff review, and expose bin/asessions-rs.

<!-- PRD_PART_2_COMPLETE -->
