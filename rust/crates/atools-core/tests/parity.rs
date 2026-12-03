use std::path::Path;

use atools_core::{config, docs, duration, labels, terminal};
use serde::Deserialize;

#[derive(Deserialize)]
struct Goldens {
    parse_duration: Vec<ParseCase>,
    duration_format: Vec<DurFmtCase>,
    format_duration_cell: Vec<StrCase>,
    duration_to_seconds: Vec<ToSecCase>,
    format_until_clock: Vec<UntilCase>,
    label_depth_level: Vec<LabelCase>,
    visible_width: Vec<WidthCase>,
    clip_visible: Vec<ClipCase>,
    pad_visible: Vec<PadCase>,
    physical_rows: Vec<PhysCase>,
    split_incomplete_ansi: Vec<SplitCase>,
    is_chrome_line: Vec<ChromeCase>,
    simple_stream_filter: Vec<StreamCase>,
    guide_path: Vec<DocsCase>,
}

#[derive(Deserialize)]
struct ParseCase { input: String, ok: Option<String>, err: bool }
#[derive(Deserialize)]
struct DurFmtCase {
    seconds: f64,
    unit_pair: [String; 2],
    shows_seconds: bool,
    two_col: String,
    compact: String,
    pretty: String,
    live: String,
}
#[derive(Deserialize)]
struct StrCase { raw: String, out: String }
#[derive(Deserialize)]
struct ToSecCase { raw: String, out: Option<i64> }
#[derive(Deserialize)]
struct UntilCase { start_ts: f64, watchdog: String, now: f64, out: String }
#[derive(Deserialize)]
struct LabelCase { name: String, out: Option<u32> }
#[derive(Deserialize)]
struct WidthCase { text: String, width: usize }
#[derive(Deserialize)]
struct ClipCase { text: String, max_width: usize, reset: bool, out: String }
#[derive(Deserialize)]
struct PadCase { text: String, width: usize, out: String }
#[derive(Deserialize)]
struct PhysCase { lines: Vec<String>, cols: usize, out: usize }
#[derive(Deserialize)]
struct SplitCase { buf: String, out: [String; 2] }
#[derive(Deserialize)]
struct ChromeCase { line: String, out: bool }
#[derive(Deserialize)]
struct StreamCase { recent: usize, chunks: Vec<String>, outs: Vec<String> }
#[derive(Deserialize)]
struct DocsCase { tool: String, kind: String, rel: String }

fn load_goldens() -> Goldens {
    let raw = include_str!("fixtures/wave0_goldens.json");
    serde_json::from_str(raw).expect("valid wave0_goldens.json")
}

#[test]
fn parity_config_constants() {
    assert_eq!(config::TRANSCRIPTS_GLOB, "/root/.cursor/projects/*/agent-transcripts/*/*.jsonl");
    assert_eq!(config::CHATS_GLOB_BASE, "/root/.cursor/chats/*");
    assert_eq!(config::PROJECTS_TRANSCRIPTS_BASE, "/root/.cursor/projects/*/agent-transcripts");
    let p = config::router_config_path();
    assert!(!p.as_os_str().is_empty());
}

#[test]
fn parity_docs_guide_path() {
    let g = load_goldens();
    let root = Path::new("/repo");
    for c in g.guide_path {
        let got = docs::guide_path(root, &c.tool, &c.kind);
        assert_eq!(got, root.join(&c.rel), "tool={} kind={}", c.tool, c.kind);
    }
}

#[test]
fn parity_duration() {
    let g = load_goldens();
    for c in g.parse_duration {
        let got = duration::parse_duration(&c.input);
        if c.err {
            assert!(got.is_err(), "expected err for {:?}", c.input);
        } else {
            assert_eq!(got.ok(), c.ok, "input={:?}", c.input);
        }
    }
    for c in g.duration_format {
        let (a, b) = duration::duration_unit_pair(c.seconds);
        assert_eq!([a, b], c.unit_pair, "seconds={}", c.seconds);
        assert_eq!(duration::duration_shows_seconds(c.seconds), c.shows_seconds);
        assert_eq!(duration::format_two_col_duration(c.seconds), c.two_col);
        assert_eq!(duration::format_compact_duration(c.seconds), c.compact);
        assert_eq!(duration::format_pretty_span(c.seconds), c.pretty);
        assert_eq!(duration::format_live_duration(c.seconds), c.live);
    }
    for c in g.format_duration_cell {
        assert_eq!(duration::format_duration_cell(&c.raw), c.out, "raw={:?}", c.raw);
    }
    for c in g.duration_to_seconds {
        assert_eq!(duration::duration_to_seconds(&c.raw), c.out, "raw={:?}", c.raw);
    }
    for c in g.format_until_clock {
        assert_eq!(
            duration::format_until_clock(c.start_ts, &c.watchdog, Some(c.now)),
            c.out,
            "wd={:?} now={}",
            c.watchdog,
            c.now
        );
    }
}

#[test]
fn parity_labels() {
    let g = load_goldens();
    for c in g.label_depth_level {
        assert_eq!(labels::label_depth_level(&c.name), c.out, "name={:?}", c.name);
    }
}

#[test]
fn parity_terminal() {
    let g = load_goldens();
    for c in g.visible_width {
        assert_eq!(terminal::visible_width(&c.text), c.width, "text={:?}", c.text);
    }
    for c in g.clip_visible {
        assert_eq!(
            terminal::clip_visible(&c.text, c.max_width, c.reset),
            c.out,
            "text={:?} mw={}",
            c.text,
            c.max_width
        );
    }
    for c in g.pad_visible {
        assert_eq!(terminal::pad_visible(&c.text, c.width), c.out, "text={:?}", c.text);
    }
    for c in g.physical_rows {
        let refs: Vec<&str> = c.lines.iter().map(String::as_str).collect();
        assert_eq!(terminal::physical_rows(&refs, c.cols), c.out);
    }
    for c in g.split_incomplete_ansi {
        let (a, b) = terminal::split_incomplete_ansi(&c.buf);
        assert_eq!([a, b], c.out, "buf={:?}", c.buf);
    }
    for c in g.is_chrome_line {
        assert_eq!(terminal::is_chrome_line(&c.line), c.out, "line={:?}", c.line);
    }
    for c in g.simple_stream_filter {
        let mut f = terminal::SimpleStreamFilter::new(c.recent);
        let mut got: Vec<String> = c.chunks.iter().map(|ch| f.feed(ch)).collect();
        got.push(f.flush_partial());
        assert_eq!(got, c.outs);
    }
}
