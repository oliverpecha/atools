//! Fleet core contracts and forum reconciliation.
//!
//! Command dispatch, the watcher, and the supervisor land in Wave 4C.

pub mod commands;
mod prod_hooks;

pub use prod_hooks::install_production_hooks;
pub mod contracts;
pub mod live_port;
pub mod port;
pub mod proc;
pub mod reconciler;
pub mod watch_state;
pub mod watcher;

pub use contracts::{CommandKind, ContractError, EventKind, FleetCommand, FleetEvent};
pub use port::{set_reconcile_port, ReconcilePort};
pub use reconciler::{
    reconcile_forum_topics, reconcile_forum_topics_with, reconcile_inbound_topic,
    session_name_from_topic_title, ReconcileReport,
};

pub const FLEET_SESSION_NAME: &str = "arouter-fleet";
