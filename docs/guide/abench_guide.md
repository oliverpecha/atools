# `abench` — Multi-Engine Model Benchmarking Operator Guide

`abench` is a deterministic, zero-orchestrator-token benchmarking harness integrated into `/root/atools` (`/root/.local/bin/abench`, `/usr/local/bin/abench`). It runs versioned YAML/JSON benchmark suites across multiple engines with SHA-256 tamper protection, auto-resume, 30s streaming heartbeats, structured failure classification, and Telegram alerts via `fleet.notify`.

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
| `arouter_goose` | `single-shot`, `agentic-readonly`, `agentic-workspace` | Invokes `arouter --engine goose` (isolated HOME & auto-compact disabled in single-shot; isolated workspace copy + `git diff --stat` in agentic) | Testing Goose harness parity or Goose agentic runs |
| `litellm` | `single-shot` | `litellm.completion(..., stream=True, stream_options={"include_usage": True})`, normalizes `nvidia:` -> `nvidia_nim/`, `google:` -> `gemini/` | Multi-provider tool-free full-context runs with explicit `reasoning_effort` |
| `direct_openai_sse` | `single-shot` | Pure stdlib `urllib.request` SSE against any `/v1/chat/completions` endpoint (NVIDIA NIM, OpenRouter, OpenAI, vLLM, Ollama) | Zero-dependency zero-tool streaming (proven on NIM `glm-5.3-flash`) |
| `cursor_cli` | `agentic-readonly`, `agentic-workspace` | Headless `agent -p --output-format json|stream-json` inside isolated workspace copy with hard process-group watchdog | Agentic/codebase benchmarks capturing `duration_ms`, `tool_calls`, and diffs |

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

## 5. Using `abench` via `abash`

When triggering long runs via `abash`, always pass `--detach` so the `abash` script returns immediately while the detached `tmux` session (`abench-<suite_id>`) runs the queue cleanly:

```bash
abench validate /root/atools/suites/r12_zero_trust_audit.yaml
abench run /root/atools/suites/r12_zero_trust_audit.yaml --detach
abench status r12_zero_trust_audit
```
