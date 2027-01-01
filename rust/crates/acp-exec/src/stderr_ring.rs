// SPDX-License-Identifier: Apache-2.0
//! Dedicated-thread stderr drain with a bounded 64 KiB rolling ring.

use std::collections::VecDeque;
use std::io::{self, Read};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};

/// Rolling capture window. Chatty children may emit far more than this.
pub const STDERR_RING_BYTES: usize = 64 * 1024;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StderrSnapshot {
    pub bytes: Vec<u8>,
    pub line_count: u64,
    pub total_bytes: u64,
}

#[derive(Debug, Default)]
struct RingInner {
    data: VecDeque<u8>,
    line_count: u64,
    total_bytes: u64,
    saw_byte: bool,
    ended_with_newline: bool,
}

impl RingInner {
    fn push(&mut self, chunk: &[u8]) {
        if chunk.is_empty() {
            return;
        }
        self.saw_byte = true;
        self.total_bytes = self.total_bytes.saturating_add(chunk.len() as u64);
        for &b in chunk {
            if b == b'\n' {
                self.line_count = self.line_count.saturating_add(1);
                self.ended_with_newline = true;
            } else {
                self.ended_with_newline = false;
            }
        }
        if chunk.len() >= STDERR_RING_BYTES {
            self.data.clear();
            self.data
                .extend(chunk[chunk.len() - STDERR_RING_BYTES..].iter().copied());
            return;
        }
        self.data.extend(chunk.iter().copied());
        if self.data.len() > STDERR_RING_BYTES {
            let extra = self.data.len() - STDERR_RING_BYTES;
            self.data.drain(..extra);
        }
    }

    fn snapshot(&self) -> StderrSnapshot {
        let mut line_count = self.line_count;
        if self.saw_byte && !self.ended_with_newline {
            line_count = line_count.saturating_add(1);
        }
        StderrSnapshot {
            bytes: self.data.iter().copied().collect(),
            line_count,
            total_bytes: self.total_bytes,
        }
    }
}

/// Background reader that keeps a child's stderr pipe empty.
pub struct StderrRing {
    inner: Arc<Mutex<RingInner>>,
    join: Option<JoinHandle<()>>,
}

impl StderrRing {
    pub fn spawn<R: Read + Send + 'static>(mut reader: R) -> Self {
        let inner = Arc::new(Mutex::new(RingInner::default()));
        let thread_inner = Arc::clone(&inner);
        let join = thread::spawn(move || drain_loop(&mut reader, &thread_inner));
        Self {
            inner,
            join: Some(join),
        }
    }

    pub fn snapshot(&self) -> StderrSnapshot {
        lock_inner(&self.inner).snapshot()
    }

    pub fn join(&mut self) {
        self.join_thread();
    }

    fn join_thread(&mut self) {
        if let Some(handle) = self.join.take() {
            let _ = handle.join();
        }
    }
}

impl Drop for StderrRing {
    fn drop(&mut self) {
        self.join_thread();
    }
}

fn lock_inner(inner: &Mutex<RingInner>) -> std::sync::MutexGuard<'_, RingInner> {
    inner.lock().unwrap_or_else(|e| e.into_inner())
}

fn drain_loop(reader: &mut impl Read, inner: &Mutex<RingInner>) {
    let mut buf = [0u8; 8192];
    loop {
        match reader.read(&mut buf) {
            Ok(0) => break,
            Ok(n) => lock_inner(inner).push(&buf[..n]),
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(_) => break,
        }
    }
}
