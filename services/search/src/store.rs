//! Append-only persistence for the in-memory index.
//!
//! Each mutation appends one JSON line; startup replays the log. A reset truncates
//! the file. This keeps writes O(1) and makes restarts cheap for moderate indexes.

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};

use crate::index::{document_from_json, document_json, Document, Index};
use crate::json::{self, Json};

/// An append-only event log backing the index.
#[derive(Debug, Clone)]
pub struct EventLog {
    path: Option<PathBuf>,
}

impl EventLog {
    /// Create a log from `DJANKI_SEARCH_INDEX_PATH`, or a no-op log when unset.
    pub fn from_env() -> Self {
        Self {
            path: std::env::var("DJANKI_SEARCH_INDEX_PATH")
                .ok()
                .filter(|path| !path.trim().is_empty())
                .map(PathBuf::from),
        }
    }

    /// Create a log at an explicit path (tests).
    pub fn at(path: impl Into<PathBuf>) -> Self {
        Self {
            path: Some(path.into()),
        }
    }

    /// Return the configured path, if any.
    pub fn path(&self) -> Option<&Path> {
        self.path.as_deref()
    }

    /// Load a persisted index by replaying the log. Unreadable or malformed lines
    /// are skipped so one corrupt append does not lose the whole index.
    pub fn load(&self) -> Index {
        let mut index = Index::new();
        let Some(path) = &self.path else {
            return index;
        };
        let Ok(contents) = fs::read_to_string(path) else {
            return index;
        };
        for line in contents.lines() {
            let Ok(value) = json::parse(line) else {
                continue;
            };
            match value.get("op").and_then(Json::as_str) {
                Some("reset") => index.reset(),
                Some("remove") => {
                    if let Some(page_id) = value.get("page_id").and_then(|value| match value {
                        Json::Number(number) => Some(*number as u64),
                        _ => None,
                    }) {
                        index.remove(page_id);
                    }
                }
                Some("upsert") => {
                    if let Some(document) = value.get("doc").and_then(document_from_json) {
                        index.upsert(document);
                    }
                }
                _ => {}
            }
        }
        index
    }

    /// Append one document upsert.
    pub fn append_upsert(&self, document: &Document) {
        self.append(&format!(
            "{{\"op\":\"upsert\",\"doc\":{}}}",
            document_json(document)
        ));
    }

    /// Append one document removal.
    pub fn append_remove(&self, page_id: u64) {
        self.append(&format!("{{\"op\":\"remove\",\"page_id\":{page_id}}}"));
    }

    /// Truncate the log and record the reset.
    pub fn append_reset(&self) {
        self.append("{\"op\":\"reset\"}");
    }

    fn append(&self, line: &str) {
        let Some(path) = &self.path else {
            return;
        };
        if let Some(parent) = path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(path) {
            let _ = writeln!(file, "{line}");
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temporary_path() -> PathBuf {
        std::env::temp_dir().join(format!(
            "djanki-search-test-{}-{}.jsonl",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ))
    }

    #[test]
    fn replays_upserts_and_removes() {
        let path = temporary_path();
        let log = EventLog::at(&path);
        log.append_upsert(&Document {
            page_id: 1,
            revision_id: 10,
            namespace: 4,
            title: "Coast".into(),
            text: "A lighthouse".into(),
            properties: "{}".into(),
        });
        log.append_upsert(&Document {
            page_id: 2,
            revision_id: 20,
            namespace: 0,
            title: "Mountain".into(),
            text: "A peak".into(),
            properties: "{}".into(),
        });
        log.append_remove(2);

        let index = log.load();
        assert_eq!(index.len(), 1);
        assert_eq!(index.search("lighthouse", 10, 0, None)[0].page_id, 1);
        assert_eq!(index.search("lighthouse", 10, 0, Some(&[4])).len(), 1);
        let _ = fs::remove_file(path);
    }

    #[test]
    fn reset_discards_prior_events() {
        let path = temporary_path();
        let log = EventLog::at(&path);
        log.append_upsert(&Document {
            page_id: 1,
            revision_id: 10,
            namespace: 4,
            title: "Coast".into(),
            text: "Text".into(),
            properties: "{}".into(),
        });
        log.append_reset();
        assert!(log.load().is_empty());
        let _ = fs::remove_file(path);
    }
}
