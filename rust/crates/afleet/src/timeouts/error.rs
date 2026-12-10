//! Timer configuration errors. `Contract` is a broken file or env value.
//! `Ambiguous` is an unknown timeout name.

use std::fmt;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TimersConfigError {
    Contract(String),
    Ambiguous(String),
}

impl TimersConfigError {
    pub fn message(&self) -> &str {
        match self {
            TimersConfigError::Contract(s) | TimersConfigError::Ambiguous(s) => s,
        }
    }
}

impl fmt::Display for TimersConfigError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.message())
    }
}

impl std::error::Error for TimersConfigError {}
