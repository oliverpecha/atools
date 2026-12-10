//! CLI for Goose composer readiness. Pane text is read from stdin.
//! Exit 0 means ready; exit 1 means not ready. Stdout stays empty.

use std::ffi::OsString;
use std::io::{self, Read, Write};
use std::path::Path;
use std::process;

use atools_tmux::{goose_initial_prompt_ready, goose_tui_idle_composer};
use clap::{Parser, Subcommand};

#[derive(Parser, Debug)]
#[command(
    name = "atools-tmux",
    about = "Tmux pane parsing and Goose TUI readiness checks"
)]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand, Debug)]
enum Command {
    /// Exit 0 when Goose finished extension load and the empty composer can take keys
    GooseInitialPromptReady {
        /// Pane text used when stdin is empty. A single existing file path is read.
        #[arg(trailing_var_arg = true, allow_hyphen_values = true)]
        pane_args: Vec<OsString>,
    },
    /// Exit 0 when Goose is showing an empty idle composer
    GooseTuiIdleComposer {
        /// Pane text used when stdin is empty. A single existing file path is read.
        #[arg(trailing_var_arg = true, allow_hyphen_values = true)]
        pane_args: Vec<OsString>,
    },
}

fn main() {
    let cli = match Cli::try_parse_from(std::env::args_os()) {
        Ok(cli) => cli,
        Err(err) => finish_clap(err),
    };
    let (ready_cmd, pane_args) = match cli.command {
        Command::GooseInitialPromptReady { pane_args } => (true, pane_args),
        Command::GooseTuiIdleComposer { pane_args } => (false, pane_args),
    };
    let pane = pane_text(&pane_args);
    let ready = if ready_cmd {
        goose_initial_prompt_ready(&pane)
    } else {
        goose_tui_idle_composer(&pane)
    };
    process::exit(if ready { 0 } else { 1 });
}

fn finish_clap(err: clap::Error) -> ! {
    let code = err.exit_code();
    let message = err.to_string();
    let mut sink: Box<dyn Write> = if err.use_stderr() {
        Box::new(io::stderr().lock())
    } else {
        Box::new(io::stdout().lock())
    };
    match sink.write_all(message.as_bytes()) {
        Ok(()) => process::exit(code),
        Err(ioe) if ioe.kind() == io::ErrorKind::BrokenPipe => process::exit(0),
        Err(_) => process::exit(if code == 0 { 0 } else { 1 }),
    }
}

fn pane_text(pane_args: &[OsString]) -> String {
    let from_stdin = read_stdin();
    if !from_stdin.is_empty() {
        return from_stdin;
    }
    if pane_args.len() == 1 {
        if let Some(path) = pane_args[0].to_str() {
            if !path.contains('\n') && Path::new(path).is_file() {
                if let Ok(bytes) = std::fs::read(path) {
                    return String::from_utf8_lossy(&bytes).into_owned();
                }
            }
        }
    }
    pane_args
        .iter()
        .map(|arg| arg.to_string_lossy().into_owned())
        .collect::<Vec<_>>()
        .join("\n")
}

fn read_stdin() -> String {
    let mut buf = Vec::new();
    let mut stdin = io::stdin();
    loop {
        match stdin.read_to_end(&mut buf) {
            Ok(_) => break,
            Err(err) if err.kind() == io::ErrorKind::Interrupted => continue,
            Err(err) if err.kind() == io::ErrorKind::BrokenPipe => {
                if buf.is_empty() {
                    process::exit(0);
                }
                break;
            }
            Err(_) => break,
        }
    }
    String::from_utf8_lossy(&buf).into_owned()
}
