use std::io::ErrorKind;
use std::process::ExitCode;

use clap::{Parser, error::ErrorKind as ClapKind};

#[derive(Parser, Debug)]
#[command(
    name = "afleet",
    about = "atools fleet supervision daemon",
    after_help = "\
afleet guide | --guide     Print the operator guide
afleet readme | --readme   Print the maintainer readme"
)]
struct Cli {}

/// Top-level `guide` / `--guide` / `readme` / `--readme`. Other argv is ignored.
fn doc_kind(args: &[std::ffi::OsString]) -> Option<&'static str> {
    let raw = args.get(1)?.to_str()?;
    let folded = raw.trim().to_ascii_lowercase();
    match folded.as_str() {
        "--guide" | "guide" => Some("guide"),
        "--readme" | "readme" => Some("readme"),
        _ => None,
    }
}

fn is_broken_pipe(err: &clap::Error) -> bool {
    if err.kind() != ClapKind::Io {
        return false;
    }
    let mut src = std::error::Error::source(err);
    while let Some(cur) = src {
        if let Some(ioe) = cur.downcast_ref::<std::io::Error>() {
            return ioe.kind() == ErrorKind::BrokenPipe;
        }
        src = cur.source();
    }
    false
}

fn is_help_arg(arg: &std::ffi::OsStr) -> bool {
    matches!(arg.to_str(), Some("--help" | "-h" | "--version" | "-V"))
}

fn exit_code(code: i32) -> ExitCode {
    if code < 0 {
        ExitCode::from(1)
    } else {
        ExitCode::from(code as u8)
    }
}

fn main() -> ExitCode {
    let args: Vec<std::ffi::OsString> = std::env::args_os().collect();
    if args.iter().any(|arg| arg.to_str().is_none()) {
        afleet::stdio::stderr_line("afleet: argument is not valid UTF-8");
        return ExitCode::from(2);
    }
    if let Some(kind) = doc_kind(&args) {
        return exit_code(afleet::docs_cli::write_kind(kind));
    }
    if args.iter().skip(1).any(|arg| is_help_arg(arg)) {
        match Cli::try_parse_from(&args) {
            Ok(_) => return ExitCode::SUCCESS,
            Err(err) => {
                if is_broken_pipe(&err) {
                    return ExitCode::SUCCESS;
                }
                err.exit();
            }
        }
    }
    match afleet::daemon::route_non_help(&args) {
        Ok(()) => {
            afleet::daemon::run_fleet(None, None, None);
            ExitCode::SUCCESS
        }
        Err(code) => exit_code(code),
    }
}
