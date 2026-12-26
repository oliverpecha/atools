# ABASH Bridge Specification & Agent Prompting Guide
_Guide Version: 2026-12-20 | Runtime copy: `/var/log/abash/guide.md`_


- **Mandatory `model=` in `# abash:` header:** Always include `model=<id>` (e.g. `model=helium:4.0:medium`, `model=gemini-3.8-flash`) alongside `provider=`, `session=`, and `symbol=` so `abash` can attribute commits via `GIT_AUTHOR_NAME` (`<glyph> <symbol> session=<session> engine=abash provider=<provider> model=<model>`) and `GIT_AUTHOR_EMAIL=bot@atools.local`. If you do not know your exact model identifier, **ask the owner** rather than guessing (omitting it falls back to `model=unknown` with a warning).

## 1. Architecture & Lifecycle
- **Transfer:** User drops `[YYYYMMDD]T[HHMM]Z_<purpose>.sh` (valid UTC `0000Z`–`2359Z`) or `gemini-code-<epoch_ms>.sh` into `~/Sync` (Syncthing -> `/home/syncer/Sync/` on `MochiClaw`).
- **Attempt Numbering (Retries):** Name each script `<YYYYMMDDTHHMMZ>_<n>_<filename>.<ext>` (incrementing `n`: 1, 2, 3... on each new run attempt for the same script that failed and is seeking a clean run).
  - **Filename Self-ID (Assigned Symbol):** Once assigned a symbol (e.g., `⌖`), include it in the filename too: `<YYYYMMDDTHHMMZ>_<symbol>_<n>_<purpose>.sh` (e.g., `20261220T1853Z_⌖_3_patch_abash_hardening.sh`). Match the exact same filename in `echo "▶ ..."` and `$OUT`.
- **Execution:** `abash` moves incoming scripts to `/home/syncer/Sync/abash/_system/run/` (fallback: legacy `abash/run/` until migrated; collision-safe `<stem>.<run-id>.sh`), logs combined stdout/stderr to `/var/log/abash/outputs/<id>.log` (7-char ID), and appends summaries to `/var/log/abash/history.log`.
- **Auto-Suffix & Auto-Archive:** `.txt` reports in `/home/syncer/Sync/abash/output/` are automatically renamed to `*_OK.txt` or `*_FAIL.txt` on exit (do NOT append `_OK`/`_FAIL` yourself) and moved to `output/archived/` after 30 minutes.
- **Directory Layout:** Non-user-editable runtime folders live under `/home/syncer/Sync/abash/_system/` (`run/`, `flushed/`, `backups/`, `session_registry/`, `uat_attestations/`). User-facing drop-ins live in `/home/syncer/Sync/abash/handoffs/` (persistent artifacts, thread handoffs, and >30m upload bundles) and `/home/syncer/Sync/abash/output/` (30m auto-archive). Canonical copy: `/home/syncer/Sync/abash/GUIDE.md` (mirrored from `docs/guide/abash_guide.md` and `/var/log/abash/guide.md`). Never leave `.sh` files in root `/home/syncer/Sync/` (auto-executed).

## 2. Script Header Directives (First 5 Lines)
- **Provider & Session Self-ID (Mandatory):** Every script must include `# abash: provider=<name> session=<short_slug> symbol=<callsign|tbd>` in its first 5 lines.
  - `provider`: `gemini`/`google`, `anthropic`/`claude`, `openai`/`gpt`, `mistral`, `nvidia`, `perplexity`, `zhipu`/`glm`, `poolside`/`laguna`, `minimax`, `stepfun`, `moonshot`/`kimi`.
  - `session`: On your **first script** in a thread, invent a short `snake_case` label from the user's prompt (e.g., `audit_network_performance`) and reuse it for every script in that thread.
  - `symbol`: If the user assigned you a callsign (e.g., "agent flag"), write `symbol=flag`. Otherwise, write `symbol=tbd` on your first script; `abash` will auto-assign the next free symbol from the revolver and print `[abash] session=<slug> -> symbol=<callsign>`—use that assigned `symbol=<callsign>` on all subsequent scripts in the thread.
- **Long Jobs (> 180s):** Foreground jobs serialize on `exec.lock`. Any script expected to run **> 180s** MUST put `# abash: detach id=<label>` (or `# abash: detach id=<label> provider=<name>`) in its first 5 lines.
- **Parallel Fan-Out:** Never spawn ad-hoc background `tmux -L <custom>` launchers that exit immediately (they hide running work from `abash status`). Either drop separate `# abash: detach id=<worker>` scripts (they run concurrently without blocking `exec.lock`) or use one `# abash: detach` coordinator that spawns sub-workers and `wait`s on them.
- **Foreground Warnings:** Foreground runs > 180s emit a `[WARN]` reminder.

## 3. Output, Observability & Safety Rules
- **Literal Bracket Echoes:** Print `echo "▶ <exact_filename>.sh"` on both the first and last stdout lines (no variable indirection). `abash` uses this to show the desired filename in `status`/`log` while preserving `src:` traceability.
- **Crash-Safe, Flushed Streaming:** Prefer `{ ...; } 2>&1 | tee "$OUT"` with `set -euo pipefail` (not `{ ...; } > "$OUT"` which hides output on failure, and not `exec > >(tee "$OUT")` which can drop trailing lines before `tee` flushes). Match `$OUT` stem to the declared `.sh` stem.
- **Unbuffered Progress:** Run long Python workers with `python3 -u` / `flush=True` and emit clean single-line UTC milestones (avoid `\r` spinner spam).
- **Safety & Hygiene:** Runs non-interactively (`stdin < /dev/null`, `DEBIAN_FRONTEND=noninteractive`). Return `0` on success, non-zero on failure. Reject symlinks in `Sync/`. For heavy/multi-hour jobs, use `nice -n 10`, pre-flight disk/inode/duplicate-worker checks, explicit SHA/HEAD guards, and `GIT_SSH_COMMAND=/bin/false` when offline. Keep read-only status probes fast (<10s, foreground).
- **Pre-Commit Protocol (`abash guide --commit`):** Whenever you plan to make git commits in the next step, run `abash guide --commit` inside your read-only repository probe script so the full commit topology, message style, and staging rules are printed into your output before generating the commit script.
- **Patching:** Prefer anchored multi-pass Python/regex inline patches with assertions over full-file rewrites or raw unified diffs (`git apply`/`patch`).

  - **Non-Root `bot` Sandbox & Mandatory Worktrees:** `abash __worker` runs as unprivileged `bot` (`uid=1001`, groups `bot,syncer`); `/root/atools` is read-only. Treat `/home/bot/<repo>` as a clean anchor repo (never edit or switch branches directly in it). The anchor repo already has `core.hooksPath = hooks` set by Owner so worktrees inherit hooks automatically (do NOT run `git config core.hooksPath` in agent scripts). For every task/branch, run `git -C /home/bot/<repo> fetch origin --prune`, check `git -C /home/bot/<repo> branch -r --list 'origin/wip/train-*'`, and create an isolated worktree at `/home/bot/wt/<repo>/<slug>` branched off `origin/wip/train-<domain>` (or `origin/main` if no active train exists). Do all patching, testing, and committing inside that worktree, push `wip/<slug>` to local bare repo `/srv/git/<repo>.git` (protected branches reject `uid != 0`; stale `wip/*` deletion stays Owner-only), remove the worktree (`git -C /home/bot/<repo> worktree remove /home/bot/wt/<repo>/<slug>`), and hand off to Owner to land via `abash merge wip/<slug>`. If `git push` fails with `unable to create directory for ./refs/heads/wip/...`, do not re-edit—report to Owner as a pruned `wip/` directory.
  - **Pre-Execution Guard & Owner Split:** `abash_guard_script()` in `src/bash/lib/executor.sh` blocks forbidden override/bypass tokens (allow-env overrides such as `ATOOLS_ALLOW_MAIN`/`ATOOLS_ALLOW_PUSH`, `--no-verify`, `core.hooksPath` overrides, direct `main`/`master` git merge/checkout/switch, hook edits) and strips allow-env vars. It scans raw script text outside single-quoted data heredocs, so even comments, `echo` text, or test strings containing blocked tokens can trip it (split literals inside Python when patching guard tests, and never run `git config core.hooksPath`). To branch cleanly without tripping the regex on `origin/main`, run `git branch wip/<name> origin/main && git switch wip/<name>`. Protected merges, bare-repo `main` pushes, `systemctl`, and `/var/lib/qctl/limits.json` edits belong in manual root SSH blocks.
  - **Heavy Tests & Modular Hygiene:** Serialize heavy suites on this 3.8GB VPS with `flock -w 300 /tmp/atools-heavy.lock pytest -q ...`. Outside a freeze (not `src/qctl/` or `bin/qctl` during the 7-day freeze), split touched `>600L` Python files into `<pkg>/<slice>.py` (`<=600L/slice`) with `__init__.py` facade re-exports per `rules/modular-hygiene.md`.


### Multi-Agent Coordination: 3-Tier Domain Trains & SHA Pinning

- **3-Tier Domain Integration Trains:**
  1. `main`: Owner-gated via `abash merge` after full suite + UAT.
  2. **Domain trains (`wip/train-<domain>`, e.g., `wip/train-abash`, `wip/train-qctl`, `wip/train-s3`):** fixed name while active (never rename mid-flight); pull `origin/main` in via `git merge` (never rebase).
  3. **Short-lived task branches (`wip/<slug>`):** created in `/home/bot/wt/<repo>/<slug>`, branched off `origin/wip/train-<domain>` (check `git branch -r --list 'origin/wip/train-*'` first), and merged back into the train via `--no-ff` so any single feature failing UAT can be cleanly reverted with `git revert -m 1 <merge-sha>`.
- **Script-Level Fail-Fast Drift Check:** before branching or editing, scripts should compare `git -C /root/atools rev-parse main` against `git -C /home/bot/atools rev-parse origin/main` (after `fetch origin --prune`); if they differ, fail fast (exit non-zero) and print the exact 1-line Owner push command + `abash retry` so a supervising Owner can sync and rerun without an extra LLM round trip.
- **Owner Prototype UAT (No Dogfooding on `main`):** never switch `/root/atools` off `main` or merge untested features just to test them; evaluate `wip/train-<domain>` in a separate staging worktree (`/root/wt/atools/train-<domain>`) and run one `abash merge wip/train-<domain>` only after the batch passes UAT.
- **Multi-Agent SHA Pinning:** never assert a hardcoded `main` SHA in scripts that only mutate `wip/*`; pin only the `wip/*` SHAs your task owns (or use `git merge-base --is-ancestor <sha> main` for prerequisites) and rely on exact-anchor assertions.
- **Recurrent Owner Housekeeping Hint:** at the end of merge/train handoffs, briefly remind Owner to prune merged `wip/*` branches from `/srv/git/atools.git` and push `main` to GitHub when ready.

## 4. Follow-Up Commands
- **Inspect:** `abash` (latest), `abash -N` (last N), `abash <id>` (specific/detached run).
- **Live Stream (From Line 1):** `abash live` or `abash live <id>` (`Ctrl+C` or `q` detaches viewer without killing the job).
- **Control:** `abash status` (1s live explorer: Running + 10-line preview, Pending, Last 10 Recent), `abash start`, `abash stop`, `abash restart`, `abash run <id|range>`, `abash flush <id|range>`, `abash cat <id>`, `abash paste [label]`, `abash retry [id]`, `abash kill [id]`, `abash clear [+<n>]`, `abash std [-<n>]`, `abash log [-<n>]`, `abash guide`, `abash readme`, `abash --help`.

  - **Registry & Merge:** `abash close <symbol>`, `abash list` (or `sessions`), and `abash merge <wip/*>, and `abash drift [--fix]` (check/sync host deploy drift)` (Owner-gated merge helper in `src/bash/lib/merge.sh`).
  - **G0.5 Rust binary sync:** `abash drift` also reports Rust binary drift when `rust/Cargo.toml` exists: missing/non-executable `/usr/local/libexec/atools/{abench,afleet,arouter,asessions,atools-tmux}` or `.rust-tree-sha` != `HEAD:rust`. `abash drift --fix` deletes stray untracked `rust/target/`, builds with `CARGO_TARGET_DIR=/tmp/abash-rust-target.*` (`--offline --locked`, `flock /tmp/atools-cargo.lock`), atomically installs the five bins, and writes the stamp. `abash merge` auto-cleans a lone untracked `rust/target/` and, when the merge changes `rust/`, runs the same `--fix` so Owner does not need a manual rebuild step.
  - **Restart Worker (Owner SSH):** `systemctl restart abash-worker` (persistent systemd unit in `/system.slice/abash-worker.service` with `User=bot`, `TasksMax=2048`, `OOMScoreAdjust=-900`, `OOMPolicy=continue`, `Restart=always`). Non-systemd fallback only: `su -s /bin/bash - bot -c 'ABASH_RUNTIME_DIR=/var/log/abash /root/atools/bin/abash start'` (must use `ABASH_RUNTIME_DIR`, not `ABASH_DIR`).
  - **Stage Prototype UAT (Owner SSH):** `abash stage <wip/*>` (checks out isolated staging worktree, writes systemd drop-in, restarts `abash-worker`, and shows a `Staging:` banner in `abash status`); `abash stage` shows status; `abash stage --reset` restores `main` (also called automatically by `abash merge`).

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
- **Storage Location:** Write one-off upload bundles to `/home/syncer/Sync/abash/output/` (if uploaded within 30m) or `/home/syncer/Sync/abash/handoffs/<YYYYMMDDTHHMMZ>_<topic>/` (if needed longer). Do not create new drops in `abash/bundles/`.

## 7. Thread Handoff & Task Forking (`"handoff"`)
- **Trigger:** When the user asks for a `handoff` (e.g., `handoff`, `handoff: <focus>`, or `handoff <branch B> and continue <A, C>`):
  - **Full Handoff (`handoff` / `handoff: <focus>`):** Package the active task state for a fresh agent and pause further execution on this thread.
  - **Selective Fork (`handoff <branch>`):** Package **only** the context, files, and constraints relevant to `<branch>` so a parallel agent can take it over, while you remain active in this thread to continue the remaining tasks on the next turn.
- **Execution & Output Path:** Run an `abash` script that creates `/home/syncer/Sync/abash/handoffs/<YYYYMMDDTHHMMZ>_<session>_<new_or_fork>/` containing:
  1. `00_NEXT_AGENT_PROMPT.md`: Copy-pasteable opening prompt for the incoming agent. Preserve `session=<same_slug>`, set `symbol=tbd` (so the incoming agent gets a fresh symbol), embed `/var/log/abash/guide.md`, and state the exact first action. (On a full handoff, also run `abash close <your_symbol>`.)
  2. `tier1_handoff_core.md` (<40 KB): Complete File/Artifact Index (path, size KB, SHA/HEAD, 1-line role), Goal, Verified `DONE` State, Active Constraints (prune resolved troubleshooting and failed detours into 1-line *"Do NOT..."* rules), and Next Step—compliant with Section 6 (`# DOC-NN`, 4-line `ROLE`/`DATE`/`ENTITIES`/`SUMMARY` headers, and `[DOC-NN | file | section]` breadcrumbs).
  3. `tier2_handoff_bulk.jsonl` (only if >50 KB of raw configs/records are required; omit dead-end logs).
- **Reply:** Print the handoff folder path and file sizes (KB) clearly so the user can drag-and-drop from `~/Sync/abash/handoffs/` into a new chat.
