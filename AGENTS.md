# atools Agent Guidelines

## Branch, Index & Test Hygiene
- Work exclusively on `wip/*` branches. Never commit to `main`/`master` and never run `git push`.
- Stage exact file paths only; never sweep unrelated WIP changes from other sessions.
- Run targeted pytest/proof checks before committing. In `Result:`, lead with observed behavioral/runtime impact, performance deltas, or verified live outcomes, and append routine test/proof suite pass counts afterward.

## Commit Message Protocol (`hooks/commit-msg`)
- Header: `<type>(<scope>): <summary> (WI-<id>)` (types: `feat|fix|refactor|perf|test|proof|audit|eval|spec|chore|docs`).
- Always leave a **blank line** immediately after the header and between sections (`Why:`, `What changed:`, `Result:`).
- Use subsystem scopes (e.g., `router`, `fleet`, `sessions`, `bench`, `abash`, `actl`, `rules`, `audit`, `rehearsals`, `docs`).
- Match existing `WI-<STREAM>-<N>` workstreams (`WI-RULES-*`, `WI-AUDIT-*`, `WI-DOCS-*`, `WI-TOOLS-*`) or open a descriptive `WI-<SUBSYSTEM>-1` rather than forcing everything into `WI-TOOLS`.
- For `fix`/`revert` commits, run `git log -n 5 --oneline -- <files>` and cite the originating bare SHA(s) in `Why:` (never `commit <sha>`, not blindly `HEAD`).
- Never bypass hooks with `--no-verify`/`-n` or alter `core.hooksPath`.

## Installed Config Sync
- `hooks/pre-commit` & `hooks/commit-msg` mirror to `~/.config/git/hooks/`.
- `rules/git-safety.md` mirrors to `~/.cursor/rules/git-safety.md` (`SYNC-01`).
- `rules/goosehints` mirrors to `~/.config/goose/.goosehints`.
- Keep repo copies and installed copies identical (via `install.sh` or direct copy).

## Benchmark & Fixture Hygiene
- **Canonical Policy**: Follow `/home/syncer/Sync/atools-bench/README.md` for all `abench` inputs, mock fixtures, and run archiving.
- **Cutover Safety**: Keep migration fixtures, `ref/` snapshots, and run archives in `/home/syncer/Sync/atools-bench/` (not `/tmp/` or `/root/atools-rust/bench/`) so they survive production cutover to `/root/atools`.
