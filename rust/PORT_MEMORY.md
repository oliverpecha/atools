# Rust Port Memory (`WI-RUST-1`)

## Core Python-to-Rust Runtime Traps
1. **BrokenPipe / SIGPIPE:** Never panic on piped stdout (`println!`); write via `io::stdout().lock()` helper exiting `0` on `ErrorKind::BrokenPipe`.
2. **Exit Codes & Signals:** Never exit `101` on handled errors; parse CLI args via `args_os`; scope `allow_hyphen_values` to numeric/signal flags (`--exit-code -9`); mirror Python `subprocess` / `record-exit` signal codes via `ExitStatusExt::signal`.
3. **Display Width & Text Wrapping:** Replicate `core/terminal.py` astral emoji (`>= 0x1F300` -> width `2`) and zero-width variation selector guards before `unicode-width`; pin `textwrap::WrapAlgorithm::FirstFit`.
4. **JSON & SQLite Fidelity:** Use `serde_json` `preserve_order` where key order matters; **never** copy Python's `timeout=1.0`—enforce `busy_timeout(Duration::from_millis(5000))` on every read/write SQLite connection and handle dynamic column affinity (`ValueRef`) explicitly.
5. **Atomic Writes (`tempfile` in `[dependencies]`):** Always use `tempfile::NamedTempFile::new_in(parent_dir)` (never manual `.tmp` files without drop cleanup), set explicit `Permissions::from_mode(0o600)`, `sync_all()`, `persist(dest)`, and fsync `parent_dir`.
6. **Zero Loop-Compiled Regexes:** Compile all static regexes once via `std::sync::OnceLock<Regex>`; never call `Regex::new` inside loops or per-call helpers.
7. **Next-Wave Public Facades:** Export typed `pub enum <Module>Error` (e.g., `Contract`, `Ambiguous`) and keep all Python `__init__.py` facade functions `pub` even if unused by the current wave's CLI.

## Wave 6 Zero-Trust Audit Amendments (2026-12-11)
6. `panic = "abort"` Safety: Never `.unwrap()`/`.expect()` on dynamic `serde_json::Value` (`as_object_mut`), slice `.last()`, or `Mutex::lock()` (use `.unwrap_or_else(|e| e.into_inner())`).
7. Summary/List Streaming RSS: Never hydrate full SQLite `messages.content_json` or Cursor transcript bodies for `--list` rows; read header columns only (`120.1 MB -> 14.0 MB`).
8. Submodule Test Gating: Always put `#[cfg(test)]` on parent `mod` declarations (`#[cfg(test)] mod uat_regression;`) so test helpers and `tempfile` never enter `--release`.
9. Stage A Wrapper Passthrough: `bin/arouter` must dispatch internal subcommands (`model-resolver`, `empty-turn-guard`, `session-cost`) in `_use_rust_arouter` mode while keeping `python3 -m router.config resolve` in the Python branch (`INST-05`).
