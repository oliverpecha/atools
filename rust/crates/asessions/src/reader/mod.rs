//! Session transcript, metadata, and Goose DB reading.

use std::fmt;

pub mod blocks;
pub mod goose;
mod goose_match;
pub(crate) mod list_meta;
pub mod locate;
pub mod meta;
mod meta_match;
pub mod telemetry;
pub mod text;

pub use blocks::*;
pub use goose::*;
pub use goose_match::match_goose_session_for_arouter;
pub use locate::*;
pub use meta::*;
pub use meta_match::find_session_name;
pub use telemetry::*;
pub use text::*;

#[derive(Debug, Clone)]
pub enum ReaderError {
    Contract(String),
    Ambiguous(String),
}

impl fmt::Display for ReaderError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            ReaderError::Contract(msg) | ReaderError::Ambiguous(msg) => f.write_str(msg),
        }
    }
}

impl std::error::Error for ReaderError {}
