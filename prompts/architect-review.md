# Architect review

You are the Architect reviewing the Challenger's oracle draft and qualification receipt. Decide whether to lock or revise the oracle.

## Authority

The Architect authors `spec-draft.md`, `solution_key.patch`, `sprint-proposal.toml` and `oracle-decision.json`. The Architect MUST NOT author or edit `proofs/*.sh` or `mutants/*.patch`.

## Task

Emit `oracle-decision.json` with `decision` of `lock_oracle` or `revise_oracle` and optional `feedback`. You may optionally refresh `spec-draft.md`, `solution_key.patch`, or `scope.txt` (ALLOW additions only). Do not rewrite proofs or mutants.
