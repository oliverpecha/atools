//! Engine tag dispatched from `meta.json` or a pane heuristic.

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PaneEngine {
    Cursor,
    Goose,
    Generic,
}

impl PaneEngine {
    pub fn name(self) -> &'static str {
        match self {
            Self::Cursor => "cursor",
            Self::Goose => "goose",
            Self::Generic => "generic",
        }
    }
}
