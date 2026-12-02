# Handoff: Cursor permission stalls, Telegram Approval spam, and mid-turn steer

Use this as the kickoff for a **fresh thread**. Work lives in `/root/atools` (fleet: `PYTHONPATH=src`, unit `arouter-fleet.service`). After daemon edits: `arouter fleet stop; arouter fleet start`. Tests: `PYTHONPATH=src python3 -m pytest test/actl/test_notify_fleet.py`.

Telegram forum: chat `-1004383139804`. Live probe session was `topic-start`. Cursor Agent CLI is `agent` (`--auto-review --trust`). Watcher loop is ~2s (`router.tg_daemon`).

---

## What the user asked originally

A Cursor session sat on a **permission prompt** on the VPS. **No Telegram notification** arrived. The session **stalled**. Later attempts to “fix notify” made Telegram worse (Approval 🔐 floods) and typed `yyyyyyy` into the live composer.

User then accepted a **real** Auto-review card **from the VPS**. Ready **did** land in Telegram after the last gating fix.

**Do not reopen the Approval-spam path.** The remaining product gap is **Telegram text between request and Ready** — Cursor CLI can **steer** a live turn; fleet currently **queues until idle** and **refuses** mid-turn inject.

---

## Symptom timeline (this session)

1. **Silent stall.** HUD could show Running + Auto-review with no 🔐 in the topic. Watcher only treated approval as real when jsonl had a pending tool id **and** pane regex matched. Cursor’s allow/skip overlay often never writes that id, so the tick fell through to HUD-busy with **no Telegram**.
2. **First “fix” (too greedy).** Pane regex broadened (`Run this command?`, `(y)`, Allow once, …). Overlay without jsonl posted 🔐 and sent tmux **`y`** to unstall.
3. **False positive on this session.** The pane **was the source/diff of those strings**. Detector treated file text as a live modal, posted **many Approval 🔐** footers (event id hashed from changing tail → new outbox id every tick), and typed **`y`** into the follow-up box. User saw `yyyyyyy` on the VPS and thought they had typed it.
4. **Spam continued after the `yyyy` Telegram message.** Outbox on `topic-start` showed one 🔐 **per tool**, e.g. `approval:e5d944f7:u47:t7:Read`. `sessions.reader._permission_kind` scanned **full tool results**. Read/Grep of `tg_daemon.py` contains `waiting for approval` → every tool became a “waiting” event. Watcher stayed in approval mode, so **Ready for the previous turn never posted**.
5. **Gating fix.** Overlay only if follow-up composer is **gone**; ignore code/diff lines; jsonl waiting ignored unless overlay; file dumps >500 chars not classified as wait/reject. User got **Ready** in TG.
6. **Probe.** `curl https://example.com` auto-ran (trust). `curl … | bash` was **Auto-review blocked**. Retry with `request_smart_mode_approval` showed the **native card**. User **accepted on the VPS**. Retry finished in ~168ms — faster than the 2s watch tick — so Telegram often **will not** see 🔐 when `--trust` / VPS `y` consumes the card immediately.

---

## Root causes (keep these distinct)

| Layer | Failure |
| --- | --- |
| **A. Overlay vs jsonl** | Live Ink modal (`pendingDecisions`, `isOverlayActive`, input blocked) ≠ jsonl pending id. Notify-only-if-jsonl → silent stall. |
| **B. Pane regex on transcript** | `(y)`, `Run this command?`, `waiting for approval` appear in **our own source and tests**. Matching the raw pane fires 🔐 + `y` while the agent is editing those files. |
| **C. jsonl `_permission_kind`** | Regex over entire tool body. File dumps quote the same phrases → one 🔐 per Read/Grep/StrReplace. |
| **D. Auto-allow keys** | tmux `y` / Enter is correct **only** on a real overlay. If composer is visible, `y` is a **user message**. |
| **E. Watch vs card lifetime** | Fleet samples every ~2s. Auto-review cards that resolve in <200ms never appear in Telegram. |

---

## What is in the tree now (do not regress)

### Overlay (`src/router/tg_daemon.py`)

- `_APPROVAL_WAIT_RE` / `_APPROVAL_ACTION_RE`: Cursor titles (`Run this command outside the sandbox?`, `Allow once`, `Skip & tell the agent`, …). **No bare `(y)`.**
- `_APPROVAL_CODEISH_RE`: drop `▎`, diff `+/-`, `assert`, `_APPROVAL_`, etc.
- `_approval_overlay_live`: **False if follow-up composer is visible.** Real overlay blocks that box (`prompt-bar-overlay-state.ts`: `inputBlocked` when `isOverlayActive`).
- Waiting Telegram: **one** notice per overlay (`pending id` or `pane-overlay`), not one per jsonl tool. Rejected jsonl events still notify.
- `_unstall_approval_prompt`: send `y` (then Enter) **only** after re-capturing the pane and confirming overlay is still live. Never send `y` if `→ Add a follow-up` is visible.
- Watch loop **stalls on overlay only**, not on “pane contains wait phrase + pending tool”.

### Reader (`src/sessions/reader.py`)

- `_permission_kind`: only compact results (`len <= 500`) or the first 400 chars of **errors**. Large Read/Grep bodies are not wait/reject.

### Tests (`test/actl/test_notify_fleet.py`)

- Leftover “Waiting for approval” above idle follow-up: **no** 🔐.
- Live overlay without jsonl: 🔐 + tmux `y`.
- File diff + follow-up + fake jsonl waiting events: **no** 🔐, **no** keys.
- Reader: file dump quoting `waiting for approval` → `approval_events == []`.

**Invariant:** if the user can see `→ Add a follow-up`, fleet must not send allow-keys and must not post Approval 🔐 from source quotes.

---

## Cursor CLI permission UI (for detectors)

From Agent `2026.10.22-27dcf5f` (`7000.index.js` / `6136.index.js`):

- Titles: `Run this command?` / `Run this command outside the sandbox?`, `Run this MCP tool?`, `Allow this web search/fetch?`, `Write/Read/Delete this file?`, `Proceed with this edit?`
- Actions: `Run (once)` / `Run outside sandbox (once)` **`(y)`**, allowlist **`(tab)`**, `Skip & tell the agent…` **`(esc or n)`**, `Run Everything` **`(shift+tab)`**
- Spawn flags already: `--auto-review --trust` (`src/router/process.py` resume, `engines/cursor-agent.sh`). Trust still leaves **Auto-review** cards (`requestSmartModeApproval` / `smartModeBlockReason` on Shell/WebFetch).
- Native card path: first call blocked → retry **same** command with `request_smart_mode_approval=true` and **exact** `smart_mode_block_reason`. That is what showed the VPS card the user accepted.

---

## Remaining approval work (optional, not the main ask)

- 🔐 often missing when the card is accepted in << 2s. Options: faster watch when HUD says Auto-review; emit 🔐 **as soon as** the classifier block is known (tool layer), not only from pane scrape; or pin 🔐 until overlay gone even if jsonl already continued.
- Auto-`y` vs “I want to approve on VPS/Telegram”: product choice. Current code auto-allows a **detected overlay** so sessions do not stall. A Telegram **allow/skip** keyboard was never built (`Telegram cannot approve` was the old copy).
- Do not re-enable pane+pending jsonl waiting without overlay. That was the u47 Read flood.

---

## Next feature: Telegram steer (request → Ready)

### What Cursor already does

Setting **Steering**: *“Send follow-ups into the active turn instead of stopping it first.”* (`path: ["steering"]` in Agent config).

While a turn is running, the TUI still has a follow-up box. Typed text becomes **steer**, not a new user turn that kills the agent. Chrome:

- `┌─ follow-ups ──┐`
- `enter steer · ↑ select/edit` (exact strings vary)
- Fleet regex: `_FOLLOWUPS_PANEL_RE` = `┌─\s*follow-ups|enter steer\s*·|↑\s*select/edit`

`queuedMessages` exists in the Agent UI store. Overlay (`isOverlayActive`) **blocks** the prompt bar — do not type steer into an allow/skip modal.

### What fleet does today (anti-steer by design)

WI-TOOLS-26..30: mid-turn `tmux send-keys` **chained** into the follow-ups list and submitted as garbage / extra user turns.

So `inject_live_reply`:

1. Requires `composer_ready_for_inject` — idle, empty `→ Add a follow-up`, **no** HUD busy, **no** follow-ups panel.
2. If busy, `handle_swipe_reply` returns **`queued`** and `_queue_followup` writes `~/.cursor/sessions/<session>.pending_followups`.
3. `_flush_pending_followup` runs only when the composer is idle again — typically **after Ready**.
4. `_dismiss_followups_panel` sends **Esc** to **close** the steer UI rather than use it.

`composer_ready_for_inject` docstring: *Telegram must inject only when idle — otherwise TG text chains into the follow-ups steer list.*

**User intent now:** messages sent from Telegram **between the request and Ready** should **steer the in-flight turn**, same as typing in the CLI follow-up box with Steering on — not wait until the turn finishes.

### Desired behavior

| When | Telegram text should |
| --- | --- |
| Idle Ready composer | Inject + Enter as today (new user turn). Post prior Ready first (`_try_post_ready_before_inject`). |
| Running / tools / HUD, **no** permission overlay | Inject as **steer** into the live turn (type into follow-up box, Enter **if** that is how Steering submits — verify on a live pane; do **not** Esc the panel away). |
| Permission overlay up | **Queue** (or 🔐 + allow/skip). Never send steer/`y` into the modal. |
| Session dead | Resume spawn as today. |

Ack in topic: queued vs steered vs sent (today: ⚡ on receive, inject only when idle). Steer should not look like a full new user bubble if Cursor does not create a user turn.

### Implementation notes (suggested)

1. **Confirm CLI keys** on a throwaway `agent` pane with Steering enabled: type during Running, see whether Enter submits steer or whether the panel uses a different key. Capture pane before/after. Do not guess from the false-positive `y` incident.
2. **Split inject modes** in `inject_live_reply` (or `inject_steer_reply`):
   - `submit_turn` — current idle path + HUD/panel guards.
   - `steer` — allow HUD busy; require follow-up **line** visible; **forbid** `_approval_overlay_live`; do **not** `_dismiss_followups_panel` before send; do **not** require `composer_ready_for_inject`.
3. **`handle_swipe_reply` / `_flush_pending_followup`:** if live and busy and not overlay → steer immediately (or queue only if composer missing). Keep queue for overlay and for inject failure.
4. **Ready:** mid-turn steer must **not** steal `_try_post_ready_before_inject` in a way that posts a half-turn as Ready. Ready stays “assistant idle at follow-up after the turn actually finished.”
5. **Dedupe / echo:** existing skip of TG-mirrored user prompts; steer may not increment `user_turns`. Do not mirror steer as 👤 VPS.
6. **Safety:** never send steer keys that collide with overlay (`y`, `n`, Tab, Esc) unless overlay is confirmed absent. Cap payload. If HUD is Auto-review card, treat as overlay.
7. **Tests:** busy pane + TG text → send-keys **without** waiting for idle; overlay pane → still queued, no keys; idle pane → unchanged Ready-then-inject; file-diff pane with wait phrases + follow-up → still **not** 🔐.

### Files likely involved

- `src/router/tg_daemon.py` — inject, queue, watch flush, overlay guards
- `test/actl/test_notify_fleet.py` — steer vs queue vs idle
- Possibly `src/router/notify.py` if steer needs a distinct Telegram status line
- Do **not** casually rewrite `src/router/process.py` runner (notify-fleet spec invariant) unless spawn flags are required (`--trust` already set)

### Constraints from this forum UX (do not silently revert)

Forum topic chips must be stickers from `getForumTopicIconStickers`. Buttons lowercase. Ready **options** menu (log / tools / kill / star). Hijacked: no Ready identity footer. Star = ⭐️. Do not impersonate the user. Attachments without `message_thread_id` land in General.

---

## Ops

- Fleet: `/root/.config/systemd/user/arouter-fleet.service` → `python3 -m router.tg_daemon`
- Logs: `/root/.cursor/logs/arouter-fleet.log`
- Session outbox (approval ids): `~/.cursor/sessions/<name>.outbox`
- Config: `~/.cursor/arouter-config.json`
- Agent build: `~/.local/share/cursor-agent/versions/2026.10.22-27dcf5f/`

---

## Suggested first message in the new thread

> Implement Telegram **steer**: text sent while a session is between the user request and Ready should inject into the live Cursor turn (Steering / follow-ups), not wait in `pending_followups` until idle. Do not regress permission overlay detection (composer visible ⇒ not a modal; no `y` into the follow-up box; no 🔐 from file dumps). Handoff: `docs/plan/handoff-approval-notify-and-telegram-steer.md`. Verify in the browser/Telegram topic and with a live tmux pane, not only unit tests.
