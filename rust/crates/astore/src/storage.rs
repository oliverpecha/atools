//! Wave 1A: canonical session storage & internal-storage subcommands.

pub mod canonical;
pub mod cli;
pub mod deletion;
pub mod grok;
pub mod primitives;
pub mod transcripts;

#[cfg(test)]
mod record_exit_tests;
