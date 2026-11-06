# AROUTER Developer Readme & Agent Extension Contract

Internal layout and rules for `arouter` (`bin/arouter`, `src/router/`).

> **MANDATORY DIRECTIVE FOR ALL AI AGENTS:**
> If you modify arouter launch, resume, labels, or explorer ACTIVE rows, you **MUST** keep `docs/guide/arouter_guide.md` and `docs/guide/arouter_readme.md` synchronized, and keep `asessions` help/guide in agreement (`docs/guide/asessions_*.md`).

---

## 1. Filesystem map

| Component | Path |
|---|---|
| CLI | `atools/bin/arouter` |
| Python CLI | `atools/src/router/cli.py` |
| Spawn / resume / ps | `atools/src/router/process.py` |
| Tier config | `~/.cursor/arouter-config.json` (`src/router/config.py`) |
| Engine adapters | `atools/engines/*.sh` |
| Session metadata | `~/.cursor/sessions/<label>.json` (+ `.exit`, `.run.sh`, `.boot.sh`) |
| Logs | `~/.cursor/logs/<label>.log` (override `ATOOLS_LOG_DIR`) |
| Cursor chats | `~/.cursor/chats/*/<uuid>/` (`meta.json`, `store.db`) |
| Transcripts | `~/.cursor/projects/*/agent-transcripts/<uuid>/` |

Metadata keys: `session` (tmux id, same string as label today), **`label`**, `tier`, `model`, `engine`, `chat_id`, `resumed_from`, `watchdog`, `prompt`, `start_time`.

---

## 2. Label vs Cursor name

- **Label** (`-l` / `--label`, aliases `-n` / `--name`): tmux session + metadata filename. Default new run: `arun-<tier>-<epoch>`. Default agent-origin resume: `none-<uuid8>`.
- **Cursor name**: `meta.json` `title`, shown as explorer NAME via `pick_display_name`.
- Generated labels (`resume-*`, `agent-resumed-*`, `none-*`, `arun-*`) are not treated as friendly display names.

Resume reuses an existing label when metadata `chat_id` / `resumed_from` matches the UUID.

---

## 3. Resume contract

`resume_tracked_session`:

1. Resolve transcript UUID (`resolve_session_path`).
2. Pick label (`resolve_resume_session_name`).
3. `resume_tier_and_model(old)`:
   - arouter tiers `cheap|balanced|smart|auto` (and `acheap` aliases) → keep tier, pass `--model`.
   - otherwise → stored/listed tier `none`, do **not** pass `--model`.
4. Dispatch: `agent --auto-review --trust [--model <m>] --resume <uuid>` inside tmux + watchdog (default 8h).
5. Same Cursor thread. New tmux wrapper only. Attach defaults to the stream proxy at the live follow-up box (no TUI replay): Ctrl+C opens shell / resume / kill / asessions (Ctrl+B is Cursor left, not tmux). `-t/--tmux` is raw PTY (Cursor Ctrl+C confirm; nest-safe `switch-client`). `asessions --resume` prints the audit header and last 3 user turns first.

Live untracked `agent` stays listed as tier `agent` (`source=agent`). After asessions resume it is tmux-tracked with tier `none`.

---

## 4. CLI flags that must stay aligned

| Flag | Meaning |
|---|---|
| `-l`, `--label` | Label (arouter). Aliases: `-n`, `--name` |
| `-d`, `--detach` | Do not attach/stream |
| `-t`, `--timeout` | Watchdog (`off` / `0` disables; bare int = minutes) |
| `--guide` / `guide` | Print `docs/guide/arouter_guide.md` |
| `--readme` / `readme` | Print this file |
| `--help` | Short help (not the guide) |
| `fleet start\|stop\|status` | Telegram watcher; `start` installs systemd `Restart=always` (tmux loop fallback) and logs to `~/.cursor/logs/arouter-fleet.log` |

`asessions -l` is **`--list`**, not label. asessions label flag is `--label` (aliases `-n`/`--name` except `asessions rm -n` = dry-run).

---

## 5. Help / guide / readme purity

`--help`, `--guide`, and `--readme` must not spawn tmux, create metadata, or mutate config.

When help text changes, update `bin/arouter` `show_help`, `router.cli.print_help`, and both guide files.

---

## 6. Planned label sweep (do not implement here)

Ephemeral labels (`none-*`, default `arun-*` without a user `--label`) may later be garbage-collected by age. Durable user labels must be kept. Filtering must key off **label**, never Cursor title.

Depth suffix is on the **arouter label** (session id), not a Telegram field. Labels ending `-L{n}` with `n > 1` must not create Forum Topics or post Ready/Finished (`telegram_transmit_allowed` / `purge_deep_level_topics` in `src/router/notify.py`). `-L0`, `-L1`, and labels without the suffix (including default sha/`arun-*`) still transmit. `asessions` uses the same split: unlabeled/`-L0`/`-L1` are main; `-L2`+ are sub.
