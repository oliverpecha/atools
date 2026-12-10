//! Stdout helpers that exit 0 on SIGPIPE instead of panicking.

use std::io::{self, Write};
use std::process;

fn handle(err: io::Error) {
    if err.kind() == io::ErrorKind::BrokenPipe {
        process::exit(0);
    }
}

pub fn out_print(text: &str) {
    let mut stdout = io::stdout().lock();
    if let Err(err) = stdout.write_all(text.as_bytes()) {
        handle(err);
    }
}

pub fn out_println(text: &str) {
    let mut stdout = io::stdout().lock();
    if let Err(err) = writeln!(stdout, "{text}") {
        handle(err);
    }
}

pub fn err_println(text: &str) {
    let mut stderr = io::stderr().lock();
    if let Err(err) = writeln!(stderr, "{text}") {
        if err.kind() == io::ErrorKind::BrokenPipe {
            process::exit(0);
        }
    }
}
