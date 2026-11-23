# AROUTER Agent Operations Guide

How autonomous agents launch, label, monitor, resume, and orchestrate multi-engine runs (`goose` and `cursor`) via `arouter`.

---

## 1. Execution Model & Canonical Storage

`arouter` spawns CLI agents (`goose` or `cursor`) inside detached tmux sessions with a watchdog timer, a unique **label**, an **engine**, a **tier**, and canonical session artifacts under `/var/log/atools/sessions/<canonical_id>/` (`meta.json`, `transcript.jsonl`, `console.log`, `exit.code`; override root via `ATOOLS_SESSIONS_ROOT`).

---

## 2. Launching Runs (`--detach`)

Always pass `--detach`, an explicit `--engine`, a tier (`cheap`, `balanced`, `smart`) or `--model`, and a unique `--label` (short flags like `-d`/`-e`/`-l`/`-m`/`-t`/`-a` are rejected):

```bash
arouter --engine goose cheap --label audit-db-L2 --actions 15 --timeout 20m --detach "inspect schema migrations"
acheap --label hotfix --detach "fix the flaky test"
```

- **Engines (`--engine`)**: `goose` (multi-provider via Goose CLI: `nvidia`, `google`, `openrouter`, etc.) or `cursor` (Cursor `agent` CLI). Defaults resolve from `~/.atools/arouter/config.json`.
- **Tiers**: `cheap`, `balanced`, `smart` (or shorthand wrappers `acheap`, `abalanced`, `asmart`). `auto` is only valid on engines with an explicit `auto` tier mapping (e.g., `cursor`); passing `auto` to `goose` fails fast with exit code `2`.
- **Budgets & Watchdog**:
  - `--actions` / `--max-actions`: Maximum agent turn/action budget.
  - `--thinking`: Thinking level (`none`, `minimal`, `low`, `medium`, `high`). Capability-aware: L1 defaults ≥ `medium`, L2 defaults to `low`, clamped to model floor, and omitted on non-thinking models.
  - `--model`: Target a specific `<model>` or `<provider>:<model>` directly.
  - `--timeout`: Watchdog timeout (default `30m` for new spawns, `8h` for resume; bare integer = minutes; `off` or `0` disables).
- **Quoting Rule**: Avoid unescaped backticks inside double-quoted prompt strings; use single quotes or `printf` when passing shell snippets.

---

## 3. Identifiers & Exit Codes

| Identifier | Format & Role |
|---|---|
| **Label (`--label`)** | Unique arouter session handle (`--name` alias). Default: `arun-<tier>-<epoch>`. Must be unique across active and canonical sessions. |
| **Canonical ID** | 32-char hex UUID directory under `/var/log/atools/sessions/<id>/` storing `meta.json` and logs. |
| **Engine Session ID** | Native thread ID (`engine_session_id` / `chat_id` — Goose `YYYYMMDD_NNN` or Cursor UUID) used for thread continuation. |

### Deterministic Exit Codes

- **`0`**: Command succeeded.
- **`2`**: Invalid CLI usage, rejected short flag, or unsupported tier (e.g., `arouter --engine goose auto` or `arouter log` singular typo).
- **`73` (`EX_CANTCREAT`)**: Duplicate label collision — label already exists in active tmux or canonical storage.
- **`75` (`EX_TEMPFAIL`)**: L2 worker pod concurrency semaphore saturated.

---

## 4. Non-Interactive Monitoring, Logs & Lifecycle

- **List active runs**: `arouter ps` (columns: `LABEL`, `ENGINE`, `TIER`, `MODEL`, `ELAPSED`).
- **Read execution logs**: `arouter logs <label>` (strips TUI spinner noise and appends L2 pod `authoritative.log` when present).
- **Resume finished/timed-out session**: `arouter resume --label <label>` (or `arouter resume <canonical_id> --detach "follow-up prompt"`). Preserves the original tier (`cheap`/`balanced`/`smart`/`auto`) and re-applies `--model`.
- **Terminate run**: `arouter kill <label>`.
- **Inspect history non-interactively**: `asessions --list` or `asessions --label <label>`.
- **Inspect tier mappings**: `arouter --show` / `arouter --show cheap`.

---

## 5. Multi-Agent Orchestration (`-L{n}`) & L2 Pod Isolation

When an L1 orchestrator spawns sub-agents, append a depth suffix `-L{n}` (`n >= 2`, bumping `L1` → `-L2`, `L2` → `-L3`) to every child `--label`:

| Label Suffix | Role | Execution & Isolation Contract |
|---|---|---|
| Unlabeled, `…-L0`, `…-L1` | L1 Orchestrator | Runs in host workspace; passes `ATOOLS_CANONICAL_ID` to children so `parent_id` provenance is recorded. |
| `…-L2`, `…-L3`, … | L2+ Worker Pod | Runs in an isolated transient systemd unit (`engines/goose.sh`) with ephemeral UID, allowlisted `FILES` staging (`pod_fs.py`), network-isolated host `VERIFY` (`PrivateNetwork=yes`), and 2-gate digest validation (`digest_tool.py`). |

### Rules for L1 Orchestrators & L2 Workers

1. **Single-loop polling (L1)**: Remove stale digest files before dispatch and wait in a single blocking shell loop rather than burning turns polling `arouter ps`/`arouter logs`.
2. **No git in L2 workspaces**: L2 pods run in isolated non-git copies of allowlisted `FILES`; never invoke `git diff` or `git status` inside L2 tasks.
3. **Stop on green `VERIFY` (L2)**: Once the host-verified `VERIFY` command exits `0`, emit the 5-line digest immediately without extra verification churn.
4. **Do not probe CLI docs**: Rely on this guide (`arouter --guide`) rather than spending turns running `--help`.
