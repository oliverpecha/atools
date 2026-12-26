# AROUTER Developer Readme & Agent Extension Contract

Internal layout and rules for `arouter` (`bin/arouter`, `rust/crates/arouter/`, `rust/crates/asessions/`, `engines/`).

> **MANDATORY DIRECTIVE FOR ALL AI AGENTS:**
> If you modify arouter launch, resume, labels, canonical storage, or explorer ACTIVE rows, you **MUST** keep `docs/guide/arouter_guide.md` and `docs/guide/arouter_readme.md` synchronized, and keep `asessions` help/guide in agreement (`docs/guide/asessions_*.md`).

---

## 1. Filesystem Map

| Component | Path |
|---|---|
| Entrypoint CLI | `atools/bin/arouter` |
| Rust Router CLI | `atools/rust/crates/arouter/` |
| Spawn / resume / ps / logs | `atools/rust/crates/arouter/src/process/` |
| Tier & engine config | `~/.atools/arouter/config.json` (`rust/crates/arouter/src/config.rs`) |
| Canonical session storage | Non-root / `HOME != /root`: `~/.atools/sessions/<canonical_id>/`; root: `/var/log/atools/sessions/<canonical_id>/` (`rust/crates/asessions/src/storage/`; override `ATOOLS_SESSIONS_ROOT` or `config.json` `sessions_root`) |
| Adapter env-file fallback | `/etc/atools/uid-$EUID.env` → `$HOME/.env` → `/root/.env` (`ATOOLS_ENV_FILE` wins; `engines/grok.sh`, `engines/libexec/goose_env.sh`) |
| Root auth sync helper | `atools/bin/atools-sync-agent-auth` (root-only copy of `/root/.grok/auth.json` into agent homes) |
| Session reader & SQLite adapters | `atools/rust/crates/asessions/src/reader/` |
| `asessions` CLI & explorer | `atools/rust/crates/asessions/` |
| Telegram notify & topic ledger | `atools/rust/crates/afleet/` (`/var/log/atools/telegram_topics_ledger.jsonl`) |
| Telegram daemon, commands & TUI parser | `atools/rust/crates/afleet/` |
| Engine adapters & recipes | `atools/engines/*.sh`, `atools/engines/recipes/*.yaml` |
| Pod FS & digest helpers | `atools/engines/libexec/pod_fs.py`, `digest_tool.py`, `credential_exec.sh` |
| Grok CLI sessions | `~/.grok/sessions/` and `~/.grok/agent-host/sessions/` (primary) |
| Legacy Cursor chats (read-only) | `~/.cursor/chats/*/<uuid>/` (`meta.json`, `store.db`) |
| Goose native SQLite store | `~/.local/share/goose/sessions/sessions.db` |

Canonical `meta.json` keys (`schema_version=1`): `id`, `label`, `session`, `name`, `engine`, `engine_session_id`, `chat_id`, `session_id`, `parent_id`, `tier`, `model`, `watchdog`, `prompt`, `status`, `start_time`, `artifacts` (`meta_json`, `transcript_jsonl`, `console_log`, `exit_code`, plus L2 `digest_txt` / `authoritative_log`).

---

## 2. Label vs Engine Name & 1-to-1 Uniqueness

- **Label** (`--label`, alias `--name`): unique arouter session tag (short flags rejected). Default new run: `arun-<tier>-<epoch>`. Default agent-origin resume: `none-<uuid8>`.
- **1-to-1 Enforcement**: `spawn_detached_session` rejects duplicate active tmux labels or existing canonical labels with exit code `73` (`EX_CANTCREAT`) before creating metadata.
- **Parent-Child Provenance**: When a child spawn with a distinct label inherits `ATOOLS_CANONICAL_ID` from a parent L1 session, `storage.py` records `parent_id` and mints a fresh canonical ID. `parent_id` is lineage only: `execution_class` stays `L1` unless the label ends in `-L{n}` with `n > 1`. Telegram still omits a dedicated Forum Topic for children with `parent_id`. Goose pod isolation remains the `-L2`+ suffix plus `FILES:`/`TASK:`/`VERIFY:`.
- **Engine Name**: Native title (`meta.json` `title` for Grok or `sessions.name` for Goose), shown as explorer **NAME** via `pick_display_name`. Generated labels (`resume-*`, `agent-resumed-*`, `none-*`, `arun-*`) are excluded from friendly display names. Legacy `~/.cursor` titles are read-only.

---

## 3. Resume Contract

`resume_tracked_session`:

1. Resolve native transcript/session path (`resolve_session_path` — supports Grok sessions under `~/.grok` and virtual `goose:<id>` URIs; legacy Cursor JSONL/SQLite under `~/.cursor` is read-only).
2. Pick or reuse canonical label (`resolve_resume_session_name` via `engine_session_id` / `chat_id` / `resumed_from`).
3. `resume_tier_and_model(old)`:
   - arouter tiers `cheap|balanced|smart|auto` (and `acheap` aliases) → keep tier, pass `--model`.
   - otherwise → stored/listed tier `none`, do **not** pass `--model`.
4. Dispatch:
   - **Grok**: Grok CLI inside tmux + watchdog (default 8h). `--engine cursor` is a retired alias that routes to `grok`. Legacy `~/.cursor` transcripts are read-only and are not resumed as live Cursor sessions.
   - **Goose L1**: `goose session --resume --name <id>` with SQLite-backed turn telemetry and TUI prompt injection.
   - **Goose L2+ (`-L2`+)**: Warm workspace continuation over preserved pod directory without replaying stale SQLite chat history.
5. Attach defaults to the stream proxy at the live follow-up box (Ctrl+C opens shell / resume / kill / asessions; `-t/--tmux` is raw PTY). `asessions --resume` prints the audit header and last 3 user turns first.

---

## 4. L1/L2 Sandboxed Pod Contract (`engines/goose.sh`)

- **L1 (`pacer.yaml`)**: Runs on host workspace, dispatches `-L2` workers, and polls digests in a single blocking loop.
- **L2+ (`runner.yaml` / `retriever.yaml`)**: Executes inside an isolated transient systemd unit (`systemd-run`) with ephemeral worker UIDs, concurrency semaphore (exit `75` on saturation), allowlisted host-to-pod staging (`pod_fs.py` with TOCTOU drift guard), network-isolated host verification (`PrivateNetwork=yes`), secret redaction (`digest_tool.py` / `storage.py`), and 2-gate digest validation.

---

## 5. Multi-Engine Telemetry, Errors & `asessions` Governance

- **Live Telemetry Dispatch**: `get_session_turn_telemetry(..., engine=)` routes empty-transcript Goose L1 sessions to `match_goose_session_for_arouter` (SQLite `sessions.db`). Grok transcript parsing is primary; legacy Cursor JSONL parsing stays isolated and read-only.
- **Error Turn Isolation**:
  - `strip_tui_chrome_lines(..., engine=)` preserves Goose `"Ran into this error: ..."` text rather than matching the legacy Cursor `_TOOL_TRACE_RE`.
  - User turns reset `last_msg = None` so `_busy_tick` (`💭 Pre-tool`) never leaks a prior turn answer.
  - SQLite `type="error"` blocks and live pane API errors set `is_error=True` without incrementing `agent_turns`, rendering `❌ Error · turn blocked` and `⚠️` topic status.
- **`asessions` UID Governance**: `list_sessions()` and interactive explorer `history()` call `get_all_history_records(..., strict=False)` so pre-existing duplicate legacy labels do not crash table rendering, while direct API/label resolution remains strictly fail-closed (`AmbiguousSessionError`).
- **Pytest Isolation**: `ATOOLS_NOTIFY_DISABLE=1` and pytest detection in the Rust `afleet` notify path block live `api.telegram.org` calls and ledger writes during test runs.

---

## 6. CLI Flags That Must Stay Aligned

| Flag | Meaning |
|---|---|
| `--engine` | Target engine (`goose`, `grok`, `codex`, `claude`, `agy`, `aider`, `vibe`; `cursor` is a retired alias that routes to `grok`) |
| `--label`, `--name` | Label (arouter). Short flags `-l`/`-n` rejected (depth suffixes `-L0`/`-L1`/`-L2`+ are strict uppercase only) |
| `--role <name>` | Semantic role metadata (`ATOOLS_ROLE`, persisted as `role` in foreground & detached session JSON; full `actl`/`qctl`/`asessions`/`afleet` `--role` cutover scheduled in `TSUITE-P2 >= 2026-12-29`) |
| `--detach` | Do not attach/stream (short flag `-d` rejected) |
| `--worktree-mode` | Git worktree cwd (`ATOOLS_WORKTREE_MODE=1`; Goose skips `pod_fs`, preserves `.git`; subworkers exit `64`) |
| `--sandbox-deny <PATH>` | Repeatable deny overlay (`TemporaryFileSystem=<PATH>:ro`) |
| `--sandbox-ro <PATH>` | Repeatable read-only bind (`BindReadOnlyPaths`) |
| `--sandbox-rw <PATH>` | Repeatable read-write bind (`BindPaths`) |
| `--profile-home <PATH>` | Persistent role HOME bound read-write |
| `--timeout` | Watchdog (`off` / `0` disables; bare int = minutes; Goose `RuntimeMaxSec` follows this) |
| `--model` | Direct `<model>` or `<provider>:<model>` target |
| `--thinking` | Thinking level (`none`, `minimal`, `low`, `medium`, `high`; clamped per model, L1 ≥ medium, L2 = low) |
| `--turns`, `--max-turns` | Max turn budget (`0` or `unlimited` omits `--max-turns`) |
| `--actions`, `--max-actions` | Max turn/action budget (`0` or `unlimited` omits `--max-turns`; short flags `-a`/`-m` rejected) |
| `--single-shot` | Run pure 1-turn tool-free full-context pass (`single_shot.yaml`, `ATOOLS_SINGLE_SHOT=1`) |
| `--instructions <path>` | File path for large single-shot prompt/context (`ATOOLS_INSTRUCTIONS_FILE`, up to 4 MB) |
| `config` / `--config` | Interactive engine, tier, turn, and timeout configuration |
| `--guide` / `guide` | Print `docs/guide/arouter_guide.md` |
| `--readme` / `readme` | Print this file |
| `--help` | Short help (not the guide) |
| `logs <session> --wiretap` / `fleet wiretap <id\|label>` | Inspect canonical per-session `<id>/tg_wire.jsonl` (or global `ATOOLS_TELEGRAM_AUDIT_LOG`, `--raw`/`--md`/`--limit N`) |

`asessions -l` is **`--list`**, not label. `asessions` label flag is `--label` (aliases `-n`/`--name` except `asessions rm -n` = dry-run).

---

## 7. Help / Guide / Readme Purity & Depth Sweep

- `--help`, `--guide`, and `--readme` must never spawn tmux, create metadata, or mutate config.
- When help text changes, update `bin/arouter` `show_help`, `rust/crates/arouter/src/cli/help.rs`, and both guide files.
- Depth suffix `-L{n}` with `n > 1` suppresses Forum Topic creation (`telegram_transmit_allowed` / `purge_deep_level_topics` in the Rust `afleet` notify path) and groups under **ACTIVE SUB** in `asessions`.

---

## 8. Execution Levels, L2 Dispatch & Fleet Wiretap Sync

- **L0 / L1 / L2 Limits, Auto-Compaction, Unlimited Turns & Single-Shot Mode**: L0/L1 run on host (`goose session`, turns default `50` / cap `100`, no auto-exit; `-L0` skips `pacer.yaml` and defaults `GOOSE_AUTO_COMPACT_THRESHOLD=0.80`, while `-L1`/unlabeled defaults to `0.50`). L2/L3+ run in transient systemd unit `atools-runner-<label>` with ephemeral UID (`goose run --text`, turns default `15` / cap `25`, max `3` concurrent pods with exit `75` when full, default `GOOSE_AUTO_COMPACT_THRESHOLD=0.80`, auto-exits and writes `~/.atools/arouter/digests/<label>.digest`). Caller-exported `GOOSE_AUTO_COMPACT_THRESHOLD` overrides L0/L1/L2 defaults. Passing `0` or `unlimited` to `--turns`/`--actions` omits `--max-turns` for unlimited turns. `--single-shot` (`single_shot.yaml`, `ATOOLS_SINGLE_SHOT=1`) runs `goose run --no-session --no-profile --max-turns 1 --instructions <file> -q` with `GOOSE_AUTO_COMPACT_THRESHOLD=0.0` (compaction disabled) and `GOOSE_DISABLE_SESSION_NAMING=true` (up to 4 MB via `--instructions`, recording `exit.code` in canonical storage for standalone and `-L2` labels). Piped stdin in normal mode is capped by `ATOOLS_MAX_PIPED_BYTES` (default `32 KB`, max `256 KB`).
- **L2 Dispatch, TOCTOU & Digest Contract**: Prompt requires `FILES:` (relative non-symlink non-`.git` paths, no `..` or globs; missing targets allowed as new outputs), `TASK:` (avoid backticks/`$()` inside double-quoted bash strings), and `VERIFY:` (single-line host verification command `<=4096` bytes). `pod_fs.py` hashes `FILES:` pre-run and aborts publish on host drift (avoid live Syncthing dirs; stage in `/tmp`). L2 ends with the 5-line `runner.yaml` digest; L1 polls `~/.atools/arouter/digests/<label>.digest` in a single blocking loop requiring `RUNNER_EXIT_CODE: 0` + `VERIFIER_EXIT_CODE: 0`.
- **Mid-Run Fleet Notifications & Wiretap**: `fleet` forwards `**Plan**`, `**Finding**`, and `**Pivot**` bubbles equally as `📍 Milestone` cards (`category="cognition"`, alongside unprefixed initial `pretool` `💭 Thought` cards) ahead of the final `Ready` card; inspect via `arouter fleet status` and `arouter fleet wiretap <id|label>` (if enabled).

---

## 9. Doc Coupling & `Docs:` Commit Trailers

`docs/guide/doc_coupling.json` is the machine-readable map from source files and symbols to the guides and parity test that must move together. Couplings `arouter-cli-options` and `arouter-runtime-defaults` cover `bin/arouter`, `rust/crates/arouter/src/cli/help.rs`, `rust/crates/arouter/src/config.rs` (`resolve_runtime_defaults`), `docs/guide/arouter_guide.md`, and this readme. `test/router/test_doc_parity.py` fails when an enforced flag or runtime default drifts.

Commit bodies that touch those surfaces carry a trailer inside or after `Result:`:

```text
Docs: <repo-relative-doc-path> | none
```

Use a repo-relative path such as `docs/guide/arouter_guide.md` when the commit updates a governed doc. Use `Docs: none` when the change has no documentation impact. The inline `# STIGMERGY [doc-coupling: ...]` comments above `ENGINE=`, the CLI option loop, `print_help()`, and `resolve_runtime_defaults()` point back at this manifest.
