CONVERGENCE_3TRACK-Rust_port-actl_v2-test_suite-RULING.md

• Canonical Artifact: CONVERGENCE_3TRACK-Rust_port-actl_v2-test_suite-RULING.md
• Ruling Status: APPROVED WITH MANDATORY AMENDMENTS (Authoritative 3-Track Convergence Specification)
• Effective Date (UTC): 2026-12-23T18:01:00Z
• Host & Verified Baseline: MochiClaw (2 vCPUs, 3,819 MB RAM, 2,047 MB swap) | /root/atools (main @ a8a2a7d8441797142b71827e5b7978e97f5206c2) | /root/atools-rust (wip/rust-migration @ fea75845471c90290f25aee857cc8db8e1e9a5c6, certified STAGE B: GO)
• Review Quorum Consolidated: Review A ([20261223T1711Z_convergence_3track_board_review_Sol.md]), Review B ([20261223T1711Z_convergence_3track_board_review_Sonnet.md]), Live-Host Probe Reviewer ✿ ([source: 3, 4]), and Final Owner Addendum (2026-12-23)
• Strict Priority Weighting: 1. ACTL_v2-* (Control-Graph Stages 3–5) > 2. RUST-* (Stage B Default-Rust Cutover & Stage C Sunset) > 3. TSUITE-* (4-Lane Boundary Architecture)

1. Governing Mandate & Standing Naming Conventions


1.1 Solo-Founder Pragmatism & Anti-Bloat Mandate

All execution waves, reviews, and amendments under this ruling are governed strictly by the Owner's Operational Mandate:
• Optimize for validated product progress per token and wall-clock hour — never for architectural symmetry, language purity, or speculative scale.
• Disposable-VPS Redline Parallelism: Treat MochiClaw hardware as disposable and run waves at full throttle. Protect control daemons (abash-worker.service OOMScoreAdjust=-900, qctl.service OOMScoreAdjust=-800, OOMPolicy=continue) and bound heavy compiler phases inside transient systemd-run memory scopes so worker OOMs self-heal cleanly without concurrency-downgrade state machines.
• Match Language to Layer Stability ("No rustc Over Wet Clay"): Keep actl 100% in Python (fluid orchestration layer, immediately dispatchable via qctl multi-slot waves) and keep the Execution Plane in Rust (arouter, asessions, afleet, abench, atools-tmux), communicating strictly across process/CLI and JSON file boundaries.
• Zero Dual-Track Parity Loops or Process Ceremony: Two tiers only (Owner -> Worker Wave). Raw SHA-bound command receipts are the sole merge evidence (D-59, L11), with formal signoff files written strictly at ACTL_v2-S3-C, ACTL_v2-S4-E1b (PB-4), and ACTL_v2-S4-E2.

1.2 Mandatory Standing Track Prefix Conventions (RUST-* / ACTL_v2-* / TSUITE-*)

To eliminate stage-number collisions across tracks (e.g., former "S5" colliding with Actl Stage 5), all trackers (Stage_graph.md), branch names, commit scopes, and wave receipts MUST use these exact prefixes:

Track Prefix	Domain Scope	Canonical Milestone IDs
ACTL_v2-*
	Actl v2 Control-Graph Delivery (Stages 3–5, Actl_control_graph_plan.md)	ACTL_v2-S3-HOST, ACTL_v2-S3-PRE (WI-1..WI-4), ACTL_v2-S3-C, ACTL_v2-S3-D, ACTL_v2-S3-E (cond.), ACTL_v2-S4-L1..L3, ACTL_v2-S4-E1a, ACTL_v2-S4-E1b, ACTL_v2-S4-E2, ACTL_v2-S5-L1..L2, ACTL_v2-S5-E1
RUST-*
	Rust Execution-Plane Migration (arouter, asessions, afleet, abench, atools-tmux)	RUST-A (opt-in fea7584 baseline), RUST-B (default-Rust wrapper flip on main, ATOOLS_USE_PY=1 hot), RUST-C (post-decoupling Python deletion & kill-switch sunset)
TSUITE-*
	4-Lane Test & Boundary Architecture (pytest.ini, root test/conftest.py, post-freeze qctl selectors)	TSUITE-P1 (pinned-safe root pytest.ini + test/conftest.py + non-root launchkit test fix), TSUITE-P2 (post-2026-12-29 python-actl.sh -m "not slow_e2e" + bin/atest / Makefile cleanup)


2. Verified Live-Host Blockers & Plan Corrections (B1–B8)

The following eight items were uncovered by live host probes (✿ [source: 3, 4]), adversarial plan review ([source: 5, 6]), and the Owner's Step 0 audit. Every item MUST be resolved in the exact step assigned below before ACTL_v2-S3-C runs:

ID	Blocker / Contradiction	Exact Verified Evidence	Mandatory Disposition
B1
	fea7584 Is Still RUST-A (Opt-In), Not RUST-B Default-Rust	bin/arouter:43-45 on fea7584 checks [[ "${ATOOLS_USE_PY:-0}" != "1" ]] && [[ "${ATOOLS_RUST_ALL:-0}" == "1" || "${ATOOLS_RUST_AROUTER:-0}" == "1" ]] (same opt-in guard across bin/{asessions,afleet,abench} and engines/goose.sh). Fast-forwarding main to fea7584 alone leaves Python as default!	Step 0 (RUST-B): Fast-forward main to fea7584, then immediately land one atomic RUST-B wrapper-flip commit switching bin/{arouter,asessions,afleet,abench} and engines/goose.sh _atools_tmux_check to default to /usr/local/libexec/atools/<bin> whenever ATOOLS_USE_PY != 1 (preserving bin/asessions 0-arg TTY Python explorer fallback BG-08). Verify pytest -q test/router/test_doc_parity.py test/test_doc_coupling.py immediately on the flip commit so Python default_engine=goose vs. Rust DEFAULT_ENGINE="grok" (config.rs:13) does not break pre-commit doc parity.
B2
	Stale limits.json pinned_kit_sha256sums Aborts qctl Waves	/var/lib/qctl/limits.json holds 2edb70f7..., whereas origin/main:src/qctl/launchkit/SHA256SUMS hashes to 1d6f124641321a6d39e9cbe0d2fb1f55d12b1bf53fb13c102a844677b3932957 (updated by 5d98384).	Step 0: Update /var/lib/qctl/limits.json pinned_kit_sha256sums to 1d6f124641321a6d39e9cbe0d2fb1f55d12b1bf53fb13c102a844677b3932957 and remove retired "/root/atools-rust" from allowed_repos.
B3
	2 Existing Non-Root Failures in test/actl	Live probe in detached non-root worktree failed test_launchkit_v31.py::test_rust_w7_sccache_and_slot_target_dirs and test_step_a_launchkit.py::test_fanout_per_worktree_identity_and_det_checks_author (1,826 passed, 2 failed). python-actl.sh runs pytest -q test/actl twice as qrunner.	Step 1-PRE (TSUITE-P1): Reproduce under qrunner/bot after RUST-B lands and fix non-root/worktree assumptions in those 2 non-pinned test files before dispatching any qctl wave.
B4
	Foreground arouter Writes ZERO <session>.json & Flat Mode Needs ATOOLS_SESSION_DIR	bin/arouter:724-844 runs spawn-detached (and save_session_metadata) only when DETACH=1 or stdout is a TTY; non-TTY foreground skips to run_supervised (line 844) with zero metadata written. Also store.rs:37-65 writes flat <ATOOLS_SESSION_DIR>/<session>.json only when ATOOLS_SESSION_DIR is non-empty.	ACTL_v2-S3-PRE: (1) Export sprint ATOOLS_SESSION_DIR in src/actl/session.py during WI-2 (do not wait until S4-E1a); (2) write <session>.json containing the 4 D-61 fields on both --detach (spawn.rs / metadata.py) and foreground run_supervised (whenever SESSION_LABEL + ATOOLS_SESSION_DIR are set) during WI-3.
B5
	WI-2 and WI-4 Collide on src/actl/cmd_dispatch_impl.py	WI-2 patches cmd_dispatch_impl.py:222-227 (../../mailboxes/... paths) while WI-4 patches cmd_dispatch_impl.py:34 (--engine default=""). They are not file-disjoint.	Step 1A/1B/1C: Run WI-1 + WI-2 (qctl MAXPAR=2 on wip/train-actl) in parallel with WI-3 only (abash on wip/s3-pre-d52, 100% disjoint router/engine/Rust files). Merge wip/train-actl and wip/s3-pre-d52 serially onto main, then execute WI-4 last on unified main.
B6
	Stale Stage_graph.md Baseline & Missing Rust allowed_paths	DOC-02/DOC-03 still reference baseline 0557691 and omit rust/crates/arouter/** from S3-PRE and S4-L2 allowed_paths.	Step 1-PRE (TSUITE-P1): Refresh Stage_graph.md baseline to the RUST-B main SHA, adopt RUST-*/ACTL_v2-*/TSUITE-* IDs, and explicitly add rust/crates/arouter/** to ACTL_v2-S3-PRE (WI-3) and ACTL_v2-S4-L2 allowed_paths.
B7
	Stale /home/bot/atools Anchor Repo State	/home/bot/atools is sitting on wip/abash-worker-perf (77e4ca5) with 25 local stale wip/* branches. (Note: rust/.cargo/config.toml already points offline Cargo to /usr/local/share/atools-cargo-vendor with mold, so pod-cargo works offline once fea7584 is on main.)	Step 0: Reset /home/bot/atools anchor cleanly to origin/main post-RUST-B.
B8
	Dual-Mode D-61 Parity, S3-C Runtime Proof & RUST-C Boundary	ATOOLS_USE_PY=1 remains hot during RUST-B; atools-llm-proxy.service stays on Python src/router/llm_proxy.py (13c65ff); qctl has 3 send_telegram imports.	WI-3 (A1): Assert 4 D-61 fields under both Rust and ATOOLS_USE_PY=1. S3-C: Assert ATOOLS_USE_PY is unset, record Rust binary trace, clear /var/lib/qctl/PAUSE via EXIT trap. RUST-C: Gate deletion on 0 ratchet allowlist imports, standalone llm_proxy.py retention, and explicit ATOOLS_USE_PY=1 sunset.


3. Consolidated Rulings on the 6 Board Decision Questions


Q1. Sequencing: RUST-B Cutover Before ACTL_v2-S3-PRE — CONFIRMED (RUST-B FIRST)

1. Single-Track Collapse First: bin/arouter (+192/-40 lines) and engines/goose.sh (+190/-45 lines) diverged substantially on wip/rust-migration (fea7584). Executing S3-HOST backup + RUST-B promotion + wrapper default-flip before ACTL_v2-S3-PRE eliminates dual-track merge drift and requires touching Rust arouter only once in WI-3.
2. Provider-Prefix-Stripping resolved_family Mapper (WI-3 Mandatory Spec):
	• Because arouter supports routed model specs (openrouter:anthropic/claude-*, google_flex:gemini-*, nvidia:mistralai/*) and grok tier "default" (config.rs:49), WI-3 MUST determine resolved_family in both Rust and Python using this exact deterministic normalization order:
		1. Strip any leading <provider>: route prefix (openrouter:, google:, google_flex:, gemini_flex:, nvidia:, anthropic:, openai:, native:) and any vendor path prefix (anthropic/, google/, meta-llama/, mistralai/, deepseek/, qwen/, x-ai/).
		2. Lowercase the bare model slug and match prefix/substring rules:
			• claude* -> "anthropic"
			• gemini* | gemma* -> "google"
			• grok* -> "xai"
			• gpt* | o1* | o3* | o4* | codex* | chatgpt* -> "openai"
			• mistral* | codestral* | ministral* | pixtral* -> "mistral"
			• deepseek* -> "deepseek"
			• qwen* | qwq* -> "qwen"
			• llama* -> "meta"
		3. Fallback ONLY when bare model is "", "default", or "auto": map canonical engine ("grok" / "cursor" -> "xai", "claude" / "claude-code" -> "anthropic", "codex" / "openai-codex" -> "openai", "vibe" / "mistral-vibe" -> "mistral", "agy" / "google-agy" -> "google"). If still unresolved, write "unknown" (which Invariant F MUST fail closed on rather than silently passing cross-family verification).
3. Cold Reproducible Rebuild Discipline (G0.5): Rebuilding and installing /usr/local/libexec/atools/arouter after WI-3 (and S4-L2) MUST use the certified CARGO_BUILD_JOBS=1 CARGO_INCREMENTAL=0 --offline --locked + --remap-path-prefix build command under flock /tmp/atools-cargo.lock and record the installed binary SHA-256 in the merge receipt.

Q2. ACTL_v2-S4-L2 (--sandbox-*) Placement — CANONICAL RUST arouter + SHARED bin/arouter DISPATCHER

1. No New Duplicate Python Sandbox Module: Do not create src/router/sandbox.py only to re-port it in RUST-C. Implement canonical path validation and systemd-run unit construction once in Rust (rust/crates/arouter/src/process/sandbox.rs), exposed both internally to rust/crates/arouter/src/process/script.rs (for --detach <session>.run.sh generation) and via a subcommand /usr/local/libexec/atools/arouter sandbox-argv ....
2. Kill-Switch Isolation Parity (Mandatory Safety Invariant): In bin/arouter, run_supervised MUST apply the exact same /usr/local/libexec/atools/arouter sandbox-argv systemd-run prefix regardless of whether ATOOLS_USE_PY=1 is set (and if ATOOLS_USE_PY=1 is used with --detach + --sandbox-*, Python spawn_detached_session must either invoke arouter sandbox-argv or fail closed with exit 2 — never silently drop --sandbox-* kernel isolation when ATOOLS_USE_PY=1 is flipped!).
3. Pre-Resolution Symlink Inspection & Single systemd-run Nesting:
	• Because std::fs::canonicalize / Path.resolve(strict=True) follows symlinks silently, sandbox.rs MUST inspect every prefix component of caller-supplied --sandbox-{deny,ro,rw} and --profile-home paths with fs::symlink_metadata (lstat) before canonicalization and fail closed (exit 2) on any unexpected symlink component or ambiguous overlapping ro/rw target.
	• When arouter launches arouter-sbx-<session>.service (RestrictNamespaces=yes, NoNewPrivileges=yes, SystemCallFilter=~@mount), it exports ATOOLS_IN_SANDBOX_UNIT=1 so engines/goose.sh (under --worktree-mode) executes goose directly inside that unit instead of attempting a nested systemd-run.

Q3. In-Process Coupling & RUST-C Deletion Gate — CONFIRMED WITH 4 EXIT CONDITIONS

RUST-A/RUST-B are unaffected because Python source remains on disk, while RUST-C Python deletion is strictly gated on all four conditions below:
1. src/actl/ Decoupled (6 -> 0 router.process imports at ACTL_v2-S4-E1a): All 6 sites (session.py:121,199, cmd_verify_impl.py:27, verify/orchestrator.py:463, next_rules/phase3.py:77, cmd_dispatch_impl.py:61) move to Option C file-ledger reads (<ATOOLS_SESSION_DIR>/<session>.{json,exit,log}), is_active_session(), and bin/arouter kill.
2. src/qctl/ Decoupled (3 -> 0 fleet.notify imports post-2026-12-29): After the qctl freeze expires, route launchkit/common.sh:268, scheduler/import_gate.py:211, and scheduler/status.py:137 through bin/afleet CLI (or a <=25-LoC self-contained stdlib shim in src/qctl/ if general_group="bench_alert" CLI flags are absent).
3. atools-llm-proxy.service Preserved (13c65ff): Keep src/router/llm_proxy.py standalone (or relocate to libexec/llm_proxy.py with unit update) until OpenRouter cache_control (13c65ff) is explicitly ported and certified in Rust arouter/src/llm_proxy/.
4. Explicit ATOOLS_USE_PY=1 Sunset: Owner signs off end of the RUST-B bake-in window and removes ATOOLS_USE_PY=1 branches from bin/* in the same atomic RUST-C commit that deletes src/{router,fleet,sessions,bench}/ (so ATOOLS_USE_PY=1 never dangles pointing to deleted modules).

Q4. TSUITE-* 4-Lane Architecture, P-S0-02.sh Safety & qctl Freeze — ROOT CHANGES NOW; PROFILE SELECTOR POST-FREEZE

1. Pinned-Safe Root pytest.ini & test/conftest.py (TSUITE-P1, Execute Now):
	• P-S0-02.sh:328 monitors proof, fixtures, test/actl, src/actl/INTERFACES.md, tools, and two docs/plan/ files. Root pytest.ini and root test/conftest.py are unpinned.
	• Register slow_e2e in pytest.ini markers, set norecursedirs = .git __pycache__ .venv venv build dist *.egg-info fixtures rust target (preserving standard exclusions), update _hermetic_fleet_notify_env in test/conftest.py to match Path(str(fspath)).name == "test_notify_fleet.py" as well as test/fleet/, and attach pytest.mark.slow_e2e dynamically to test/actl/test_p01_doctor.py via pytest_collection_modifyitems.
	• Amendment A2: Empirically run proof/stage0/P-S0-02.sh and ACTL_P02_SELFTEST=1 proof/stage0/P-S0-02.sh immediately after editing pytest.ini and test/conftest.py.
2. No qctl Freeze Exception & No Silent Global addopts Deselect:
	• Do not edit src/qctl/launchkit/profiles/python-actl.sh during the 7-day freeze (saves only ~142s/task across 3 total Stages 3–5 waves).
	• Do not set addopts = -m "not slow_e2e" globally in pytest.ini (which would silently skip test_p01_doctor.py during PB-5 and amerge full-suite runs). Wait until >= 2026-12-29 (TSUITE-P2) to add -m "not slow_e2e" to python-actl.sh (re-pinning SHA256SUMS + limits.json).
3. Canonical 4-Lane Boundary Architecture Table (TSUITE-*):

Lane	Scope & Purpose	Canonical Command	When Executed
Lane 1: fast_py
	Hermetic Python unit/contract tests (actl, qctl, abash, ratchet) excluding slow_e2e	pytest -q -m "not slow_e2e"	Per-iteration agent dev, post-Dec-29 qctl python-actl waves
Lane 2: rust_cargo
	Offline Rust workspace unit tests + clippy -D warnings	flock -w 900 /tmp/atools-cargo.lock cargo test --workspace --offline --locked	Any RUST-* or D-52 rust/ edit (WI-3, S4-L2)
Lane 3: boundary_proofs
	Cross-language CLI/process boundary proofs & frozen PB-2/PB-5 gates	proof/stage0/P-S0-02.sh + proof/run_suite_{actl_s0,engines,session_persistence,exit_code,commit_msg}.sh	Every D-52 merge, qctl gate (P-S0-02.sh), amerge
Lane 4: slow_e2e
	Subprocess-heavy end-to-end doctor, compliance audit & live kernel/smoke probes	pytest -q -m slow_e2e + audit/atools-compliance_audit.sh --cursor --self-test	Pre-amerge Owner gate, ACTL_v2-S3-PRE, S4-E1b, S4-E2


Q5. Parallelization Bounds on 3.8 GB VPS — REDLINE WITH BOUNDED CARGO SCOPE & SERIAL MERGES

1. Memory & Lock Isolation (A4): qctl waves run inside one shared qctl-wave-<id> cgroup (MemoryHigh=2000M, MemoryMax=2400M, OOMScoreAdjust=200). Any abash or root Cargo build running concurrently MUST execute inside a bounded transient unit with CARGO_BUILD_JOBS=1:
systemd-run --pipe --wait -p MemoryHigh=900M -p MemoryMax=1200M -p OOMScoreAdjust=300 flock -w 900 /tmp/atools-cargo.lock ....
2. Heavy Pytest Serialization: abash workers running full pytest or PB-5 suites MUST acquire flock -w 900 /tmp/atools-heavy.lock so they serialize cleanly with python-actl.sh's HEAVY_LOCK.
3. Host Merge Serialization (A5): qctl QueueLock only serializes intra-wave task imports on wip/train-actl. All merges into /root/atools main (amerge wip/train-actl, amerge wip/s3-pre-d52, root binary install) are executed serially, one at a time, by the Owner.

Q6. Enforcing Strict Black-Box arouter Against Agent Workarounds — 10-POINT RATCHET + SKILL GUARDRAIL

To stop future agents from coding around bin/arouter, ACTL_v2-S3-PRE WI-4 lands test/actl/test_arouter_blackbox_contract.py (~80 LoC, <0.2s runtime) + a 2-line preventive rule in skills/actl-implementer/SKILL.md:
1. Shrinking Internal-Import Allowlist (AST/Token Scan across src/actl/** & src/qctl/**, abench Exempt):
	• Permits only the exact 6 legacy from router.process sites in src/actl/ (must drop to 0 at ACTL_v2-S4-E1a) and 3 from fleet.notify import send_telegram sites in src/qctl/ (must drop to 0 before RUST-C). Any new router.*, fleet.*, sessions.*, or bench.* import fails immediately.
2. Hard Ban on engines/* Adapter Paths: Zero references/invocations of engines/goose.sh, engines/grok.sh, goose_systemd.sh, goose_env.sh, or pod_fs.py inside src/actl/** or src/qctl/**.
3. Hard Ban on Direct Provider CLI Subprocess Calls (Owner Tightening #1): Scan subprocess.*, os.exec*, shutil.which, and shell scripts in src/actl/** and src/qctl/** (explicitly exempting src/actl/doctor*.py health probes and audit/) to forbid invoking raw provider CLIs (goose, grok, claude, codex, aider, vibe, agent-host, cursor-agent).
4. Hard Ban on Direct /usr/local/libexec/atools/* & bin/*-rs Bypasses (Owner Tightening #2): Control planes (src/actl/**, src/qctl/**) MUST invoke public bin/{arouter,asessions,afleet}, never /usr/local/libexec/atools/* or bin/{arouter,asessions,afleet,abench,atools-tmux}-rs (which silently bypass ATOOLS_USE_PY=1 and bin/arouter resolution).
5. Hard Ban on Reading/Parsing arouter Config JSON Directly (Owner Tightening #3): Forbid opening or parsing arouter/config.json or arouter-config.json in src/actl/** and src/qctl/** (exempting src/qctl/scheduler/sandbox_exec.py:29 exporting the ATOOLS_CONFIG path string).
6. Hard Ban on Engine-Private Env Writes/Injections: Forbid assignments/exports of ATOOLS_GROK_*, GOOSE_*, CURSOR_*, or ATOOLS_THINKING in src/actl/** (0 allowed) and freeze src/qctl/** to the single existing block in src/qctl/launchkit/fanout.sh:439-444 (must drop to 0 post-2026-12-29).
7. Behavioral D-61 Default-Omission & Dynamic Config-Flip Test: Prove actl dispatch-impl defaults --engine to "", omits --engine from arouter argv unless explicitly passed by a human, and switches resolved engines solely by flipping default_engine in a temporary ATOOLS_CONFIG.
8. Live bin/arouter --help Dual-Mode Flag Parity: Execute bin/arouter --help under both default Rust and ATOOLS_USE_PY=1 and assert every flag emitted by src/actl/session.py (--label, --timeout, --detach, --worktree-mode, and in Stage 4 --sandbox-{deny,ro,rw} / --profile-home) is documented and accepted.
9. Dual-Mode / Dual-Topology D-61 <session>.json Audit Receipt (A1, B4): Verify <ATOOLS_SESSION_DIR>/<session>.json records resolver-derived resolved_engine, resolved_model, resolved_family (with provider: prefix stripped), and execution_class across Rust + ATOOLS_USE_PY=1 and --detach + foreground.
10. Preventive 2-Line Guardrail in skills/actl-implementer/SKILL.md (Owner Tightening #5): Add to WI-4:"Treat bin/arouter as a strict black box. Never call engines/*, /usr/local/libexec/atools/*, *-rs, raw goose/grok/claude/codex CLIs, read arouter/config.json, or import router.* from control-plane code; pass only documented arouter --help flags and read resolved_* from <session>.json."
11. Post-Freeze fanout.sh & .exit Cleanup (>= 2026-12-29): Keep src/qctl/launchkit/fanout.sh untouched until 2026-12-29. Post-freeze, remove the RUNNER_ENGINE=grok env injection (lines 439-444), pass --engine/--model only on explicit non-default role overrides (updating fanout.sh's git-author check at lines 436,492,590 to read resolved_engine/resolved_model from <session>.json), and add negative tests for empty, malformed, stale, and non-zero .exit payloads on the 5d98384 flat .exit fallback.

4. Authoritative Step-by-Step Execution Run Sheet


Step 0 — ACTL_v2-S3-HOST + RUST-B Default-Rust Cutover (Owner Root SSH, ~25 min)

1. Pre-Cutover Recovery Bundle (S3-HOST #1):
	• Verify /root/atools can reach both a8a2a7d (main) and fea7584 (wip/rust-migration), create /home/syncer/Sync/abash/bundles/atools-pre-rust-b-a8a2a7d-fea7584.bundle --all, run git bundle verify, and verify main + wip/rust-migration refs in a mktemp -d scratch clone (Syncthing replicates off-host asynchronously; do not block SSH on Mac UI).
2. Install mutmut (S3-HOST #2):
	• systemd-run --pipe --wait -p MemoryMax=1200M python3 -m pip install --break-system-packages mutmut and record mutmut --version, pip freeze | grep mutmut, and systemctl --version in the S3-HOST receipt.
3. Promote fea7584 & Land RUST-B Default-Flip Commit (B1):
	• In /root/atools: git merge --ff-only fea7584.
	• Commit feat(rust-b): flip bin wrappers and goose tmux check to default Rust with ATOOLS_USE_PY=1 fallback:
		• Update _use_rust_* in bin/{arouter,asessions,afleet,abench} and _atools_tmux_check in engines/goose.sh from opt-in (ATOOLS_RUST_ALL == 1) to default-on ([[ "${ATOOLS_USE_PY:-0}" != "1" ]] && [[ -x /usr/local/libexec/atools/<bin> ]]), keeping bin/asessions 0-arg interactive TTY fallback to Python explorer intact (BG-08).
		• Run pytest -q test/router/test_doc_parity.py test/test_doc_coupling.py (aligning any default_engine doc assertion if triggered), sha256sum -c /home/syncer/Sync/atools-bench/runs/wave7/20261223T1113Z_s3_remediated/SHA256SUMS.txt (5/5 OK), bash -x bin/arouter --help (proves Rust exec), and ATOOLS_USE_PY=1 bash -x bin/arouter --help (proves Python fallback).
	• Confirm systemctl is-active atools-llm-proxy.service is active on Python /root/atools/src/router/llm_proxy.py.
	• Push main to /srv/git/atools.git, remove /root/atools-rust worktree, and reset /home/bot/atools cleanly to origin/main (B7).
4. Fix qctl limits.json (B2):
	• Update /var/lib/qctl/limits.json: set "pinned_kit_sha256sums": "1d6f124641321a6d39e9cbe0d2fb1f55d12b1bf53fb13c102a844677b3932957" and "allowed_repos": ["/root/atools"].

Step 1-PRE — TSUITE-P1 Hygiene & Tracker Refresh (abash -> Owner amerge, ~15 min)

• Branch wip/tsuite-p1-hygiene off new RUST-B origin/main:
	1. Update pytest.ini (markers = slow_e2e: ..., standard + fixtures rust target norecursedirs).
	2. Update root test/conftest.py (test_notify_fleet.py basename in _hermetic_fleet_notify_env; dynamic pytest.mark.slow_e2e on test/actl/test_p01_doctor.py; env-leak tripwire).
	3. Reproduce and fix the 2 non-root failures in test/actl/test_launchkit_v31.py and test/actl/test_step_a_launchkit.py (B3) so full pytest -q test/actl passes 100% under non-root (bot/qrunner).
	4. Refresh docs/plan/Actl_dec22/Stage_graph.md (B6): update baseline SHA to RUST-B main, apply ACTL_v2-* / RUST-* / TSUITE-* prefixes, add rust/crates/arouter/** to ACTL_v2-S3-PRE and ACTL_v2-S4-L2 allowed_paths, and record the 4-Lane TSUITE-* table.
	5. Run proof/stage0/P-S0-02.sh + ACTL_P02_SELFTEST=1 proof/stage0/P-S0-02.sh (A2) and flock -w 900 /tmp/atools-heavy.lock pytest -q test/actl, then amerge wip/tsuite-p1-hygiene.

Step 1A || Step 1B — Disjoint Parallel Pre-Flight Waves (ACTL_v2-S3-PRE WI-1..WI-3)

Run Step 1A and Step 1B concurrently against post-TSUITE-P1 main (100% file-disjoint):
• Step 1A (qctl python-actl Wave on wip/train-actl, MAXPAR=2):
	• WI-1 (WI-ACTL_S3-QUALFIX): src/actl/qualify.py + test/actl/test_s3_qualify_regressions.py (coverage.md §3.6 ->|→|: grammar & 2-digit proof prefix resolution; _fresh_qual() binding base_sha + active_solution_key digest; lock_oracle() default live_run="none" + schema validation before write).
	• WI-2 (WI-ACTL_S3-MBOXENV): src/actl/cmd_dispatch_impl.py (../../mailboxes/implementer/{inbox,outbox} relative paths) + src/actl/session.py (ATOOLS_NOTIFY_POLICY=silent, scrub ATOOLS_SUBWORKER_ACTIVE, and export sprint ATOOLS_SESSION_DIR so flat <session>.json is active per B4) + test/actl/test_s3_dispatch_env.py.
• Step 1B (abash Solo D-52 Worker on wip/s3-pre-d52, ZERO src/actl/ Edits):
	• WI-3 (WI-TOOLS_D52-WTMODE):
		• Add --worktree-mode (ATOOLS_WORKTREE_MODE=1) to bin/arouter, Rust rust/crates/arouter/src/cli/help.rs, Python src/router/cli.py, engines/goose.sh (bypass pod_fs.py, preserve .git, fail closed exit 64 if IS_SUBWORKER=true or unset mode lacks FILES:/VERIFY:), engines/libexec/goose_systemd.sh (dynamic RuntimeMaxSec from WATCHDOG_TIMEOUT), and docs/guide/{arouter_guide.md,arouter_readme.md,doc_coupling.json}.
		• Emit the 4 D-61 audit fields (resolved_engine, resolved_model, resolved_family [using the prefix-stripping Q1 mapper], execution_class) into <ATOOLS_SESSION_DIR>/<session>.json across both Rust (spawn.rs + foreground run_supervised) and Python (metadata.py + foreground run_supervised).
		• Build & test Cargo inside systemd-run --pipe --wait -p MemoryHigh=900M -p MemoryMax=1200M -p OOMScoreAdjust=300 flock -w 900 /tmp/atools-cargo.lock ... (A4) and verify dual-mode (Rust + ATOOLS_USE_PY=1) and dual-topology (--detach + foreground) tests (A1, B4).

Step 1C — Serial Host Merge + ACTL_v2-S3-PRE WI-4 (A5, B5)

1. Owner merges amerge wip/train-actl -> main.
2. Owner merges amerge wip/s3-pre-d52 -> main, performs cold reproducible root rebuild of arouter (G0.5 flags under flock /tmp/atools-cargo.lock), atomically install -m 0755s /usr/local/libexec/atools/arouter, and records the new arouter SHA-256.
3. Dispatch & merge WI-4 (WI-ACTL_S3-BLACKBOX) on unified main:
	• src/actl/cmd_dispatch_impl.py (--engine default=""), src/actl/session.py (--worktree-mode, omit --engine when "" or "default", keep engine: str = "cursor" signature until S4-E1b), skills/actl-implementer/SKILL.md (2-line black-box rule), test/actl/test_arouter_blackbox_contract.py (10-point ratchet), test/actl/test_s3w1_session_flags.py, test/actl/test_s3w2_dispatch_engine_default.py.
	• Pass full PB-5 gate list + 1-shot live /var/tmp/actl-smoke actl dispatch-impl (no --engine, verifying Rust execution, .git intact, <session>.json 4 D-61 fields populated).

Step 2 — ACTL_v2-S3-C Thesis Gate (Interactive, qctl Paused)

• Touch /var/lib/qctl/PAUSE inside a wrapper with trap 'rm -f /var/lib/qctl/PAUSE' EXIT, verify 0 active qctl tasks, and assert ATOOLS_USE_PY is unset so Implementer executes certified Rust arouter (capturing binary path proof in scorecard).
• Run 1 real 50–150 LoC cross-family sprint + diff-scoped held-out mutmut audit (asserting |M_elig| > 0 and cross-family resolved_family != Challenger Family B).
• Record docs/plan/signoffs/stage3-c-scorecard.md using deterministic precedence Path 4 (Stop & Ship S0–S3) -> Path 2 (Read-Only Challenger Dispatch) -> Path 3 (Insert ACTL_v2-S3-E AST Mutmut Q5) -> Path 1 (Full Go).

Step 3 — ACTL_v2-S3-D -> Stage 4 -> Stage 5 (If S3-C != Path 4)

1. ACTL_v2-S3-D (+ Conditional ACTL_v2-S3-E if Path 3): Land 1-page spec-S3.md, 7 DOC-22 fixes in actl_Design.md, phase12.py lock/qualify hints, D-61 addendum entry, and lock O-12 (Option C ledger) & O-16 (cli.py --repo).
2. Wave 4A (qctl MAXPAR=2 on wip/train-actl): ACTL_v2-S4-L1 (routing.py) + ACTL_v2-S4-L3 (cmd_gc.py with shared seq.state_lock & conservative is_active_session).
3. Wave 4B (abash Solo D-52 on wip/s4-l2-arouter-sandbox): ACTL_v2-S4-L2 canonical Rust arouter (process/sandbox.rs + script.rs + sandbox-argv) + bin/arouter run_supervised parity (enforcing sandbox-argv regardless of ATOOLS_USE_PY, lstat pre-canonicalize symlink rejection, ProtectHome=tmpfs + ro /root/atools + TemporaryFileSystem=<ACTL_ROOT>:ro + SystemCallFilter=~@mount) -> Owner amerge + root reproducible arouter install + full PB-5.
4. ACTL_v2-S4-E1a (Non-Frozen Wiring & Option C Decoupling): Wire routing/escalation, --sandbox-*, Option C ATOOLS_SESSION_DIR, sessions.tsv Invariant F enforcement, universal M-07 wall_clock kill matrix, and shrink src/actl/ router.process ratchet allowlist from 6 -> 0.
5. ACTL_v2-S4-E1b (Single Batched PB-4 / P-S0-02.sh Pin Refresh): Update INTERFACES.md, cli.py --repo (O-16), retire turns = 60 (config/graph.toml, sprint.py, test_p09_defaults.py), refresh P-S0-02.sh blob hashes once, run fresh-seed D-29 mutation check, and write docs/plan/signoffs/stage4-pb4-approval.md.
6. ACTL_v2-S4-E2 (Deterministic In-Unit Kernel Security Receipt): Run in-unit Python errno/mountinfo/CapEff/NoNewPrivs/symlink probe as atools_worker (uid=999) + 1 live actl dispatch-impl + Option C .exit liveness proof -> write docs/plan/signoffs/stage4-e2-security-receipt.md.
7. Affirmative Owner Stage 5 Go -> Wave 5A (ACTL_v2-S5-L1 + ACTL_v2-S5-L2, qctl MAXPAR=2) -> ACTL_v2-S5-E1 (curator.py, cmd_curate.py, E1.4–E1.6 closing DOC-22 ImportError vacuous-test bypass).

Step 4 — Post-Freeze Maintenance (>= 2026-12-29) & RUST-C Python Deletion

1. TSUITE-P2 & qctl Black-Box Alignment (>= 2026-12-29):
	• Add -m "not slow_e2e" to src/qctl/launchkit/profiles/python-actl.sh (default + reversed), clean up src/qctl/launchkit/fanout.sh (lines 439-458 grok env injection & hardcoded --engine/--model, reading resolved_* from <session>.json for git author verification, plus negative tests on 5d98384 .exit fallback), decouple qctl's 3 send_telegram sites (ratchet allowlist -> 0), re-pin src/qctl/launchkit/SHA256SUMS + /var/lib/qctl/limits.json, and clean up bin/atest / Makefile.
2. RUST-C Deletion Cutover (Gated on Ratchet Allowlist == 0 + Owner Kill-Switch Sunset):
	• Retain standalone llm_proxy.py for atools-llm-proxy.service (13c65ff).
	• Remove ATOOLS_USE_PY=1 fallback branches from bin/{arouter,asessions,afleet,abench} and engines/goose.sh (porting or explicitly retiring bin/asessions 0-arg TTY explorer if still Python-backed) and delete superseded src/{router,fleet,sessions,bench}/ modules in one verified commit.

5. Summary Tracker Delta (Apply to docs/plan/Actl_dec22/Stage_graph.md in TSUITE-P1)


Node ID	Track / Lane	Branch / Wave	Key Scope Amendments Over Dec-22 v2 Plan
ACTL_v2-S3-HOST
	Host Prereq	Owner Root SSH	Bundle before RUST-B FF; install mutmut in MemoryMax=1200M & log exact version
RUST-B
	Execution Plane	main (fea7584 + flip)	FF fea7584 + flip bin/* & goose.sh to default Rust (ATOOLS_USE_PY!=1); fix limits.json (B1, B2)
TSUITE-P1
	Test Suite	wip/tsuite-p1-hygiene	Root pytest.ini + test/conftest.py, fix 2 non-root launchkit tests (B3), refresh Stage_graph.md, prove P-S0-02.sh (A2)
ACTL_v2-S3-PRE
	Control + D-52	1A wip/train-actl (WI-1,2) || 1B wip/s3-pre-d52 (WI-3) -> 1C WI-4	Authorize rust/crates/arouter/**; export ATOOLS_SESSION_DIR in WI-2; emit 4 D-61 fields in Rust+Py & detach+fg (B4); serialize WI-4 after WI-2 (B5); 10-point ratchet + SKILL.md rule
ACTL_v2-S3-C
	Thesis Gate	Interactive (PAUSE trap)	Prove ATOOLS_USE_PY unset (live Rust binary trace); |M_elig| > 0; EXIT trap removes PAUSE
ACTL_v2-S4-L2
	D-52 Sandbox	wip/s4-l2-arouter-sandbox	Authorize rust/crates/arouter/**; canonical Rust process/sandbox.rs + sandbox-argv; lstat symlink check; run_supervised enforces sandbox-argv even under ATOOLS_USE_PY=1
ACTL_v2-S4-E1a
	Control Wiring	wip/s4-e1a-wire	Option C file ledger shrinks src/actl/ router.process ratchet allowlist 6 -> 0
TSUITE-P2
	Post-Freeze	>= 2026-12-29	python-actl.sh -m "not slow_e2e", fanout.sh black-box cleanup, qctl send_telegram 3 -> 0, re-pin SHA256SUMS
RUST-C
	Python Sunset	Post-S4-E1a & >= Dec 29	Gated on ratchet allowlist == 0, standalone llm_proxy.py preserved (13c65ff), ATOOLS_USE_PY=1 formally retired
