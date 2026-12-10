//! Process-wide lock for tests that mutate environment variables and hooks.

use std::sync::{Mutex, MutexGuard};

pub fn lock() -> MutexGuard<'static, ()> {
    static LOCK: Mutex<()> = Mutex::new(());
    LOCK.lock().unwrap_or_else(|err| err.into_inner())
}
