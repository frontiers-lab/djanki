//! The render-v1 implementation: escaped HTML for headings, links, lists, tables,
//! definition lists, emphasis, citations, highlighted code, verbatim elements,
//! galleries and a table of contents. Behavior is pinned by
//! `apps/parser/contracts/render-v1.json`.
//!
//! Like the fact parser, every scan is linear and the renderer only emits the tags
//! the contract allows; all source characters are HTML-escaped. Cite,
//! SyntaxHighlight, `<nowiki>`, `<pre>` and `<code>` are pre-processed into opaque
//! tokens so the block renderer does not re-interpret their contents, and the
//! Python reference implementation follows the same two-stage design.

use std::collections::{BTreeMap, BTreeSet};
use std::env;

use crate::parser::parse_heading;

const REFLIST_TOKEN: &str = "\u{0}REFLIST\u{0}";
const CODE_TOKEN_PREFIX: &str = "CODE";
const PRE_TOKEN_PREFIX: &str = "PRE";
const NOWIKI_TOKEN_PREFIX: &str = "NOWIKI";
const CODETAG_TOKEN_PREFIX: &str = "CODETAG";
const REF_TOKEN_PREFIX: &str = "REF";
const TOC_MARKER: &str = "__TOC__";

/// Expanded source after verbatim elements and references became opaque tokens.
struct Prepared {
    /// Source text with `\0CODE<n>\0`, `\0PRE<n>\0`, `\0REF<n>\0` and friends.
    text: String,
    /// Rendered `pre`/`code` HTML for each highlighted-code token.
    code_blocks: Vec<String>,
    /// Rendered `pre` HTML for each `<pre>` token.
    pre_blocks: Vec<String>,
    /// Escaped text for each `<nowiki>` token.
    nowiki_texts: Vec<String>,
    /// Rendered `<code>` HTML for each inline-code token.
    code_tags: Vec<String>,
    /// Footnote text in document order; the 1-based position is the number.
    ref_entries: Vec<String>,
    /// Entry index for each ref token, by token index.
    token_numbers: Vec<usize>,
    /// Whether the source contained a `<references/>` marker.
    marker_seen: bool,
}

/// Shared rendering inputs threaded through the block and inline helpers.
struct RenderContext<'a> {
    /// Browser route prefix for internal links.
    link_prefix: &'a str,
    /// File-name to download-URL map for `<img>` rendering.
    images: &'a BTreeMap<String, String>,
    thumbnails: Option<&'a ThumbnailMap>,
    /// File-name to MIME type map selecting audio/video markup.
    media: Option<&'a MediaMap>,
    /// Case-folded prefix to absolute URL template for interwiki links.
    interwiki: &'a BTreeMap<String, String>,
    /// Renderer title keys that resolve to an existing page, if the caller knows.
    existing_titles: Option<&'a BTreeSet<String>>,
}

/// One heading in document order with its unique anchor id.
struct Heading {
    /// Heading source text without the surrounding equals marks.
    text: String,
    /// Unique anchor id.
    slug: String,
}

/// Whitelisted HTML attributes for tables and cells.
#[derive(Default, Clone)]
struct Attributes {
    /// `class` attribute.
    class: Option<String>,
    /// `id` attribute.
    id: Option<String>,
    /// `style` attribute.
    style: Option<String>,
    /// `colspan` attribute, validated as a positive integer.
    colspan: Option<String>,
    /// `rowspan` attribute, validated as a positive integer.
    rowspan: Option<String>,
    /// `scope` attribute, validated against the known values.
    scope: Option<String>,
}

/// Normalized image-link parameters for one mapped file.
#[derive(Default)]
struct ImageOptions {
    /// Whether the image is wrapped in a `figure`.
    figure: bool,
    /// Optional width in pixels.
    width: Option<String>,
    /// Optional height in pixels.
    height: Option<String>,
    /// Optional `left`/`right`/`center`/`none` alignment.
    alignment: Option<String>,
    /// Whether the `upright` hint is present.
    upright: bool,
    /// Optional caption text.
    caption: Option<String>,
}

/// Render one wikitext document to escaped HTML.
pub fn render_html(
    wikitext: &str,
    link_prefix: &str,
    images: &BTreeMap<String, String>,
    interwiki: &BTreeMap<String, String>,
    existing_titles: Option<&BTreeSet<String>>,
) -> String {
    render_html_with_thumbnails(wikitext, link_prefix, images, interwiki, existing_titles, None)
}

pub fn render_html_with_thumbnails(
    wikitext: &str,
    link_prefix: &str,
    images: &BTreeMap<String, String>,
    interwiki: &BTreeMap<String, String>,
    existing_titles: Option<&BTreeSet<String>>,
    thumbnails: Option<&ThumbnailMap>,
) -> String {
    render_html_with_maps(
        wikitext,
        link_prefix,
        images,
        interwiki,
        existing_titles,
        thumbnails,
        None,
    )
}

/// Render wikitext with thumbnail and audio/video media hints.
///
/// A mapped file whose MIME type in `media` starts with `audio/` or `video/`
/// renders a controls element instead of an image, matching the Python
/// reference renderer; other MIME types keep image markup.
pub fn render_html_with_maps(
    wikitext: &str,
    link_prefix: &str,
    images: &BTreeMap<String, String>,
    interwiki: &BTreeMap<String, String>,
    existing_titles: Option<&BTreeSet<String>>,
    thumbnails: Option<&ThumbnailMap>,
    media: Option<&MediaMap>,
) -> String {
    let ctx = RenderContext {
        link_prefix,
        images,
        thumbnails,
        media,
        interwiki,
        existing_titles,
    };
    let text = wikitext.replace("\r\n", "\n").replace('\r', "\n");
    let prepared = prepare_document(&text);
    let headings = heading_plan(&prepared.text);
    let lines: Vec<&str> = prepared.text.split('\n').collect();
    let mut blocks: Vec<String> = Vec::new();
    let mut paragraph: Vec<String> = Vec::new();
    let mut list_lines: Vec<(usize, char, String)> = Vec::new();
    let mut definition_lines: Vec<(char, String)> = Vec::new();
    let mut heading_cursor = 0usize;
    let mut used_slugs: BTreeSet<String> = BTreeSet::new();
    let mut index = 0;

    while index < lines.len() {
        let line = lines[index];
        index += 1;
        if line.trim().is_empty() {
            flush_paragraph(&mut paragraph, &ctx, &mut blocks);
            flush_list(&mut list_lines, &ctx, &mut blocks);
            flush_definitions(&mut definition_lines, &ctx, &mut blocks);
            continue;
        }

        let stripped = line.trim();
        if let Some(block) = block_token(stripped, &prepared) {
            flush_paragraph(&mut paragraph, &ctx, &mut blocks);
            flush_list(&mut list_lines, &ctx, &mut blocks);
            flush_definitions(&mut definition_lines, &ctx, &mut blocks);
            blocks.push(block);
            continue;
        }

        if stripped == REFLIST_TOKEN {
            flush_paragraph(&mut paragraph, &ctx, &mut blocks);
            flush_list(&mut list_lines, &ctx, &mut blocks);
            flush_definitions(&mut definition_lines, &ctx, &mut blocks);
            blocks.push(render_references_list(&prepared.ref_entries, &ctx));
            continue;
        }

        if stripped == TOC_MARKER {
            flush_paragraph(&mut paragraph, &ctx, &mut blocks);
            flush_list(&mut list_lines, &ctx, &mut blocks);
            flush_definitions(&mut definition_lines, &ctx, &mut blocks);
            blocks.push(render_toc(&headings));
            continue;
        }

        if line.trim_start().starts_with("{|") {
            flush_paragraph(&mut paragraph, &ctx, &mut blocks);
            flush_list(&mut list_lines, &ctx, &mut blocks);
            flush_definitions(&mut definition_lines, &ctx, &mut blocks);
            let mut table_lines = vec![line];
            let mut depth = 1;
            while index < lines.len() {
                table_lines.push(lines[index]);
                let stripped_line = lines[index].trim_start();
                if stripped_line.starts_with("{|") {
                    depth += 1;
                } else if stripped_line.starts_with("|}") {
                    depth -= 1;
                }
                index += 1;
                if depth == 0 {
                    break;
                }
            }
            blocks.push(render_table(&table_lines, &ctx));
            continue;
        }

        if let Some((gallery_lines, next_index)) = collect_gallery(&lines, index, stripped) {
            flush_paragraph(&mut paragraph, &ctx, &mut blocks);
            flush_list(&mut list_lines, &ctx, &mut blocks);
            flush_definitions(&mut definition_lines, &ctx, &mut blocks);
            index = next_index;
            blocks.push(render_gallery(&gallery_lines, &ctx));
            continue;
        }

        if is_horizontal_rule(stripped) {
            flush_paragraph(&mut paragraph, &ctx, &mut blocks);
            flush_list(&mut list_lines, &ctx, &mut blocks);
            flush_definitions(&mut definition_lines, &ctx, &mut blocks);
            blocks.push("<hr>".to_string());
            continue;
        }

        if let Some((level, heading_text)) = parse_heading(line) {
            flush_paragraph(&mut paragraph, &ctx, &mut blocks);
            flush_list(&mut list_lines, &ctx, &mut blocks);
            flush_definitions(&mut definition_lines, &ctx, &mut blocks);
            let slug = if heading_cursor < headings.len() {
                headings[heading_cursor].slug.clone()
            } else {
                let slug = unique_slug(&slugify_heading(&heading_text), &mut used_slugs);
                slug
            };
            heading_cursor += 1;
            used_slugs.insert(slug.clone());
            blocks.push(format!(
                "<h{level} id=\"{}\">{}</h{level}>",
                escape_html(&slug),
                render_inline(&heading_text, &ctx)
            ));
            continue;
        }

        if let Some((depth, kind, text)) = parse_list_line(line) {
            flush_paragraph(&mut paragraph, &ctx, &mut blocks);
            flush_definitions(&mut definition_lines, &ctx, &mut blocks);
            list_lines.push((depth, kind, text));
            continue;
        }

        if let Some((mark, text)) = parse_definition_line(line) {
            flush_paragraph(&mut paragraph, &ctx, &mut blocks);
            flush_list(&mut list_lines, &ctx, &mut blocks);
            definition_lines.push((mark, text));
            continue;
        }

        flush_list(&mut list_lines, &ctx, &mut blocks);
        flush_definitions(&mut definition_lines, &ctx, &mut blocks);
        paragraph.push(line.trim().to_string());
    }

    flush_paragraph(&mut paragraph, &ctx, &mut blocks);
    flush_list(&mut list_lines, &ctx, &mut blocks);
    flush_definitions(&mut definition_lines, &ctx, &mut blocks);
    let mut html = substitute_tokens(&blocks.join("\n"), &prepared, &ctx);
    if !prepared.marker_seen && !prepared.ref_entries.is_empty() {
        let references = render_references_list(&prepared.ref_entries, &ctx);
        if !html.is_empty() {
            html.push('\n');
        }
        html.push_str("<h2>References</h2>\n");
        html.push_str(&references);
    }
    html
}

/// Return the table of contents for `wikitext` without rendering its body.
pub fn table_of_contents(wikitext: &str) -> String {
    let text = wikitext.replace("\r\n", "\n").replace('\r', "\n");
    let prepared = prepare_document(&text);
    render_toc(&heading_plan(&prepared.text))
}

/// Extract verbatim elements and references into tokens, rendering them once.
fn prepare_document(text: &str) -> Prepared {
    let mut code_blocks: Vec<String> = Vec::new();
    let mut pre_blocks: Vec<String> = Vec::new();
    let mut nowiki_texts: Vec<String> = Vec::new();
    let mut code_tags: Vec<String> = Vec::new();
    let stripped = extract_verbatim(
        text,
        &mut code_blocks,
        &mut pre_blocks,
        &mut nowiki_texts,
        &mut code_tags,
    );
    let (text, ref_entries, token_numbers, marker_seen) = collect_references(&stripped);
    Prepared {
        text,
        code_blocks,
        pre_blocks,
        nowiki_texts,
        code_tags,
        ref_entries,
        token_numbers,
        marker_seen,
    }
}

/// Return the index encoded in a standalone `\0PREFIX<n>\0` token.
fn token_index(text: &str, prefix: &str) -> Option<usize> {
    let inner = text.strip_prefix('\u{0}')?.strip_suffix('\u{0}')?;
    inner.strip_prefix(prefix)?.parse().ok()
}

/// Return pre-rendered HTML when the line is a block-level verbatim token.
fn block_token(stripped: &str, prepared: &Prepared) -> Option<String> {
    if let Some(index) = token_index(stripped, CODE_TOKEN_PREFIX) {
        if let Some(block) = prepared.code_blocks.get(index) {
            return Some(block.clone());
        }
    }
    if let Some(index) = token_index(stripped, PRE_TOKEN_PREFIX) {
        if let Some(block) = prepared.pre_blocks.get(index) {
            return Some(block.clone());
        }
    }
    None
}

/// Return whether a line is a MediaWiki `----` horizontal rule.
fn is_horizontal_rule(stripped: &str) -> bool {
    let chars: Vec<char> = stripped.chars().collect();
    chars.len() >= 4 && chars.iter().all(|&c| c == '-')
}

/// Return the gallery body and the index after its closing line, or `None`.
fn collect_gallery<'a>(
    lines: &[&'a str],
    index: usize,
    stripped: &str,
) -> Option<(Vec<&'a str>, usize)> {
    if !stripped.starts_with('<') {
        return None;
    }
    let (name, _, self_closing, _) = start_tag_at(stripped, 0)?;
    if name != "gallery" {
        return None;
    }
    if self_closing {
        return Some((Vec::new(), index));
    }
    for cursor in index..lines.len() {
        if lines[cursor].trim().eq_ignore_ascii_case("</gallery>") {
            return Some((lines[index..cursor].to_vec(), cursor + 1));
        }
    }
    None
}

/// Return `(name, attributes, self_closing, end)` for a start tag at `index`.
fn start_tag_at(text: &str, index: usize) -> Option<(String, String, bool, usize)> {
    let bytes = text.as_bytes();
    if bytes.get(index) != Some(&b'<') {
        return None;
    }
    let mut cursor = index + 1;
    if !bytes.get(cursor)?.is_ascii_alphabetic() {
        return None;
    }
    while cursor < bytes.len() && bytes[cursor].is_ascii_alphanumeric() {
        cursor += 1;
    }
    let name = text[index + 1..cursor].to_ascii_lowercase();
    let attributes_start = cursor;
    let mut quote: Option<u8> = None;
    while cursor < bytes.len() {
        let byte = bytes[cursor];
        if let Some(open) = quote {
            if byte == open {
                quote = None;
            }
        } else if byte == b'"' || byte == b'\'' {
            quote = Some(byte);
        } else if byte == b'>' {
            break;
        }
        cursor += 1;
    }
    if cursor >= bytes.len() {
        return None;
    }
    let raw_attributes = &text[attributes_start..cursor];
    let trimmed = raw_attributes.trim_end();
    let self_closing = trimmed.ends_with('/');
    let attributes = if self_closing {
        trimmed[..trimmed.len() - 1].trim_end().to_string()
    } else {
        raw_attributes.to_string()
    };
    Some((name, attributes, self_closing, cursor + 1))
}

/// Return `(start, end)` offsets of the next closing tag named `name`.
fn find_closing_tag(text: &str, start: usize, name: &str) -> Option<(usize, usize)> {
    let bytes = text.as_bytes();
    let needle = format!("</{name}");
    let needle_bytes = needle.as_bytes();
    let mut cursor = start;
    while cursor + needle_bytes.len() <= bytes.len() {
        if bytes[cursor..cursor + needle_bytes.len()].eq_ignore_ascii_case(needle_bytes) {
            let after = cursor + needle_bytes.len();
            match bytes.get(after) {
                Some(byte) if byte.is_ascii_whitespace() || *byte == b'>' => {
                    let mut end = after;
                    while end < bytes.len() && bytes[end] != b'>' {
                        end += 1;
                    }
                    if end >= bytes.len() {
                        return None;
                    }
                    return Some((cursor, end + 1));
                }
                Some(_) => {}
                None => return None,
            }
        }
        cursor += 1;
    }
    None
}

/// Return the value of an unquoted or quoted attribute, or `None`.
fn tag_attribute(attributes: &str, key: &str) -> Option<String> {
    let bytes = attributes.as_bytes();
    let key_bytes = key.as_bytes();
    let mut index = 0;
    while index + key_bytes.len() <= bytes.len() {
        if bytes[index..index + key_bytes.len()].eq_ignore_ascii_case(key_bytes) {
            let before = if index == 0 { b' ' } else { bytes[index - 1] };
            let after_index = index + key_bytes.len();
            let after = bytes.get(after_index).copied().unwrap_or(b' ');
            let boundary_before = before.is_ascii_whitespace() || before == b'/';
            let boundary_after =
                after.is_ascii_whitespace() || after == b'=' || after == b'>' || after == b'/';
            if boundary_before && boundary_after {
                let mut cursor = after_index;
                while cursor < bytes.len() && bytes[cursor].is_ascii_whitespace() {
                    cursor += 1;
                }
                if bytes.get(cursor) != Some(&b'=') {
                    index += 1;
                    continue;
                }
                cursor += 1;
                while cursor < bytes.len() && bytes[cursor].is_ascii_whitespace() {
                    cursor += 1;
                }
                let Some(&quote) = bytes.get(cursor) else {
                    return None;
                };
                if quote == b'"' || quote == b'\'' {
                    let value_start = cursor + 1;
                    let mut end = value_start;
                    while end < bytes.len() && bytes[end] != quote {
                        end += 1;
                    }
                    if end >= bytes.len() {
                        return None;
                    }
                    return Some(
                        String::from_utf8_lossy(&bytes[value_start..end])
                            .trim()
                            .to_string(),
                    );
                }
                let value_start = cursor;
                let mut end = cursor;
                while end < bytes.len()
                    && !bytes[end].is_ascii_whitespace()
                    && bytes[end] != b'/'
                    && bytes[end] != b'>'
                {
                    end += 1;
                }
                return Some(
                    String::from_utf8_lossy(&bytes[value_start..end])
                        .trim()
                        .to_string(),
                );
            }
        }
        index += 1;
    }
    None
}

/// Return whether a language attribute is safe to place in a class name.
fn is_valid_language(language: &str) -> bool {
    !language.is_empty()
        && language
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'+' | b'.' | b'-'))
}

/// Render escaped code with an optional `language-*` class.
fn render_code_block(code: &str, attributes: &str) -> String {
    let language =
        tag_attribute(attributes, "lang").or_else(|| tag_attribute(attributes, "language"));
    let code_class = match language {
        Some(language) if is_valid_language(&language) => {
            format!(" class=\"language-{}\"", escape_html(&language))
        }
        _ => String::new(),
    };
    format!(
        "<pre class=\"mw-highlight\"><code{code_class}>{}</code></pre>",
        escape_html(code)
    )
}

/// Replace verbatim elements and `br`/`hr` tags with opaque tokens.
fn extract_verbatim(
    text: &str,
    code_blocks: &mut Vec<String>,
    pre_blocks: &mut Vec<String>,
    nowiki_texts: &mut Vec<String>,
    code_tags: &mut Vec<String>,
) -> String {
    let mut output = String::new();
    let mut index = 0;
    while index < text.len() {
        if text.as_bytes()[index] == b'<' {
            if let Some((name, attributes, self_closing, end)) = start_tag_at(text, index) {
                if name == "br" || name == "hr" {
                    output.push_str(if name == "br" {
                        "\u{0}BR\u{0}"
                    } else {
                        "\u{0}HR\u{0}"
                    });
                    index = end;
                    continue;
                }
                if name == "nowiki" || name == "pre" || name == "code" {
                    let (content, next_index) = if self_closing {
                        (String::new(), end)
                    } else {
                        match find_closing_tag(text, end, &name) {
                            Some((closing_start, closing_end)) => {
                                (text[end..closing_start].to_string(), closing_end)
                            }
                            None => {
                                output.push_str(&escape_html(&text[index..end]));
                                index = end;
                                continue;
                            }
                        }
                    };
                    if name == "nowiki" {
                        let token = nowiki_texts.len();
                        nowiki_texts.push(escape_html(&content));
                        output.push_str(&format!("\u{0}NOWIKI{token}\u{0}"));
                    } else if name == "pre" {
                        let token = pre_blocks.len();
                        pre_blocks.push(format!("<pre>{}</pre>", escape_html(&content)));
                        output.push_str(&format!("\u{0}PRE{token}\u{0}"));
                    } else {
                        let token = code_tags.len();
                        code_tags.push(format!("<code>{}</code>", escape_html(&content)));
                        output.push_str(&format!("\u{0}CODETAG{token}\u{0}"));
                    }
                    index = next_index;
                    continue;
                }
                if name == "syntaxhighlight" || name == "source" {
                    if self_closing {
                        let token = code_blocks.len();
                        code_blocks.push(render_code_block("", &attributes));
                        output.push_str(&format!("\u{0}CODE{token}\u{0}"));
                        index = end;
                        continue;
                    }
                    if let Some((closing_start, closing_end)) = find_closing_tag(text, end, &name) {
                        let token = code_blocks.len();
                        code_blocks.push(render_code_block(&text[end..closing_start], &attributes));
                        output.push_str(&format!("\u{0}CODE{token}\u{0}"));
                        index = closing_end;
                        continue;
                    }
                    output.push_str(&text[index..end]);
                    index = end;
                    continue;
                }
            }
        }
        let character = text[index..].chars().next().expect("index is in bounds");
        output.push(character);
        index += character.len_utf8();
    }
    output
}

/// Replace ref/references elements with tokens and collect footnote entries.
fn collect_references(text: &str) -> (String, Vec<String>, Vec<usize>, bool) {
    let mut output = String::new();
    let mut entries: Vec<String> = Vec::new();
    let mut numbers: BTreeMap<String, usize> = BTreeMap::new();
    let mut token_numbers: Vec<usize> = Vec::new();
    let mut marker_seen = false;
    let mut index = 0;
    while index < text.len() {
        if text.as_bytes()[index] == b'<' {
            if let Some((name, attributes, self_closing, end)) = start_tag_at(text, index) {
                if name == "ref" {
                    if self_closing {
                        let token = token_numbers.len();
                        token_numbers.push(register_reference(
                            &mut entries,
                            &mut numbers,
                            tag_attribute(&attributes, "name"),
                            String::new(),
                        ));
                        output.push_str(&format!("\u{0}REF{token}\u{0}"));
                        index = end;
                        continue;
                    }
                    if let Some((closing_start, closing_end)) = find_closing_tag(text, end, &name) {
                        let body = text[end..closing_start].trim().to_string();
                        let token = token_numbers.len();
                        token_numbers.push(register_reference(
                            &mut entries,
                            &mut numbers,
                            tag_attribute(&attributes, "name"),
                            body,
                        ));
                        output.push_str(&format!("\u{0}REF{token}\u{0}"));
                        index = closing_end;
                        continue;
                    }
                    output.push_str(&text[index..end]);
                    index = end;
                    continue;
                }
                if name == "references" {
                    marker_seen = true;
                    output.push_str(REFLIST_TOKEN);
                    index = if self_closing {
                        end
                    } else {
                        find_closing_tag(text, end, &name)
                            .map(|(_, closing_end)| closing_end)
                            .unwrap_or(end)
                    };
                    continue;
                }
            }
        }
        let character = text[index..].chars().next().expect("index is in bounds");
        output.push(character);
        index += character.len_utf8();
    }
    (output, entries, token_numbers, marker_seen)
}

/// Return the 0-based footnote index for a reference, reusing a defined name.
fn register_reference(
    entries: &mut Vec<String>,
    numbers: &mut BTreeMap<String, usize>,
    name: Option<String>,
    content: String,
) -> usize {
    match name.filter(|name| !name.is_empty()) {
        Some(name) => {
            if let Some(&existing) = numbers.get(&name) {
                if entries[existing].is_empty() && !content.is_empty() {
                    entries[existing] = content;
                }
                existing
            } else {
                entries.push(content);
                let index = entries.len() - 1;
                numbers.insert(name, index);
                index
            }
        }
        None => {
            entries.push(content);
            entries.len() - 1
        }
    }
}

/// Render one inline citation marker linking to its footnote.
fn render_reference_sup(number: usize) -> String {
    format!("<sup class=\"reference\"><a href=\"#cite_note-{number}\">[{number}]</a></sup>")
}

/// Render the numbered references list shown at a `references` marker.
fn render_references_list(entries: &[String], ctx: &RenderContext<'_>) -> String {
    let mut html = String::from("<ol class=\"references\">");
    for (index, content) in entries.iter().enumerate() {
        let number = index + 1;
        let rendered = if content.is_empty() {
            String::new()
        } else {
            render_inline(content, ctx)
        };
        html.push_str(&format!(
            "<li id=\"cite_note-{number}\"><span class=\"reference-text\">{rendered}</span></li>"
        ));
    }
    html.push_str("</ol>");
    html
}

/// Split a token body into its uppercase prefix and numeric suffix.
fn split_token(inner: &str) -> (&str, &str) {
    let split = inner
        .find(|character: char| !character.is_ascii_uppercase())
        .unwrap_or(inner.len());
    (&inner[..split], &inner[split..])
}

/// Replace reference, verbatim, rule and references-marker tokens with HTML.
fn substitute_tokens(html: &str, prepared: &Prepared, ctx: &RenderContext<'_>) -> String {
    let mut output = String::new();
    let mut cursor = 0;
    while let Some(offset) = html[cursor..].find('\u{0}') {
        let start = cursor + offset;
        output.push_str(&html[cursor..start]);
        let Some(end_offset) = html[start + 1..].find('\u{0}') else {
            output.push_str(&html[start..]);
            return output;
        };
        let end = start + 1 + end_offset;
        let inner = &html[start + 1..end];
        let (prefix, rest) = split_token(inner);
        match prefix {
            REF_TOKEN_PREFIX => {
                if let Ok(index) = rest.parse::<usize>() {
                    if let Some(&entry) = prepared.token_numbers.get(index) {
                        output.push_str(&render_reference_sup(entry + 1));
                    }
                }
            }
            CODE_TOKEN_PREFIX => {
                if let Ok(index) = rest.parse::<usize>() {
                    if let Some(block) = prepared.code_blocks.get(index) {
                        output.push_str(block);
                    }
                }
            }
            PRE_TOKEN_PREFIX => {
                if let Ok(index) = rest.parse::<usize>() {
                    if let Some(block) = prepared.pre_blocks.get(index) {
                        output.push_str(block);
                    }
                }
            }
            NOWIKI_TOKEN_PREFIX => {
                if let Ok(index) = rest.parse::<usize>() {
                    if let Some(text) = prepared.nowiki_texts.get(index) {
                        output.push_str(text);
                    }
                }
            }
            CODETAG_TOKEN_PREFIX => {
                if let Ok(index) = rest.parse::<usize>() {
                    if let Some(tag) = prepared.code_tags.get(index) {
                        output.push_str(tag);
                    }
                }
            }
            "BR" if rest.is_empty() => output.push_str("<br>"),
            "HR" if rest.is_empty() => output.push_str("<hr>"),
            "REFLIST" if rest.is_empty() => {
                output.push_str(&render_references_list(&prepared.ref_entries, ctx));
            }
            _ => {
                output.push('\u{0}');
                output.push_str(inner);
                output.push('\u{0}');
            }
        }
        cursor = end + 1;
    }
    output.push_str(&html[cursor..]);
    output
}

/// Return every real heading with a unique slug, skipping table contents.
fn heading_plan(text: &str) -> Vec<Heading> {
    let mut headings = Vec::new();
    let mut used: BTreeSet<String> = BTreeSet::new();
    let mut table_depth = 0usize;
    for line in text.split('\n') {
        let stripped = line.trim();
        if stripped.starts_with("{|") {
            table_depth += 1;
            continue;
        }
        if stripped.starts_with("|}") {
            table_depth = table_depth.saturating_sub(1);
            continue;
        }
        if table_depth > 0 {
            continue;
        }
        if let Some((_level, text)) = parse_heading(line) {
            let slug = unique_slug(&slugify_heading(&text), &mut used);
            used.insert(slug.clone());
            headings.push(Heading { text, slug });
        }
    }
    headings
}

/// Return `base` or the first free `base_N` suffix not in `used`.
fn unique_slug(base: &str, used: &mut BTreeSet<String>) -> String {
    if !used.contains(base) {
        return base.to_string();
    }
    let mut suffix = 2;
    loop {
        let candidate = format!("{base}_{suffix}");
        if !used.contains(&candidate) {
            return candidate;
        }
        suffix += 1;
    }
}

/// Return heading source with link markup and emphasis reduced to visible text.
fn heading_visible_text(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut output = String::new();
    let mut index = 0;
    while index < chars.len() {
        if chars[index] == '[' && index + 1 < chars.len() && chars[index + 1] == '[' {
            if let Some(end) = find_sequence(&chars, index + 2, "]]") {
                let inner = &chars[index + 2..end];
                let label = match inner.iter().position(|&c| c == '|') {
                    Some(position) => &inner[position + 1..],
                    None => inner,
                };
                output.extend(label.iter());
                index = end + 2;
                continue;
            }
        }
        if chars[index] == '<' {
            if let Some(end) = chars[index..].iter().position(|&c| c == '>') {
                index += end + 1;
                continue;
            }
        }
        if chars[index] == '\u{0}' {
            if let Some(end) = chars[index + 1..].iter().position(|&c| c == '\u{0}') {
                index += end + 2;
                continue;
            }
        }
        output.push(chars[index]);
        index += 1;
    }
    output.replace("'''", "").replace("''", "")
}

/// Return the MediaWiki-style anchor id for one heading's source text.
fn slugify_heading(text: &str) -> String {
    let visible = heading_visible_text(text);
    let collapsed = visible.split_whitespace().collect::<Vec<_>>().join(" ");
    let mut slug = String::new();
    for character in collapsed.chars() {
        if character == ' ' {
            slug.push('_');
        } else if character.is_alphanumeric() || matches!(character, '_' | '-' | '.') {
            slug.push(character);
        }
    }
    if slug.is_empty() {
        "section".to_string()
    } else {
        slug
    }
}

/// Render a flat `div.toc` block linking to every heading anchor.
fn render_toc(headings: &[Heading]) -> String {
    if headings.is_empty() {
        return String::new();
    }
    let mut html = String::from("<div class=\"toc\"><ul>");
    for heading in headings {
        html.push_str(&format!(
            "<li><a href=\"#{}\">{}</a></li>",
            escape_html(&heading.slug),
            escape_html(&heading_visible_text(&heading.text))
        ));
    }
    html.push_str("</ul></div>");
    html
}

/// Return the whitelisted, validated attributes present in `fragment`.
fn parse_attributes(fragment: &str, keys: &[&str]) -> Attributes {
    let mut attributes = Attributes::default();
    for key in keys {
        let Some(value) = tag_attribute(fragment, key) else {
            continue;
        };
        if value.is_empty() {
            continue;
        }
        if (*key == "rowspan" || *key == "colspan")
            && (value
                .parse::<u32>()
                .map(|number| number == 0)
                .unwrap_or(true))
        {
            continue;
        }
        if *key == "scope"
            && !matches!(
                value.to_ascii_lowercase().as_str(),
                "row" | "col" | "rowgroup" | "colgroup"
            )
        {
            continue;
        }
        match *key {
            "class" => attributes.class = Some(value),
            "id" => attributes.id = Some(value),
            "style" => attributes.style = Some(value),
            "colspan" => attributes.colspan = Some(value),
            "rowspan" => attributes.rowspan = Some(value),
            "scope" => attributes.scope = Some(value.to_ascii_lowercase()),
            _ => {}
        }
    }
    attributes
}

/// Render whitelisted attributes in contract order with escaped values.
fn attribute_html(attributes: &Attributes) -> String {
    let mut parts: Vec<String> = Vec::new();
    if let Some(class) = &attributes.class {
        parts.push(format!("class=\"{}\"", escape_html(class)));
    }
    if let Some(id) = &attributes.id {
        parts.push(format!("id=\"{}\"", escape_html(id)));
    }
    if let Some(style) = &attributes.style {
        parts.push(format!("style=\"{}\"", escape_html(style)));
    }
    if let Some(colspan) = &attributes.colspan {
        parts.push(format!("colspan=\"{}\"", escape_html(colspan)));
    }
    if let Some(rowspan) = &attributes.rowspan {
        parts.push(format!("rowspan=\"{}\"", escape_html(rowspan)));
    }
    if let Some(scope) = &attributes.scope {
        parts.push(format!("scope=\"{}\"", escape_html(scope)));
    }
    if parts.is_empty() {
        String::new()
    } else {
        format!(" {}", parts.join(" "))
    }
}

/// Split `class="x" | content` cell attributes from the cell text.
fn split_cell(part: &str, kind: &'static str) -> (&'static str, Attributes, String) {
    if let Some(position) = part.find('|') {
        let (left, right) = part.split_at(position);
        if left.contains('=') && left.len() < 300 {
            return (
                kind,
                parse_attributes(
                    left,
                    &["class", "id", "style", "colspan", "rowspan", "scope"],
                ),
                right[1..].trim().to_string(),
            );
        }
    }
    (kind, Attributes::default(), part.trim().to_string())
}

/// Render a `{| ... |}` table, including nested tables.
fn render_table(lines: &[&str], ctx: &RenderContext<'_>) -> String {
    let mut rows: Vec<Vec<(&'static str, Attributes, String)>> = Vec::new();
    let mut caption: Option<String> = None;
    let mut table_attributes = Attributes::default();
    let mut nested_tables: Vec<String> = Vec::new();
    let mut current: Option<usize> = None;
    let mut index = 0;
    while index < lines.len() {
        let stripped = lines[index].trim();
        let position = index;
        index += 1;
        if stripped.starts_with("{|") {
            if position == 0 {
                table_attributes = parse_attributes(
                    stripped.strip_prefix("{|").unwrap_or(""),
                    &["class", "id", "style"],
                );
                continue;
            }
            let mut block: Vec<&str> = Vec::new();
            let mut depth = 0;
            let mut cursor = position;
            while cursor < lines.len() {
                block.push(lines[cursor]);
                let inner = lines[cursor].trim();
                if inner.starts_with("{|") {
                    depth += 1;
                } else if inner.starts_with("|}") {
                    depth -= 1;
                }
                cursor += 1;
                if depth == 0 {
                    break;
                }
            }
            index = cursor;
            if current.is_none() {
                rows.push(Vec::new());
                current = Some(rows.len() - 1);
            }
            let row = current.unwrap();
            if rows[row].is_empty() {
                rows[row].push(("td", Attributes::default(), String::new()));
            }
            let token = format!("\u{0}TABLE{}\u{0}", nested_tables.len());
            if let Some((_, _, text)) = rows[row].last_mut() {
                if !text.is_empty() {
                    text.push(' ');
                }
                text.push_str(&token);
            }
            nested_tables.push(render_table(&block, ctx));
            continue;
        }
        if stripped.is_empty() || stripped.starts_with("|}") {
            continue;
        }
        if let Some(text) = stripped.strip_prefix("|+") {
            caption = Some(text.trim().to_string());
            continue;
        }
        if stripped.starts_with("|-") {
            rows.push(Vec::new());
            current = Some(rows.len() - 1);
            continue;
        }
        let (kind, rest) = if let Some(rest) = stripped.strip_prefix('!') {
            ("th", rest)
        } else if let Some(rest) = stripped.strip_prefix('|') {
            ("td", rest)
        } else {
            if let Some(position) = current {
                if let Some((_, _, text)) = rows[position].last_mut() {
                    *text = format!("{text} {}", stripped).trim().to_string();
                }
            }
            continue;
        };
        if current.is_none() {
            rows.push(Vec::new());
            current = Some(rows.len() - 1);
        }
        let position = current.unwrap();
        let cells = if kind == "th" {
            rest.split("!!")
        } else {
            rest.split("||")
        };
        for cell in cells {
            rows[position].push(split_cell(cell, kind));
        }
    }

    let mut html = format!("<table{}>", attribute_html(&table_attributes));
    if let Some(caption) = caption {
        html.push_str("<caption>");
        html.push_str(&render_inline(&caption, ctx));
        html.push_str("</caption>");
    }
    for row in rows {
        if row.is_empty() {
            continue;
        }
        html.push_str("<tr>");
        for (kind, attributes, text) in row {
            let mut rendered = render_inline(&text, ctx);
            for (nested_index, nested_html) in nested_tables.iter().enumerate() {
                rendered = rendered.replace(&format!("\u{0}TABLE{nested_index}\u{0}"), nested_html);
            }
            html.push_str(&format!(
                "<{kind}{}>{rendered}</{kind}>",
                attribute_html(&attributes)
            ));
        }
        html.push_str("</tr>");
    }
    html.push_str("</table>");
    html
}

/// Render a `<gallery>` body as a simple `ul.gallery` image list.
fn render_gallery(lines: &[&str], ctx: &RenderContext<'_>) -> String {
    let mut html = String::from("<ul class=\"gallery\">");
    for raw in lines {
        let entry = raw.trim();
        if entry.is_empty() {
            continue;
        }
        let (name, caption) = match entry.split_once('|') {
            Some((name, caption)) => (name.trim(), caption.trim()),
            None => (entry, ""),
        };
        let lookup = file_lookup_name(name);
        let url = ctx.images.get(name).or_else(|| ctx.images.get(&lookup));
        match url {
            None => {
                html.push_str(&format!("<li>{}</li>", escape_html(entry)));
            }
            Some(url) => {
                let alt = if caption.is_empty() { &lookup } else { caption };
                html.push_str(&format!(
                    "<li><img src=\"{}\" alt=\"{}\">",
                    escape_html(url),
                    escape_html(alt)
                ));
                if !caption.is_empty() {
                    html.push_str("<span class=\"gallery-caption\">");
                    html.push_str(&render_inline(caption, ctx));
                    html.push_str("</span>");
                }
                html.push_str("</li>");
            }
        }
    }
    html.push_str("</ul>");
    html
}

/// Return a gallery/file name without a `File:` or `Image:` prefix.
fn file_lookup_name(name: &str) -> String {
    if let Some(position) = name.find(':') {
        let (prefix, remainder) = name.split_at(position);
        let file = env::var("DJANKI_FILE_NAMESPACE").unwrap_or_else(|_| "File".into());
        let file = file.replace('_', " ").to_lowercase();
        let prefix = prefix.trim().replace('_', " ").to_lowercase();
        if prefix == file || prefix == "image" {
            return remainder[1..].trim().to_string();
        }
    }
    name.trim().to_string()
}

fn flush_paragraph(paragraph: &mut Vec<String>, ctx: &RenderContext<'_>, blocks: &mut Vec<String>) {
    if paragraph.is_empty() {
        return;
    }
    let body = paragraph
        .iter()
        .map(|line| render_inline(line, ctx))
        .collect::<Vec<_>>()
        .join("\n");
    if !body.trim().is_empty() {
        blocks.push(format!("<p>{}</p>", body.trim()));
    }
    paragraph.clear();
}

fn flush_list(
    lines: &mut Vec<(usize, char, String)>,
    ctx: &RenderContext<'_>,
    blocks: &mut Vec<String>,
) {
    if lines.is_empty() {
        return;
    }
    blocks.push(render_list(lines, ctx));
    lines.clear();
}

fn flush_definitions(
    lines: &mut Vec<(char, String)>,
    ctx: &RenderContext<'_>,
    blocks: &mut Vec<String>,
) {
    if lines.is_empty() {
        return;
    }
    blocks.push(render_definitions(lines, ctx));
    lines.clear();
}

fn parse_list_line(line: &str) -> Option<(usize, char, String)> {
    let chars: Vec<char> = line.chars().collect();
    let mut depth = 0;
    while depth < chars.len() && (chars[depth] == '*' || chars[depth] == '#') {
        depth += 1;
    }
    if depth == 0 {
        return None;
    }
    let kind = chars[depth - 1];
    let text: String = chars[depth..].iter().collect();
    Some((depth, kind, text.trim_start().to_string()))
}

fn parse_definition_line(line: &str) -> Option<(char, String)> {
    let mut chars = line.chars();
    let mark = chars.next()?;
    if mark != ';' && mark != ':' {
        return None;
    }
    let rest: String = chars.collect();
    Some((mark, rest.trim_start().to_string()))
}

fn render_list(lines: &[(usize, char, String)], ctx: &RenderContext<'_>) -> String {
    let mut index = 0;
    let mut html = String::new();
    while index < lines.len() {
        let depth = lines[index].0;
        html.push_str(&render_list_block(lines, &mut index, depth, ctx));
    }
    html
}

fn render_list_block(
    lines: &[(usize, char, String)],
    index: &mut usize,
    depth: usize,
    ctx: &RenderContext<'_>,
) -> String {
    let kind = lines[*index].1;
    let tag = if kind == '*' { "ul" } else { "ol" };
    let mut html = format!("<{tag}>");
    while *index < lines.len() && lines[*index].0 == depth && lines[*index].1 == kind {
        let text = &lines[*index].2;
        *index += 1;
        html.push_str("<li>");
        html.push_str(&render_inline(text, ctx));
        while *index < lines.len() && lines[*index].0 > depth {
            let child_depth = lines[*index].0;
            html.push_str(&render_list_block(lines, index, child_depth, ctx));
        }
        html.push_str("</li>");
    }
    html.push_str(&format!("</{tag}>"));
    html
}

fn render_definitions(lines: &[(char, String)], ctx: &RenderContext<'_>) -> String {
    let mut html = String::from("<dl>");
    for (mark, text) in lines {
        if *mark == ';' {
            if let Some(position) = text.find(':') {
                let (term, definition) = text.split_at(position);
                html.push_str("<dt>");
                html.push_str(&render_inline(term.trim(), ctx));
                html.push_str("</dt><dd>");
                html.push_str(&render_inline(definition[1..].trim(), ctx));
                html.push_str("</dd>");
            } else {
                html.push_str("<dt>");
                html.push_str(&render_inline(text.trim(), ctx));
                html.push_str("</dt>");
            }
        } else {
            html.push_str("<dd>");
            html.push_str(&render_inline(text.trim(), ctx));
            html.push_str("</dd>");
        }
    }
    html.push_str("</dl>");
    html
}

/// Render inline tags, links and emphasis, escaping all other text.
fn render_inline(text: &str, ctx: &RenderContext<'_>) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut output = String::new();
    let mut cursor = 0;
    let mut search = 0;
    while search < chars.len() {
        if chars[search] == '<' {
            if let Some((name, _attributes, self_closing, end)) = start_tag_at_chars(&chars, search)
            {
                if (name == "sup" || name == "sub") && !self_closing {
                    if let Some((closing_start, closing_end)) =
                        find_closing_tag_chars(&chars, end, &name)
                    {
                        output.push_str(&render_inline_chars(&chars[cursor..search], ctx));
                        let inner: String = chars[end..closing_start].iter().collect();
                        output
                            .push_str(&format!("<{name}>{}</{name}>", render_inline(&inner, ctx)));
                        cursor = closing_end;
                        search = closing_end;
                        continue;
                    }
                }
            }
        }
        search += 1;
    }
    output.push_str(&render_inline_chars(&chars[cursor..], ctx));
    output
}

/// Return a start tag from a character slice for the inline tag scanner.
fn start_tag_at_chars(chars: &[char], index: usize) -> Option<(String, String, bool, usize)> {
    if chars.get(index) != Some(&'<') {
        return None;
    }
    let mut cursor = index + 1;
    if !chars.get(cursor)?.is_ascii_alphabetic() {
        return None;
    }
    while cursor < chars.len() && chars[cursor].is_ascii_alphanumeric() {
        cursor += 1;
    }
    let name: String = chars[index + 1..cursor]
        .iter()
        .collect::<String>()
        .to_ascii_lowercase();
    let attributes_start = cursor;
    let mut quote: Option<char> = None;
    while cursor < chars.len() {
        let character = chars[cursor];
        if let Some(open) = quote {
            if character == open {
                quote = None;
            }
        } else if character == '"' || character == '\'' {
            quote = Some(character);
        } else if character == '>' {
            break;
        }
        cursor += 1;
    }
    if cursor >= chars.len() {
        return None;
    }
    let raw_attributes: String = chars[attributes_start..cursor].iter().collect();
    let trimmed = raw_attributes.trim_end();
    let self_closing = trimmed.ends_with('/');
    let attributes = if self_closing {
        trimmed[..trimmed.len() - 1].trim_end().to_string()
    } else {
        raw_attributes
    };
    Some((name, attributes, self_closing, cursor + 1))
}

/// Return the next closing tag for `name` from a character slice.
fn find_closing_tag_chars(chars: &[char], start: usize, name: &str) -> Option<(usize, usize)> {
    let needle: Vec<char> = format!("</{name}").chars().collect();
    let mut cursor = start;
    while cursor + needle.len() <= chars.len() {
        if chars[cursor..cursor + needle.len()]
            .iter()
            .zip(needle.iter())
            .all(|(left, right)| left.eq_ignore_ascii_case(right))
        {
            let after = cursor + needle.len();
            match chars.get(after) {
                Some(character) if character.is_whitespace() || *character == '>' => {
                    let mut end = after;
                    while end < chars.len() && chars[end] != '>' {
                        end += 1;
                    }
                    if end >= chars.len() {
                        return None;
                    }
                    return Some((cursor, end + 1));
                }
                Some(_) => {}
                None => return None,
            }
        }
        cursor += 1;
    }
    None
}

fn render_inline_chars(chars: &[char], ctx: &RenderContext<'_>) -> String {
    let mut output = String::new();
    let mut plain_start = 0;
    let mut index = 0;
    while index < chars.len() {
        if chars[index] == '[' {
            if index + 1 < chars.len() && chars[index + 1] == '[' {
                if let Some((html, end)) = render_internal_link(chars, index, ctx) {
                    output.push_str(&render_emphasis(&chars[plain_start..index]));
                    output.push_str(&html);
                    index = end;
                    plain_start = index;
                    continue;
                }
            } else if let Some((html, end)) = render_external_link(chars, index) {
                output.push_str(&render_emphasis(&chars[plain_start..index]));
                output.push_str(&html);
                index = end;
                plain_start = index;
                continue;
            }
        }
        index += 1;
    }
    output.push_str(&render_emphasis(&chars[plain_start..]));
    output
}

fn render_internal_link(
    chars: &[char],
    start: usize,
    ctx: &RenderContext<'_>,
) -> Option<(String, usize)> {
    let end = find_sequence(chars, start + 2, "]]")?;
    let inner = &chars[start + 2..end];
    let pipe = inner.iter().position(|&c| c == '|');
    let (target_part, caption) = match pipe {
        Some(position) => (&inner[..position], Some(&inner[position + 1..])),
        None => (inner, None),
    };
    if target_part.is_empty()
        || target_part
            .iter()
            .any(|&c| c == '[' || c == ']' || c == '|')
    {
        return None;
    }
    if let Some(caption) = caption {
        if caption.iter().any(|&c| c == '[' || c == ']') {
            return None;
        }
    }
    let raw_target: String = target_part.iter().collect();
    let caption_text = caption.map(|caption| caption.iter().collect::<String>());
    Some((
        render_wiki_link_with_maps(
            &raw_target,
            caption_text.as_deref(),
            ctx.link_prefix,
            ctx.images,
            ctx.interwiki,
            ctx.existing_titles,
            ctx.thumbnails,
            ctx.media,
        ),
        end + 2,
    ))
}

/// Return the renderer's namespace-less existence key for one link target.
fn title_key(raw: &str) -> String {
    let mut value = raw.trim();
    if let Some(rest) = value.strip_prefix(':') {
        value = rest.trim();
    }
    let value = value.split('#').next().unwrap_or("").trim();
    let folded = value.replace('_', " ");
    folded
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .to_lowercase()
}

/// Render one wiki link (``[[Target|caption]]``) to HTML.
pub fn render_wiki_link(
    raw_target: &str,
    caption: Option<&str>,
    link_prefix: &str,
    images: &BTreeMap<String, String>,
    interwiki: &BTreeMap<String, String>,
    existing_titles: Option<&BTreeSet<String>>,
) -> String {
    render_wiki_link_with_maps(
        raw_target,
        caption,
        link_prefix,
        images,
        interwiki,
        existing_titles,
        None,
        None,
    )
}

/// Render one wiki link with thumbnail and media hints (see
/// [`render_html_with_maps`]).
#[allow(clippy::too_many_arguments)]
pub fn render_wiki_link_with_maps(
    raw_target: &str,
    caption: Option<&str>,
    link_prefix: &str,
    images: &BTreeMap<String, String>,
    interwiki: &BTreeMap<String, String>,
    existing_titles: Option<&BTreeSet<String>>,
    thumbnails: Option<&ThumbnailMap>,
    media: Option<&MediaMap>,
) -> String {
    let raw_target = raw_target.trim();
    let target = raw_target.split('#').next().unwrap_or("").trim();
    let caption_text = caption
        .map(|caption| caption.trim().to_string())
        .filter(|caption| !caption.is_empty());
    let label = caption_text
        .clone()
        .or_else(|| Some(target.to_string()))
        .filter(|label| !label.is_empty())
        .unwrap_or_else(|| raw_target.to_string());

    if let Some(position) = target.find(':') {
        let (prefix, remainder) = target.split_at(position);
        let interwiki_target = remainder[1..].trim();
        if !raw_target.starts_with(':') && !interwiki_target.is_empty() {
            if let Some(template) = interwiki.get(&prefix.trim().to_lowercase()) {
                let mut href = template.replace(
                    "$1",
                    &encode_component(&interwiki_target.replace(' ', "_"), true),
                );
                if let Some((_, fragment)) = raw_target.split_once('#') {
                    if !fragment.is_empty() {
                        href.push('#');
                        href.push_str(&encode_component(fragment, false));
                    }
                }
                return format!(
                    "<a class=\"external\" rel=\"nofollow\" href=\"{}\">{}</a>",
                    escape_html(&href),
                    render_emphasis(&label.chars().collect::<Vec<_>>())
                );
            }
        }
        let prefix = prefix.trim().replace('_', " ").to_lowercase();
        let category = env::var("DJANKI_CATEGORY_NAMESPACE").unwrap_or_else(|_| "Category".into());
        let category = category.replace('_', " ").to_lowercase();
        if prefix == category {
            return String::new();
        }
        let file = env::var("DJANKI_FILE_NAMESPACE").unwrap_or_else(|_| "File".into());
        let file = file.replace('_', " ").to_lowercase();
        if prefix == file || prefix == "image" {
            let filename = remainder[1..].trim();
            let filename = if filename.is_empty() {
                target.to_string()
            } else {
                filename.to_string()
            };
            if let Some(url) = images.get(&filename) {
                if let Some(mime) = media.and_then(|map| map.get(&filename)) {
                    if mime.starts_with("audio/") || mime.starts_with("video/") {
                        return render_media(url, &filename, mime);
                    }
                }
                return render_image(url, &filename, caption, thumbnails.and_then(|map| map.get(&filename)));
            }
            let href = format!("{link_prefix}{}", encode_title(target));
            return format!(
                "<a class=\"file\" href=\"{}\">{}</a>",
                escape_html(&href),
                render_emphasis(&filename.chars().collect::<Vec<_>>())
            );
        }
    }

    if target.is_empty() {
        return render_emphasis(&label.chars().collect::<Vec<_>>());
    }
    let class_attribute = match existing_titles {
        Some(existing) if !existing.contains(&title_key(target)) => " class=\"new\"",
        _ => "",
    };
    let href = format!("{link_prefix}{}", encode_title(target));
    format!(
        "<a{class_attribute} href=\"{}\">{}</a>",
        escape_html(&href),
        render_emphasis(&label.chars().collect::<Vec<_>>())
    )
}

/// Per-file thumbnail URLs indexed by rendered width.
pub type ThumbnailMap = BTreeMap<String, BTreeMap<String, String>>;

/// Per-file MIME types selecting audio/video markup for mapped files.
pub type MediaMap = BTreeMap<String, String>;

/// Render a mapped audio/video file as a controls element.
///
/// Only the `audio/` and `video/` prefixes select an element; the filename is
/// escaped fallback text, matching the Python reference renderer.
fn render_media(media_url: &str, filename: &str, mime_type: &str) -> String {
    let tag = if mime_type.starts_with("audio/") {
        "audio"
    } else {
        "video"
    };
    format!(
        "<{tag} controls src=\"{}\">{}</{tag}>",
        escape_html(media_url),
        escape_html(filename)
    )
}

fn render_image(image_url: &str, filename: &str, caption: Option<&str>, thumbnails: Option<&BTreeMap<String, String>>) -> String {
    let options = file_parameters(caption);
    let image_url = options.width.as_ref()
        .and_then(|width| thumbnails.and_then(|urls| urls.get(width)))
        .map_or(image_url, String::as_str);
    let alt = options
        .caption
        .clone()
        .unwrap_or_else(|| filename.to_string());
    let mut classes: Vec<String> = Vec::new();
    if let Some(alignment) = &options.alignment {
        classes.push(format!("mw-align-{alignment}"));
    }
    if options.upright {
        classes.push("mw-upright".to_string());
    }
    let class_attribute = if classes.is_empty() {
        String::new()
    } else {
        format!(" class=\"{}\"", classes.join(" "))
    };
    let width_attribute = match &options.width {
        Some(width) => format!(" width=\"{width}\""),
        None => String::new(),
    };
    let height_attribute = match &options.height {
        Some(height) => format!(" height=\"{height}\""),
        None => String::new(),
    };
    let image = format!(
        "<img src=\"{}\" alt=\"{}\"{}{}{}>",
        escape_html(image_url),
        escape_html(&alt),
        class_attribute,
        width_attribute,
        height_attribute
    );
    if options.figure {
        let figcaption = match &options.caption {
            Some(caption) => format!(
                "<figcaption>{}</figcaption>",
                render_emphasis(&caption.chars().collect::<Vec<_>>())
            ),
            None => String::new(),
        };
        format!("<figure>{image}{figcaption}</figure>")
    } else {
        image
    }
}

/// Return normalized image options from file-link parameters.
fn file_parameters(caption: Option<&str>) -> ImageOptions {
    let Some(caption) = caption else {
        return ImageOptions::default();
    };
    let mut options = ImageOptions::default();
    let mut thumbnail = false;
    let mut frame = false;
    let mut frameless = false;
    for part in caption.split('|') {
        let value = part.trim();
        if value.is_empty() {
            continue;
        }
        let lowered = value.to_lowercase();
        if lowered == "thumb" || lowered == "thumbnail" {
            thumbnail = true;
        } else if lowered == "frame" {
            frame = true;
        } else if lowered == "frameless" {
            frameless = true;
        } else if lowered == "border" {
            continue;
        } else if matches!(lowered.as_str(), "left" | "right" | "center" | "none") {
            options.alignment = Some(lowered);
        } else if lowered == "upright" || is_upright_value(&lowered) {
            options.upright = true;
        } else if let Some((width, height)) = parse_image_size(&lowered) {
            options.width = width;
            options.height = height;
        } else if lowered.len() > 2
            && lowered.ends_with("px")
            && lowered[..lowered.len() - 2]
                .chars()
                .all(|c| c.is_ascii_digit())
        {
            options.width = Some(lowered[..lowered.len() - 2].to_string());
        } else {
            options.caption = Some(value.to_string());
        }
    }
    options.figure = thumbnail || frame || frameless;
    if frame {
        options.width = None;
        options.height = None;
    }
    options
}

/// Return whether `upright=NN` or `upright=NN.NN` is a valid scale hint.
fn is_upright_value(value: &str) -> bool {
    let Some(rest) = value.strip_prefix("upright=") else {
        return false;
    };
    let mut seen_dot = false;
    !rest.is_empty()
        && rest.chars().all(|c| {
            if c == '.' && !seen_dot {
                seen_dot = true;
                true
            } else {
                c.is_ascii_digit()
            }
        })
}

/// Parse `NNxNNpx` into an optional width and height.
fn parse_image_size(value: &str) -> Option<(Option<String>, Option<String>)> {
    let body = value.strip_suffix("px")?;
    let (width, height) = body.split_once('x')?;
    let valid = |part: &str| part.chars().all(|c| c.is_ascii_digit());
    if (!width.is_empty() && !valid(width)) || (!height.is_empty() && !valid(height)) {
        return None;
    }
    if width.is_empty() && height.is_empty() {
        return None;
    }
    Some((
        if width.is_empty() {
            None
        } else {
            Some(width.to_string())
        },
        if height.is_empty() {
            None
        } else {
            Some(height.to_string())
        },
    ))
}

fn render_external_link(chars: &[char], start: usize) -> Option<(String, usize)> {
    let rest: String = chars[start + 1..].iter().collect();
    let scheme_length = if rest.starts_with("https://") {
        "https://".len()
    } else if rest.starts_with("http://") {
        "http://".len()
    } else {
        return None;
    };
    let url_end = rest
        .char_indices()
        .skip(scheme_length)
        .find(|(_, c)| c.is_whitespace() || *c == ']')
        .map(|(offset, _)| offset)
        .unwrap_or(rest.len());
    let url = &rest[..url_end];
    if url.len() <= scheme_length {
        return None;
    }
    let mut cursor = url_end;
    let mut label: Option<String> = None;
    if rest[cursor..]
        .chars()
        .next()
        .is_some_and(char::is_whitespace)
    {
        while let Some(c) = rest[cursor..].chars().next() {
            if !c.is_whitespace() {
                break;
            }
            cursor += c.len_utf8();
        }
        let label_end = rest[cursor..]
            .find(']')
            .map(|offset| cursor + offset)
            .unwrap_or(rest.len());
        let candidate = rest[cursor..label_end].trim();
        if !candidate.is_empty() {
            label = Some(candidate.to_string());
        }
        cursor = label_end;
    }
    if !rest[cursor..].starts_with(']') {
        return None;
    }
    let label = label.unwrap_or_else(|| url.to_string());
    Some((
        format!(
            "<a href=\"{}\" rel=\"nofollow\">{}</a>",
            escape_html(url),
            render_emphasis(&label.chars().collect::<Vec<_>>())
        ),
        start + 1 + cursor + 1,
    ))
}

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

fn render_emphasis(chars: &[char]) -> String {
    let mut output = String::new();
    let mut plain = String::new();
    let mut index = 0;
    while index < chars.len() {
        if chars[index] == '\'' {
            if index + 2 < chars.len() && chars[index + 1] == '\'' && chars[index + 2] == '\'' {
                if let Some(close) = find_sequence(chars, index + 3, "'''") {
                    output.push_str(&escape_html(&plain));
                    plain.clear();
                    let inner: String = chars[index + 3..close].iter().collect();
                    output.push_str("<strong>");
                    output.push_str(&escape_html(&inner));
                    output.push_str("</strong>");
                    index = close + 3;
                    continue;
                }
            }
            if index + 1 < chars.len() && chars[index + 1] == '\'' {
                if let Some(close) = find_sequence(chars, index + 2, "''") {
                    output.push_str(&escape_html(&plain));
                    plain.clear();
                    let inner: String = chars[index + 2..close].iter().collect();
                    output.push_str("<em>");
                    output.push_str(&escape_html(&inner));
                    output.push_str("</em>");
                    index = close + 2;
                    continue;
                }
            }
        }
        plain.push(chars[index]);
        index += 1;
    }
    output.push_str(&escape_html(&plain));
    output
}

fn encode_title(target: &str) -> String {
    let replaced = target.replace(' ', "_");
    let mut output = String::new();
    for byte in replaced.bytes() {
        if byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'.' | b'_' | b'~') {
            output.push(byte as char);
        } else {
            output.push_str(&format!("%{byte:02X}"));
        }
    }
    output
}

/// Percent-encode one URL component, optionally keeping `/` as a path separator.
fn encode_component(value: &str, safe_slash: bool) -> String {
    let mut output = String::new();
    for byte in value.bytes() {
        if byte.is_ascii_alphanumeric()
            || matches!(byte, b'-' | b'.' | b'_' | b'~')
            || (safe_slash && byte == b'/')
        {
            output.push(byte as char);
        } else {
            output.push_str(&format!("%{byte:02X}"));
        }
    }
    output
}

pub(crate) fn escape_html(input: &str) -> String {
    let mut output = String::with_capacity(input.len());
    for c in input.chars() {
        match c {
            '&' => output.push_str("&amp;"),
            '<' => output.push_str("&lt;"),
            '>' => output.push_str("&gt;"),
            '"' => output.push_str("&quot;"),
            '\'' => output.push_str("&#x27;"),
            c => output.push(c),
        }
    }
    output
}

#[cfg(test)]
mod tests {
    use super::*;

    fn render(wikitext: &str) -> String {
        render_html(wikitext, "/wiki/", &BTreeMap::new(), &BTreeMap::new(), None)
    }

    fn render_images(wikitext: &str, images: &BTreeMap<String, String>) -> String {
        render_html(wikitext, "/wiki/", images, &BTreeMap::new(), None)
    }

    #[test]
    fn escapes_raw_html_and_renders_markup() {
        assert_eq!(render("Text"), "<p>Text</p>");
        assert_eq!(
            render("<script>alert(1)</script>"),
            "<p>&lt;script&gt;alert(1)&lt;/script&gt;</p>"
        );
        assert_eq!(render("== H =="), "<h2 id=\"H\">H</h2>");
    }

    #[test]
    fn renders_links_and_hides_categories() {
        assert_eq!(
            render("See [[Foo|the foo]]."),
            "<p>See <a href=\"/wiki/Foo\">the foo</a>.</p>"
        );
        assert_eq!(render("Text [[Category:Science]]"), "<p>Text</p>");
        assert_eq!(
            render("[[File:Photo.jpg|thumb]]"),
            "<p><a class=\"file\" href=\"/wiki/File%3APhoto.jpg\">Photo.jpg</a></p>"
        );
    }

    #[test]
    fn renders_mapped_images() {
        let mut images = BTreeMap::new();
        images.insert("Photo.jpg".to_string(), "/api/v1/files/1/".to_string());
        assert_eq!(
            render_images("[[File:Photo.jpg]]", &images),
            "<p><img src=\"/api/v1/files/1/\" alt=\"Photo.jpg\"></p>"
        );
        assert_eq!(
            render_images("[[File:Photo.jpg|thumb|200px|A caption]]", &images),
            "<p><figure><img src=\"/api/v1/files/1/\" alt=\"A caption\" width=\"200\"><figcaption>A caption</figcaption></figure></p>"
        );
    }

    #[test]
    fn selects_exact_width_thumbnail_or_keeps_original() {
        let images = BTreeMap::from([("Photo.jpg".to_string(), "/files/photo".to_string())]);
        let thumbnails = BTreeMap::from([(
            "Photo.jpg".to_string(),
            BTreeMap::from([("200".to_string(), "/thumb/photo-200".to_string())]),
        )]);
        for (markup, url) in [
            ("[[File:Photo.jpg|200px]]", "/thumb/photo-200"),
            ("[[File:Photo.jpg|240px]]", "/files/photo"),
            ("[[File:Photo.jpg]]", "/files/photo"),
        ] {
            let html = render_html_with_thumbnails(
                markup, "/wiki/", &images, &BTreeMap::new(), None, Some(&thumbnails),
            );
            assert!(html.contains(&format!("src=\"{url}\"")), "{html}");
        }
    }

    #[test]
    fn renders_audio_and_video_media_but_not_other_mime_types() {
        let images = BTreeMap::from([
            ("Song.mp3".to_string(), "/files/song".to_string()),
            ("Clip.mp4".to_string(), "/files/clip".to_string()),
            ("Photo.jpg".to_string(), "/files/photo".to_string()),
        ]);
        let media = MediaMap::from([
            ("Song.mp3".to_string(), "audio/mpeg".to_string()),
            ("Clip.mp4".to_string(), "video/mp4".to_string()),
            ("Photo.jpg".to_string(), "image/jpeg".to_string()),
        ]);
        let html = render_html_with_maps(
            "[[File:Song.mp3]] [[File:Clip.mp4]] [[File:Photo.jpg]]",
            "/wiki/",
            &images,
            &BTreeMap::new(),
            None,
            None,
            Some(&media),
        );
        assert_eq!(
            html,
            "<p><audio controls src=\"/files/song\">Song.mp3</audio> <video controls src=\"/files/clip\">Clip.mp4</video> <img src=\"/files/photo\" alt=\"Photo.jpg\"></p>"
        );
    }

    #[test]
    fn renders_interwiki_links_and_falls_back() {
        let mut interwiki = BTreeMap::new();
        interwiki.insert(
            "w".to_string(),
            "https://en.wikipedia.org/wiki/$1".to_string(),
        );
        let render_interwiki =
            |text: &str| render_html(text, "/wiki/", &BTreeMap::new(), &interwiki, None);
        assert_eq!(
            render_interwiki("[[w:Main Page|Wikipedia]]"),
            "<p><a class=\"external\" rel=\"nofollow\" href=\"https://en.wikipedia.org/wiki/Main_Page\">Wikipedia</a></p>"
        );
        assert_eq!(
            render_interwiki("[[w:Main Page]]"),
            "<p><a class=\"external\" rel=\"nofollow\" href=\"https://en.wikipedia.org/wiki/Main_Page\">w:Main Page</a></p>"
        );
        assert_eq!(
            render_interwiki("[[unknown:Foo]]"),
            "<p><a href=\"/wiki/unknown%3AFoo\">unknown:Foo</a></p>"
        );
    }

    #[test]
    fn renders_nested_lists_and_tables() {
        assert_eq!(
            render("* one\n** one.a\n* two"),
            "<ul><li>one<ul><li>one.a</li></ul></li><li>two</li></ul>"
        );
        assert_eq!(
            render("{|\n|-\n! A !! B\n|-\n| 1 || 2\n|}"),
            "<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>"
        );
    }

    #[test]
    fn renders_red_links_when_titles_are_known() {
        let existing: BTreeSet<String> = ["foo".to_string()].into_iter().collect();
        let html = render_html(
            "[[Foo]] [[Bar|bar]]",
            "/wiki/",
            &BTreeMap::new(),
            &BTreeMap::new(),
            Some(&existing),
        );
        assert_eq!(
            html,
            "<p><a href=\"/wiki/Foo\">Foo</a> <a class=\"new\" href=\"/wiki/Bar\">bar</a></p>"
        );
    }
}
