//! The Djanki search service: a search-v1 index with HTTP endpoints.
//!
//! Environment:
//! - `DJANKI_SEARCH_BIND` (default `127.0.0.1:8788`)
//! - `DJANKI_INTERNAL_TOKEN` (empty disables all routes)
//!
//! The Django outbox sink pushes current documents; a full rebuild resets the index
//! and re-pushes. The index persists through an append-only event log
//! (`DJANKI_SEARCH_INDEX_PATH`) and is replayed on startup.

use std::env;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, RwLock};
use std::thread;
use std::time::Duration;

use djanki_search::index::{Document, Index};
use djanki_search::json::{self, Json};
use djanki_search::store::EventLog;

const MAX_BODY_BYTES: usize = 2_000_000;
const MAX_HEADER_BYTES: usize = 64 * 1024;
const MAX_RESULTS: usize = 100;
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
        bind: env::var("DJANKI_SEARCH_BIND").unwrap_or_else(|_| "127.0.0.1:8788".into()),
    };
    let listener = match TcpListener::bind(&config.bind) {
        Ok(listener) => listener,
        Err(error) => {
            eprintln!("cannot bind {}: {error}", config.bind);
            std::process::exit(1);
        }
    };
    eprintln!(
        "djanki-search listening on {} (internal token: {})",
        config.bind,
        if config.token.is_empty() {
            "disabled"
        } else {
            "configured"
        }
    );
    let log = Arc::new(EventLog::from_env());
    let index = Arc::new(RwLock::new(log.load()));
    for stream in listener.incoming() {
        match stream {
            Ok(stream) => {
                let Some(guard) = ConnectionGuard::acquire() else {
                    reject_overloaded(stream);
                    continue;
                };
                let config = config.clone();
                let index = Arc::clone(&index);
                let log = Arc::clone(&log);
                thread::spawn(move || {
                    let _guard = guard;
                    if let Err(error) = handle(stream, &config, &index, &log) {
                        eprintln!("request failed: {error}");
                    }
                });
            }
            Err(error) => eprintln!("accept failed: {error}"),
        }
    }
}

fn handle(
    stream: TcpStream,
    config: &Config,
    index: &Arc<RwLock<Index>>,
    log: &Arc<EventLog>,
) -> std::io::Result<()> {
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
    let method = parts.next().unwrap_or("").to_string();
    let target = parts.next().unwrap_or("").to_string();
    let (path, query) = match target.split_once('?') {
        Some((path, query)) => (path.to_string(), query.to_string()),
        None => (target, String::new()),
    };

    let mut content_length = 0usize;
    let mut token = String::new();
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
        if line.is_empty() {
            break;
        }
        if let Some((name, value)) = line.split_once(':') {
            if name.trim().eq_ignore_ascii_case("content-length") {
                content_length = value.trim().parse().unwrap_or(0);
            } else if name.trim().eq_ignore_ascii_case("x-djanki-internal-token") {
                token = value.trim().to_string();
            }
        }
    }
    if content_length > MAX_BODY_BYTES {
        return respond(
            &mut writer,
            "413 Payload Too Large",
            "application/json",
            "{\"error\":{\"code\":\"payload_too_large\",\"message\":\"Body too large\",\"details\":{}}}",
            None,
        );
    }
    let mut body = vec![0u8; content_length];
    if content_length > 0 {
        reader.read_exact(&mut body)?;
    }

    match (method.as_str(), path.as_str()) {
        ("GET", "/healthz") | ("GET", "/readyz") => {
            return respond(&mut writer, "200 OK", "text/plain", "ok\n", None);
        }
        _ => {}
    }
    if config.token.is_empty() {
        return respond(
            &mut writer,
            "404 Not Found",
            "text/plain",
            "not found\n",
            None,
        );
    }
    if !tokens_equal(&token, &config.token) {
        return respond(
            &mut writer,
            "403 Forbidden",
            "application/json",
            "{\"error\":{\"code\":\"permission_denied\",\"message\":\"A valid internal token is required\",\"details\":{}}}",
            None,
        );
    }

    match (method.as_str(), path.as_str()) {
        ("POST", "/internal/v1/index") => handle_index(&mut writer, index, log, &body),
        ("DELETE", path) if path.starts_with("/internal/v1/index/") => {
            let page_id = path.trim_start_matches("/internal/v1/index/");
            match page_id.parse::<u64>() {
                Ok(page_id) => {
                    index.write().expect("index lock").remove(page_id);
                    log.append_remove(page_id);
                    respond(&mut writer, "200 OK", "application/json", "{\"ok\":true}", None)
                }
                Err(_) => respond_json_error(&mut writer, "400 Bad Request", "validation_error", "invalid page id"),
            }
        }
        ("POST", "/internal/v1/index/reset") => {
            index.write().expect("index lock").reset();
            log.append_reset();
            respond(&mut writer, "200 OK", "application/json", "{\"ok\":true}", None)
        }
        ("GET", "/internal/v1/search") => handle_search(&mut writer, index, &query),
        (_, "/internal/v1/search") | (_, "/internal/v1/index") => respond(
            &mut writer,
            "405 Method Not Allowed",
            "application/json",
            "{\"error\":{\"code\":\"method_not_allowed\",\"message\":\"Method not allowed\",\"details\":{}}}",
            None,
        ),
        _ => respond(&mut writer, "404 Not Found", "text/plain", "not found\n", None),
    }
}

fn handle_index(
    writer: &mut TcpStream,
    index: &Arc<RwLock<Index>>,
    log: &Arc<EventLog>,
    body: &[u8],
) -> std::io::Result<()> {
    let Ok(text) = std::str::from_utf8(body) else {
        return respond_json_error(
            writer,
            "400 Bad Request",
            "validation_error",
            "body must be UTF-8",
        );
    };
    let value = match json::parse(text) {
        Ok(value) => value,
        Err(error) => {
            let message = format!("Invalid JSON: {error}");
            return respond_json_error(writer, "400 Bad Request", "validation_error", &message);
        }
    };
    let Some(title) = value.get("title").and_then(Json::as_str) else {
        return respond_json_error(
            writer,
            "400 Bad Request",
            "validation_error",
            "title is required",
        );
    };
    let Some(document_text) = value.get("text").and_then(Json::as_str) else {
        return respond_json_error(
            writer,
            "400 Bad Request",
            "validation_error",
            "text is required",
        );
    };
    let properties = match value.get("properties") {
        Some(Json::String(text)) => text.clone(),
        Some(other) => json::compact(other),
        None => "{}".to_string(),
    };
    let page_id = value.get("page_id").and_then(|value| match value {
        Json::Number(number) => Some(*number as u64),
        _ => None,
    });
    let revision_id = value.get("revision_id").and_then(|value| match value {
        Json::Number(number) => Some(*number as u64),
        _ => None,
    });
    let namespace = value
        .get("namespace")
        .and_then(|value| match value {
            Json::Number(number) => Some(*number as u64),
            _ => None,
        })
        .unwrap_or(0);
    let mut index = index.write().expect("index lock");
    let document = match page_id {
        Some(page_id) => Document {
            page_id,
            revision_id: revision_id.unwrap_or(page_id),
            namespace,
            title: title.to_string(),
            text: document_text.to_string(),
            properties,
        },
        None => {
            let properties = properties.clone();
            let page_id = index.index_anonymous(
                title.to_string(),
                document_text.to_string(),
                properties.clone(),
            );
            Document {
                page_id,
                revision_id: page_id * 100,
                namespace,
                title: title.to_string(),
                text: document_text.to_string(),
                properties,
            }
        }
    };
    let page_id = document.page_id;
    index.upsert(document.clone());
    log.append_upsert(&document);
    let body = format!("{{\"ok\":true,\"page_id\":{page_id}}}");
    respond(writer, "200 OK", "application/json", &body, None)
}

fn handle_search(
    writer: &mut TcpStream,
    index: &Arc<RwLock<Index>>,
    query: &str,
) -> std::io::Result<()> {
    let parameters = parse_query(query);
    let Some(raw_query) = parameters.get("q") else {
        return respond_json_error(
            writer,
            "400 Bad Request",
            "validation_error",
            "q is required",
        );
    };
    let limit = parameters
        .get("limit")
        .and_then(|value| value.parse::<usize>().ok())
        .unwrap_or(20)
        .clamp(1, MAX_RESULTS);
    let offset = parameters
        .get("offset")
        .and_then(|value| value.parse::<usize>().ok())
        .unwrap_or(0);
    // Additive namespace filter: `namespace=0,10`; absence searches all,
    // an empty value matches nothing (database filter semantics).
    let namespaces: Option<Vec<u64>> = parameters.get("namespace").map(|value| {
        value
            .split(',')
            .filter_map(|token| token.trim().parse::<u64>().ok())
            .collect()
    });
    let hits = index
        .read()
        .expect("index lock")
        .search(raw_query, limit, offset, namespaces.as_deref());
    let results: Vec<String> = hits
        .iter()
        .map(|hit| {
            format!(
                "{{\"page_id\":{},\"revision_id\":{},\"namespace\":{},\"title\":\"{}\",\"snippet\":\"{}\"}}",
                hit.page_id,
                hit.revision_id,
                hit.namespace,
                json::escape(&hit.title),
                json::escape(&hit.snippet)
            )
        })
        .collect();
    let body = format!("{{\"results\":[{}]}}", results.join(","));
    respond(
        writer,
        "200 OK",
        "application/json",
        &body,
        Some("search/1"),
    )
}

fn parse_query(query: &str) -> std::collections::BTreeMap<String, String> {
    let mut parameters = std::collections::BTreeMap::new();
    for pair in query.split('&') {
        if pair.is_empty() {
            continue;
        }
        let (key, value) = pair.split_once('=').unwrap_or((pair, ""));
        parameters.insert(percent_decode(key), percent_decode(value));
    }
    parameters
}

fn percent_decode(input: &str) -> String {
    let bytes = input.as_bytes();
    let mut output = Vec::with_capacity(bytes.len());
    let mut index = 0;
    while index < bytes.len() {
        match bytes[index] {
            b'+' => {
                output.push(b' ');
                index += 1;
            }
            b'%' if index + 2 < bytes.len() => {
                let high = (bytes[index + 1] as char).to_digit(16);
                let low = (bytes[index + 2] as char).to_digit(16);
                match (high, low) {
                    (Some(high), Some(low)) => {
                        output.push((high * 16 + low) as u8);
                        index += 3;
                    }
                    _ => {
                        output.push(bytes[index]);
                        index += 1;
                    }
                }
            }
            byte => {
                output.push(byte);
                index += 1;
            }
        }
    }
    String::from_utf8_lossy(&output).to_string()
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
