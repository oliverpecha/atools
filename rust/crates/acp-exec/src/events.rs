// SPDX-License-Identifier: Apache-2.0
//! Single-writer append spool of monotonic JSONL event records with cursor tailing.

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::fs::{File, OpenOptions};
use std::io::{self, BufRead, BufReader, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct EventRecord {
    pub seq: u64,
    pub ts_ms: u64,
    pub kind: String,
    pub payload: Value,
}

pub struct EventSpoolWriter {
    file: File,
    next_seq: u64,
    bytes_written: u64,
}

pub struct EventCursorReader {
    path: PathBuf,
    byte_cursor: u64,
    seq_cursor: u64,
}

pub fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

impl EventSpoolWriter {
    pub fn create(path: impl AsRef<Path>) -> io::Result<Self> {
        let file = OpenOptions::new()
            .create(true)
            .write(true)
            .truncate(true)
            .open(path)?;
        Ok(Self {
            file,
            next_seq: 1,
            bytes_written: 0,
        })
    }

    pub fn append(&mut self, kind: &str, payload: Value, ts_ms: u64) -> io::Result<EventRecord> {
        let rec = EventRecord {
            seq: self.next_seq,
            ts_ms,
            kind: kind.to_string(),
            payload,
        };
        let mut line = serde_json::to_vec(&rec).map_err(io::Error::other)?;
        line.push(b'\n');
        self.file.write_all(&line)?;
        self.file.flush()?;
        self.bytes_written = self.bytes_written.saturating_add(line.len() as u64);
        self.next_seq = self.next_seq.saturating_add(1);
        Ok(rec)
    }

    pub fn append_now(&mut self, kind: &str, payload: Value) -> io::Result<EventRecord> {
        self.append(kind, payload, now_ms())
    }

    pub fn next_seq(&self) -> u64 {
        self.next_seq
    }

    pub fn bytes_written(&self) -> u64 {
        self.bytes_written
    }

    pub fn total_seq(&self) -> u64 {
        self.next_seq.saturating_sub(1)
    }
}

impl EventCursorReader {
    pub fn open(path: impl AsRef<Path>) -> io::Result<Self> {
        let path = path.as_ref().to_path_buf();
        File::open(&path)?;
        Ok(Self {
            path,
            byte_cursor: 0,
            seq_cursor: 0,
        })
    }

    pub fn byte_cursor(&self) -> u64 {
        self.byte_cursor
    }

    pub fn seq_cursor(&self) -> u64 {
        self.seq_cursor
    }

    pub fn tail(&mut self) -> io::Result<Vec<EventRecord>> {
        let mut file = File::open(&self.path)?;
        file.seek(SeekFrom::Start(self.byte_cursor))?;
        let mut reader = BufReader::new(file);
        let mut out = Vec::new();
        let mut buf = Vec::new();
        loop {
            buf.clear();
            let n = reader.read_until(b'\n', &mut buf)?;
            if n == 0 {
                break;
            }
            if buf.last() != Some(&b'\n') {
                break;
            }
            let rec: EventRecord =
                serde_json::from_slice(&buf[..buf.len() - 1]).map_err(io::Error::other)?;
            self.byte_cursor = self.byte_cursor.saturating_add(n as u64);
            self.seq_cursor = rec.seq;
            out.push(rec);
        }
        Ok(out)
    }
}
