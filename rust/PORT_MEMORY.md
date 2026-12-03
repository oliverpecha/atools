# Rust Port Memory (`WI-RUST-1`)

## Core Python-to-Rust Runtime Traps
1. **BrokenPipe / SIGPIPE:** Never panic on piped stdout (`println!`); write via `io::stdout().lock()` helper exiting `0` on `ErrorKind::BrokenPipe`.
2. **Exit Codes & Signals:** Never exit `101` on handled errors; parse CLI args via `args_os`; mirror Python `subprocess` / `record-exit` signal codes via `ExitStatusExt::signal`.
3. **Display Width & Text Wrapping:** Replicate `core/terminal.py` astral emoji (`>= 0x1F300` -> width `2`) and zero-width variation selector guards before `unicode-width`; pin `textwrap::WrapAlgorithm::FirstFit`.
4. **JSON & SQLite Fidelity:** Use `serde_json` `preserve_order` where key order matters; open SQLite with `busy_timeout(5000ms)` and handle dynamic column affinity explicitly.
5. **Atomic Writes:** Use `NamedTempFile::new_in(parent_dir)`, explicit `Permissions::from_mode`, `sync_all()`, `persist()`, and fsync parent dir.
