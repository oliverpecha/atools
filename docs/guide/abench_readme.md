# `abench` Maintainer & Extension Contract

## 1. Architecture & Module Map

- `bin/abench` — Symlink-resolving Bash entrypoint that execs the Rust `abench` binary
- `rust/crates/abench/src/schema/` — Typed manifest/result types, schema validator, SHA-256 helper
- `rust/crates/abench/src/validators.rs` — Pure validation pipeline returning deterministic exit codes (`0`, `42`–`47`, `404`)
- `rust/crates/abench/src/runner.rs` — Sequential queue orchestrator: pre/post SHA tamper guard, skip-on-PASS auto-resume, RPM cooldown, 30s heartbeat updates, `BENCH_STOPPED.md` + `suite_meta.json`
- `rust/crates/abench/src/probe.rs` — Fast preflight + opt-in `--ping` arithmetic check (`(17*23)+(41*19) = 1170`)
- `rust/crates/abench/src/indexer.rs` — Report Metadata parser + `results.jsonl` merger -> Markdown batch index + token/cost table
- `rust/crates/abench/src/notify.rs` — Telegram notify bridge without reimplementing HTTP calls
- `rust/crates/abench/src/adapters/` — Engine adapters

## 2. Adding a New Engine Adapter

Add a new adapter module under `rust/crates/abench/src/adapters/` and register it in `rust/crates/abench/src/adapters/mod.rs`. Keep the same `preflight` / `run` contract used by the existing Goose, Grok, Cursor, and OpenAI adapters.

### Adapter Invariants
1. **Secrets Hygiene:** Load keys exclusively in-memory via `load_secret_from_env_or_dotenv(...)`. Never print, log, or include keys in `AdapterResult`, `state.txt`, or report files.
2. **Process-Group Cleanup:** Subprocess adapters MUST spawn with `start_new_session=True` and call `kill_process_group(proc)` on watchdog timeout (`exit_code=124`).
3. **Workspace Isolation:** Any agentic adapter with write/shell tools MUST run inside an isolated copy under `work_dir / "runs" / spec.slug / "workspace"` unless explicitly opted out.
4. **Reasoning Separation:** Capture hidden reasoning separately (`AdapterResult.reasoning`) and persist raw thoughts to `run_dir / "reasoning.txt"` so visible reports stay clean.
5. **Workspace Templating & Headless L1 Parity:** Agentic adapters should substitute `{{WORKSPACE}}` in `staged_prompt` with the run's isolated workspace path and record `workspace_dir` in `extra_meta`. For `arouter_goose`, `engines/goose.sh` executes headless `goose run --instructions` in the L1 branch when `--instructions` is passed without `--single-shot` (keeping `asessions` telemetry and clean exit without a TTY). Avoid dots in run slugs (tmux `pipe-pane` `rc=78`) and set `forbid_auto_compact: false` / `forbid_tool_abort: false` on multi-turn suites.

## 3. Running Tests

```bash
cd /root/atools
CARGO_TARGET_DIR=/tmp/cargo-target-rustc rust/bin/pod-cargo test --manifest-path rust/Cargo.toml -p abench --offline --locked
```

## 4. Reference Suites

- `suites/r12_zero_trust_audit.yaml` — Track 1 single-shot zero-trust gate review (`/home/syncer/Sync/20261120T0100Z_R12_bundle.txt`, outputs in `/home/syncer/Sync/bundle-audit/`).
- `suites/xc47_nim_toolcall.yaml` — Track 2 multi-turn `agentic-workspace` benchmark (brief `/home/syncer/Sync/20261120T0050Z_PS5-3_to_XC4-7_DOCS_BRIEF.md`, clean 335-row template `/home/syncer/Sync/bundle-audit/xc47-toolcall/workspace_template/`, read-only worktree `/tmp/xc47-wt-d3da26c`, outputs in `/home/syncer/Sync/bundle-audit/xc47-toolcall/wave2_nim_clean/`).
- `suites/rehearsal_r46_smoke.yaml` — Fast multi-engine smoke rehearsal (`fixtures/bench/r46_mini_evidence.txt`).
