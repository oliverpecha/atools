use clap::{Parser, Subcommand};
use std::env;
use std::ffi::OsString;
use std::process;

use asessions::storage::cli::{dispatch, InternalStorageCmd};

#[derive(Parser, Debug)]
#[command(name = "asessions", about = "atools session management CLI")]
struct Cli {
    #[command(subcommand)]
    command: TopCmd,
}

#[derive(Subcommand, Debug)]
enum TopCmd {
    /// Internal canonical session storage commands
    InternalStorage {
        #[command(subcommand)]
        subcmd: InternalStorageCmd,
    },
}

fn main() {
    let args: Vec<OsString> = env::args_os().collect();
    if args.get(1).is_some_and(|a| a == "internal-storage") {
        let cli = Cli::parse_from(args);
        let code = match cli.command {
            TopCmd::InternalStorage { subcmd } => match dispatch(subcmd) {
                Ok(c) => c,
                Err(err) => {
                    eprintln!("{err}");
                    1
                }
            },
        };
        process::exit(code);
    }
    process::exit(asessions::dispatch::run(&args));
}
