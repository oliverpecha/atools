# AROUTER Specification & Prompting Guide

How to launch, label, resume, and inspect Cursor Agent runs on this VPS via `arouter` / `acheap` / `abalanced` / `asmart`.

---

## 1. What arouter is

`arouter` wraps Cursor `agent` in tmux with a watchdog, a **label**, a **tier**, and metadata under `~/.cursor/sessions/`. That is what makes a run show up in `asessions` ACTIVE and `arouter ps`.

A bare `agent` process (no arouter) is still listed in ACTIVE as tier `agent`. It has no watchdog and no label until you resume it through asessions/arouter.

---

## 2. Name vs label vs Cursor title

| Term | Meaning |
|---|---|
| **Cursor name / title** | Semantic chat title from Cursor `meta.json` (what `agent ls` shows). Explorer **NAME** column. |
| **Label** | arouter tag for tmux + metadata (`-l` / `--label`). Default: `arun-<tier>-<epoch>`. Used later to filter and sweep short-lived spawns. |
| **Chat id** | Cursor transcript UUID. Resume always continues this thread (`agent --resume <uuid>`). It does not start a new Cursor chat. |

Do not call the label a “session name” in new flags or docs. Cursor already owns “name”.

```
arouter cheap -l hotfix --detach "fix the flaky test"
arouter resume -l hotfix
asessions --label hotfix
```

Aliases `-n` / `--name` still work. Prefer `--label`.

---

## 3. Tiers

| How you start | Stored / listed tier | Model flag |
|---|---|---|
| `acheap` / `arouter cheap` | `cheap` | arouter mapping (`arouter --get cheap`) |
| `abalanced` / `smart` | `balanced` / `smart` | same |
| `arouter` with no tier token | `auto` | arouter `auto` mapping |
| Live foreground `agent` | `agent` | whatever that process used |
| Resume of that agent via asessions | `none` | **no** `--model` (thread keeps its own model) |

Resume of a **cheap/acheap** (or balanced/smart) run after kill or timeout **keeps that tier** and passes `--model` again. It does not fall back to `auto`.

---

## 4. Timeouts

- New arouter runs default watchdog **30m** (`-t` / `--timeout`; `off` disables).
- Resume default watchdog **8h**.
- Bare integer is minutes (`30` → `30m`).

---

## 5. Commands agents should prefer

- Inspect running jobs: `arouter ps` (columns: **LABEL**, TIER, MODEL, ELAPSED).
- Attach: `arouter attach <label>` (stream proxy at the live Cursor composer; does not replay TUI/log frames). VPS keys go into that box; Telegram injects only when it is idle and empty. **Ctrl+C** opens the manage menu: back to shell / resume stream / kill / asessions. Enter or `b` leaves the agent running. Ctrl+B is Cursor “left”, not a detach key. Raw tmux PTY: `arouter attach <label> -t` (then Cursor’s own Ctrl+C confirm applies; nest-safe `switch-client` if already in tmux).
- Kill: `arouter kill <label>`, or `k` / second Ctrl+C from the stream manage menu.
- Resume finished/timed-out chat: `arouter resume <uuid|label>` (or `asessions --resume`). asessions prints the audit + last 3 turns, then attaches the live follow-up box on the stream path.
- Telegram fleet: `arouter fleet start|stop|status`. `start` installs a systemd user unit (`Restart=always`) that runs the daemon; crash/exit lines go to `~/.cursor/logs/arouter-fleet.log`. If systemd is unavailable it falls back to a tmux restart loop. **Topic reply while the VPS session is dead:** fleet resumes the Cursor chat id from the topic registry, injects your text, and continues (🔥). Live-but-busy sessions queue (⚡) and flush when the follow-up box is idle. Slash commands (all listed by `/help`): `/cheap`, `/balanced`, `/smart`, `/sessions` (`/ps`, `/topics`), `/clear`, `/kill`, `/gc` (`/gctopics`), `/help` (`/start`). Any other `/text` inside a topic is a follow-up. `/clear` in a topic deletes tracked messages in that tab; in General it deletes tracked General messages only. Telegram bots cannot list old history, so `/clear` cannot wipe messages from before fleet started tracking IDs. Ready turns attach local files named in the reply; the Telegram caption is the absolute VPS path. Inbound files land in `/home/syncer/Sync/fleet` and the follow-up text is that absolute path. The topic **log** button attaches `asessions <label> --markdown` (headings / quotes / fenced commands) to the requesting topic, then deletes the temp file. The TTY `asessions` dump is unchanged.
- Tier map: `arouter --show` / `arouter --show cheap`
- This file: `arouter --guide`
- Maintainer contract: `arouter --readme`
- Short help: `arouter --help`

Explorer: `asessions` (Enter/r resumes with 8h watchdog).

---

## 6. Labels, depth (`-Ln`), and Telegram

Labels mark arouter-owned jobs. Telegram does **not** encode labels: the arouter session id *is* the label (`-l` / `-n`). If you omit one, arouter invents it (`arun-<tier>-<epoch>`, or a short sha / `none-<uuid8>` on resume). Generated labels are ephemeral; durable ones are what you set with `--label hotfix`.

When an arouter session **spawns** further asessions, finish every **arouter label** with a depth suffix `-L{n}` where `n >= 1`. Fleet keys Telegram off that label string only:

| Arouter label | Role | Telegram Forum Topic | asessions explorer |
|---|---|---|---|
| no `-Ln`, `…-L0`, or `…-L1` (including bare sha / `arun-*`) | Orchestrator / top-level | **Yes** — create topic and post Ready/Finished | **ACTIVE MAIN** / Last Main 5 / `[h]` |
| `…-L2`, `…-L3`, … | Leaf / deeper workers | **No** — never create a topic; fleet swipes any existing `-L{n}` tab with `n > 1` | **ACTIVE SUB**; `[h]` then `→` |

Examples: `label-example-L1` is transmitted; `one-level-L3` and `ps53-r11w2-r1f-L2` are not. Spawned workers must bump the digit (`L1` → `-L2`, `L2` → `-L3`).
