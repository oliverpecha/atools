# Stage 1-2 lessons, addendum 2026-12

1. **Mocked tests can hide a refused call.** actl built `-n -t -d` while the real `arouter` accepts long flags only; mocked tests passed. Add a contract check against the real binary's help text.
2. **A proof is only as strong as the clone it runs in.** `P-S2-18` diffs against `merge-base HEAD main`; when `HEAD` is the merge on `main` it compares nothing. Name proofs by what they actually check and retire the ones that check nothing.
3. **`grep -q` in a pipeline under `pipefail` is a race.** The reader exits at the first match, the writer dies of SIGPIPE, and a correct test reports failure. Test membership without a pipe. Evidence: the original `P-S0-02` failed 6 of 12 runs.
4. **Approvals bound to a hash, plans printed before approval.** Every owner-action script prints its plan unapproved, accepts only an approval file holding its own sha256, and consumes it only on success.
5. **Merge by equal tree.** Gate the merge in a scratch clone, merge for real, then require the same tree hash and the expected parents; keep a rollback ref.
6. **Unattended chains need interlocks.** Detach defaults, process-group kills, status-hash baselines, lock checks and a stop file were all needed for the overnight queue.
7. **Docs drift because nothing enforces it.** Agents skipped `--help`, guide and README updates. Instructions in prose are advisory; enforce with a deterministic check whose error message says how to fix it.
8. **Renames leave residue.** The engine rename to `grok` left old names in help, guide, config and about 130 engine values in code and tests. Plan the census with the rename, and never reproduce the retired name in new text.
9. **Test host-config changes on a copy.** A config edit meant as a test left the default engine changed until restored; use a fake `HOME`.
10. **Evidence has to be the raw output.** A review bundle once held the runner script instead of its output, and a positive control reported "pass" over failing lines. Bundle the archived output with its hash, and bind it to the commit and tree under test.
11. **Capacity.** One gated Python item takes about 10 minutes; the machine has little memory, so `MAXPAR=1`.
