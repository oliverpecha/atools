// SPDX-License-Identifier: Apache-2.0
//! Headless ACP supervisor CLI.

use std::path::PathBuf;
use std::process;
use std::time::Duration;

use acp_exec::protocol::ExecMode;
use acp_exec::supervisor::{run_supervisor, SupervisorConfig};
use clap::{Parser, ValueEnum};

#[derive(Clone, Copy, Debug, ValueEnum)]
enum ModeArg {
    Oneshot,
    Batch,
    Interactive,
}

impl From<ModeArg> for ExecMode {
    fn from(value: ModeArg) -> Self {
        match value {
            ModeArg::Oneshot => Self::Oneshot,
            ModeArg::Batch => Self::Batch,
            ModeArg::Interactive => Self::Interactive,
        }
    }
}

#[derive(Parser, Debug)]
#[command(
    name = "acp-exec",
    about = "Headless 4-thread ACP supervisor",
    trailing_var_arg = true
)]
struct Cli {
    #[arg(long = "run-dir")]
    run_dir: PathBuf,
    #[arg(long = "run-id")]
    run_id: String,
    #[arg(long, value_enum)]
    mode: ModeArg,
    #[arg(long = "idle-timeout")]
    idle_timeout: Option<u64>,
    #[arg(long = "wall-timeout")]
    wall_timeout: Option<u64>,
    #[arg(required = true, allow_hyphen_values = true)]
    engine: Vec<String>,
}

fn main() {
    let cli = Cli::parse();
    let cfg = SupervisorConfig {
        run_dir: cli.run_dir,
        run_id: cli.run_id,
        mode: cli.mode.into(),
        idle_timeout: Duration::from_secs(cli.idle_timeout.unwrap_or(300)),
        wall_timeout: Duration::from_secs(cli.wall_timeout.unwrap_or(3600)),
        engine_cmd: cli.engine,
    };
    match run_supervisor(cfg) {
        Ok(code) => process::exit(code),
        Err(err) => {
            eprintln!("acp-exec: {err}");
            process::exit(1);
        }
    }
}
