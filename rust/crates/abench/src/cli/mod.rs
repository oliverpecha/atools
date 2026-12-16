//! CLI dispatch for validate, probe, run, status, stop, and index.

mod ops;

use std::ffi::{OsStr, OsString};
use std::fs;
use std::io::ErrorKind as IoKind;
use std::path::{Path, PathBuf};
use std::process::Command;

use clap::error::ErrorKind;
use clap::{Parser, Subcommand};

use crate::adapters::get_adapter;
use crate::indexer::{build_suite_index, default_index_path};
use crate::probe::run_probe;
use crate::runner::BenchmarkRunner;
use crate::schema::{load_manifest, sha256_file, validate_suite_schema};
use crate::util::{println_err, println_out, py_repr, shlex_quote, which, write_out};

pub use ops::{ppid_from_proc_stat, status_label};
use ops::{cmd_status, cmd_stop, tmux_alive};

#[derive(Parser, Debug)]
#[command(
    name = "abench",
    about = "Extensible multi-engine LLM & agent benchmarking CLI (zero orchestrator tokens)"
)]
struct Cli {
    #[command(subcommand)]
    cmd: Cmd,
}

#[derive(Subcommand, Debug)]
enum Cmd {
    /// Validate suite manifest, artifact SHA, and adapter preflight
    Validate { suite: String },
    /// Preflight SHA/404/adapter checks + optional live arithmetic ping
    Probe {
        suite: String,
        #[arg(long, default_value = "")]
        only: String,
        #[arg(long)]
        ping: bool,
    },
    /// Run benchmark suite sequentially (auto-resumes on PASS)
    Run {
        suite: String,
        #[arg(long)]
        detach: bool,
        #[arg(long, default_value = "")]
        only: String,
        #[arg(long)]
        force: bool,
        #[arg(long)]
        dry_run: bool,
    },
    /// Show queue liveness, state, stop banner, results summary, and log tail
    Status { suite_id: Option<String> },
    /// Terminate detached tmux benchmark session and child processes
    Stop { suite_id: String },
    /// Regenerate Markdown batch index and JSONL summary from output_dir
    Index {
        suite: String,
        #[arg(long, default_value = "")]
        out: String,
        #[arg(long)]
        dry_run: bool,
    },
}

pub fn run<I, T>(args: I) -> i32
where
    I: IntoIterator<Item = T>,
    T: Into<OsString>,
{
    let args: Vec<OsString> = args.into_iter().map(Into::into).collect();
    let rest = args.get(1..).unwrap_or(&[]);
    if rest.iter().any(|a| is_arg(a, "--guide") || is_arg(a, "guide")) {
        return print_doc("abench_guide.md");
    }
    if rest.iter().any(|a| is_arg(a, "--readme") || is_arg(a, "readme")) {
        return print_doc("abench_readme.md");
    }
    match Cli::try_parse_from(&args) {
        Ok(cli) => dispatch(cli),
        Err(err) => {
            let code = match err.kind() {
                ErrorKind::DisplayHelp | ErrorKind::DisplayVersion => 0,
                _ => 2,
            };
            match err.print() {
                Ok(()) => code,
                Err(ioe) if ioe.kind() == IoKind::BrokenPipe => 0,
                Err(_) => code,
            }
        }
    }
}

fn is_arg(arg: &OsStr, lit: &str) -> bool {
    arg == lit
}

fn dispatch(cli: Cli) -> i32 {
    match cli.cmd {
        Cmd::Validate { suite } => cmd_validate(&suite),
        Cmd::Probe { suite, only, ping } => cmd_probe(&suite, &only, ping),
        Cmd::Run { suite, detach, only, force, dry_run } => cmd_run(&suite, detach, &only, force, dry_run),
        Cmd::Status { suite_id } => cmd_status(suite_id.as_deref()),
        Cmd::Stop { suite_id } => cmd_stop(&suite_id),
        Cmd::Index { suite, out, dry_run } => cmd_index(&suite, &out, dry_run),
    }
}

fn cmd_validate(suite_path: &str) -> i32 {
    let suite = match load_manifest(Path::new(suite_path)) {
        Ok(suite) => suite,
        Err(err) => {
            println_err(&format!("ERROR: failed to load manifest: {err}"));
            return 1;
        }
    };
    let mut errors = validate_suite_schema(&suite);
    if let Some(art) = &suite.artifact {
        let ap = Path::new(&art.path);
        if !ap.exists() {
            errors.push(format!("Missing artifact: {}", ap.display()));
        } else if let Some(expected) = &art.expected_sha256 {
            match sha256_file(ap) {
                Ok(got) if &got == expected => {
                    println_out(&format!(
                        "  [OK] artifact SHA-256 verified: {} ({}...)",
                        ap.display(),
                        &got[..got.len().min(12)]
                    ));
                }
                Ok(got) => errors.push(format!("SHA mismatch: got={got} expected={expected}")),
                Err(err) => errors.push(format!("SHA mismatch: unreadable artifact: {err}")),
            }
        }
    }
    for spec in &suite.runs {
        let Some(adapter) = get_adapter(&spec.adapter) else {
            errors.push(format!("{}: unknown adapter '{}'", spec.slug, spec.adapter));
            continue;
        };
        let (ok, msg) = adapter.preflight(spec);
        let tag = if ok { "OK" } else { "WARN" };
        println_out(&format!("  [{tag}] {} ({}): {msg}", spec.slug, spec.adapter));
    }
    if !errors.is_empty() {
        for err in errors {
            println_err(&format!("ERROR: {err}"));
        }
        return 1;
    }
    println_out(&format!("Suite '{}' validated ({} runs).", suite.suite_id, suite.runs.len()));
    0
}

fn cmd_probe(suite_path: &str, only: &str, ping: bool) -> i32 {
    let suite = match load_manifest(Path::new(suite_path)) {
        Ok(suite) => suite,
        Err(err) => {
            println_err(&format!("ERROR: failed to load manifest: {err}"));
            return 1;
        }
    };
    let only_owned = parse_only(only);
    let (rc, lines) = run_probe(&suite, only_owned.as_deref(), ping);
    for line in lines {
        println_out(&line);
    }
    rc
}

fn cmd_run(suite_path: &str, detach: bool, only: &str, force: bool, dry_run: bool) -> i32 {
    let suite_path = match Path::new(suite_path).canonicalize() {
        Ok(p) => p,
        Err(_) => PathBuf::from(suite_path),
    };
    let suite = match load_manifest(&suite_path) {
        Ok(suite) => suite,
        Err(err) => {
            println_err(&format!("ERROR: failed to load manifest: {err}"));
            return 1;
        }
    };
    let schema_errs = validate_suite_schema(&suite);
    if !schema_errs.is_empty() {
        for err in schema_errs {
            println_err(&format!("ERROR: {err}"));
        }
        return 1;
    }
    let only_owned = parse_only(only);
    if let Some(only_slugs) = &only_owned {
        let known: std::collections::BTreeSet<&str> = suite.runs.iter().map(|r| r.slug.as_str()).collect();
        let mut unknown: Vec<&str> = only_slugs.iter().map(String::as_str).filter(|s| !known.contains(s)).collect();
        unknown.sort();
        if !unknown.is_empty() {
            let avail: Vec<&str> = known.into_iter().collect();
            println_err(&format!(
                "ERROR: unknown --only slug(s): {} (available: {})",
                unknown.join(", "),
                avail.join(", ")
            ));
            return 1;
        }
    }
    let selected: Vec<_> = suite
        .runs
        .iter()
        .filter(|r| only_owned.as_ref().map(|set| set.iter().any(|s| s == &r.slug)).unwrap_or(true))
        .collect();
    if dry_run {
        println_out(&format!(
            "DRY-RUN suite={} output_dir={} work_dir={} selected={}/{}",
            suite.suite_id,
            suite.output_dir,
            suite.work_dir,
            selected.len(),
            suite.runs.len()
        ));
        for (i, run) in selected.iter().enumerate() {
            let pre = run
                .pre_filtered_status
                .as_ref()
                .map(|s| format!(" [PRE-FILTERED {s}]"))
                .unwrap_or_default();
            let params = serde_json::Value::Object(run.params.clone());
            println_out(&format!(
                "  {}. {} | {} | {} | mode={} | params={}{pre}",
                i + 1,
                run.slug,
                run.adapter,
                run.model,
                run.mode,
                py_repr(&params)
            ));
        }
        return 0;
    }
    if detach {
        return detach_run(&suite, &suite_path, only, force);
    }
    let runner = match BenchmarkRunner::new(suite) {
        Ok(runner) => runner,
        Err(err) => {
            println_err(&format!("ERROR: {err}"));
            return 1;
        }
    };
    runner.run(only_owned.as_deref(), force)
}

fn detach_run(suite: &crate::schema::SuiteConfig, suite_path: &Path, only: &str, force: bool) -> i32 {
    let sess = format!("abench-{}", suite.suite_id);
    if which("tmux").is_none() {
        println_err("ERROR: tmux required for --detach");
        return 1;
    }
    if tmux_alive(&sess) {
        println_err(&format!(
            "ERROR: tmux session '{sess}' is already running (use `abench status {}` or `abench stop {}`)",
            suite.suite_id, suite.suite_id
        ));
        return 1;
    }
    let work = PathBuf::from(&suite.work_dir);
    if let Err(err) = fs::create_dir_all(&work) {
        println_err(&format!("ERROR: {err}"));
        return 1;
    }
    let log_file = work.join("queue.log");
    let exe = match std::env::current_exe() {
        Ok(exe) => exe,
        Err(err) => {
            println_err(&format!("ERROR: {err}"));
            return 1;
        }
    };
    let mut inner = vec![exe.display().to_string(), "run".into(), suite_path.display().to_string()];
    if !only.is_empty() {
        inner.extend(["--only".into(), only.to_string()]);
    }
    if force {
        inner.push("--force".into());
    }
    let quoted = inner.iter().map(|s| shlex_quote(s)).collect::<Vec<_>>().join(" ");
    let shell_cmd = format!("{quoted} 2>&1 | tee -a {}", shlex_quote(&log_file.display().to_string()));
    match Command::new("tmux")
        .args(["new-session", "-d", "-s", &sess, "bash", "-lc", &shell_cmd])
        .status()
    {
        Ok(status) if status.success() => {
            println_out(&format!("Launched detached tmux session: {sess} (log: {})", log_file.display()));
            0
        }
        Ok(status) => status.code().unwrap_or(1),
        Err(err) => {
            println_err(&format!("ERROR: {err}"));
            1
        }
    }
}

fn cmd_index(suite_path: &str, out: &str, dry_run: bool) -> i32 {
    let suite = match load_manifest(Path::new(suite_path)) {
        Ok(suite) => suite,
        Err(err) => {
            println_err(&format!("ERROR: failed to load manifest: {err}"));
            return 1;
        }
    };
    let default_out = default_index_path(&suite);
    let out_md = if dry_run {
        None
    } else if out.is_empty() {
        Some(default_out)
    } else {
        Some(PathBuf::from(out))
    };
    let out_jsonl = if dry_run {
        None
    } else {
        Some(PathBuf::from(&suite.work_dir).join("index_results.jsonl"))
    };
    match build_suite_index(&suite, out_md.as_deref(), out_jsonl.as_deref()) {
        Ok((md, rows, written)) => {
            if dry_run {
                println_out(&md);
            } else {
                println_out(&format!(
                    "Wrote index ({} runs): {}",
                    rows.len(),
                    written.map(|p| p.display().to_string()).unwrap_or_default()
                ));
                if let Some(path) = out_jsonl {
                    println_out(&format!("Wrote machine-readable summary: {}", path.display()));
                }
            }
            0
        }
        Err(err) => {
            println_err(&format!("ERROR: {err}"));
            1
        }
    }
}

fn parse_only(raw: &str) -> Option<Vec<String>> {
    let items: Vec<String> = raw.split(',').map(str::trim).filter(|s| !s.is_empty()).map(str::to_string).collect();
    if items.is_empty() {
        None
    } else {
        Some(items)
    }
}

fn print_doc(filename: &str) -> i32 {
    let doc = repo_dir().join("docs").join("guide").join(filename);
    if !doc.is_file() {
        println_err(&format!("ERROR: documentation file not found: {}", doc.display()));
        return 1;
    }
    match fs::read(&doc) {
        Ok(bytes) => {
            let mut text = String::from_utf8_lossy(&bytes).into_owned();
            text.push('\n');
            write_out(&text);
            0
        }
        Err(err) => {
            println_err(&format!("ERROR: failed to read {}: {err}", doc.display()));
            1
        }
    }
}

fn repo_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../..")
        .canonicalize()
        .unwrap_or_else(|_| PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../.."))
}
