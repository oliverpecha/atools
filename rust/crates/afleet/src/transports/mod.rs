//! Messaging transport adapters and the active broadcast hub.
//!
//! `TelegramTransport` itself is Wave 4B. Register it with
//! [`set_telegram_transport_factory`] so [`default_transports`] can build it.

mod base;
mod hub;
pub mod mobile_http;
pub mod telegram;

pub use base::{Transport, TransportError};
pub use hub::{
    broadcast_message, broadcast_mirror_user_turn, broadcast_status, broadcast_turn_ready,
    broadcast_typing, default_transports, get_active_transports, set_active_transports,
    set_telegram_transport_factory,
};
