//! Argument types for `asessions internal-storage`.

use clap::{Args, Subcommand};

#[derive(Subcommand, Debug)]
pub enum InternalStorageCmd {
    /// Initialize or resume a canonical session directory and meta.json
    InitSession(InitSessionArgs),
    /// Bind an engine-native session ID to a canonical session
    BindNativeId(BindNativeIdArgs),
    /// Verify that a canonical session has a bound native engine_session_id
    VerifyNativeBound(VerifyNativeBoundArgs),
    /// Record an incomplete native ID binding failure
    RecordBindingIncomplete(RecordBindingIncompleteArgs),
    /// Poll an L1 Goose SQLite DB for the matching native session ID
    PollL1NativeId(PollL1NativeIdArgs),
    /// Resolve an L2 pod Goose native session ID from SQLite
    ResolvePodSid(ResolvePodSidArgs),
    /// Publish authoritative L2 logs, digest, transcript, and exit metadata
    PublishL2(PublishL2Args),
    /// Record exit code and sync session transcript artifact
    RecordExit(RecordExitArgs),
}

#[derive(Args, Debug)]
pub struct InitSessionArgs {
    #[arg(long)]
    pub label: String,
    #[arg(long, default_value = "goose")]
    pub engine: String,
    #[arg(long, default_value = "")]
    pub tier: String,
    #[arg(long, default_value = "gemini-3.8-flash")]
    pub model: String,
    #[arg(long, default_value = "")]
    pub cwd: String,
    #[arg(long, default_value = "")]
    pub canonical_id: String,
    #[arg(long, default_value = "")]
    pub parent_id: String,
    #[arg(long, default_value = "")]
    pub engine_session_id: String,
    #[arg(long)]
    pub resume: bool,
}

#[derive(Args, Debug)]
pub struct BindNativeIdArgs {
    #[arg(long)]
    pub canonical_id: String,
    #[arg(long)]
    pub engine_session_id: String,
    #[arg(long, default_value = "")]
    pub db_path: String,
}

#[derive(Args, Debug)]
pub struct PollL1NativeIdArgs {
    #[arg(long)]
    pub canonical_id: String,
    #[arg(long)]
    pub db_path: String,
    #[arg(long)]
    pub cwd: String,
    #[arg(long, allow_hyphen_values = true)]
    pub spawn_epoch: f64,
    #[arg(long, default_value = "")]
    pub explicit_sid: String,
}

#[derive(Args, Debug)]
pub struct VerifyNativeBoundArgs {
    #[arg(long)]
    pub canonical_id: String,
}

#[derive(Args, Debug)]
pub struct RecordBindingIncompleteArgs {
    #[arg(long)]
    pub canonical_id: String,
    #[arg(long, default_value_t = 78, allow_hyphen_values = true)]
    pub exit_code: i64,
}

#[derive(Args, Debug)]
pub struct ResolvePodSidArgs {
    #[arg(long)]
    pub db_path: String,
    #[arg(long)]
    pub label: String,
    #[arg(long, default_value = "")]
    pub explicit_sid: String,
    #[arg(long, default_value = "")]
    pub canonical_id: String,
}

#[derive(Args, Debug)]
pub struct PublishL2Args {
    #[arg(long)]
    pub canonical_id: String,
    #[arg(long)]
    pub label: String,
    #[arg(long, allow_hyphen_values = true)]
    pub runner_exit: i64,
    #[arg(long, allow_hyphen_values = true)]
    pub verifier_exit: i64,
    #[arg(long, allow_hyphen_values = true)]
    pub final_exit: i64,
    #[arg(long)]
    pub digest_file: String,
    #[arg(long)]
    pub runner_log: String,
    #[arg(long)]
    pub verify_log: String,
    #[arg(long, default_value = "")]
    pub pod_db: String,
    #[arg(long)]
    pub allow_mock_unmapped: bool,
}

#[derive(Args, Debug)]
pub struct RecordExitArgs {
    #[arg(long)]
    pub canonical_id: String,
    #[arg(long, allow_hyphen_values = true)]
    pub exit_code: i64,
}
