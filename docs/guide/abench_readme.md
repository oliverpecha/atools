# `abench` Maintainer & Extension Contract

## 1. Architecture & Module Map

- `bin/abench` — Symlink-resolving Bash entrypoint (`PYTHONPATH=/root/atools/src` -> `python3 -m bench.cli`)
- `src/bench/schema.py` — Typed manifest/result dataclasses (`ArtifactSpec`, `ValidatorConfig`, `RunSpec`, `SuiteConfig`, `AdapterResult`), schema validator, SHA-256 helper
- `src/bench/validators.py` — Pure validation pipeline (`validate_result`) returning `ValidationOutcome` with deterministic exit codes (`0`, `42`–`47`, `404`)
- `src/bench/runner.py` — Sequential queue orchestrator (`BenchmarkRunner`): pre/post SHA tamper guard, skip-on-PASS auto-resume, RPM cooldown, 30s heartbeat updates, `BENCH_STOPPED.md` + `suite_meta.json`
- `src/bench/probe.py` — Fast preflight + opt-in `--ping` arithmetic check (`(17*23)+(41*19) = 1170`)
- `src/bench/indexer.py` — Report Metadata parser + `results.jsonl` merger -> Markdown batch index + token/cost table
- `src/bench/notify.py` — Bridges to `fleet.notify.send_telegram(..., extra={"mode": "system"})` without reimplementing HTTP calls
- `src/bench/adapters/` — Engine adapters inheriting `BaseAdapter`

## 2. Adding a New Engine Adapter

Subclass `BaseAdapter` in `src/bench/adapters/<engine>.py` and register it via `register_adapter("<name>", MyAdapter)` (or add to `ADAPTER_REGISTRY` in `src/bench/adapters/__init__.py`):

```python
from pathlib import Path
from typing import Optional
from bench.adapters import BaseAdapter, HeartbeatFn, register_adapter
from bench.schema import AdapterResult, RunSpec, SuiteConfig

class CodexCliAdapter(BaseAdapter):
    name = "codex_cli"

    def preflight(self, spec: RunSpec) -> tuple[bool, str]:
        return True, "ready"

    def run(
        self,
        suite: SuiteConfig,
        spec: RunSpec,
        staged_prompt: str,
        work_dir: Path,
        heartbeat: Optional[HeartbeatFn] = None,
    ) -> AdapterResult:
        ...

register_adapter("codex_cli", CodexCliAdapter)
```

### Adapter Invariants
1. **Secrets Hygiene:** Load keys exclusively in-memory via `load_secret_from_env_or_dotenv(...)`. Never print, log, or include keys in `AdapterResult`, `state.txt`, or report files.
2. **Process-Group Cleanup:** Subprocess adapters MUST spawn with `start_new_session=True` and call `kill_process_group(proc)` on watchdog timeout (`exit_code=124`).
3. **Workspace Isolation:** Any agentic adapter with write/shell tools MUST run inside an isolated copy under `work_dir / "runs" / spec.slug / "workspace"` unless explicitly opted out.
4. **Reasoning Separation:** Capture hidden reasoning separately (`AdapterResult.reasoning`) and persist raw thoughts to `run_dir / "reasoning.txt"` so visible reports stay clean.
5. **Workspace Templating & Headless L1 Parity:** Agentic adapters should substitute `{{WORKSPACE}}` in `staged_prompt` with the run's isolated workspace path and record `workspace_dir` in `extra_meta`. For `arouter_goose`, `engines/goose.sh` executes headless `goose run --instructions` in the L1 branch when `--instructions` is passed without `--single-shot` (keeping `asessions` telemetry and clean exit without a TTY). Avoid dots in run slugs (tmux `pipe-pane` `rc=78`) and set `forbid_auto_compact: false` / `forbid_tool_abort: false` on multi-turn suites.

## 3. Running Tests

```bash
cd /root/atools
env -u PYTHONPATH pytest -q test/bench test/router/test_unlimited_and_single_shot.py
```

## 4. Reference Suites

- `suites/r12_zero_trust_audit.yaml` — Track 1 single-shot zero-trust gate review (`/home/syncer/Sync/20261120T0100Z_R12_bundle.txt`, outputs in `/home/syncer/Sync/bundle-audit/`).
- `suites/xc47_nim_toolcall.yaml` — Track 2 multi-turn `agentic-workspace` benchmark (brief `/home/syncer/Sync/20261120T0050Z_PS5-3_to_XC4-7_DOCS_BRIEF.md`, clean 335-row template `/home/syncer/Sync/bundle-audit/xc47-toolcall/workspace_template/`, read-only worktree `/tmp/xc47-wt-d3da26c`, outputs in `/home/syncer/Sync/bundle-audit/xc47-toolcall/wave2_nim_clean/`).
- `suites/rehearsal_r46_smoke.yaml` — Fast multi-engine smoke rehearsal (`fixtures/bench/r46_mini_evidence.txt`).
