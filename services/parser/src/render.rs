//! The render-v1 implementation: escaped HTML for headings, links, lists, tables,
//! definition lists, emphasis, citations and highlighted code. Behavior is pinned
//! by `apps/parser/contracts/render-v1.json`.
//!
//! Like the fact parser, every scan is linear and the renderer only emits the tags
//! the contract allows; all source characters are HTML-escaped. Cite and
//! SyntaxHighlight are pre-processed into opaque tokens so the block renderer does
//! not re-interpret their contents, and the Python reference implementation follows
//! the same two-stage design.

use std::collections::BTreeMap;
use std::env;

use crate::parser::parse_heading;

const REFLIST_TOKEN: &str = "\u{0}REFLIST\u{0}";
const CODE_TOKEN_PREFIX: &str = "CODE";
const REF_TOKEN_PREFIX: &str = "REF";

/// Expanded source after code and reference elements became opaque tokens.
struct Prepared {
    /// Source text with `\0CODE<n>\0`, `\0REF<n>\0` and `\0REFLIST\0` tokens.
    text: String,
    /// Rendered `pre`/`code` HTML for each code token, by index.
    code_blocks: Vec<String>,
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
    /// Case-folded prefix to absolute URL template for interwiki links.
    interwiki: &'a BTreeMap<String, String>,
}

/// Render one wikitext document to escaped HTML.
pub fn render_html(
    wikitext: &str,
    link_prefix: &str,
    images: &BTreeMap<String, String>,
    interwiki: &BTreeMap<String, String>,
) -> String {
    let ctx = RenderContext {
        link_prefix,
        images,
        interwiki,
    };
    let text = wikitext.replace("\r\n", "\n").replace('\r', "\n");
    let prepared = prepare_document(&text);
    let lines: Vec<&str> = prepared.text.split('\n').collect();
    let mut blocks: Vec<String> = Vec::new();
    let mut paragraph: Vec<String> = Vec::new();
    let mut list_lines: Vec<(usize, char, String)> = Vec::new();
    let mut definition_lines: Vec<(char, String)> = Vec::new();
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
        if let Some(code_index) = token_index(stripped, CODE_TOKEN_PREFIX) {
            if code_index < prepared.code_blocks.len() {
                flush_paragraph(&mut paragraph, &ctx, &mut blocks);
                flush_list(&mut list_lines, &ctx, &mut blocks);
                flush_definitions(&mut definition_lines, &ctx, &mut blocks);
                blocks.push(prepared.code_blocks[code_index].clone());
                continue;
            }
        }

        if stripped == REFLIST_TOKEN {
            flush_paragraph(&mut paragraph, &ctx, &mut blocks);
            flush_list(&mut list_lines, &ctx, &mut blocks);
            flush_definitions(&mut definition_lines, &ctx, &mut blocks);
            blocks.push(render_references_list(&prepared.ref_entries, &ctx));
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

        if let Some((level, heading_text)) = parse_heading(line) {
            flush_paragraph(&mut paragraph, &ctx, &mut blocks);
            flush_list(&mut list_lines, &ctx, &mut blocks);
            flush_definitions(&mut definition_lines, &ctx, &mut blocks);
            blocks.push(format!(
                "<h{level}>{}</h{level}>",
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

/// Extract code blocks and references into tokens, rendering their HTML once.
fn prepare_document(text: &str) -> Prepared {
    let mut code_blocks: Vec<String> = Vec::new();
    let stripped = extract_code_blocks(text, &mut code_blocks);
    let (text, ref_entries, token_numbers, marker_seen) = collect_references(&stripped);
    Prepared {
        text,
        code_blocks,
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

/// Replace `syntaxhighlight`/`source` elements with rendered-code tokens.
fn extract_code_blocks(text: &str, blocks: &mut Vec<String>) -> String {
    let mut output = String::new();
    let mut index = 0;
    while index < text.len() {
        if text.as_bytes()[index] == b'<' {
            if let Some((name, attributes, self_closing, end)) = start_tag_at(text, index) {
                if name == "syntaxhighlight" || name == "source" {
                    if self_closing {
                        let token = blocks.len();
                        blocks.push(render_code_block("", &attributes));
                        output.push_str(&format!("\u{0}CODE{token}\u{0}"));
                        index = end;
                        continue;
                    }
                    if let Some((closing_start, closing_end)) = find_closing_tag(text, end, &name) {
                        let token = blocks.len();
                        blocks.push(render_code_block(&text[end..closing_start], &attributes));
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

/// Replace reference, references-marker and code tokens with rendered HTML.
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
        if let Some(index) = inner
            .strip_prefix(REF_TOKEN_PREFIX)
            .and_then(|rest| rest.parse::<usize>().ok())
        {
            if let Some(&entry) = prepared.token_numbers.get(index) {
                output.push_str(&render_reference_sup(entry + 1));
            }
        } else if let Some(index) = inner
            .strip_prefix(CODE_TOKEN_PREFIX)
            .and_then(|rest| rest.parse::<usize>().ok())
        {
            if let Some(block) = prepared.code_blocks.get(index) {
                output.push_str(block);
            }
        } else if inner == "REFLIST" {
            output.push_str(&render_references_list(&prepared.ref_entries, ctx));
        } else {
            output.push('\u{0}');
            output.push_str(inner);
            output.push('\u{0}');
        }
        cursor = end + 1;
    }
    output.push_str(&html[cursor..]);
    output
}

fn flush_paragraph(
    paragraph: &mut Vec<String>,
    ctx: &RenderContext<'_>,
    blocks: &mut Vec<String>,
) {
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

fn render_table(lines: &[&str], ctx: &RenderContext<'_>) -> String {
    let mut rows: Vec<Vec<(&'static str, Option<String>, String)>> = Vec::new();
    let mut caption: Option<String> = None;
    let mut table_class: Option<String> = None;
    let mut table_id: Option<String> = None;
    let mut nested_tables: Vec<String> = Vec::new();
    let mut current: Option<usize> = None;
    let mut index = 0;
    while index < lines.len() {
        let stripped = lines[index].trim();
        let position = index;
        index += 1;
        if stripped.starts_with("{|") {
            if position == 0 {
                let (class, id) = table_attributes(stripped.strip_prefix("{|").unwrap_or(""));
                table_class = class;
                table_id = id;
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
                rows[row].push(("td", None, String::new()));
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

    let mut attributes = Vec::new();
    if let Some(class) = table_class {
        attributes.push(format!("class=\"{}\"", escape_html(&class)));
    }
    if let Some(id) = table_id {
        attributes.push(format!("id=\"{}\"", escape_html(&id)));
    }
    let opening = if attributes.is_empty() {
        "<table>".to_string()
    } else {
        format!("<table {}>", attributes.join(" "))
    };
    let mut html = opening;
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
        for (kind, class, text) in row {
            let mut rendered = render_inline(&text, ctx);
            for (nested_index, nested_html) in nested_tables.iter().enumerate() {
                rendered = rendered.replace(&format!("\u{0}TABLE{nested_index}\u{0}"), nested_html);
            }
            let attribute = match class {
                Some(class) => format!(" class=\"{}\"", escape_html(&class)),
                None => String::new(),
            };
            html.push_str(&format!("<{kind}{attribute}>{rendered}</{kind}>"));
        }
        html.push_str("</tr>");
    }
    html.push_str("</table>");
    html
}

fn table_attributes(fragment: &str) -> (Option<String>, Option<String>) {
    (class_attribute(fragment), id_attribute(fragment))
}

fn id_attribute(fragment: &str) -> Option<String> {
    let lower = fragment.to_lowercase();
    let position = lower.find("id")?;
    let rest = fragment[position + 2..].trim_start();
    let rest = rest.strip_prefix('=')?.trim_start();
    let quote = rest.chars().next()?;
    if quote != '"' && quote != '\'' {
        return None;
    }
    let end = rest[1..].find(quote)?;
    Some(rest[1..1 + end].to_string())
}

fn class_attribute(fragment: &str) -> Option<String> {
    let lower = fragment.to_lowercase();
    let position = lower.find("class")?;
    let rest = fragment[position + 5..].trim_start();
    let rest = rest.strip_prefix('=')?.trim_start();
    let quote = rest.chars().next()?;
    if quote != '"' && quote != '\'' {
        return None;
    }
    let end = rest[1..].find(quote)?;
    Some(rest[1..1 + end].to_string())
}

fn split_cell(part: &str, kind: &'static str) -> (&'static str, Option<String>, String) {
    if let Some(position) = part.find('|') {
        let (left, right) = part.split_at(position);
        if left.contains('=') && left.len() < 200 {
            return (kind, class_attribute(left), right[1..].trim().to_string());
        }
    }
    (kind, None, part.trim().to_string())
}

fn render_inline(text: &str, ctx: &RenderContext<'_>) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut output = String::new();
    let mut plain_start = 0;
    let mut index = 0;
    while index < chars.len() {
        if chars[index] == '[' {
            if index + 1 < chars.len() && chars[index + 1] == '[' {
                if let Some((html, end)) = render_internal_link(&chars, index, ctx) {
                    output.push_str(&render_emphasis(&chars[plain_start..index]));
                    output.push_str(&html);
                    index = end;
                    plain_start = index;
                    continue;
                }
            } else if let Some((html, end)) = render_external_link(&chars, index) {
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
        render_wiki_link(
            &raw_target,
            caption_text.as_deref(),
            ctx.link_prefix,
            ctx.images,
            ctx.interwiki,
        ),
        end + 2,
    ))
}

/// Render one wiki link (``[[Target|caption]]``) to HTML.
pub fn render_wiki_link(
    raw_target: &str,
    caption: Option<&str>,
    link_prefix: &str,
    images: &BTreeMap<String, String>,
    interwiki: &BTreeMap<String, String>,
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
                return render_image(url, &filename, caption);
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
    let href = format!("{link_prefix}{}", encode_title(target));
    format!(
        "<a href=\"{}\">{}</a>",
        escape_html(&href),
        render_emphasis(&label.chars().collect::<Vec<_>>())
    )
}

fn render_image(image_url: &str, filename: &str, caption: Option<&str>) -> String {
    let (thumbnail, width, caption_text) = file_parameters(caption);
    let alt = caption_text.clone().unwrap_or_else(|| filename.to_string());
    let width_attribute = match width {
        Some(width) => format!(" width=\"{width}\""),
        None => String::new(),
    };
    let image = format!(
        "<img src=\"{}\" alt=\"{}\"{}>",
        escape_html(image_url),
        escape_html(&alt),
        width_attribute
    );
    if thumbnail {
        let figcaption = match caption_text {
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

fn file_parameters(caption: Option<&str>) -> (bool, Option<String>, Option<String>) {
    let Some(caption) = caption else {
        return (false, None, None);
    };
    let mut thumbnail = false;
    let mut width: Option<String> = None;
    let mut caption_text: Option<String> = None;
    for part in caption.split('|') {
        let value = part.trim();
        if value.is_empty() {
            continue;
        }
        let lowered = value.to_lowercase();
        if lowered == "thumb" || lowered == "thumbnail" {
            thumbnail = true;
        } else if lowered.len() > 2
            && lowered.ends_with("px")
            && lowered[..lowered.len() - 2]
                .chars()
                .all(|c| c.is_ascii_digit())
        {
            width = Some(lowered[..lowered.len() - 2].to_string());
        } else if matches!(
            lowered.as_str(),
            "frame" | "frameless" | "border" | "left" | "right" | "center" | "none" | "upright"
        ) || (lowered.starts_with("upright=")
            && lowered[8..].chars().all(|c| c.is_ascii_digit()))
        {
            continue;
        } else {
            caption_text = Some(value.to_string());
        }
    }
    (thumbnail, width, caption_text)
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

    #[test]
    fn escapes_raw_html_and_renders_markup() {
        assert_eq!(
            render_html("Text", "/wiki/", &BTreeMap::new(), &BTreeMap::new()),
            "<p>Text</p>"
        );
        assert_eq!(
            render_html("<script>alert(1)</script>", "/wiki/", &BTreeMap::new(), &BTreeMap::new()),
            "<p>&lt;script&gt;alert(1)&lt;/script&gt;</p>"
        );
        assert_eq!(
            render_html("== H ==", "/wiki/", &BTreeMap::new(), &BTreeMap::new()),
            "<h2>H</h2>"
        );
    }

    #[test]
    fn renders_links_and_hides_categories() {
        assert_eq!(
            render_html("See [[Foo|the foo]].", "/wiki/", &BTreeMap::new(), &BTreeMap::new()),
            "<p>See <a href=\"/wiki/Foo\">the foo</a>.</p>"
        );
        assert_eq!(
            render_html("Text [[Category:Science]]", "/wiki/", &BTreeMap::new(), &BTreeMap::new()),
            "<p>Text</p>"
        );
        assert_eq!(
            render_html("[[File:Photo.jpg|thumb]]", "/wiki/", &BTreeMap::new(), &BTreeMap::new()),
            "<p><a class=\"file\" href=\"/wiki/File%3APhoto.jpg\">Photo.jpg</a></p>"
        );
    }

    #[test]
    fn renders_mapped_images() {
        let mut images = BTreeMap::new();
        images.insert("Photo.jpg".to_string(), "/api/v1/files/1/".to_string());
        assert_eq!(
            render_html("[[File:Photo.jpg]]", "/wiki/", &images, &BTreeMap::new()),
            "<p><img src=\"/api/v1/files/1/\" alt=\"Photo.jpg\"></p>"
        );
    }

    #[test]
    fn renders_thumbnails_and_widths() {
        let mut images = BTreeMap::new();
        images.insert("Photo.jpg".to_string(), "/api/v1/files/1/".to_string());
        assert_eq!(
            render_html("[[File:Photo.jpg|thumb|200px|A caption]]", "/wiki/", &images, &BTreeMap::new()),
            "<p><figure><img src=\"/api/v1/files/1/\" alt=\"A caption\" width=\"200\"><figcaption>A caption</figcaption></figure></p>"
        );
        assert_eq!(
            render_html("[[File:Photo.jpg|200px]]", "/wiki/", &images, &BTreeMap::new()),
            "<p><img src=\"/api/v1/files/1/\" alt=\"Photo.jpg\" width=\"200\"></p>"
        );
    }

    #[test]
    fn renders_interwiki_links_and_falls_back() {
        let mut interwiki = BTreeMap::new();
        interwiki.insert(
            "w".to_string(),
            "https://en.wikipedia.org/wiki/$1".to_string(),
        );
        assert_eq!(
            render_html(
                "[[w:Main Page|Wikipedia]]",
                "/wiki/",
                &BTreeMap::new(),
                &interwiki
            ),
            "<p><a class=\"external\" rel=\"nofollow\" href=\"https://en.wikipedia.org/wiki/Main_Page\">Wikipedia</a></p>"
        );
        assert_eq!(
            render_html("[[w:Main Page]]", "/wiki/", &BTreeMap::new(), &interwiki),
            "<p><a class=\"external\" rel=\"nofollow\" href=\"https://en.wikipedia.org/wiki/Main_Page\">w:Main Page</a></p>"
        );
        assert_eq!(
            render_html(
                "[[W:Foo]]",
                "/wiki/",
                &BTreeMap::new(),
                &interwiki
            ),
            "<p><a class=\"external\" rel=\"nofollow\" href=\"https://en.wikipedia.org/wiki/Foo\">W:Foo</a></p>"
        );
        assert_eq!(
            render_html("[[unknown:Foo]]", "/wiki/", &BTreeMap::new(), &interwiki),
            "<p><a href=\"/wiki/unknown%3AFoo\">unknown:Foo</a></p>"
        );
    }

    #[test]
    fn renders_nested_lists_and_tables() {
        assert_eq!(
            render_html("* one\n** one.a\n* two", "/wiki/", &BTreeMap::new(), &BTreeMap::new()),
            "<ul><li>one<ul><li>one.a</li></ul></li><li>two</li></ul>"
        );
        assert_eq!(
            render_html(
                "{|\n|-\n! A !! B\n|-\n| 1 || 2\n|}",
                "/wiki/",
                &BTreeMap::new(),
                &BTreeMap::new()
            ),
            "<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>"
        );
    }
}
