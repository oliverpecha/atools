// SPDX-License-Identifier: Apache-2.0
//! Wall-clock, idle-progress, and consecutive empty-turn watchdog.

use std::time::{Duration, Instant};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TerminationReason {
    WallClock,
    Idle,
    EmptyTurns,
}

impl TerminationReason {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::WallClock => "wall_clock",
            Self::Idle => "idle",
            Self::EmptyTurns => "empty_turns",
        }
    }
}

#[derive(Debug, Clone)]
pub struct Watchdog {
    wall: Duration,
    idle: Duration,
    empty_limit: u32,
    started: Instant,
    last_progress: Instant,
    empty_streak: u32,
}

impl Watchdog {
    pub fn new(wall: Duration, idle: Duration, empty_limit: u32) -> Self {
        let now = Instant::now();
        Self {
            wall,
            idle,
            empty_limit,
            started: now,
            last_progress: now,
            empty_streak: 0,
        }
    }

    pub fn note_progress(&mut self) {
        self.last_progress = Instant::now();
    }

    /// Record a completed model turn. Empty turns accumulate; a non-empty turn
    /// counts as progress and resets the consecutive-empty detector.
    pub fn note_turn(&mut self, empty: bool) {
        if empty {
            self.empty_streak = self.empty_streak.saturating_add(1);
        } else {
            self.empty_streak = 0;
            self.note_progress();
        }
    }

    pub fn empty_streak(&self) -> u32 {
        self.empty_streak
    }

    pub fn poll(&self) -> Option<TerminationReason> {
        self.poll_at(Instant::now())
    }

    pub fn poll_at(&self, now: Instant) -> Option<TerminationReason> {
        if now.saturating_duration_since(self.started) >= self.wall {
            return Some(TerminationReason::WallClock);
        }
        if now.saturating_duration_since(self.last_progress) >= self.idle {
            return Some(TerminationReason::Idle);
        }
        if self.empty_limit > 0 && self.empty_streak >= self.empty_limit {
            return Some(TerminationReason::EmptyTurns);
        }
        None
    }
}
