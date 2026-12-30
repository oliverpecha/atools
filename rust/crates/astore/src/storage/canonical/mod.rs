//! Canonical session metadata management, discovery, and spawn lifecycle.

mod init;
mod lifecycle;
mod l2;

pub use init::{
    build_canonical_metadata, execution_class_for_label, read_canonical_metadata,
    read_canonical_metadata_from_dir, status_from_exit_code, validate_metadata_dict,
    write_canonical_metadata, BuildMetadataParams,
};
pub use l2::get_or_create_canonical_session_for_spawn;
pub use lifecycle::{find_canonical_session, list_canonical_sessions, record_canonical_exit};
