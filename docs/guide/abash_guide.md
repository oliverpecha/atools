# ABASH Bridge Specification & Prompting Guide

## 1. Architecture & Lifecycle
- **Transfer:** User downloads `[YYYYMMDD]T[HHMM]Z_<purpose>.sh` (valid UTC `0000Z`–`2359Z`) or `gemini-code-<epoch_ms>.sh` into `~/Sync`, replicated by Syncthing to `/home/syncer/Sync/` on `MochiClaw`.
- **Execution:** `abash` (`start`/`stop`/`restart`) moves incoming scripts to `/home/syncer/Sync/abash/run/` (collision-safe `<stem>.<run-id>.sh`), saves combined output to `/var/log/abash/outputs/<id>.log` (7-char run ID), and appends summaries to `/var/log/abash/history.log`.
- **Auto-Archive:** Report files in `/home/syncer/Sync/abash/output/` older than 30 minutes move automatically to `/home/syncer/Sync/abash/output/archived/`.

## 2. Long Jobs (`# abash: detach`)
- Foreground scripts serialize on `exec.lock`. Any script expected to run **> 180s** MUST put `# abash: detach` (or `# abash: detach id=<label>`) in its first 25 lines.
- Detached scripts launch in `tmux -L abash`, log from byte 0 to `/var/log/abash/outputs/<id>.log`, and immediately release `exec.lock`. Foreground runs > 180s log a `[WARN]`.
- Chain dependent steps inside a single detached script rather than dropping multiple detached scripts at once.

## 3. Code Block Rules
- **Literal Bracket Echoes:** Declare the exact chosen filename on both the first and last stdout lines—never use variable indirection (`echo "▶ ${ID}.sh"` is forbidden; write `echo "▶ 20261031T2230Z_check.sh"`).
- **Patching:** Prefer anchored multi-pass Python/regex inline patches with assertions over full-file rewrites or raw unified diffs (`git apply`/`patch`).
- **Non-Interactive & Exit Codes:** Runs with `stdin < /dev/null` and `DEBIAN_FRONTEND=noninteractive`. Return `0` on success, non-zero on failure.
- **No Extra `.sh` in `Sync/`:** Never write exploratory `.sh` files into `/home/syncer/Sync/`. Write reports to `/home/syncer/Sync/abash/output/<YYYYMMDD>T<HHMM>Z_<purpose>.txt` and print with `cat`.

## 4. Follow-Up Commands
- **Output:** Advise `abash` (1 snippet), `abash -N` (N snippets), or `abash <id>` (detached run).
- **Live (From Line 1):** Advise `abash live` or `abash live <id>` (prints all output so far from start + tails live).
- **Manage:** `abash status` (1s live explorer: Running / Pending / Recent), `abash run <id|range>`, `abash flush <id|range>`, `abash cat <id>`, `abash retry [id]`, `abash kill [id]`.

## 5. `.md policy` (UI Formatting Protection)
> **Sticky Note — `.md policy`:** Web chat UIs break on nested Markdown fences and long heredocs. Whenever generating code that writes Markdown or shell scripts:
1. **No Heredocs with Markdown Fences:** Use `printf '%s\n'` with single-quoted lines instead of `cat << 'EOF'`.
2. **Clean Trailing Newline:** Always end code blocks with a newline after the final command.
