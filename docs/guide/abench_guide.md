# `abench` — Multi-Engine Model Benchmarking Operator Guide

`abench` is a deterministic, zero-orchestrator-token benchmarking harness integrated into `/root/atools` (`/root/.local/bin/abench`, `/usr/local/bin/abench`). It runs versioned YAML/JSON benchmark suites across multiple engines with SHA-256 tamper protection, auto-resume, 30s streaming heartbeats, structured failure classification, and Telegram alerts via `fleet.notify`.

## 0. Downstream Task Routing Map (READ FIRST)

If the user asks to **launch** or **audit** a Rust migration benchmark (even with a short/vague prompt like *"audit sonnet 5.5"* or *"run wave1b"*), jump straight to the matching downstream guide—do **not** browse `runs/` or `_archive/` first:

| User Intent | Downstream Guide (Read First) | Canonical Entry Point / Directories |
| :--- | :--- | :--- |
| **Launch a wave benchmark** (`wave1a`, `wave1b`, `wave2`, `wave3a`) | `/home/syncer/Sync/atools-bench/README.md` | `bash /home/syncer/Sync/atools-bench/tools/run_wave_bench.sh --guide` (2-turn launch; wraps `abench` + 5 `hide_paths` + `pod-cargo` + `finalize_wave_run.py`) |
| **Audit finished run(s)** (e.g., Sonnet 5.5, Neon, Hydrogen, Kimi) | `/home/syncer/Sync/atools-bench/AUDIT_PLAYBOOK.md` | `/home/syncer/Sync/atools-bench/REGISTRY.md` (run ledger) & `/home/syncer/Sync/atools-bench/runs/<wave>/<UTC>_<slug>/` (patches, `turn_telemetry.json`, `cost_rollup.md`); write reports to `/home/syncer/Sync/atools-bench/memos/` |
| **Reconcile billing / live rates** | `/home/syncer/Sync/atools-bench/README.md` | `PYTHONPATH=/root/atools/src python3 -m router.session_cost_report header --model "<prov>:<mod>"` & `/home/syncer/Sync/atools-bench/tools/cost_ledger.py` |

## 1. CLI Reference

```bash
# Validate manifest schema, artifact SHA-256, and adapter preflight (never prints secrets)
abench validate /root/atools/suites/r12_zero_trust_audit.yaml

# Fast preflight + optional live arithmetic ping ("Compute (17*23)+(41*19)" -> 1170)
abench probe /root/atools/suites/r12_zero_trust_audit.yaml
abench probe /root/atools/suites/r12_zero_trust_audit.yaml --only GLM53Flash_low --ping

# Inspect execution plan with zero side effects
abench run /root/atools/suites/r12_zero_trust_audit.yaml --dry-run

# Launch detached zero-token tmux queue (auto-skips existing PASS reports)
abench run /root/atools/suites/r12_zero_trust_audit.yaml --detach
abench run /root/atools/suites/r12_zero_trust_audit.yaml --only KimiK31Pro,GLM53Flash_low --force

# One-command dashboard (tmux liveness, BENCH_STOPPED banner, state.txt, results.jsonl, log tail)
abench status [suite_id]

# Cleanly stop detached session + descendant adapter processes
abench stop <suite_id>

# Regenerate Markdown batch index + token/cost summary table
abench index /root/atools/suites/r12_zero_trust_audit.yaml
```

## 2. Supported Engines & Benchmark Modes

| Adapter | Modes | Wire Behavior | When to Use |
| :--- | :--- | :--- | :--- |
| `arouter_goose` | `single-shot`, `agentic-readonly`, `agentic-workspace` | Invokes `arouter --engine goose` (isolated HOME & `compact=0.0` in single-shot; headless L1 `goose run --instructions` in agentic with `{{WORKSPACE}}` substitution, `workspace_dir` meta, `asessions` telemetry, and `git diff --stat`) | Testing Goose harness parity or multi-turn agentic workspace benchmarks |
| `litellm` | `single-shot` | `litellm.completion(..., stream=True, stream_options={"include_usage": True})`, normalizes `nvidia:` -> `nvidia_nim/`, `google:` -> `gemini/` | Multi-provider tool-free full-context runs with explicit `reasoning_effort` |
| `direct_openai_sse` | `single-shot` | Pure stdlib `urllib.request` SSE against any `/v1/chat/completions` endpoint (NVIDIA NIM, OpenRouter, OpenAI, vLLM, Ollama) | Zero-dependency zero-tool streaming (proven on NIM `glm-5.3-flash`) |
| `grok_cli` | `agentic-readonly`, `agentic-workspace` | Headless Grok CLI (`-p` or `--prompt-file`, `--output-format json|stream-json`) inside an isolated workspace copy with a hard process-group watchdog | Primary agentic adapter capturing `duration_ms`, `tool_calls`, and diffs |
| `cursor_cli` | `agentic-readonly`, `agentic-workspace` | Deprecated alias of `grok_cli` (`CursorCliAdapter` forwards to `GrokCliAdapter`) | Legacy manifests only |

## 3. Failure Semantics & Validator Exit Codes

- **Model-specific failure -> stub & advance:** writes a `FAIL` Markdown stub, logs `results.jsonl`, sends a best-effort Telegram alert via `fleet.notify.send_telegram`, sleeps `cooldown_sec`, and advances.
- **Systemic failure -> hard stop:** writes `BENCH_STOPPED.md` in `output_dir`, sets `state.txt` to `STOPPED_SYSTEMIC`, alerts Telegram, and exits `1`.

| Exit Code | Class | Scope | Meaning |
| :-: | :--- | :--- | :--- |
| `0` | `PASS` | Per-model | Output passed all byte, tool, regex, and custom hook checks |
| `41` | `SHA_MISMATCH` | **Systemic Hard Stop** | Target artifact missing or SHA-256 changed before or during run |
| `42` | `AUTO_COMPACT` | **Systemic Hard Stop** | Goose triggered unexpected auto-compaction loop |
| `43` | `OUTPUT_TRUNCATED` | Per-model | `finish_reason=length`, output-token limit hit, or visible output `< min_bytes` |
| `44` | `TOOL_ABORT` | Per-model | Model called `load_skill` / hit `max-turns` in zero-tool pass (recoverable if `allow_turn1_skill_recovery: true`) |
| `45` | `MISSING_MARKER` | Per-model | Required `require_any_patterns` / `require_all_patterns` regex not found |
| `46` | `CONTEXT_OVERFLOW` | Per-model | Tokenizer expanded input beyond provider hard context window |
| `47` | `CUSTOM_HOOK_FAIL` | Per-model | Suite `custom_python_hook` rejected output |
| `48` | `MAX_CONSEC_FAILS` | **Systemic Hard Stop** | Reached `max_consec_fails` consecutive model failures |
| `404` | `CATALOG_DRIFT` | Pre-filtered / Per-model | Known NVIDIA NIM `/v1/models` vs `/v1/chat/completions` 404 drift |
| `124` | `TIMEOUT` | Per-model | Hard wall-clock watchdog expired (protects against headless `-p` socket hangs) |

## 4. Operational Learnings Catalog (Post-Mortem of R12 Zero-Trust Campaign)

All 10 failure modes encountered during the R12 zero-trust release-gate audit (`/home/syncer/Sync/20261120T0100Z_R12_bundle.txt`, 334,739 B, ~96K baseline tokens) are encoded directly into `abench`:

1. **Infinite Goose auto-compaction (`exit 124`):** Single-shot Goose must disable auto-compaction (`GOOSE_AUTO_COMPACT_THRESHOLD=0.0`); `abench` treats any compaction log line as systemic hard-stop `rc=42`.
2. **Home-dir skill & `.goosehints` leakage under `--no-profile`:** `engines/goose.sh` isolates `HOME`/`XDG_*` in single-shot mode after loading credentials from `/root/.env`.
3. **Hard-wired Goose `load_skill` tool trap (`rc=44`):** Prefer `litellm` or `direct_openai_sse` for strictly zero-tool single-shot passes; enable `allow_turn1_skill_recovery: true` (`strip_turn1_skill_recovery: true`) with `max_turns: 2` when testing tool-eager models under Goose.
4. **Silent reasoning token exhaustion (`rc=43`):** Models like `z-ai/glm-5.3-flash` default to `reasoning_effort="max"` and can burn all 65,536 completion tokens on hidden thoughts with 0 visible bytes. Set `reasoning_effort` explicitly and inspect `reasoning.txt` sidecars + `reasoning_tokens`.
5. **Tokenizer expansion overflowing 128K (`rc=46`):** Never assume `bytes / 3.5` holds across tokenizers (`nemotron-3.5-bolt-e4b` expanded 336 KB to 170,601 tokens; `glm-5.3-flash` to 135,786). Log provider `prompt_tokens` and treat `CONTEXT_OVERFLOW` as deterministic.
6. **NIM HTTP 404 catalog drift vs transient 504s:** Pre-filter `_NVIDIA_ENDPOINT_404_MODELS` (`gemma-3-12b-it`, `gemma-3-4b-it`) immediately as clean 404 stubs; keep `concurrency=1`, `cooldown_sec=30`, and `sock_timeout_sec=600` for peak NIM load.
7. **Over-eager fail-fast vs silent stalls:** Model errors stub & advance; only systemic errors hard-stop (`BENCH_STOPPED.md` + `abench status` banner + Telegram alert). Live 30s heartbeats prevent mistaking slow MoE reasoning for hangs.
8. **Harness fairness:** Always tag `adapter`, `mode`, `thinking_note`, and token usage in Metadata headers (Mistral Large 4 improved from `3.5/10` under multi-turn `aCtl` to `5.0/10` in isolated single-shot; RAG chunking introduced false blockers on Claude Sonnet 5.5).
9. **Validator floor & escaping:** Pure Python replaces brittle nested bash heredocs; rubric regexes prevent skill-dump false `PASS`es.
10. **Secrets hygiene & zero-token orchestration:** Never babysit queues with an LLM; never read or echo `/root/.env` values. Keys load strictly in-process inside adapters.

### Empirical R12 Highlights
- **Top overall:** Gemini 4 Neon (High thinking) — `10.0/10` (sole model catching all 4 deep semantic waiver proof/probe bugs).
- **Top NIM / Open-Weight:** Kimi K3.1 Pro (`7.5/10`, zero false positives) and MiniMax M3.1 Flash (`7.0/10`); union covers `9/10` defect classes at `$0.00` on NIM.
- **Thinking-label caveat:** `glm-5.3-flash` at `reasoning_effort="low"` still spent `15,309` reasoning tokens (`44,267` chars) and scored `5.0/10` — always judge depth by logged `reasoning_tokens`.

## 5. Multi-Turn Agentic Benchmarks (`agentic-workspace`)

Use `mode: agentic-workspace` (or `agentic-readonly`) with `adapter: arouter_goose` when benchmarking multi-turn tool-calling workflows:

1. **Headless L1 Execution & Telemetry (`engines/goose.sh`):** Passing `--instructions <file>` without `--single-shot` runs `goose run --instructions` inside the L1 branch, preserving `pacer.yaml`, L1 auto-compaction (`0.50`), `sessions.db` binding, and full `asessions` telemetry (turns, tool calls, wire tokens, cache %) while exiting cleanly without a TTY. Set `params.max_turns: 0` for unlimited turns.
2. **Isolated Workspaces & `{{WORKSPACE}}` Templating:** Set `artifact.attach_mode: workspace_copy` pointing at a clean seed directory. `arouter_goose` copies it into `work_dir/runs/<slug>/workspace`, replaces every `{{WORKSPACE}}` token in `user_prompt` with that run's workspace path, and records `workspace_dir` in `extra_meta` so sequential runs never clobber live files.
3. **Validator Overrides for Agentic Runs:** `forbid_auto_compact` and `forbid_tool_abort` default to `true` (for single-shot). Always set both to `false` on multi-turn suites so legitimate tool calls or compactions do not trigger `rc=42`/`rc=44`.
4. **Slug Hygiene & `nvidia:*` `--thinking` Guard:**
   - **Never put dots (`.`) in `slug` or `--label`** (dots trigger tmux `pipe-pane` `rc=78`; use `KimiK31Pro`, not `KimiK3.1Pro`).
   - **Do not pass `thinking` on `arouter_goose` for `nvidia:*` models:** Goose `OpenAiCompatibleProvider` omits `GOOSE_THINKING_EFFORT` on the wire (`rc=2` guard active). Omit `thinking` to run default NIM reasoning; use `litellm` or `direct_openai_sse` for explicit `reasoning_effort` in single-shot suites.

```yaml
artifact:
  path: /home/syncer/Sync/bundle-audit/xc47-toolcall/workspace_template
  attach_mode: workspace_copy

validators:
  min_bytes: 200
  forbid_auto_compact: false
  forbid_tool_abort: false
  require_any_patterns: ["DOCS DONE", "DOCS FAILED"]

runs:
  - slug: KimiK31Pro
    adapter: arouter_goose
    model: "nvidia:moonshotai/kimi-k3.1-pro"
    out_filename: "xc47_KimiK31Pro.md"
    mode: agentic-workspace
    timeout_sec: 7200
    params:
      max_turns: 0
      max_tokens: 65536
```

## 6. Reference Benchmarks & Canonical Files

| Track / Suite | Mode & Adapter | Manifest & Reference Files |
| :--- | :--- | :--- |
| **Track 1: R12 Single-Shot Zero-Trust Audit** | `single-shot` (`arouter_goose`, `litellm`, `direct_openai_sse`, `cursor_cli`) | **Suite:** `/root/atools/suites/r12_zero_trust_audit.yaml`<br>**Artifact:** `/home/syncer/Sync/20261120T0100Z_R12_bundle.txt` (SHA-256 `e3699d8280e5134fdd77fa7fc05b19b5560896bec4d1b42fa3515ea866c8d542`)<br>**Outputs & Index:** `/home/syncer/Sync/bundle-audit/` (`REGISTRY.md`, `single-shot/wave1_scored/`, `single-shot/wave2_nim_scored/`, `memos/`) |
| **Track 2: XC4-7 Multi-Turn Tool-Calling** | `agentic-workspace` (`arouter_goose`, headless L1, `cooldown_sec: 60`) | **Suite:** `/root/atools/suites/xc47_nim_toolcall.yaml`<br>**Brief:** `/home/syncer/Sync/20261120T0050Z_PS5-3_to_XC4-7_DOCS_BRIEF.md`<br>**Workspace Template (pre-XC4-7, 335 rows):** `/home/syncer/Sync/bundle-audit/xc47-toolcall/workspace_template/`<br>**Read-Only Worktree (`d3da26c`):** `/tmp/xc47-wt-d3da26c`<br>**Wave 1 Baseline Memo:** `/home/syncer/Sync/bundle-audit/memos/PS5-3-XC4-7_MODEL_BENCHMARK_MEMO.md`<br>**Wave 2 Outputs:** `/home/syncer/Sync/bundle-audit/xc47-toolcall/wave2_nim_clean/` (workspaces in `/tmp/abench-xc47_nim_toolcall/runs/<slug>/workspace`) |
| **Track 3: `atools` Rust Migration (`wave1a`–`wave3a`)** | `agentic-workspace` (`arouter_goose` via `tools/run_wave_bench.sh`) | **Guide:** `/home/syncer/Sync/atools-bench/README.md`<br>**Audit Protocol:** `/home/syncer/Sync/atools-bench/AUDIT_PLAYBOOK.md`<br>**Index & Runs:** `/home/syncer/Sync/atools-bench/REGISTRY.md`, `/home/syncer/Sync/atools-bench/runs/<wave>/`<br>**Memos:** `/home/syncer/Sync/atools-bench/memos/` |
| **Smoke Rehearsal (Multi-Engine)** | `single-shot` + `agentic-readonly` | **Suite:** `/root/atools/suites/rehearsal_r46_smoke.yaml`<br>**Fixture:** `/root/atools/fixtures/bench/r46_mini_evidence.txt` |

## 7. Using `abench` via `abash`

When triggering long runs via `abash`, always pass `--detach` so the `abash` script returns immediately while the detached `tmux` session (`abench-<suite_id>`) runs the queue cleanly:

```bash
abench validate /root/atools/suites/r12_zero_trust_audit.yaml
abench run /root/atools/suites/r12_zero_trust_audit.yaml --detach
abench status r12_zero_trust_audit

# Track 2 (multi-turn agentic-workspace)
abench validate /root/atools/suites/xc47_nim_toolcall.yaml
abench run /root/atools/suites/xc47_nim_toolcall.yaml --detach
abench status xc47_nim_toolcall
```
