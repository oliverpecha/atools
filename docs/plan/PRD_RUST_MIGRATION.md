# PRD: Autonomous Python-to-Rust Migration for atools (WI-RUST-1)

- **Status:** v1.2 (Consolidated Adversarial Review Amendments — Uncommitted Review Draft)
- **Date:** 2026-12-02
- **Target Worktree & Branch:** /root/atools-rust on wip/rust-migration
- **Pinned Parity Baseline Commit:** 46cc839 (wip/arouter_v2: feat(bench): support headless multi-turn agentic suites and xc47 NIM manifest (WI-TOOLS-160))
- **Live Reference Checkout:** /root/atools (remains untouched on wip/arouter_v2 as the stable Python oracle)

---

## 1. Executive Summary, Scope & Non-Goals

### 1.1 Objective
Migrate the stable Python CLI and daemon subsystems of atools (core, sessions, bench, router, fleet — ~29,948 Python LOC) to a single pure-Rust Cargo workspace (rust/). Use differential CLI + state testing against the pinned 46cc839 Python implementation and arouter multi-tier orchestration (strong planners + single-concurrency L2/single-shot workers + cross-vendor adversarial review) without disrupting live MochiClaw operations.

### 1.2 Explicit Non-Goals & Deferrals
- **Defer actl (~2,315 LOC) until spec freeze:** actl is under active Stage 2/3 design and proof development; porting before freeze wastes tokens. Scheduled as Wave 5 post-freeze only.
- **No PyO3 / maturin hybrid FFI:** atools has no pyproject.toml/setup.py and communicates across CLI, filesystem, SQLite, and tmux seams.
- **No AST transpilers (paiml/depyler dropped):** Unsuitable for CLI/SQLite/tmux glue and wastes disk/compile budget. Port leaf-by-leaf against the Python oracle.
- **Preserve src/bash/abash.sh and tools/mutate.py:** abash is the host execution bridge; tools/mutate.py mutates Python ast.
- **Zero edits to proof/ or audit/ during migration (SKILL-06 / SKILL-10):** audit/atools-compliance_audit.sh:310 and proof/run_suite_*.sh remain strictly read-only.

### 1.3 Rejected Scope Creep (Anti-Reinvention Guardrails)
To prevent LLM/reviewer over-engineering, the following items are **explicitly rejected**:
- **No bespoke pod_fs.py regression test matrix:** One Wave 0 make measure-pod smoke run validates the pod workflow.
- **No custom 7-day soak telemetry daemon or migration state-machine:** Existing canonical meta.json records and abash logs already provide run evidence.
- **No permanent 3rd 46cc839 oracle worktree:** Retain /root/atools and tag v0.1.8-py-archive before Stage C (checkout via git worktree add on demand).
- **No multi-pod file-locking infrastructure:** Moot because Rust pod concurrency is hard-capped to 1 (ATOOLS_MAX_CONCURRENT_PODS=1).
- **No exhaustive Python/Rust SQLite WAL concurrency matrix:** Use rusqlite busy_timeout(5000ms) + a single isolated Stage B contention smoke check.
- **No per-module speculative Python trivia paperwork** (banker rounding, vertical-tab \x0b/\u2028, NaN edge matrices): Keep a <=10-line cheat sheet in rust/PORT_MEMORY.md and test against real atools fixtures.
- **No lockstep edits to audit/atools-compliance_audit.sh during Waves 0-4:** Violates SKILL-06; any INST-05 auditor update happens in a dedicated human-reviewed Stage C PR.

---

## 2. External References, Provenance & Non-Reinvention Rules

| Reference / Tool | Status | Role in Migration |
| :--- | :--- | :--- |
| **trycmd (snapbox)** | [VERIFIED] | Cargo-team CLI snapshot harness testing stdout, stderr, and exit codes via cargo test. |
| **proof/run_suite_*.sh** | [VERIFIED] | Unmodified repo black-box suites (session_persistence, exit_code, engines, commit_msg). |
| **Differential CLI + State Shadowing** | [ADAPTED] | Adapted from service shadowing (Anthropic Nov 2026 summary, secondary-source verified): diff stdout, stderr, exit code, and filesystem/SQLite mutations on isolated fixtures. |
| **jlevy/rust-porting-playbook** | [ADAPTED] | Small (~38-star) prompt guide used strictly as 1-page reading (bottom-up DAG, freeze I/O before edits), never as an installed dependency. |
| **rust/PORT_MEMORY.md** | [LOCAL-CONVENTION] | Repo-local <=150-line lessons file maintained exclusively by host L1 (never edited by L2 pods). |
| **apt mold + pkg-config** | [VERIFIED] | Installed strictly via apt-get install mold pkg-config libsqlite3-dev (never source-built). |

---

## 3. MochiClaw Hardware, Cumulative Disk Math & L2 Sandbox Architecture

### 3.1 Verified Host & engines/goose.sh Baseline (2026-12-02 Probes)
- **Compute & Memory:** 2 vCPU x86_64 (Linux 6.8.0-107), 3.7 GiB RAM (~2.2 GiB available), 2.0 GiB swap (100% allocated, 0% swap slack).
- **Filesystem:** Single /dev/sda1 ext4 partition (38 GiB total, **8.6 GiB free**, 1.65M free inodes). Verified via df -T that /, /tmp, and /var/lib/atools all reside on /dev/sda1 ext4 (not tmpfs).
- **L2 Pod Service Props (engines/goose.sh:896-966):** MemoryMax=2G, TasksMax=128, RuntimeMaxSec=900, ProtectSystem=strict (/usr read-only), ProtectHome=yes (/root inaccessible), and PrivateNetwork=yes + RestrictAddressFamilies=AF_UNIX in run_verify_service (goose.sh:961).
- **Pod Writable Scratch ($POD_TMP):** engines/goose.sh:11,603 sets POD_TMP="/var/lib/atools/pods/<label>/runtime/tmp" (disk-backed ext4), mounts it writable via ReadWritePaths (goose.sh:910), and injects --setenv="TMPDIR=${POD_TMP}" into both Runner (goose.sh:946) and Verify (goose.sh:964) units. However, goose.sh:939-966 strips unforwarded host env vars (like host CARGO_TARGET_DIR).

### 3.2 Mandatory Sandbox & Build Rules (P0 Fixes 1-5 & 8)
1. **Hard-Cap Concurrency to 1 (ATOOLS_MAX_CONCURRENT_PODS=1):** All Makefile / L1 dispatches export ATOOLS_MAX_CONCURRENT_PODS=1, enforced by the existing semaphore/flock gate at engines/goose.sh:113-115,583-584 (returns exit 75 if 1 pod is active). Prevents 2-3 pods from exceeding 2.2 GiB free RAM.
2. **Direct Toolchain Binary + Writable Pod CARGO_HOME:** Install Rust under /usr/local/rustup and /usr/local/cargo (--profile minimal --component clippy) and vendor crates to /usr/local/share/atools-cargo-vendor with chmod -R a+rX. Because ProtectSystem=strict makes /usr/local read-only (breaking Cargo .package-cache flock and rustup shims), invoke the resolved toolchain binary directly (/usr/local/rustup/toolchains/<stable-x86_64>/bin/cargo) with pinned RUSTUP_TOOLCHAIN and writable CARGO_HOME="$TMPDIR/cargo-home".
3. **Pod-Wide CARGO_TARGET_DIR Isolation (rust/bin/pod-cargo):** Because pod_fs.py:267,346 aborts with exit 2 if an agent turn writes rust/target inside $POD_WORKSPACE, and goose.sh:946 only forwards TMPDIR (not CARGO_*), provide a committed 6-line wrapper script rust/bin/pod-cargo (used by both TASK instructions and VERIFY:) that asserts [[ -n "${TMPDIR:-}" && "$TMPDIR" != "$PWD"* ]], exports CARGO_HOME="$TMPDIR/cargo-home", CARGO_TARGET_DIR="$TMPDIR/target", CARGO_NET_OFFLINE=true, cd-s into the rust/ directory, and execs the real toolchain cargo with --frozen. Single-quote $TMPDIR in host dispatch strings so the host shell never expands it prematurely.
4. **CWD Config Discovery + Frozen Lockfile:** Always cd rust before invoking cargo (Cargo discovers rust/.cargo/config.toml by walking upward from CWD, NOT from --manifest-path) and always pass --frozen (--offline --locked).
5. **Full Workspace Allowlist (FILES: rust):** Pass FILES: rust to pod_fs.py so all [workspace] member manifests and path dependencies (atools-core, atools-tmux) load cleanly under cargo metadata --frozen. Host Makefile sets CARGO_TARGET_DIR=/var/tmp/atools-rust-target (outside /root/atools-rust/rust/), and make preflight fails immediately if /root/atools-rust/rust/target or /root/atools-rust/rust/vendor exists.
6. **TasksMax=128 & Low-RAM Profile:** Configure CARGO_BUILD_JOBS=1, debug = 0 in [profile.dev]/[profile.test], codegen-units = 2, CARGO_INCREMENTAL=0, mold thread cap (-C link-arg=-Wl,--thread-count=2), and cargo test -- --test-threads=2 so LLVM/linker/test threads stay well below TasksMax=128.

### 3.3 Reconciled Cumulative Disk Budget (8.6 GiB Baseline on /dev/sda1)
- **Read-only Toolchain + Versioned Vendor (/usr/local/):** <= 0.8 GiB
- **Host Build Cache (/var/tmp/atools-rust-target, debug=0 + release):** <= 1.2 GiB
- **Active Single-Pod Scratch ($POD_TMP/target + cargo-home, concurrency=1):** <= 0.8 GiB (reclaimed on pod cleanup)
- **Installed Release Binaries (/usr/local/libexec/atools/):** <= 0.1 GiB
- **Maximum Cumulative Migration Footprint:** **<= 2.9 GiB** -> leaves **>= 5.7 GiB free** at peak, comfortably above a single **5.0 GiB hard stop-gate** enforced by make preflight.

---

## 4. Target Cargo Workspace & Wave-Gated Dependency Policy

### 4.1 Workspace Layout (/root/atools-rust/rust/)
- rust/Cargo.toml — Workspace root ([workspace.lints.rust] unsafe_code = "forbid", [profile.dev] debug = 0, [profile.release] lto = false, panic = "abort").
- rust/.cargo/config.toml — Vendored source replacement (/usr/local/share/atools-cargo-vendor), build.jobs = 1, and mold linker flags.
- rust/bin/pod-cargo — Wrapper setting pod-local CARGO_HOME/CARGO_TARGET_DIR from TMPDIR and enforcing cd rust + --frozen.
- rust/PORT_MEMORY.md — Concise (<=150 lines) lessons + <=10-line Python/Rust trap cheat-sheet (L1-edited only).
- Crates: atools-core (W0), asessions (W1), abench (W2), atools-tmux + arouter (W3), afleet (W4), actl (W5 post-freeze).

### 4.2 Baseline Crates (Waves 0-2) vs Pre-Approved Wave-Gated Candidates
Only host L1 may edit Cargo.toml / Cargo.lock. Vendor updates write to a new versioned directory (/usr/local/share/atools-cargo-vendor-wN, chmod -R a+rX) and swap atomically when no pod is active.

| Crate | Wave | Replaces in Python | 1-Line Justification |
| :--- | :---: | :--- | :--- |
| regex | W0 | re | Linear-time ANSI CSI/OSC, duration, and chrome-line regexes (audit patterns for lookaround absence). |
| unicode-width | W0 | unicodedata | UAX #11 East-Asian/combining width table paired with custom char_display_width astral emoji guards. |
| textwrap | W0 | textwrap.TextWrapper | Greedy word-wrapping configured explicitly with WrapAlgorithm::FirstFit to match Python TextWrapper. |
| clap (derive) | W1 | argparse | CLI parsing with trailing_var_arg / allow_hyphen_values where needed and deterministic exit code 2. |
| serde + serde_json | W1 | json | JSON/JSONL parsing (enable preserve_order feature where insertion-order parity matters). |
| rusqlite | W1 | sqlite3 | Default dynamic linking against apt libsqlite3-dev via pkg-config (no bundled feature, busy_timeout=5000ms). |
| tempfile | W1 | tempfile.mkstemp | Atomic NamedTempFile::new_in(dest_dir) + explicit chmod + parent dir fsync (avoids cross-dir EXDEV). |
| sha2 | W2 | hashlib.sha256 | File and manifest SHA-256 digests in src/bench/schema.py:78-83. |
| serde-saphyr (or saphyr) | W2 | yaml.safe_load | Active pure-Rust YAML parser replacing PyYAML in src/bench/schema.py:158 (both serde_yaml & serde_yml dropped). |
| trycmd (dev-dep) | W0+ | Custom diff glue | Runs golden CLI transcripts via CARGO_BIN_EXE inside cargo test. |

Pre-Approved Wave-Gated Candidates (Do NOT vendor on Day 1; pull in atomically only when a wave module requires them under unsafe_code = "forbid"):
- Time/ISO-8601: chrono or jiff (W1/W3 timestamps).
- POSIX Signals, Process Groups, Poll & Locks: rustix or nix + fs4 + ctrlc (W3/W4 process.py, flock, setsid/killpg, TIOCGWINSZ).
- Shell/FS/IDs: shlex, walkdir, uuid, terminal_size (W1/W3).
- HTTP/SSE/Webhooks (W2/W4): Measure /usr/bin/curl subprocess vs minimal ureq compile/RAM cost in make measure-pod before adding TLS crates.
- Explicitly Dropped: paiml/depyler, serde_yaml, serde_yml, and strsim (port Python difflib.SequenceMatcher / get_close_matches ~40-LOC Ratcliff/Obershelp + autojunk directly in W3 model_resolver).

---

## 5. Binary Installation, Wrappers & Compliance Audit Preservation

### 5.1 Atomic Install to /usr/local/libexec/atools/ (P0 Fixes 7 & 10)
- **Never exec from /root/<repo>/target/release:** /root is hidden by ProtectHome=yes in L2 pods and vulnerable to cargo clean. Host release builds (CARGO_BUILD_JOBS=1, MemoryMax=2G) install binaries atomically via install -m 0755 <built-bin> /usr/local/libexec/atools/<name>.tmp.$$ && mv -f /usr/local/libexec/atools/<name>.tmp.$$ /usr/local/libexec/atools/<name> (avoids ETXTBSY on running binaries).
- **Stage A (Candidate):** Expose bin/<name>-rs wrapper/copy for test harnesses. bin/<name> runs Python by default; setting ATOOLS_RUST_<NAME>=1 dispatches /usr/local/libexec/atools/<name>. Precedence rule: ATOOLS_USE_PY=1 strictly overrides ATOOLS_RUST_<NAME>=1 for instant emergency rollback, and engines/goose.sh scrubs both override vars before spawning child sessions so mixed-mode state never leaks.
- **Stage B (Production Default Flip):** bin/<name> (and promoted /usr/local/bin/<name> via install.sh / atomic mv) checks [[ "${ATOOLS_USE_PY:-0}" != "1" && -x /usr/local/libexec/atools/<name> ]] and execs the Rust binary, falling back cleanly to preserved bin/legacy/<name>-py if missing.
- **Stage C (Archive & Python Removal):** Tag v0.1.8-py-archive in git. Deletion of src/<pkg>/*.py and bin/legacy/<name>-py is blocked until all Stage C gates (§9.6) pass.

### 5.2 audit/atools-compliance_audit.sh Invariants (Verified Lines 177-331)
- **Staging-Dir Audit Gate:** audit/atools-compliance_audit.sh:177-180 honors ATOOLS_AUDIT_HOME, ATOOLS_SYS_BIN, and ATOOLS_USER_BIN. Before promoting any wrapper to live /usr/local/bin, make verify-wave3 populates a staging sys-bin/user-bin directory, verifies readlink -f and SHA-256 of candidate wrappers + /usr/local/libexec/atools/arouter, and runs ATOOLS_SYS_BIN="$STAGE_SYS" ATOOLS_USER_BIN="$STAGE_USR" bash audit/atools-compliance_audit.sh --cursor --repo /root/atools-rust.
- **Static & Dynamic Wrapper Parity:** /usr/local/bin/arouter and bin/arouter remain UTF-8 Bash scripts preserving deleted-CWD exit-2 check (before exec), --auto-review, --trust (ADP-FLAG-*, line 258), tier delegation (INST-WRAPD-*, line 245), and router.config resolve (INST-05, line 242). Migrating INST-05 off Python to Rust arouter config resolve (and updating line 242 of the auditor) is deferred to a dedicated human-reviewed Stage C PR.
- **Governance Sync Rule (SYNC-01..03, lines 323-329):** Before running make verify-* in /root/atools-rust, cherry-pick or sync any live updates to rules/git-safety.md, hooks/pre-commit, and .cursor/skills/atools-repair/SKILL.md so SYNC-01..03 never fail on cross-worktree drift.

---

## 6. Differential Verification & Anti-Cheat Guards

1. **Tier 1 — Golden Function Vectors:** Python oracle scripts (executed with env -u PYTHONPATH PYTHONPATH=/root/atools-rust/src and hard realpath assertions failing on /root/atools leakage) generate tests/fixtures/<fn>.json inside the target crate.
2. **Tier 2 — trycmd + Side-Effect Diffs:** Pre-captured .trycmd snapshots run against CARGO_BIN_EXE_<bin> (reachable inside ProtectHome=yes pods). For mutating commands (sessions.storage subcommands, --delete, arouter session init), host verification diffs post-run directory trees, file modes, exit.code/meta.json contents, and SQLite rows—not just stdout/stderr.
3. **Tier 3 — Unmodified Repo Proof Suites + Staging Compliance Audit:** Run proof/run_suite_*.sh on the host against candidate binaries.
4. **Host Post-Publish Anti-Cheat Gate:** After every L2 pod publish, the host Makefile runs git diff --quiet -- rust/Cargo.toml rust/Cargo.lock rust/.cargo/config.toml "rust/crates/*/tests/fixtures/**" (rejecting unauthorized worker edits to lints/dependencies/goldens) and asserts cargo test executed >= 1 non-ignored test + >= 1 trycmd case.

---

## 7. Multi-Model Orchestration & Adversarial Review Topology

| Role | Target Model Class | Execution Mode in arouter | Responsibility |
| :--- | :--- | :--- | :--- |
| L1 Planner & Escalation | Strong tier (Gemini Neon / Carbon) | Host L1 session | Authors golden fixtures, manages Cargo.toml/vendor/PORT_MEMORY.md, resolves >=2x failed L2 escalations. |
| Single-Shot Drafter | Low-cost workhorse (Mistral L4 / Grok Auto) | arouter --engine goose cheap --single-shot --instructions <prompt> | 1-turn tool-free initial Rust draft (up to 4 MB prompt, 0.0 compaction). |
| L2 Compile & Parity Pod | Low-cost workhorse (Mistral L4 / Grok Auto) | ATOOLS_MAX_CONCURRENT_PODS=1 arouter --engine goose cheap --label port-<crate>-L2 --actions 15 --detach | Iterates in single isolated pod using rust/bin/pod-cargo until clippy + cargo test --frozen pass. |
| Adversarial Challenger | Cross-vendor frontier (Claude / GPT) | Single-shot diff review before Stage B flip | Audits Python-vs-Rust diff, side-effect parity, and wrapper safety before default cutover. |

---

## 8. Minimal Makefile + Pod Dispatch Contract

- make preflight — Asserts branch == wip/rust-migration, free disk >= 5.0 GiB, ! -e rust/target, ! -e rust/vendor, SYNC-01..03 alignment, Python oracle realpath == /root/atools-rust/src, and cargo metadata --frozen.
- make measure-pod (Day-1 Gate) — Runs a cold offline build + clippy + test of a representative Wave-1 crate graph (clap + serde_json + rusqlite + trycmd) inside a transient systemd unit matching L2 limits (MemoryMax=2G, TasksMax=128, PrivateNetwork=yes), reading unit cgroup memory.peak and memory.events (oom_kill == 0). Hard gates: memory.peak <= 1,536 MiB (1.5 GiB) and cold elapsed wall-clock <= 540s (60% of RuntimeMaxSec=900).
- Mandatory L2 Pod Dispatch Template (Single-Quoted on Host):

    FILES: rust
    TASK: Implement parity for rust/crates/<crate> using ./rust/bin/pod-cargo test -p <crate>. Do not edit Cargo.toml, Cargo.lock, .cargo/config.toml, or tests/fixtures/.
    VERIFY: ./rust/bin/pod-cargo clippy -p <crate> --all-targets -- -D warnings && ./rust/bin/pod-cargo test -p <crate> -- --test-threads=2

---

## 9. Wave Specifications, Internal Goose Callers & Stage C Gate

### 9.1 Wave 0: Toolchain Bootstrap & atools-core (461 LOC)
- Install apt packages (mold, pkg-config, libsqlite3-dev), /usr/local/{rustup,cargo} (minimal + clippy), vendor Wave 0-1 crates, pass make measure-pod cgroup gate, and port src/core/{config,docs,duration,labels,terminal}.py.

### 9.2 Wave 1: asessions CLI + All 7 Internal sessions.storage Subcommands (6,488 LOC)
- Port user CLI flags (--list, --label, --audit, --delete, resume, explorer) AND freeze/port all 7 internal CLI subcommands called by engines/goose.sh:310-1142 (init-session, record-exit, poll-l1-native-id, verify-native-bound, record-binding-incomplete, resolve-pod-sid, publish-l2) as asessions internal-storage <subcmd> with full side-effect differential tests.

### 9.3 Wave 2: abench Standalone Runner (2,588 LOC)
- Port src/bench/* using serde-saphyr/saphyr to match load_manifest YAML/JSON loading (src/bench/schema.py:152-164). Document that custom_python_hook (schema.py:29,127) invokes host /usr/bin/python3 intentionally and therefore /usr/bin/python3 remains a host runtime dependency even after Stage C.

### 9.4 Wave 3: atools-tmux + arouter + goose.sh Caller Cutover (6,368 LOC)
- Extract pane.py and tmux_io.py into atools-tmux and expose CLI subcommands for goose_initial_prompt_ready and goose_tui_idle_composer (replacing engines/goose.sh:447,452 python3 -c calls).
- Port src/router/* (including inline Ratcliff/Obershelp SequenceMatcher in model_resolver). Fix hardcoded PYTHONPATH="/root/atools/src" in engines/goose.sh:15 to derive repo-relative path during Stage A/B, then switch engines/goose.sh callers to /usr/local/libexec/atools/{asessions,arouter} with ATOOLS_USE_PY=1 fallback.
- Gate on proof/run_suite_exit_code.sh, proof/run_suite_session_persistence.sh, proof/run_suite_engines.sh, and staging ATOOLS_SYS_BIN compliance audit.

### 9.5 Wave 4: afleet Daemon & Split Network Verification (14,043 LOC)
- Port src/fleet/*. Unit/compile VERIFY runs in standard L2 PrivateNetwork=yes + AF_UNIX; mock Telegram HTTP replay runs either over AF_UNIX domain sockets inside the pod or via a host-level loopback integration target (make verify-wave4-net) after measuring TLS crate build memory in make measure-pod.

### 9.6 Single Unified Retention & Stage C Deletion Rule (Resolves W1 vs §10.5)
Python files in src/{core,sessions,bench,router,fleet} are retained untouched throughout Stages A and B across Waves 0-4. Before any .py module or bin/legacy/<name>-py is deleted in Stage C:
1. Tag v0.1.8-py-archive and verify zero uncommitted drift against wip/arouter_v2 (git diff 46cc839..wip/arouter_v2 -- src/).
2. Repo-wide grep -rnE "python3?[[:space:]]+-[mc]" engines/ bin/ hooks/ proof/ audit/ .cursor/ + /etc/systemd/system/ + deferred src/actl/ import scan MUST show zero references to the modules slated for removal (except documented abench external hooks and actl-internal modules).
3. Run full live Goose L1 + L2 + single-shot integration tests with PYTHONPATH=/nonexistent (proving zero hidden Python fallback imports).

---

## 10. Core Runtime Traps Cheat-Sheet (Seeded into rust/PORT_MEMORY.md)

1. BrokenPipe / SIGPIPE on Stable Rust: Never use panicking println! on piped CLI output (asessions --list | head); write via explicit io::stdout().lock() helper exiting 0 on ErrorKind::BrokenPipe.
2. Exit Codes & Signals: Configure panic = "abort" / top-level error boundary so unhandled errors never exit 101; map signal-terminated child processes (ExitStatusExt::signal) identically to Python subprocess / record-exit conventions; parse CLI args via args_os.
3. Display Width & Text Wrapping: Replicate core/terminal.py astral emoji (>= 0x1F300 -> width 2) and zero-width variation selector guards before unicode-width, and pin textwrap::WrapAlgorithm::FirstFit.
4. JSON & SQLite Fidelity: Preserve key order (serde_json preserve_order) where Python dicts serialize sequentially; open SQLite with busy_timeout(5000ms) and handle SQLite dynamic column affinity explicitly.
5. Atomic Writes: Always create NamedTempFile::new_in(target_parent_dir), set explicit Permissions::from_mode, sync_all(), persist(), and fsync parent dir.

---

## 11. Resource, Build-Time & Cost Gates ([TO BE MEASURED])

| Metric | Planning Estimate ([TO BE MEASURED]) | Hard Stop Gate | Authoritative Sensor |
| :--- | :--- | :--- | :--- |
| Cumulative Disk Used | ~1.5 – 2.9 GiB peak (concurrency=1) | Free / disk >= 5.0 GiB (df -BG /) | make preflight (du -sh + df) |
| Pod Unit Peak Memory | ~700 – 1,350 MiB (jobs=1, codegen-units=2) | memory.peak <= 1,536 MiB & oom_kill == 0 | systemd unit cgroup v2 memory.peak / memory.events |
| Cold Pod Build + Test Time | ~120 – 360s (W1 dep graph) | Elapsed <= 540s (60% of 900s cap) | make measure-pod wall-clock timer |
| Waves 0–4 Inference Spend | ~$12 – $25 (single-pod serial L2 + single-shot) | <= $35 cumulative | asessions --audit + provider logs |

---

## 12. Day-1 Bootstrap Sequence (Post-v1.2 Sign-Off)

1. Commit approved PRD v1.2 on wip/rust-migration (WI-RUST-1).
2. Run detached abash bootstrap (WI-RUST-2): apt-get install -y mold pkg-config libsqlite3-dev, install /usr/local/{rustup,cargo} (minimal + clippy, chmod -R a+rX), scaffold rust/ workspace + rust/bin/pod-cargo, vendor Wave 0–1 crates to /usr/local/share/atools-cargo-vendor, and run make measure-pod to record real cgroup memory.peak, cold build seconds, and disk usage.
3. Execute Wave 0 (atools-core, WI-RUST-3) -> Wave 1 (asessions + 7 storage subcommands, WI-RUST-4).

