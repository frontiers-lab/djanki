//! Native Markdown rendering (markdown-v1): CommonMark with raw HTML escaped,
//! wiki links, and CJK-safe emphasis. Behavior is pinned by
//! `apps/parser/contracts/markdown-v1.json`.

use std::collections::{BTreeMap, BTreeSet, HashSet};

use pulldown_cmark::{Alignment, Event, Options, Parser, Tag, TagEnd};

use crate::parser::{is_absolute_http, link_targets, namespace_link_targets, template_targets};
use crate::render::{escape_html, render_wiki_link_with_maps, MediaMap, ThumbnailMap};

/// Structured facts extracted from one Markdown document (markdown-parser/1).
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct ParsedMarkdown {
    pub link_targets: Vec<String>,
    pub template_targets: Vec<String>,
    pub external_links: Vec<String>,
    pub images: Vec<String>,
}

/// Extract wiki links, transclusions and absolute external links from Markdown.
pub fn parse_markdown(text: &str) -> ParsedMarkdown {
    let chars: Vec<char> = text.chars().collect();
    let mut external_links: Vec<String> = Vec::new();
    let mut seen: HashSet<String> = HashSet::new();
    for event in Parser::new_ext(text, Options::empty()) {
        if let Event::Start(Tag::Link { dest_url, .. }) = event {
            let url = dest_url.as_ref();
            if is_absolute_http(url) {
                let owned = url.to_string();
                if seen.insert(owned.clone()) {
                    external_links.push(owned);
                }
            }
        }
    }
    let file = std::env::var("DJANKI_FILE_NAMESPACE").unwrap_or_else(|_| "File".into());
    ParsedMarkdown {
        link_targets: dedupe(link_targets(&chars)),
        template_targets: dedupe(template_targets(&chars)),
        external_links,
        images: namespace_link_targets(&chars, &[&file, "image"]),
    }
}

fn dedupe(values: Vec<String>) -> Vec<String> {
    let mut seen: HashSet<String> = HashSet::new();
    let mut result: Vec<String> = Vec::new();
    for value in values {
        if seen.insert(value.clone()) {
            result.push(value);
        }
    }
    result
}

/// Caller-supplied rendering hints for one Markdown document.
///
/// The maps mean the same as in the wikitext renderer (render-v1):
/// `interwiki` resolves `[[prefix:Target]]` to an external link,
/// `existing_titles` (when present, even empty) marks links to missing pages
/// with `class="new"`, `thumbnails` selects an exact-width thumbnail URL and
/// `media` selects audio/video markup by MIME type.
pub struct MarkdownRenderOptions<'a> {
    /// Browser route prefix for internal links.
    pub link_prefix: &'a str,
    /// File-name to download-URL map for mapped files.
    pub images: &'a BTreeMap<String, String>,
    /// Case-folded prefix to absolute URL template for interwiki links.
    pub interwiki: &'a BTreeMap<String, String>,
    /// Renderer title keys that resolve to an existing page, if known.
    pub existing_titles: Option<&'a BTreeSet<String>>,
    /// Per-file thumbnail URLs indexed by rendered width.
    pub thumbnails: Option<&'a ThumbnailMap>,
    /// Per-file MIME types selecting audio/video markup.
    pub media: Option<&'a MediaMap>,
}

/// Render one Markdown document to escaped HTML.
pub fn render_markdown(text: &str, link_prefix: &str, images: &BTreeMap<String, String>) -> String {
    let interwiki = BTreeMap::new();
    render_markdown_with_options(
        text,
        &MarkdownRenderOptions {
            link_prefix,
            images,
            interwiki: &interwiki,
            existing_titles: None,
            thumbnails: None,
            media: None,
        },
    )
}

/// Render one Markdown document with interwiki/red-link/thumbnail/media hints.
///
/// GFM tables render like the Python reference renderer: `thead`/`tbody` with
/// `text-align` styles only where the delimiter row declares an alignment.
pub fn render_markdown_with_options(text: &str, options: &MarkdownRenderOptions<'_>) -> String {
    render_events(text, options)
}

fn render_text(text: &str, options: &MarkdownRenderOptions<'_>) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut output = String::new();
    let mut literal = String::new();
    let mut index = 0;
    while index < chars.len() {
        if chars[index] == '[' && index + 1 < chars.len() && chars[index + 1] == '[' {
            if let Some(end) = find_sequence(&chars, index + 2, "]]") {
                let inner = &chars[index + 2..end];
                let pipe = inner.iter().position(|&c| c == '|');
                let (target_part, caption) = match pipe {
                    Some(position) => (&inner[..position], Some(&inner[position + 1..])),
                    None => (inner, None),
                };
                let valid = !target_part.is_empty()
                    && !target_part
                        .iter()
                        .any(|&c| c == '[' || c == ']' || c == '|')
                    && caption
                        .map(|caption| !caption.iter().any(|&c| c == '[' || c == ']'))
                        .unwrap_or(true);
                if valid {
                    output.push_str(&escape_html(&literal));
                    literal.clear();
                    let raw_target: String = target_part.iter().collect();
                    let caption_text = caption.map(|caption| caption.iter().collect::<String>());
                    output.push_str(&render_wiki_link_with_maps(
                        &raw_target,
                        caption_text.as_deref(),
                        options.link_prefix,
                        options.images,
                        options.interwiki,
                        options.existing_titles,
                        options.thumbnails,
                        options.media,
                    ));
                    index = end + 2;
                    continue;
                }
            }
        }
        let strong = index + 1 < chars.len() && chars[index] == '*' && chars[index + 1] == '*';
        let emphasis = chars[index] == '*' && !strong;
        if strong || emphasis {
            let marker_len = if strong { 2 } else { 1 };
            let closing = if strong { "**" } else { "*" };
            if let Some(end) = find_sequence(&chars, index + marker_len, closing) {
                let inner: String = chars[index + marker_len..end].iter().collect();
                if contains_cjk(&inner) {
                    output.push_str(&escape_html(&literal));
                    literal.clear();
                    let tag = if strong { "strong" } else { "em" };
                    let inner_html = render_text(&inner, options);
                    output.push_str(&format!("<{tag}>{inner_html}</{tag}>"));
                    index = end + marker_len;
                    continue;
                }
            }
        }
        literal.push(chars[index]);
        index += 1;
    }
    output.push_str(&escape_html(&literal));
    output
}

fn contains_cjk(text: &str) -> bool {
    text.chars().any(|c| {
        matches!(c as u32,
            0x3000..=0x303F | 0x3400..=0x4DBF | 0x4E00..=0x9FFF | 0xFF00..=0xFFEF)
    })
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

fn is_safe_url(url: &str) -> bool {
    let trimmed = url.trim();
    if trimmed.is_empty() || trimmed.chars().any(char::is_control) {
        return false;
    }
    let lowered = trimmed.to_ascii_lowercase();
    if lowered.starts_with("http://")
        || lowered.starts_with("https://")
        || lowered.starts_with("mailto:")
        || lowered.starts_with('/')
        || lowered.starts_with('#')
    {
        return true;
    }
    // Relative URLs are allowed only when no scheme prefix precedes '/', '?' or '#'.
    let prefix = trimmed.split(['/', '?', '#']).next().unwrap_or("");
    !prefix.contains(':')
}

fn render_events(text: &str, options: &MarkdownRenderOptions<'_>) -> String {
    let mut output = String::new();
    let mut in_code_block = false;
    let mut in_image: usize = 0;
    let mut link_stack: Vec<bool> = Vec::new();
    let mut image_stack: Vec<bool> = Vec::new();
    // GFM table state: column alignments, whether the head row is open,
    // whether `tbody` was emitted and the current cell index.
    let mut table_alignments: Vec<Alignment> = Vec::new();
    let mut in_table_head = false;
    let mut table_body_open = false;
    let mut table_cell_index = 0usize;
    let mut events = Parser::new_ext(text, Options::ENABLE_TABLES).peekable();
    while let Some(event) = events.next() {
        if let Event::Text(text) = event {
            if in_code_block || in_image > 0 {
                output.push_str(&escape_html(&text));
                continue;
            }
            let mut combined = text.to_string();
            while let Some(Event::Text(next)) = events.peek() {
                combined.push_str(next);
                events.next();
            }
            output.push_str(&render_text(&combined, options));
            continue;
        }
        match event {
            Event::Start(tag) => match tag {
                Tag::Paragraph => output.push_str("<p>"),
                Tag::Heading { level, .. } => output.push_str(&format!("<{level}>")),
                Tag::BlockQuote(_) => output.push_str("<blockquote>\n"),
                Tag::HtmlBlock => output.push_str("<p>"),
                Tag::CodeBlock(_) => {
                    in_code_block = true;
                    output.push_str("<pre><code>");
                }
                Tag::List(Some(_)) => output.push_str("<ol>\n"),
                Tag::List(None) => output.push_str("<ul>\n"),
                Tag::Item => output.push_str("<li>"),
                Tag::Emphasis if in_image == 0 => output.push_str("<em>"),
                Tag::Strong if in_image == 0 => output.push_str("<strong>"),
                Tag::Link { dest_url, .. } => {
                    let emit = in_image == 0 && is_safe_url(&dest_url);
                    link_stack.push(emit);
                    if emit {
                        output.push_str(&format!("<a href=\"{}\">", escape_html(&dest_url)));
                    }
                }
                Tag::Image { dest_url, .. } => {
                    let emit = in_image == 0 && is_safe_url(&dest_url);
                    image_stack.push(emit);
                    in_image += 1;
                    if emit {
                        output.push_str(&format!(
                            "<img src=\"{}\" alt=\"",
                            escape_html(&dest_url)
                        ));
                    }
                }
                Tag::Table(alignments) => {
                    table_alignments = alignments;
                    in_table_head = false;
                    table_body_open = false;
                    output.push_str("<table>\n");
                }
                Tag::TableHead => {
                    in_table_head = true;
                    table_cell_index = 0;
                    output.push_str("<thead>\n<tr>\n");
                }
                Tag::TableRow => {
                    if !table_body_open {
                        table_body_open = true;
                        output.push_str("<tbody>\n");
                    }
                    table_cell_index = 0;
                    output.push_str("<tr>\n");
                }
                Tag::TableCell => {
                    let tag = if in_table_head { "th" } else { "td" };
                    let style = match table_alignments.get(table_cell_index) {
                        Some(Alignment::Left) => " style=\"text-align:left\"",
                        Some(Alignment::Center) => " style=\"text-align:center\"",
                        Some(Alignment::Right) => " style=\"text-align:right\"",
                        _ => "",
                    };
                    table_cell_index += 1;
                    output.push_str(&format!("<{tag}{style}>"));
                }
                _ => {}
            },
            Event::End(tag) => match tag {
                TagEnd::Paragraph => output.push_str("</p>\n"),
                TagEnd::Heading(level) => output.push_str(&format!("</{level}>\n")),
                TagEnd::BlockQuote(_) => output.push_str("</blockquote>\n"),
                TagEnd::HtmlBlock => output.push_str("</p>\n"),
                TagEnd::CodeBlock => {
                    in_code_block = false;
                    output.push_str("</code></pre>\n");
                }
                TagEnd::List(true) => output.push_str("</ol>\n"),
                TagEnd::List(false) => output.push_str("</ul>\n"),
                TagEnd::Item => output.push_str("</li>\n"),
                TagEnd::Emphasis if in_image == 0 => output.push_str("</em>"),
                TagEnd::Strong if in_image == 0 => output.push_str("</strong>"),
                TagEnd::Link => {
                    if link_stack.pop().unwrap_or(false) {
                        output.push_str("</a>");
                    }
                }
                TagEnd::Image => {
                    in_image = in_image.saturating_sub(1);
                    if image_stack.pop().unwrap_or(false) {
                        output.push_str("\">");
                    }
                }
                TagEnd::TableHead => {
                    in_table_head = false;
                    output.push_str("</tr>\n</thead>\n");
                }
                TagEnd::TableRow => output.push_str("</tr>\n"),
                TagEnd::TableCell => {
                    output.push_str(if in_table_head { "</th>\n" } else { "</td>\n" });
                }
                TagEnd::Table => {
                    if table_body_open {
                        output.push_str("</tbody>\n");
                        table_body_open = false;
                    }
                    table_alignments.clear();
                    output.push_str("</table>\n");
                }
                _ => {}
            },
            Event::Code(code) => {
                if in_image > 0 {
                    output.push_str(&escape_html(&code));
                } else {
                    output.push_str(&format!("<code>{}</code>", escape_html(&code)));
                }
            }
            Event::Html(html) | Event::InlineHtml(html) => output.push_str(&escape_html(&html)),
            Event::SoftBreak => output.push('\n'),
            Event::HardBreak => {
                if in_image > 0 {
                    // A raw <br> would land inside alt="..."; keep alt text-only.
                    output.push(' ');
                } else {
                    output.push_str("<br>\n");
                }
            }
            Event::Rule => output.push_str("<hr>\n"),
            _ => {}
        }
    }
    output
}

#[cfg(test)]
mod tests {
    use super::*;

    fn images() -> BTreeMap<String, String> {
        BTreeMap::new()
    }

    #[test]
    fn renders_cjk_emphasis_without_spaces() {
        assert_eq!(
            render_markdown("这是**粗体**文字", "/wiki/", &images()),
            "<p>这是<strong>粗体</strong>文字</p>\n"
        );
        assert_eq!(
            render_markdown("**中文**，后面", "/wiki/", &images()),
            "<p><strong>中文</strong>，后面</p>\n"
        );
    }

    #[test]
    fn escapes_raw_html_and_renders_blocks() {
        assert_eq!(
            render_markdown("<script>x</script>", "/wiki/", &images()),
            "<p>&lt;script&gt;x&lt;/script&gt;</p>\n"
        );
        assert_eq!(
            render_markdown("# Title\n\n- a\n- b", "/wiki/", &images()),
            "<h1>Title</h1>\n<ul>\n<li>a</li>\n<li>b</li>\n</ul>\n"
        );
    }

    #[test]
    fn renders_wiki_links() {
        assert_eq!(
            render_markdown("[[Foo|bar]]", "/wiki/", &images()),
            "<p><a href=\"/wiki/Foo\">bar</a></p>\n"
        );
    }

    #[test]
    fn refuses_unsafe_urls_and_keeps_alt_text_plain() {
        assert_eq!(
            render_markdown("[x](javascript:alert(1))", "/wiki/", &images()),
            "<p>x</p>\n"
        );
        assert_eq!(
            render_markdown("![a](data:text/html,x)", "/wiki/", &images()),
            "<p>a</p>\n"
        );
        assert!(render_markdown("[x](https://example.com)", "/wiki/", &images())
            .contains("<a href=\"https://example.com\">x</a>"));
        let alt = render_markdown("![a `b` *c*](https://example.com/i.png)", "/wiki/", &images());
        assert!(alt.contains("alt=\"a b c\""));
        assert!(!alt.contains("<code>"));
        assert!(!alt.contains("<em>"));
    }

    #[test]
    fn renders_gfm_tables_with_alignment_and_wiki_links() {
        assert_eq!(
            render_markdown("| A | B |\n|:--|--:|\n| 1 | [[Foo]] |", "/wiki/", &images()),
            "<table>\n<thead>\n<tr>\n<th style=\"text-align:left\">A</th>\n<th style=\"text-align:right\">B</th>\n</tr>\n</thead>\n<tbody>\n<tr>\n<td style=\"text-align:left\">1</td>\n<td style=\"text-align:right\"><a href=\"/wiki/Foo\">Foo</a></td>\n</tr>\n</tbody>\n</table>\n"
        );
        assert_eq!(
            render_markdown("| A |\n|---|\n| 1 |", "/wiki/", &images()),
            "<table>\n<thead>\n<tr>\n<th>A</th>\n</tr>\n</thead>\n<tbody>\n<tr>\n<td>1</td>\n</tr>\n</tbody>\n</table>\n"
        );
    }

    #[test]
    fn honours_existing_titles_interwiki_thumbnails_and_media() {
        let images = BTreeMap::from([
            ("P.jpg".to_string(), "/f/1".to_string()),
            ("S.mp3".to_string(), "/f/2".to_string()),
        ]);
        let interwiki = BTreeMap::from([(
            "w".to_string(),
            "https://en.wikipedia.org/wiki/$1".to_string(),
        )]);
        let existing = BTreeSet::new();
        let thumbnails = ThumbnailMap::from([(
            "P.jpg".to_string(),
            BTreeMap::from([("200".to_string(), "/t/200".to_string())]),
        )]);
        let media = MediaMap::from([("S.mp3".to_string(), "audio/mpeg".to_string())]);
        let html = render_markdown_with_options(
            "[[Missing]] [[w:Foo|W]] [[File:P.jpg|200px]] [[File:S.mp3]]",
            &MarkdownRenderOptions {
                link_prefix: "/wiki/",
                images: &images,
                interwiki: &interwiki,
                existing_titles: Some(&existing),
                thumbnails: Some(&thumbnails),
                media: Some(&media),
            },
        );
        assert_eq!(
            html,
            "<p><a class=\"new\" href=\"/wiki/Missing\">Missing</a> <a class=\"external\" rel=\"nofollow\" href=\"https://en.wikipedia.org/wiki/Foo\">W</a> <img src=\"/t/200\" alt=\"P.jpg\" width=\"200\"> <audio controls src=\"/f/2\">S.mp3</audio></p>\n"
        );
    }

    #[test]
    fn image_alt_never_emits_raw_tags_on_hard_break() {
        let html = render_markdown("![a  \nb](https://example.com/i.png)", "/wiki/", &images());
        assert!(html.contains("alt=\"a b\""));
        assert!(!html.contains("<br>"));
    }
}
