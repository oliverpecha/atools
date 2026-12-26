# AROUTER Agent Operations Guide

How autonomous agents launch, label, monitor, resume, and orchestrate multi-engine runs (`goose` and `grok`) via `arouter`.

---

## 1. Execution Model & Canonical Storage

`arouter` spawns CLI agents (`goose` or `grok`) inside detached tmux sessions with a watchdog timer, a unique **label**, an **engine**, a **tier**, and canonical session artifacts under the active sessions root (`meta.json`, `transcript.jsonl`, `console.log`, `exit.code`). Non-root users (`HOME` other than `/root`) default to `~/.atools/sessions/<canonical_id>/`; root defaults to `/var/log/atools/sessions/<canonical_id>/`. Override with `ATOOLS_SESSIONS_ROOT` or `sessions_root` in `~/.atools/arouter/config.json`. Adapter env files resolve as `/etc/atools/uid-$EUID.env` → `$HOME/.env` → `/root/.env` (override with `ATOOLS_ENV_FILE`). Root can copy Grok credentials to agent users with `atools-sync-agent-auth` without relaxing `/root` permissions.

---

## 2. Launching Runs (`--detach`)

Always pass `--detach`, an explicit `--engine`, a tier (`cheap`, `balanced`, `smart`) or `--model`, and a unique `--label` (short flags like `-d`/`-e`/`-l`/`-m`/`-t`/`-a` are rejected). Worktree sprints pass `--worktree-mode` so Goose keeps `.git` and skips `pod_fs.py` (subworkers fail closed with exit `64`):

```bash
arouter --engine goose cheap --label audit-db-L2 --actions 15 --timeout 20m --detach "inspect schema migrations"
acheap --label hotfix --detach "fix the flaky test"
```

- **Engines (`--engine`)**: `goose` (multi-provider via Goose CLI: `nvidia`, `google`, `openrouter`, etc.) or `grok` (Grok CLI). `--engine cursor` is a retired alias that routes to `grok`. Defaults resolve from `~/.atools/arouter/config.json`.
- **Runtime defaults (`--set-default`)**: `arouter --set-default <key> <value>` (or `arouter --set-default <key>=<value>`) writes `default_engine`, `default_tier`, `default_turns`, or `default_timeout` non-interactively. Code fallbacks when no config file is present are `default_engine` `grok` (Rust default; Python `ATOOLS_USE_PY=1` falls back to `goose`), `default_tier` `auto`, `default_turns` `50`, and `default_timeout` `30m`. Related config commands: `config` / `--config`, `--show`, `--get`, `--set`, `guide` / `--guide`, `readme` / `--readme`, and `--help`. Tier selection is also available as `--tier`.
- **Tiers**: `cheap`, `balanced`, `smart` (or shorthand wrappers `acheap`, `abalanced`, `asmart`). `auto` is only valid on engines with an explicit `auto` tier mapping (e.g., `grok`); passing `auto` to `goose` fails fast with exit code `2`.
- **Budgets, Single-Shot & Watchdog**:
  - `--turns` / `--max-turns` and `--actions` / `--max-actions`: Maximum agent turn/action budget (`0` or `unlimited` omits `--max-turns` for unlimited turns).
  - `--single-shot` and `--instructions <path>`: Run a pure 1-turn, tool-free full-context pass (`goose run --no-session --no-profile --max-turns 1 --instructions <file> -q` using `single_shot.yaml`), bypassing `MAX_ARG_STRLEN` (128 KB) and the 256 KB stdin cap (up to 4 MB), setting `GOOSE_AUTO_COMPACT_THRESHOLD=0.0` (auto-compaction disabled) and `GOOSE_DISABLE_SESSION_NAMING=true`, and recording `exit.code` in canonical storage for both standalone and `-L2` labels.
  - `--thinking`: Thinking level (`none`, `minimal`, `low`, `medium`, `high`). Capability-aware: L1 defaults ≥ `medium`, L2 defaults to `low`, clamped to model floor, and omitted on non-thinking models.
  - `--model`: Target a specific `<model>` or `<provider>:<model>` directly.
  - `--timeout`: Watchdog timeout. `30m` is the code fallback default for new spawns when `config.json` does not set `default_timeout`. A live `~/.atools/arouter/config.json` value (for example `"default_timeout": "1h"`) overrides the active default at runtime and is shown by `arouter --help`. Resume keeps its own default of `8h` unless `--timeout` is passed explicitly. Bare integer = minutes; `off` or `0` disables. Goose systemd units derive `RuntimeMaxSec` from this watchdog (fallback `1800s`).
  - `--role <name>`: Export `ATOOLS_ROLE=<name>` and persist `"role"` in `<session>.json` / `meta.json` across both foreground (Mode 2) and `--detach` runs (e.g., `architect`, `challenger`, `implementer`, `curator`, `worker`, `verifier`, `subworker`). Orthogonal to Goose pod `execution_class` (`L0`/`L1`/`L2`); only explicit `--role subworker` or strict uppercase `-L2`+ triggers sub-session classification (lowercase slugs like `w5a-s5-l2` remain normal `L1` main sessions). *Post-freeze control-plane cutover (`TSUITE-P2`, `>= 2026-12-29`): wire `src/actl/session.py` (`--role <persona>`), `src/qctl/launchkit/fanout.sh` (`--role worker|verifier`), `test_arouter_blackbox_contract.py` (`SESSION_FLAGS`), and `asessions`/`afleet` role column & filtering.*
  - `--worktree-mode`: Export `ATOOLS_WORKTREE_MODE=1`. Goose runs headless in the caller git worktree (`.git` preserved, persistent SQLite binding when unsandboxed so `[r]` resumes into interactive Goose TUI). Strict uppercase subworker labels (`-L2`+) fail closed (`64`). Without this flag, Goose L2 pods still require `FILES:`/`VERIFY:` headers, while non-TTY foreground L1 runs execute `goose run --text` deterministically.
  - `--sandbox-deny <PATH>` / `--sandbox-ro <PATH>` / `--sandbox-rw <PATH>` / `--profile-home <PATH>`: Canonical Rust `arouter sandbox-argv` builds an `arouter-sbx-<session>.service` unit (`ProtectHome=tmpfs`, read-only repo bind, `TemporaryFileSystem=<deny>:ro`, `BindReadOnlyPaths`, `BindPaths`, `NoNewPrivileges=yes`, `RestrictNamespaces=yes`, `SystemCallFilter=~@mount`, `RuntimeMaxSec` from `--timeout`). Paths are `lstat`-checked before canonicalize; symlinks, relative paths, and conflicting `ro`/`rw` targets fail closed (`exit 2`). A specific `ro`/`rw` child under a `--sandbox-deny` parent is allowed. Isolation is applied even when `ATOOLS_USE_PY=1`.
- **Quoting Rule**: Avoid unescaped backticks inside double-quoted prompt strings; use single quotes or `printf` when passing shell snippets.

---

## 3. Identifiers & Exit Codes

| Identifier | Format & Role |
|---|---|
| **Label (`--label`)** | Unique arouter session handle (`--name` alias). Default: `arun-<tier>-<epoch>`. Must be unique across active and canonical sessions. |
| **Canonical ID** | 32-char hex UUID directory under `/var/log/atools/sessions/<id>/` storing `meta.json` and logs. |
| **Engine Session ID** | Native thread ID (`engine_session_id` / `chat_id` — Goose `YYYYMMDD_NNN` or Grok session id; legacy Cursor UUIDs under `~/.cursor` are read-only) used for thread continuation. |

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

1. **Label vs parent provenance**: Append `-L2` (or deeper) only when you want Goose pod isolation. A child that inherits `ATOOLS_CANONICAL_ID` records `parent_id` for lineage and skips its own Forum Topic, but stays host-class `L1` unless the label has `-L{n}` with `n > 1`. Use that for parallel Grok helpers on the host workspace; use `-L2` plus `FILES:`/`TASK:`/`VERIFY:` for isolated Goose pods. `--engine cursor` remains a retired alias that routes to `grok`.
2. **Single-loop polling (L1)**: Remove stale digest files before dispatch and wait in a single blocking shell loop rather than burning turns polling `arouter ps`/`arouter logs`.
3. **No git in L2 workspaces**: L2 pods run in isolated non-git copies of allowlisted `FILES`; never invoke `git diff` or `git status` inside L2 tasks.
4. **Stop on green `VERIFY` (L2)**: Once the host-verified `VERIFY` command exits `0`, emit the 5-line digest immediately without extra verification churn.
5. **Do not probe CLI docs**: Rely on this guide (`arouter guide` / `arouter --guide`) rather than spending turns running `--help`.

---

## 6. Execution Levels & Limits (L0 / L1 / L2)

| Dimension | Unlabeled / `-L0` / `-L1` | `-L2` / `-L3`+ |
|---|---|---|
| **Workspace & Unit** | Host workspace; interactive `goose session` | Transient systemd unit (`atools-runner-<label>`) with ephemeral UID; `goose run --text` |
| **Telegram Topic** | Enabled (except `-L{n}` with `n > 1` suppressed) | Suppressed (grouped under `ACTIVE SUB`) |
| **Turn / Action Budget** | Default `50`, hard cap `100` (`0` or `unlimited` omits `--max-turns` for unlimited turns) | Default `15`, hard cap `25` (`0` or `unlimited` omits `--max-turns`) |
| **Concurrency** | Interactive tmux session (subject to label uniqueness / exit `73`) | Max `3` concurrent pods (exit `75` when full) |
| **Goose Auto-Compact Threshold** | `-L0` standalone: `0.80`; `-L1` / unlabeled orchestrator: `0.50` (`--single-shot` sets `0.0` + `GOOSE_DISABLE_SESSION_NAMING=true`; overridable via `GOOSE_AUTO_COMPACT_THRESHOLD`) | `0.80` (`--single-shot` sets `0.0`; overridable via `GOOSE_AUTO_COMPACT_THRESHOLD`) |
| **Exit & Digest Behavior** | Does NOT auto-exit after final turn (stays at `> Enter to send` until `/exit` or watchdog timeout); `-L0` skips `pacer.yaml` | Auto-exits and writes `~/.atools/arouter/digests/<label>.digest` |

### Input Size Limits

- **Piped `stdin`**: Capped at `ATOOLS_MAX_PIPED_BYTES` (default `32 KB`, hard cap `256 KB`).
- **Inline prompt strings**: Subject to Linux `MAX_ARG_STRLEN` (`~128 KB`).
- **Large payloads (`--single-shot` + `--instructions`)**: Use `--single-shot --instructions <file>` (supports up to 4 MB without hitting Linux `MAX_ARG_STRLEN` or the 256 KB piped stdin cap).

---

## 7. L2 Pod Dispatch Contract

Use this mandatory prompt schema when dispatching L2 pods:

```text
FILES: relative/path1, relative/path2
TASK: <concise task; no backticks or $() inside double-quoted bash strings>
VERIFY: <single-line host-run verification command, <=4096 bytes>
```

- **`FILES:` rules**: Relative paths only — no absolute paths, `..`, globs, symlinks, or `.git`. Missing target files are allowed as new outputs.
- **TOCTOU staging rule**: `pod_fs.py` hashes all `FILES:` on the host before start and aborts publish if any host file changes mid-run. Avoid running L2 directly on live-synced directories (such as Syncthing); stage in a neutral directory like `/tmp` and copy verified outputs.
- **Output contract**: L2 workers end with the 5-line `runner.yaml` digest; L1 polls `~/.atools/arouter/digests/<label>.digest` in a single blocking loop and requires `RUNNER_EXIT_CODE: 0` + `VERIFIER_EXIT_CODE: 0`.

---

## 8. Mid-Run Telegram Notifications & Wiretap

- **Mid-run assistant bubbles**: `fleet` forwards `**Plan**`, `**Finding**`, and `**Pivot**` bubbles equally as `📍 Milestone` cards (`category="cognition"`, alongside unprefixed initial `pretool` `💭 Thought` cards) rather than waiting solely for the final `Ready` card.
- **Inspecting outbound Telegram traffic**: Use `arouter fleet status` and `arouter logs <session> --wiretap [--raw] [--md] [--limit N]` (which reads canonical `<ATOOLS_SESSIONS_ROOT>/<id>/tg_wire.jsonl` first, falling back to `ATOOLS_TELEGRAM_AUDIT_LOG` with 20 MB `.1` rotation) to inspect daemon state and outbound Telegram traffic.
