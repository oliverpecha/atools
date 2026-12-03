use clap::Parser;
use regex::Regex;
use rusqlite::Connection;
use serde::{Deserialize, Serialize};
use textwrap::{Options, WrapAlgorithm};
use unicode_width::UnicodeWidthStr;

#[derive(Parser)]
struct Cli {
    #[arg(default_value = "ok")]
    tag: String,
}

#[derive(Serialize, Deserialize, PartialEq, Debug)]
struct ProbeRow {
    tag: String,
    width: usize,
}

fn run_probe(tag: &str) -> ProbeRow {
    let re = Regex::new(r"^[a-z0-9_-]+$").expect("valid regex");
    assert!(re.is_match(tag));
    let conn = Connection::open_in_memory().expect("sqlite mem");
    conn.execute("CREATE TABLE t (v TEXT NOT NULL)", []).expect("ddl");
    conn.execute("INSERT INTO t (v) VALUES (?1)", [tag]).expect("ins");
    let got: String = conn.query_row("SELECT v FROM t LIMIT 1", [], |r| r.get(0)).expect("sel");
    let wrapped = textwrap::fill(&got, Options::new(16).wrap_algorithm(WrapAlgorithm::FirstFit));
    let _tmp = tempfile::NamedTempFile::new().expect("tmp");
    ProbeRow { width: UnicodeWidthStr::width(wrapped.as_str()), tag: wrapped }
}

fn main() {
    let cli = Cli::parse();
    let row = run_probe(&cli.tag);
    println!("{}", serde_json::to_string(&row).expect("json"));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wave1_graph_smoke() {
        let row = run_probe("probe_ok");
        assert_eq!(row.tag, "probe_ok");
        assert_eq!(row.width, 8);
        let _ = std::any::type_name::<trycmd::TestCases>();
    }
}
