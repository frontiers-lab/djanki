//! The search-v1 in-memory index: case-insensitive substring matching over title,
//! main text and canonical properties, with plain-text snippets.

use std::collections::BTreeMap;

/// One indexed document.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Document {
    pub page_id: u64,
    pub revision_id: u64,
    /// Page namespace id, for namespace-filtered queries (0 = main).
    pub namespace: u64,
    pub title: String,
    pub text: String,
    /// Canonical JSON text of the page properties; matched as plain text.
    pub properties: String,
}

/// One query result.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Hit {
    pub page_id: u64,
    pub revision_id: u64,
    /// Page namespace id of the hit.
    pub namespace: u64,
    pub title: String,
    pub snippet: String,
}

/// The in-memory index. Documents are keyed by page id.
#[derive(Debug, Default)]
pub struct Index {
    documents: BTreeMap<u64, Document>,
    next_id: u64,
}

impl Index {
    /// Create an empty index.
    pub fn new() -> Self {
        Self {
            documents: BTreeMap::new(),
            next_id: 1,
        }
    }

    /// Remove every document and reset the anonymous id sequence.
    pub fn reset(&mut self) {
        self.documents.clear();
        self.next_id = 1;
    }

    /// Insert or replace a document.
    pub fn upsert(&mut self, document: Document) {
        self.documents.insert(document.page_id, document);
    }

    /// Insert a document without a page id and return the assigned id.
    ///
    /// This is the path the search-v1 conformance suite uses; production
    /// indexing always supplies a real page id.
    pub fn index_anonymous(&mut self, title: String, text: String, properties: String) -> u64 {
        let page_id = self.next_id;
        self.next_id += 1;
        self.upsert(Document {
            page_id,
            revision_id: page_id * 100,
            namespace: 0,
            title,
            text,
            properties,
        });
        page_id
    }

    /// Remove one document, returning whether it existed.
    pub fn remove(&mut self, page_id: u64) -> bool {
        self.documents.remove(&page_id).is_some()
    }

    /// Number of indexed documents.
    pub fn len(&self) -> usize {
        self.documents.len()
    }

    /// Whether the index is empty.
    pub fn is_empty(&self) -> bool {
        self.documents.is_empty()
    }

    /// Return matching hits, honouring limit, offset and namespace filter.
    ///
    /// `namespaces` of `None` searches every namespace; `Some(&[])` matches
    /// nothing, mirroring the database projection's filter semantics.
    pub fn search(
        &self,
        query: &str,
        limit: usize,
        offset: usize,
        namespaces: Option<&[u64]>,
    ) -> Vec<Hit> {
        let needle = query.to_lowercase();
        if needle.is_empty() {
            return Vec::new();
        }
        let mut hits: Vec<(u8, Hit)> = self
            .documents
            .values()
            .filter(|document| {
                namespaces
                    .map(|allowed| allowed.contains(&document.namespace))
                    .unwrap_or(true)
                    && haystack(document).to_lowercase().contains(&needle)
            })
            .map(|document| {
                let score = if document.title.to_lowercase().contains(&needle) {
                    0
                } else {
                    1
                };
                (
                    score,
                    Hit {
                        page_id: document.page_id,
                        revision_id: document.revision_id,
                        namespace: document.namespace,
                        title: document.title.clone(),
                        snippet: snippet(document, query),
                    },
                )
            })
            .collect();
        hits.sort_by_key(|(score, hit)| (*score, hit.page_id));
        hits.into_iter()
            .map(|(_, hit)| hit)
            .skip(offset)
            .take(limit)
            .collect()
    }
}

fn haystack(document: &Document) -> String {
    format!(
        "{}\n{}\n{}",
        document.title, document.text, document.properties
    )
}

fn snippet(document: &Document, query: &str) -> String {
    const RADIUS: usize = 70;
    // Excerpts read as prose, like the database path's plain_snippet_text:
    // markup is stripped before excerpting so raw source never surfaces.
    let text = plain_snippet_text(&document.text);
    let title = plain_snippet_text(&document.title);
    for candidate in [&text, &title] {
        if let Some(excerpted) = excerpt(candidate, query, RADIUS) {
            return excerpted;
        }
    }
    let combined = plain_snippet_text(&haystack(document));
    excerpt(&combined, query, RADIUS)
        .unwrap_or_else(|| combined.chars().take(RADIUS * 2).collect())
}

/// Strip Markdown/wikitext syntax so excerpts read as prose.
///
/// Mirrors `plain_snippet_text` in `apps/search/services/index.py`: wiki and
/// Markdown links reduce to their label, heading marks and table rules are
/// removed, pipes become spaces, emphasis/code marks are dropped and
/// whitespace collapses.
pub fn plain_snippet_text(text: &str) -> String {
    let mut output = String::new();
    for line in text.lines() {
        let trimmed = line.trim();
        if is_table_rule(trimmed) {
            output.push(' ');
            continue;
        }
        let mut line = trimmed.to_string();
        if let Some(rest) = strip_markdown_heading(&line) {
            line = rest.to_string();
        } else if let Some(rest) = strip_wiki_heading(&line) {
            line = rest.to_string();
        }
        output.push_str(&strip_links(&line));
        output.push(' ');
    }
    let output = output.replace('|', " ");
    let output = output
        .replace("**", "")
        .replace("__", "")
        .replace("~~", "")
        .replace('`', "");
    output.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// Whether a line is a Markdown table delimiter row (`| --- | --- |`).
fn is_table_rule(line: &str) -> bool {
    !line.is_empty()
        && line.contains('-')
        && line
            .chars()
            .all(|c| matches!(c, '|' | ':' | '-' | ' ' | '\t'))
}

/// Strip a leading Markdown heading mark (`## Title` -> `Title`).
fn strip_markdown_heading(line: &str) -> Option<&str> {
    let hashes = line.chars().take_while(|&c| c == '#').count();
    if (1..=6).contains(&hashes) {
        let rest = &line[hashes..];
        if rest.starts_with(char::is_whitespace) {
            return Some(rest.trim_start());
        }
    }
    None
}

/// Strip surrounding wikitext heading marks (`== Title ==` -> `Title`).
fn strip_wiki_heading(line: &str) -> Option<&str> {
    let leading = line.chars().take_while(|&c| c == '=').count();
    let trailing = line.chars().rev().take_while(|&c| c == '=').count();
    if (1..=6).contains(&leading) && (1..=6).contains(&trailing) && line.len() > leading + trailing {
        let inner = line[leading..line.len() - trailing].trim();
        if !inner.is_empty() {
            return Some(inner);
        }
    }
    None
}

/// Reduce wiki links to their label and Markdown links/images to their text.
fn strip_links(line: &str) -> String {
    let chars: Vec<char> = line.chars().collect();
    let mut output = String::new();
    let mut index = 0;
    while index < chars.len() {
        if chars[index] == '[' && index + 1 < chars.len() && chars[index + 1] == '[' {
            if let Some(end) = find_sequence(&chars, index + 2, "]]") {
                let inner: String = chars[index + 2..end].iter().collect();
                if !inner.contains('[') && !inner.contains(']') {
                    let label = inner.split_once('|').map_or(inner.as_str(), |(_, label)| label);
                    output.push_str(label);
                    index = end + 2;
                    continue;
                }
            }
        }
        let image = chars[index] == '!'
            && index + 1 < chars.len()
            && chars[index + 1] == '[';
        if chars[index] == '[' || image {
            let start = if image { index + 1 } else { index };
            if let Some(close) = find_sequence(&chars, start + 1, "](") {
                if let Some(end) = find_sequence(&chars, close + 2, ")") {
                    let label: String = chars[start + 1..close].iter().collect();
                    output.push_str(&label);
                    index = end + 1;
                    continue;
                }
            }
        }
        output.push(chars[index]);
        index += 1;
    }
    output
}

/// Find `pattern` in `chars` at or after `start`.
fn find_sequence(chars: &[char], start: usize, pattern: &str) -> Option<usize> {
    let pattern: Vec<char> = pattern.chars().collect();
    let mut index = start;
    while index + pattern.len() <= chars.len() {
        if chars[index..index + pattern.len()] == pattern[..] {
            return Some(index);
        }
        index += 1;
    }
    None
}

fn excerpt(text: &str, query: &str, radius: usize) -> Option<String> {
    if text.is_empty() || query.is_empty() {
        return None;
    }
    let lower = text.to_lowercase();
    let position = lower.find(&query.to_lowercase())?;
    let start = floor_boundary(text, position.saturating_sub(radius));
    let end = ceiling_boundary(text, (position + query.len() + radius).min(text.len()));
    let prefix = if start > 0 { "…" } else { "" };
    let suffix = if end < text.len() { "…" } else { "" };
    Some(format!("{prefix}{}{suffix}", &text[start..end]))
}

fn floor_boundary(text: &str, mut index: usize) -> usize {
    while index > 0 && !text.is_char_boundary(index) {
        index -= 1;
    }
    index
}

fn ceiling_boundary(text: &str, mut index: usize) -> usize {
    while index < text.len() && !text.is_char_boundary(index) {
        index += 1;
    }
    index
}

/// Serialize a document as a JSON object.
pub fn document_json(document: &Document) -> String {
    format!(
        "{{\"page_id\":{},\"revision_id\":{},\"namespace\":{},\"title\":\"{}\",\"text\":\"{}\",\"properties\":\"{}\"}}",
        document.page_id,
        document.revision_id,
        document.namespace,
        crate::json::escape(&document.title),
        crate::json::escape(&document.text),
        crate::json::escape(&document.properties)
    )
}

/// Build a document from a persisted JSON object.
pub fn document_from_json(value: &crate::json::Json) -> Option<Document> {
    let page_id = match value.get("page_id")? {
        crate::json::Json::Number(number) => *number as u64,
        _ => return None,
    };
    let revision_id = match value.get("revision_id")? {
        crate::json::Json::Number(number) => *number as u64,
        _ => page_id,
    };
    // Logs written before namespaces were indexed replay as main (0); the
    // next full rebuild push corrects them.
    let namespace = match value.get("namespace") {
        Some(crate::json::Json::Number(number)) => *number as u64,
        _ => 0,
    };
    Some(Document {
        page_id,
        revision_id,
        namespace,
        title: value.get("title")?.as_str()?.to_string(),
        text: value.get("text")?.as_str()?.to_string(),
        properties: value.get("properties")?.as_str()?.to_string(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn document(page_id: u64, title: &str, text: &str) -> Document {
        Document {
            page_id,
            revision_id: page_id * 10,
            namespace: 0,
            title: title.into(),
            text: text.into(),
            properties: "{}".into(),
        }
    }

    #[test]
    fn matches_case_insensitively_and_pages() {
        let mut index = Index::new();
        index.upsert(document(1, "Coast", "A lighthouse stands by the coast."));
        index.upsert(document(2, "Mountain", "A granite peak rises inland."));

        let hits = index.search("LIGHTHOUSE", 20, 0, None);
        assert_eq!(hits.len(), 1);
        assert_eq!(hits[0].page_id, 1);
        assert!(hits[0].snippet.to_lowercase().contains("lighthouse"));
        assert_eq!(index.search("a", 1, 1, None).len(), 1);
    }

    #[test]
    fn title_matches_rank_before_body_matches() {
        let mut index = Index::new();
        index.upsert(document(1, "Coast", "A lighthouse by the sea"));
        index.upsert(document(2, "Lighthouse keeper", "A title page"));
        let hits = index.search("lighthouse", 10, 0, None);
        assert_eq!(hits[0].page_id, 2);
        assert_eq!(hits[1].page_id, 1);
    }

    #[test]
    fn filters_by_namespace() {
        let mut index = Index::new();
        index.upsert(document(1, "Coast", "A lighthouse stands."));
        let mut templated = document(2, "Template coast", "A lighthouse template.");
        templated.namespace = 10;
        index.upsert(templated);

        let main = index.search("lighthouse", 10, 0, Some(&[0]));
        assert_eq!(main.len(), 1);
        assert_eq!(main[0].namespace, 0);
        let templates = index.search("lighthouse", 10, 0, Some(&[10]));
        assert_eq!(templates.len(), 1);
        assert_eq!(templates[0].page_id, 2);
        assert!(index.search("lighthouse", 10, 0, Some(&[])).is_empty());
        assert_eq!(index.search("lighthouse", 10, 0, None).len(), 2);
    }

    #[test]
    fn snippets_are_plain_text_without_markup() {
        let mut index = Index::new();
        index.upsert(document(
            1,
            "Coast",
            "## 章节\n参见 [[普通化学|化学]] 与 **lighthouse**。\n| a | b |\n| --- | --- |",
        ));
        let hits = index.search("lighthouse", 10, 0, None);
        assert_eq!(hits.len(), 1);
        assert!(!hits[0].snippet.contains("##"), "{}", hits[0].snippet);
        assert!(!hits[0].snippet.contains("[["), "{}", hits[0].snippet);
        assert!(!hits[0].snippet.contains("**"), "{}", hits[0].snippet);
        assert!(!hits[0].snippet.contains('|'), "{}", hits[0].snippet);
        assert!(hits[0].snippet.contains("化学"), "{}", hits[0].snippet);
        assert_eq!(
            plain_snippet_text("== 历史 ==\n[x](https://example.com) `code`"),
            "历史 x code"
        );
    }

    #[test]
    fn empty_query_matches_nothing() {
        let mut index = Index::new();
        index.upsert(document(1, "Coast", "Text"));
        assert!(index.search("", 20, 0, None).is_empty());
    }
}
