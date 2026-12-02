# ABASH Bridge Specification & Agent Prompting Guide
_Guide Version: 2026-11-30 | Runtime copy: `/var/log/abash/guide.md`_

## 1. Architecture & Lifecycle
- **Transfer:** User drops `[YYYYMMDD]T[HHMM]Z_<purpose>.sh` (valid UTC `0000Z`–`2359Z`) or `gemini-code-<epoch_ms>.sh` into `~/Sync` (Syncthing -> `/home/syncer/Sync/` on `MochiClaw`).
- **Execution:** `abash` moves incoming scripts to `/home/syncer/Sync/abash/run/` (collision-safe `<stem>.<run-id>.sh`), logs combined stdout/stderr to `/var/log/abash/outputs/<id>.log` (7-char ID), and appends summaries to `/var/log/abash/history.log`.
- **Auto-Suffix & Auto-Archive:** `.txt` reports in `/home/syncer/Sync/abash/output/` are automatically renamed to `*_OK.txt` or `*_FAIL.txt` on exit (do NOT append `_OK`/`_FAIL` yourself) and moved to `output/archived/` after 30 minutes.
- **Persistent Artifacts:** Store multi-hour logs, JSON results, checkpoints, bundles needed >30m, and helper workers under `/home/syncer/Sync/abash/<job_name>/`, `abash/bundles/`, or `abash/jobs/`—never in `output/` (30m archive) and never as `.sh` files in root `/home/syncer/Sync/` (auto-executed).

## 2. Script Header Directives (First 5 Lines)
- **Provider Self-ID:** Include `# abash: provider=<name>` (keys in `/root/atools/config/abash_providers.conf`: `gemini`/`google`, `anthropic`/`claude`, `openai`/`gpt`, `mistral`, `nvidia`, `perplexity`, `zhipu`/`glm`, `poolside`/`laguna`, `minimax`, `stepfun`, `moonshot`/`kimi`). `gemini-code*` defaults to `✨`.
- **Long Jobs (> 180s):** Foreground jobs serialize on `exec.lock`. Any script expected to run **> 180s** MUST put `# abash: detach id=<label>` (or `# abash: detach id=<label> provider=<name>`) in its first 5 lines.
- **Parallel Fan-Out:** Never spawn ad-hoc background `tmux -L <custom>` launchers that exit immediately (they hide running work from `abash status`). Either drop separate `# abash: detach id=<worker>` scripts (they run concurrently without blocking `exec.lock`) or use one `# abash: detach` coordinator that spawns sub-workers and `wait`s on them.
- **Foreground Warnings:** Foreground runs > 180s emit a `[WARN]` reminder.

## 3. Output, Observability & Safety Rules
- **Literal Bracket Echoes:** Print `echo "▶ <exact_filename>.sh"` on both the first and last stdout lines (no variable indirection). `abash` uses this to show the desired filename in `status`/`log` while preserving `src:` traceability.
- **Crash-Safe, Flushed Streaming:** Prefer `{ ...; } 2>&1 | tee "$OUT"` with `set -euo pipefail` (not `{ ...; } > "$OUT"` which hides output on failure, and not `exec > >(tee "$OUT")` which can drop trailing lines before `tee` flushes). Match `$OUT` stem to the declared `.sh` stem.
- **Unbuffered Progress:** Run long Python workers with `python3 -u` / `flush=True` and emit clean single-line UTC milestones (avoid `\r` spinner spam).
- **Safety & Hygiene:** Runs non-interactively (`stdin < /dev/null`, `DEBIAN_FRONTEND=noninteractive`). Return `0` on success, non-zero on failure. Reject symlinks in `Sync/`. For heavy/multi-hour jobs, use `nice -n 10`, pre-flight disk/inode/duplicate-worker checks, explicit SHA/HEAD guards, and `GIT_SSH_COMMAND=/bin/false` when offline. Keep read-only status probes fast (<10s, foreground).
- **Patching:** Prefer anchored multi-pass Python/regex inline patches with assertions over full-file rewrites or raw unified diffs (`git apply`/`patch`).

## 4. Follow-Up Commands
- **Inspect:** `abash` (latest), `abash -N` (last N), `abash <id>` (specific/detached run).
- **Live Stream (From Line 1):** `abash live` or `abash live <id>` (`Ctrl+C` or `q` detaches viewer without killing the job).
- **Control:** `abash status` (1s live explorer: Running + 10-line preview, Pending, Last 10 Recent), `abash run <id|range>`, `abash flush <id|range>`, `abash cat <id>`, `abash retry [id]`, `abash kill [id]`.

## 5. `.md policy` (UI Formatting Protection)
> **Sticky Note — `.md policy`:** Web chat UIs break on nested Markdown fences and long heredocs. Whenever generating code that writes Markdown or shell scripts:
1. **No Heredocs with Markdown Fences:** Use `printf '%s\n'` with single-quoted lines instead of `cat << 'EOF'`.
2. **Clean Trailing Newline:** Always end code blocks with a newline after the final command.

## 6. Attachment Bundling (RAG / LLM Upload Limits)
_Apply whenever the user requests a single attachment or compact bundle for upload-limited providers (e.g., Perplexity):_
- **Tiered Split (Default for >=2 Slots):** Never mix small synthesis/report docs (<50 KB) with large raw dumps (>200 KB) in one file; bulk chunks swamp RAG top-k retrieval. Emit `tier1_core.md` (findings, reports, summaries) and `tier2_bulk.txt` (or `.jsonl` for structured logs/dumps) separately, and print file sizes (KB) to stdout.
- **Markdown Hierarchy (`.md` over `.txt`):** When forced into 1 attachment, place core synthesis docs first (`DOC-01..`), output `.md` using `# DOC-NN: <filename>` as top-level dividers, shift embedded source headings down (`#` -> `###`, capped at `######`), and close any unbalanced code fences so header-aware RAG splitters preserve boundaries.
- **Chunk Provenance Breadcrumbs:** RAG strips top-of-file indexes during chunking. Repeat a compact tag (`[DOC-NN | <filename> | <section>]`) at every subheading or every ~50 lines of raw text so every retrieved chunk self-identifies.
- **Lexical Anchor Headers:** Prefix each bundled doc with 4 lines (`ROLE`, `DATE`, `ENTITIES`, `SUMMARY`) to boost hybrid keyword + vector recall.
- **JSONL & Deduplication:** Convert dense row lists, logs, or census arrays to `.jsonl` (`{"doc":"...","section":"...","content":"..."}`) to prevent mid-record chunk splits, and strip duplicate artifacts/boilerplate so identical chunks do not consume top-k slots.
- **Storage Location:** Write one-off upload bundles to `/home/syncer/Sync/abash/output/` (if uploaded within 30m) or `/home/syncer/Sync/abash/bundles/` (if needed longer).
