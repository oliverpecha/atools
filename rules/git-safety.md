# Global Agent Operating Guidelines

## Git Safety & Branch Hygiene
1. **Branch Protection:** NEVER commit directly to `main`, `master`, or release branches. Always verify that `git branch --show-current` begins with `wip/` before staging or committing.
2. **Feature Isolation:** All experiments, patches, and refactors MUST occur on an isolated `wip/*` branch. If on a protected branch, checkout a wip branch first.
3. **No Upstream Mutations:** NEVER execute `git push` or modify remote refs under any circumstances. Remote synchronization is strictly reserved for human operators.
4. **Assertion-Gated Exit:** Never commit until all project tests/proofs pass. Conclude every completed run with `git status`.
5. **Commit Protocol & Work Item Tagging:** Format commits as `<type>(<scope>): <summary> (WI-<id>)`, followed by a **blank line** (required so `git --oneline` does not collapse the message), then blank-line-separated `Why:`, `What changed:` (`- <file>: <change>` bullets), and `Result:` sections (lead `Result:` with observed behavioral/runtime impact, performance deltas, or verified outcomes; append routine test/proof suite pass counts afterward). For `fix`/`revert` commits, run `git log -n 5 --oneline -- <files>` first and cite the originating/relevant bare SHA(s) in `Why:` (never `commit <sha>`, not blindly `HEAD`). Pick the matching `WI-<STREAM>-<N>` namespace or open a descriptive `WI-<SUBSYSTEM>-1` for a distinct workstream. NEVER bypass hooks with `--no-verify` or `-n`, and NEVER modify `.git/hooks` or `core.hooksPath`.
6. **Multi-Worktree Isolation:** NEVER checkout, rebase, or mutate a branch checked out in another linked worktree. Cross-worktree integration is performed exclusively via `--no-ff` merge gates on the integration branch.
