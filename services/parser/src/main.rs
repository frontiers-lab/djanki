//! The Djanki parser service: `POST /internal/v1/parse` implementing parse-v1.
//!
//! Configuration comes from the environment:
//! - `DJANKI_PARSER_BIND` (default `127.0.0.1:8787`)
//! - `DJANKI_INTERNAL_TOKEN` (empty disables `/internal/v1/parse`, matching Django)
//! - `DJANKI_CATEGORY_NAMESPACE` / `DJANKI_FILE_NAMESPACE` (default Category/File)
//!
//! The service has no dependencies and speaks plain HTTP/1.1 with `Connection:
//! close`, so it builds and runs anywhere a Rust toolchain exists.

use std::collections::{BTreeMap, BTreeSet};
use std::env;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::thread;
use std::time::Duration;

use djanki_parser::json;
use djanki_parser::markdown::{
    parse_markdown, render_markdown_with_options, MarkdownRenderOptions, ParsedMarkdown,
};
use djanki_parser::parser::{parse, ParsedWikitext};
use djanki_parser::render::{render_html_with_maps, ThumbnailMap};

const MAX_BODY_BYTES: usize = 1_000_000;
const MAX_HEADER_BYTES: usize = 64 * 1024;
const MAX_CONNECTIONS: usize = 256;

static ACTIVE_CONNECTIONS: AtomicUsize = AtomicUsize::new(0);

struct ConnectionGuard;

impl ConnectionGuard {
    fn acquire() -> Option<Self> {
        if ACTIVE_CONNECTIONS.fetch_add(1, Ordering::SeqCst) >= MAX_CONNECTIONS {
            ACTIVE_CONNECTIONS.fetch_sub(1, Ordering::SeqCst);
            return None;
        }
        Some(Self)
    }
}

impl Drop for ConnectionGuard {
    fn drop(&mut self) {
        ACTIVE_CONNECTIONS.fetch_sub(1, Ordering::SeqCst);
    }
}

fn reject_overloaded(mut stream: TcpStream) {
    let _ = respond(
        &mut stream,
        "503 Service Unavailable",
        "text/plain",
        "server busy\n",
        None,
    );
}

#[derive(Clone)]
struct Config {
    token: String,
    bind: String,
}

fn main() {
    let config = Config {
        token: env::var("DJANKI_INTERNAL_TOKEN").unwrap_or_default(),
        bind: env::var("DJANKI_PARSER_BIND").unwrap_or_else(|_| "127.0.0.1:8787".into()),
    };
    let listener = match TcpListener::bind(&config.bind) {
        Ok(listener) => listener,
        Err(error) => {
            eprintln!("cannot bind {}: {error}", config.bind);
            std::process::exit(1);
        }
    };
    eprintln!(
        "djanki-parser listening on {} (internal token: {})",
        config.bind,
        if config.token.is_empty() {
            "disabled"
        } else {
            "configured"
        }
    );
    for stream in listener.incoming() {
        match stream {
            Ok(stream) => {
                let Some(guard) = ConnectionGuard::acquire() else {
                    reject_overloaded(stream);
                    continue;
                };
                let config = config.clone();
                thread::spawn(move || {
                    let _guard = guard;
                    if let Err(error) = handle(stream, &config) {
                        eprintln!("request failed: {error}");
                    }
                });
            }
            Err(error) => eprintln!("accept failed: {error}"),
        }
    }
}

fn handle(stream: TcpStream, config: &Config) -> std::io::Result<()> {
    stream.set_read_timeout(Some(Duration::from_secs(10)))?;
    stream.set_write_timeout(Some(Duration::from_secs(10)))?;
    let mut writer = stream.try_clone()?;
    let mut reader = BufReader::new(stream);

    let mut header_bytes = 0usize;
    let request_line = match read_line_bounded(&mut reader, MAX_HEADER_BYTES, &mut header_bytes) {
        Ok(Some(line)) => line,
        Ok(None) => return Ok(()),
        Err(error) if error.kind() == std::io::ErrorKind::InvalidData => {
            return respond(
                &mut writer,
                "431 Request Header Fields Too Large",
                "text/plain",
                "headers too large\n",
                None,
            );
        }
        Err(error) => return Err(error),
    };
    let mut parts = request_line.split_whitespace();
    let method = parts.next().unwrap_or("");
    let path = parts.next().unwrap_or("").split('?').next().unwrap_or("");

    let mut content_length = 0usize;
    let mut token = String::new();
    let mut header_bytes = 0usize;
    loop {
        let line = match read_line_bounded(&mut reader, MAX_HEADER_BYTES, &mut header_bytes) {
            Ok(Some(line)) => line,
            Ok(None) => break,
            Err(error) if error.kind() == std::io::ErrorKind::InvalidData => {
                return respond(
                    &mut writer,
                    "431 Request Header Fields Too Large",
                    "text/plain",
                    "headers too large\n",
                    None,
                );
            }
            Err(error) => return Err(error),
        };
        let line = line.trim_end();
        if line.is_empty() {
            break;
        }
        if let Some((name, value)) = line.split_once(':') {
            let name = name.trim();
            let value = value.trim();
            if name.eq_ignore_ascii_case("content-length") {
                content_length = value.parse().unwrap_or(0);
            } else if name.eq_ignore_ascii_case("x-djanki-internal-token") {
                token = value.to_string();
            }
        }
    }

    if content_length > MAX_BODY_BYTES {
        return respond(
            &mut writer,
            "413 Payload Too Large",
            "application/json",
            "{\"error\":{\"code\":\"payload_too_large\",\"message\":\"Body exceeds 1000000 bytes\",\"details\":{}}}",
            None,
        );
    }
    let mut body = vec![0u8; content_length];
    if content_length > 0 {
        reader.read_exact(&mut body)?;
    }

    match (method, path) {
        ("GET", "/healthz") | ("GET", "/readyz") => {
            respond(&mut writer, "200 OK", "text/plain", "ok\n", None)
        }
        ("POST", "/internal/v1/parse") => handle_parse(&mut writer, config, &token, &body),
        ("POST", "/internal/v1/parse-markdown") => {
            handle_parse_markdown(&mut writer, config, &token, &body)
        }
        ("POST", "/internal/v1/render") => handle_render(&mut writer, config, &token, &body),
        ("POST", "/internal/v1/render-markdown") => {
            handle_render_markdown(&mut writer, config, &token, &body)
        }
        (_, "/internal/v1/parse") => respond(
            &mut writer,
            "405 Method Not Allowed",
            "application/json",
            "{\"error\":{\"code\":\"method_not_allowed\",\"message\":\"Use POST\",\"details\":{}}}",
            None,
        ),
        _ => respond(
            &mut writer,
            "404 Not Found",
            "text/plain",
            "not found\n",
            None,
        ),
    }
}

fn handle_parse(
    writer: &mut TcpStream,
    config: &Config,
    token: &str,
    body: &[u8],
) -> std::io::Result<()> {
    if config.token.is_empty() {
        return respond(writer, "404 Not Found", "text/plain", "not found\n", None);
    }
    if !tokens_equal(token, &config.token) {
        return respond(
            writer,
            "403 Forbidden",
            "application/json",
            "{\"error\":{\"code\":\"permission_denied\",\"message\":\"A valid internal token is required\",\"details\":{}}}",
            None,
        );
    }
    let Ok(text) = std::str::from_utf8(body) else {
        return respond(
            writer,
            "400 Bad Request",
            "application/json",
            "{\"error\":{\"code\":\"validation_error\",\"message\":\"Request body must be UTF-8 JSON\",\"details\":{}}}",
            None,
        );
    };
    let value = match json::parse(text) {
        Ok(value) => value,
        Err(error) => {
            let message = format!("Invalid JSON: {error}");
            return respond_json_error(writer, "400 Bad Request", "validation_error", &message);
        }
    };
    let Some(wikitext) = value.get("wikitext").and_then(|value| value.as_str()) else {
        return respond_json_error(
            writer,
            "400 Bad Request",
            "validation_error",
            "wikitext is required",
        );
    };
    if wikitext.chars().count() > MAX_BODY_BYTES {
        return respond_json_error(
            writer,
            "400 Bad Request",
            "validation_error",
            "wikitext exceeds 1000000 characters",
        );
    }
    let facts = parse(wikitext);
    respond(
        writer,
        "200 OK",
        "application/json",
        &facts_json(&facts),
        Some("wikitext-parser/1"),
    )
}

fn handle_parse_markdown(
    writer: &mut TcpStream,
    config: &Config,
    token: &str,
    body: &[u8],
) -> std::io::Result<()> {
    if config.token.is_empty() {
        return respond(writer, "404 Not Found", "text/plain", "not found\n", None);
    }
    if !tokens_equal(token, &config.token) {
        return respond(
            writer,
            "403 Forbidden",
            "application/json",
            "{\"error\":{\"code\":\"permission_denied\",\"message\":\"A valid internal token is required\",\"details\":{}}}",
            None,
        );
    }
    let Ok(text) = std::str::from_utf8(body) else {
        return respond(
            writer,
            "400 Bad Request",
            "application/json",
            "{\"error\":{\"code\":\"validation_error\",\"message\":\"Request body must be UTF-8 JSON\",\"details\":{}}}",
            None,
        );
    };
    let value = match json::parse(text) {
        Ok(value) => value,
        Err(error) => {
            let message = format!("Invalid JSON: {error}");
            return respond_json_error(writer, "400 Bad Request", "validation_error", &message);
        }
    };
    let Some(markdown) = value.get("markdown").and_then(|value| value.as_str()) else {
        return respond_json_error(
            writer,
            "400 Bad Request",
            "validation_error",
            "markdown is required",
        );
    };
    if markdown.chars().count() > MAX_BODY_BYTES {
        return respond_json_error(
            writer,
            "400 Bad Request",
            "validation_error",
            "markdown exceeds 1000000 characters",
        );
    }
    let facts = parse_markdown(markdown);
    respond(
        writer,
        "200 OK",
        "application/json",
        &markdown_facts_json(&facts),
        Some("markdown-parser/1"),
    )
}

fn read_line_bounded<R: BufRead>(
    reader: &mut R,
    max_total: usize,
    used: &mut usize,
) -> std::io::Result<Option<String>> {
    let mut bytes: Vec<u8> = Vec::new();
    loop {
        if *used >= max_total || bytes.len() >= 8192 {
            return Err(std::io::Error::new(
                std::io::ErrorKind::InvalidData,
                "header line too large",
            ));
        }
        let mut byte = [0u8; 1];
        if reader.read(&mut byte)? == 0 {
            if bytes.is_empty() {
                return Ok(None);
            }
            break;
        }
        *used += 1;
        if byte[0] == b'\n' {
            break;
        }
        bytes.push(byte[0]);
    }
    Ok(Some(
        String::from_utf8_lossy(&bytes)
            .trim_end_matches('\r')
            .to_string(),
    ))
}

fn handle_render(
    writer: &mut TcpStream,
    config: &Config,
    token: &str,
    body: &[u8],
) -> std::io::Result<()> {
    if config.token.is_empty() {
        return respond(writer, "404 Not Found", "text/plain", "not found\n", None);
    }
    if !tokens_equal(token, &config.token) {
        return respond(
            writer,
            "403 Forbidden",
            "application/json",
            "{\"error\":{\"code\":\"permission_denied\",\"message\":\"A valid internal token is required\",\"details\":{}}}",
            None,
        );
    }
    let Ok(text) = std::str::from_utf8(body) else {
        return respond(
            writer,
            "400 Bad Request",
            "application/json",
            "{\"error\":{\"code\":\"validation_error\",\"message\":\"Request body must be UTF-8 JSON\",\"details\":{}}}",
            None,
        );
    };
    let value = match json::parse(text) {
        Ok(value) => value,
        Err(error) => {
            let message = format!("Invalid JSON: {error}");
            return respond_json_error(writer, "400 Bad Request", "validation_error", &message);
        }
    };
    let Some(wikitext) = value.get("wikitext").and_then(|value| value.as_str()) else {
        return respond_json_error(
            writer,
            "400 Bad Request",
            "validation_error",
            "wikitext is required",
        );
    };
    let link_prefix = value
        .get("link_prefix")
        .and_then(|value| value.as_str())
        .unwrap_or("/wiki/");
    let images = string_map(&value, "images");
    let interwiki = interwiki_map(&value);
    let existing_titles = existing_titles(&value);
    let thumbnails = thumbnail_map(&value);
    let media = string_map(&value, "media");
    let html = render_html_with_maps(
        wikitext,
        link_prefix,
        &images,
        &interwiki,
        existing_titles.as_ref(),
        Some(&thumbnails),
        Some(&media),
    );
    let response = format!("{{\"html\":\"{}\"}}", json::escape(&html));
    respond(
        writer,
        "200 OK",
        "application/json",
        &response,
        Some("wikitext-renderer/1"),
    )
}

fn handle_render_markdown(
    writer: &mut TcpStream,
    config: &Config,
    token: &str,
    body: &[u8],
) -> std::io::Result<()> {
    if config.token.is_empty() {
        return respond(writer, "404 Not Found", "text/plain", "not found\n", None);
    }
    if !tokens_equal(token, &config.token) {
        return respond(
            writer,
            "403 Forbidden",
            "application/json",
            "{\"error\":{\"code\":\"permission_denied\",\"message\":\"A valid internal token is required\",\"details\":{}}}",
            None,
        );
    }
    let Ok(text) = std::str::from_utf8(body) else {
        return respond(
            writer,
            "400 Bad Request",
            "application/json",
            "{\"error\":{\"code\":\"validation_error\",\"message\":\"Request body must be UTF-8 JSON\",\"details\":{}}}",
            None,
        );
    };
    let value = match json::parse(text) {
        Ok(value) => value,
        Err(error) => {
            let message = format!("Invalid JSON: {error}");
            return respond_json_error(writer, "400 Bad Request", "validation_error", &message);
        }
    };
    let Some(markdown) = value.get("markdown").and_then(|value| value.as_str()) else {
        return respond_json_error(
            writer,
            "400 Bad Request",
            "validation_error",
            "markdown is required",
        );
    };
    let link_prefix = value
        .get("link_prefix")
        .and_then(|value| value.as_str())
        .unwrap_or("/wiki/");
    let images = string_map(&value, "images");
    let interwiki = interwiki_map(&value);
    let existing_titles = existing_titles(&value);
    let thumbnails = thumbnail_map(&value);
    let media = string_map(&value, "media");
    let html = render_markdown_with_options(
        markdown,
        &MarkdownRenderOptions {
            link_prefix,
            images: &images,
            interwiki: &interwiki,
            existing_titles: existing_titles.as_ref(),
            thumbnails: Some(&thumbnails),
            media: Some(&media),
        },
    );
    let response = format!("{{\"html\":\"{}\"}}", json::escape(&html));
    respond(
        writer,
        "200 OK",
        "application/json",
        &response,
        Some("markdown-renderer/1"),
    )
}

/// Read an optional string-to-string object field (`images`, `media`).
fn string_map(value: &json::Json, field: &str) -> BTreeMap<String, String> {
    let mut map = BTreeMap::new();
    if let Some(json::Json::Object(entries)) = value.get(field) {
        for (name, entry) in entries {
            if let Some(entry) = entry.as_str() {
                map.insert(name.clone(), entry.to_string());
            }
        }
    }
    map
}

/// Read the optional `interwiki` object, case-folding prefixes.
fn interwiki_map(value: &json::Json) -> BTreeMap<String, String> {
    string_map(value, "interwiki")
        .into_iter()
        .map(|(prefix, template)| (prefix.to_lowercase(), template))
        .collect()
}

/// Read the optional `existing_titles` array; absence disables red links.
fn existing_titles(value: &json::Json) -> Option<BTreeSet<String>> {
    match value.get("existing_titles") {
        Some(json::Json::Array(entries)) => Some(
            entries
                .iter()
                .filter_map(|entry| entry.as_str().map(str::to_string))
                .collect(),
        ),
        _ => None,
    }
}

/// Read the optional `thumbnails` object of per-file width-to-URL maps.
fn thumbnail_map(value: &json::Json) -> ThumbnailMap {
    let mut thumbnails = ThumbnailMap::new();
    if let Some(json::Json::Object(files)) = value.get("thumbnails") {
        for (filename, entry) in files {
            if let json::Json::Object(widths) = entry {
                let urls = widths
                    .iter()
                    .filter_map(|(width, url)| {
                        url.as_str().map(|url| (width.clone(), url.to_string()))
                    })
                    .collect();
                thumbnails.insert(filename.clone(), urls);
            }
        }
    }
    thumbnails
}

fn tokens_equal(left: &str, right: &str) -> bool {
    if left.len() != right.len() {
        return false;
    }
    let mut difference = 0u8;
    for (a, b) in left.bytes().zip(right.bytes()) {
        difference |= a ^ b;
    }
    difference == 0
}

fn respond_json_error(
    writer: &mut TcpStream,
    status: &str,
    code: &str,
    message: &str,
) -> std::io::Result<()> {
    let body = format!(
        "{{\"error\":{{\"code\":\"{}\",\"message\":\"{}\",\"details\":{{}}}}}}",
        json::escape(code),
        json::escape(message)
    );
    respond(writer, status, "application/json", &body, None)
}

fn respond(
    writer: &mut TcpStream,
    status: &str,
    content_type: &str,
    body: &str,
    contract: Option<&str>,
) -> std::io::Result<()> {
    let mut headers = format!(
        "HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\nContent-Length: {}\r\nConnection: close\r\n",
        body.len()
    );
    if let Some(contract) = contract {
        headers.push_str(&format!("X-Djanki-Contract: {contract}\r\n"));
    }
    headers.push_str("\r\n");
    writer.write_all(headers.as_bytes())?;
    writer.write_all(body.as_bytes())?;
    writer.flush()
}

fn facts_json(facts: &ParsedWikitext) -> String {
    let mut out = String::from("{\"redirect_target\":");
    match &facts.redirect_target {
        Some(target) => {
            out.push('"');
            out.push_str(&json::escape(target));
            out.push('"');
        }
        None => out.push_str("null"),
    }
    push_string_array(&mut out, "link_targets", &facts.link_targets);
    push_string_array(&mut out, "template_targets", &facts.template_targets);
    push_string_array(&mut out, "sections", &facts.sections);
    push_string_array(&mut out, "categories", &facts.categories);
    push_string_array(&mut out, "images", &facts.images);
    push_string_array(&mut out, "external_links", &facts.external_links);
    out.push('}');
    out
}

fn markdown_facts_json(facts: &ParsedMarkdown) -> String {
    let mut out = String::from("{\"link_targets\":[");
    push_values(&mut out, &facts.link_targets);
    out.push_str("],\"template_targets\":[");
    push_values(&mut out, &facts.template_targets);
    out.push_str("],\"external_links\":[");
    push_values(&mut out, &facts.external_links);
    out.push_str("],\"images\":[");
    push_values(&mut out, &facts.images);
    out.push_str("]}");
    out
}

fn push_string_array(out: &mut String, name: &str, values: &[String]) {
    out.push_str(",\"");
    out.push_str(name);
    out.push_str("\":[");
    push_values(out, values);
    out.push(']');
}

fn push_values(out: &mut String, values: &[String]) {
    for (index, value) in values.iter().enumerate() {
        if index > 0 {
            out.push(',');
        }
        out.push('"');
        out.push_str(&json::escape(value));
        out.push('"');
    }
}
