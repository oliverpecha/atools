//! Adapter registry mirroring `bench.adapters`.

mod base;
mod cursor;
mod goose;
mod grok;
mod openai;
mod openai_params;
mod openai_parse;

use std::sync::{Mutex, OnceLock};

pub use base::{
    finite_heartbeat_secs, get_nvidia_404_models, is_known_nvidia_404,
    load_secret_from_env_or_dotenv, Adapter, HeartbeatFn,
};
pub use cursor::{parse_cursor_json, parse_cursor_stream_json, CursorCliAdapter};
pub use goose::{goose_wait_timeout, plan_goose_launch, ArouterGooseAdapter, GooseLaunchOpts};
pub use grok::{
    build_grok_command, normalize_grok_model, normalize_grok_reasoning_effort, parse_grok_json,
    parse_grok_stream_json, resolve_grok_binary, GrokCliAdapter,
};
pub use openai::DirectOpenAISSEAdapter;

type Factory = fn() -> Box<dyn Adapter>;

fn registry() -> &'static Mutex<Vec<(String, Factory)>> {
    static REG: OnceLock<Mutex<Vec<(String, Factory)>>> = OnceLock::new();
    REG.get_or_init(|| {
        Mutex::new(vec![
            ("arouter_goose".into(), || {
                Box::new(ArouterGooseAdapter) as Box<dyn Adapter>
            }),
            ("direct_openai_sse".into(), || {
                Box::new(DirectOpenAISSEAdapter) as Box<dyn Adapter>
            }),
            ("cursor_cli".into(), || {
                Box::new(CursorCliAdapter) as Box<dyn Adapter>
            }),
            ("grok_cli".into(), || {
                Box::new(GrokCliAdapter) as Box<dyn Adapter>
            }),
        ])
    })
}

fn lock() -> std::sync::MutexGuard<'static, Vec<(String, Factory)>> {
    registry().lock().unwrap_or_else(|err| err.into_inner())
}

pub fn register_adapter(name: &str, factory: Factory) {
    let mut reg = lock();
    if let Some(slot) = reg.iter_mut().find(|(n, _)| n == name) {
        slot.1 = factory;
    } else {
        reg.push((name.to_string(), factory));
    }
}

pub fn get_adapter(name: &str) -> Option<Box<dyn Adapter>> {
    lock()
        .iter()
        .find(|(n, _)| n == name)
        .map(|(_, factory)| factory())
}

pub fn adapter_names() -> Vec<String> {
    lock().iter().map(|(n, _)| n.clone()).collect()
}
