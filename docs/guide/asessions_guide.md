# ASESSIONS Specification & Prompting Guide

How to browse, resume, and delete Cursor Agent chats with `asessions`. Prefer this over grepping `~/.cursor/chats` or writing one-off Python.

---

## 1. What asessions is

`asessions` is the workspace explorer for Cursor transcripts **and** arouter-tracked jobs.

- **NAME** = Cursor chat title (`meta.json`), not the arouter label.
- **Label** = arouter tmux/metadata tag (`--label`). Use it to address a job when the title is ambiguous.
- **Chat id** = transcript UUID. Resume continues this thread.

---

## 2. Everyday commands

```
asessions                     Interactive explorer (TTY)
asessions --list              Static history table
asessions <uuid|label|#>      Full transcript
asessions --label hotfix      Transcript by arouter label
asessions <id> --summary      Duration / token economics
asessions <id> --depth        Turn totals only (not `-t`, which is watchdog timeout)
asessions <id> --last 5       Print last 5 user turns (and the audit header)
asessions --resume <id>       Tracked resume (last 3 user turns, 8h watchdog)
asessions <id> --resume 8     Resume and open last 8 user turns
asessions --resume --label hotfix -t 2h --last all
asessions rm <id|#...>        Delete transcripts (confirm unless -f)
asessions --help
asessions --guide
asessions --readme
```

`--list` short flag is `-l`. Label is `--label` (aliases `-n` / `--name`). Under `rm`, `-n` is dry-run.

---

## 3. Explorer keys

| Key | Action |
|---|---|
| Enter / r | Finished row: tracked resume (audit + last 3 turns, then live Agent TUI). Active row: attach the live tmux pane (or explain live `agent`). |
| o | Open **full** transcript |
| d | Delete (confirm). Active: confirm, then kill, then delete. |
| k | Kill active only |
| h / b | Full history / back |
| q | Quit |

---

## 4. ACTIVE columns

Shared columns on ACTIVE and RECENT: NAME, LABEL, ELAPSED, LEFT/FINISHED, TIER (yellow), MODEL (blue).

ELAPSED and LEFT use the two biggest units (` 7h 50m`, ` 5m 12s`). When the smaller unit is seconds (under 1 hour) they redraw every wall-clock second. LEFT is watchdog remaining on ACTIVE (bold red). RECENT uses FINISHED (`HH:MM` + `Mon DD 'YY` UTC, end time).

The query is not a table column. Under the highlighted row: `QUERY: "…"` (clipped with `...` before the closing quote if it would wrap), then a separator rule. Selected NAME is bold on both lists.

Tiers you will see:

- `cheap` / `balanced` / `smart` / `auto` — arouter-started (or resumed with that tier kept)
- `agent` — live Cursor `agent` not in arouter tmux
- `none` — that chat after asessions/arouter resume (tracked, no arouter model flag)

LEFT is empty (gray dash) when there is no watchdog (live `agent`).

History **TIME/DATE** is **ended** (`updatedAtMs`), not start.

---

## 5. Resume semantics (do not invent a new thread)

`asessions --resume` / explorer Enter calls `resume_tracked_session`:

- Same Cursor UUID (`agent --resume <uuid>`).
- New or reused **label** in tmux.
- cheap/acheap/… stays that tier + `--model`.
- Former `agent` run becomes tier `none`, label default `none-<uuid8>`.
- Prints the session audit header then **last 3 user turns**, then **tmux-attaches** the live Agent follow-up box (native TUI: typing, cursor, colors, mouse-wheel / `Ctrl-B [` scroll). **Detach without killing:** `Ctrl-B` then `d` (if you were already in tmux, arouter `switch-client`s so the prefix still works; return with `tmux switch-client -l`). Ctrl+C inside the Agent TUI goes to the agent — it does not detach. Telegram injects still clear the composer so turns do not chain. `--last N` / `-L N` (or `asessions <id> --resume N`) changes how many turns print before attach. `[o]` still dumps the full log without resuming.

---

## 6. Labels (sweep later)

User `--label` values are durable. Generated `none-*` / `arun-*` labels mark temporary arouter wrappers and may be swept by age in a later tool. Explorer NAME (Cursor title) is not the sweep key.
