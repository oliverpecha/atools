//! Stdout writes that exit 0 on a closed pipe, matching Python's SIGPIPE handling.

use std::io::{self, Write};

pub fn stdout_line(text: &str) {
    let mut out = io::stdout().lock();
    if let Err(err) = writeln!(out, "{text}") {
        if err.kind() == io::ErrorKind::BrokenPipe {
            std::process::exit(0);
        }
    }
}

pub fn stdout_text(text: &str) {
    let mut out = io::stdout().lock();
    if let Err(err) = write!(out, "{text}") {
        if err.kind() == io::ErrorKind::BrokenPipe {
            std::process::exit(0);
        }
    }
}

pub fn stderr_line(text: &str) {
    let mut err = io::stderr().lock();
    if let Err(err) = writeln!(err, "{text}") {
        if err.kind() == io::ErrorKind::BrokenPipe {
            std::process::exit(0);
        }
    }
}
