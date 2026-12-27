# ASESSIONS Developer Readme & Agent Extension Contract

Internal rules for `asessions` (`bin/asessions`, `rust/crates/asessions/`).

> **MANDATORY DIRECTIVE FOR ALL AI AGENTS:**
> If you change explorer columns, resume, delete-active, or identity (engine session title vs arouter **label**), update `docs/guide/asessions_guide.md`, `docs/guide/asessions_readme.md`, and keep arouter docs (`docs/guide/arouter_*.md`) consistent. Goose and Grok are the active engines; `~/.cursor` transcripts are read-only legacy.

---

## 1. Layout

| Component | Path |
|---|---|
| CLI | `atools/bin/asessions` → `rust/crates/asessions/` |
| Transcript resolve/delete | `rust/crates/asessions/src/storage/` |
| Titles, clocks, display names | `rust/crates/asessions/src/reader/` |
| Tracked resume | `rust/crates/arouter/` resume path |
| Docs | `docs/guide/asessions_{guide,readme}.md` |

Identity resolution order for display: engine session title (Grok or Goose) → non-generated arouter **label** → uuid prefix. Legacy Cursor `title` under `~/.cursor` is read-only. Generated prefixes (`resume-`, `agent-resumed-`, `none-`) are not friendly names.

Depth (`-Ln` on the arouter label, same parser as the Rust label-depth helper): unlabeled / `-L0` / `-L1` are **main**; `-L2`+ are **sub**. `role=subworker` or `execution_class=L2` also classify as **sub**. Explorer ACTIVE, Last Main 5, and `[h]` default to main. Full-table `→` is sub only; `←` is unfiltered. Canonical init persists trimmed `ATOOLS_ROLE` as `meta.json` `role`.

---

## 2. Flags

| Flag | Meaning |
|---|---|
| `--list`, `-l`, `list` | Static table (`-l` is list, **not** label) |
| `--role <name>` / `--role=<name>` | Case-insensitive filter on persisted session `role` for `--list` and the explorer |
| `--label`, `--name`, `-n` | Resolve by arouter label (`-n` is **not** dry-run except under `rm`) |
| `--resume` | Tracked resume (audit + last 3 user turns, then the live Agent follow-up box; stream path, not log replay) |
| `-L` / `--last N` | How many user turns to open (`all` = every turn). Resume default is 3. View default is all. |
| `--depth` / `depth` | Print user/agent/tool turn totals only. Not `-t` (watchdog timeout). |
| `--markdown` / `--md` | Markdown transcript (headings, blockquotes, fenced shell). TTY dump is unchanged. |
| `-t` / `--timeout`, `-d` / `--detach` | Resume watchdog / detach |
| `--guide` / `guide`, `--readme` / `readme` | Print docs (read-only) |
| `--help` / `-h` | Short help |

---

## 3. Delete active

Explorer `[d]` on an ACTIVE row confirms (“still running. Kill it and delete it?”), SIGTERM/tmux-kills, then `delete_sessions` on `chat_id` + label. `[k]` kills only.

---

## 4. Time fields

History TIME/DATE use `updated_ms` (end / last activity), fallback `created_ms`. Duration is created→updated compact two-unit clock.

---

## 5. Help / guide / readme purity

`--help`, `--guide`, `--readme` must not open the explorer or spawn resume.

When short help changes, update `print_sessions_help()` and both asessions guide files.
