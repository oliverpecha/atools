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
- Attach: `arouter attach <label>`
- Kill: `arouter kill <label>`
- Resume finished/timed-out chat: `arouter resume <uuid|label>` (or `asessions --resume`). asessions prints the audit + last 3 turns, then **tmux-attaches** the live Agent TUI. Scroll with the mouse wheel or `Ctrl-B` then `[`. Detach with `Ctrl-B` then `d`.
- Telegram fleet: `arouter fleet start|stop|status`. `start` installs a systemd user unit (`Restart=always`) that runs the daemon; crash/exit lines go to `~/.cursor/logs/arouter-fleet.log`. If systemd is unavailable it falls back to a tmux restart loop.
- Tier map: `arouter --show` / `arouter --show cheap`
- This file: `arouter --guide`
- Maintainer contract: `arouter --readme`
- Short help: `arouter --help`

Explorer: `asessions` (Enter/r resumes with 8h watchdog).

---

## 6. Labels and future sweep

Labels mark arouter-owned jobs. Generated labels (`arun-*`, `none-<uuid8>`) are the ones considered ephemeral. A later sweeper will drop temporary age-spawned agents by label without touching Cursor titles or durable labels you set with `--label hotfix`.
