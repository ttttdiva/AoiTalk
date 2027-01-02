//! Exact loopback HTTP readiness probes.
//!
//! A probe is a single `GET http://127.0.0.1:<port><route>` without proxies
//! and without following redirects: a login redirect or another listener
//! cannot satisfy readiness. Only status 200 counts.

use std::io::{self, Read, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::time::Duration;

use serde_json::Value;

/// Per-operation socket timeout (Python `timeout=1.5`).
pub const PROBE_TIMEOUT: Duration = Duration::from_millis(1500);
/// Body bytes read for a "meaningful" HTML probe.
pub const MEANINGFUL_BYTES: usize = 64 * 1024;
const MAX_JSON_BYTES: usize = 1024 * 1024;
const MAX_HEADER_BYTES: usize = 64 * 1024;

/// A received response (body possibly truncated at the requested limit).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Response {
    pub status: u16,
    pub body: Vec<u8>,
}

fn find(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    haystack.windows(needle.len()).position(|w| w == needle)
}

enum Framing {
    Length(usize),
    Chunked,
    UntilClose,
}

/// Decode a chunked body. Returns the decoded bytes and whether the
/// terminating chunk was seen; truncated input yields the decoded prefix.
fn dechunk(raw: &[u8]) -> (Vec<u8>, bool) {
    let mut out = Vec::new();
    let mut rest = raw;
    loop {
        let Some(line_end) = find(rest, b"\r\n") else {
            return (out, false);
        };
        let size_text = String::from_utf8_lossy(&rest[..line_end]);
        let size_text = size_text.split(';').next().unwrap_or("").trim();
        let Ok(size) = usize::from_str_radix(size_text, 16) else {
            return (out, false);
        };
        rest = &rest[line_end + 2..];
        if size == 0 {
            return (out, true);
        }
        let take = size.min(rest.len());
        out.extend_from_slice(&rest[..take]);
        if rest.len() < size + 2 {
            return (out, false);
        }
        rest = &rest[size + 2..];
    }
}

/// GET `route` on `127.0.0.1:port`, reading at most `limit` body bytes.
pub fn get(port: u16, route: &str, limit: usize) -> io::Result<Response> {
    let addr = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    let mut stream = TcpStream::connect_timeout(&addr, PROBE_TIMEOUT)?;
    stream.set_read_timeout(Some(PROBE_TIMEOUT))?;
    stream.set_write_timeout(Some(PROBE_TIMEOUT))?;
    let request = format!(
        "GET {route} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUser-Agent: aoitalk-supervisor\r\n\
         Accept: */*\r\nAccept-Encoding: identity\r\nConnection: close\r\n\r\n"
    );
    stream.write_all(request.as_bytes())?;

    let mut raw = Vec::new();
    let mut chunk = [0u8; 16 * 1024];
    let mut head: Option<(u16, Framing, usize)> = None;
    loop {
        if let Some((status, framing, start)) = &head {
            let body = &raw[*start..];
            let done = match framing {
                Framing::Length(length) => body.len() >= *length || body.len() >= limit,
                Framing::Chunked => {
                    let (decoded, complete) = dechunk(body);
                    complete || decoded.len() >= limit
                }
                Framing::UntilClose => body.len() >= limit,
            };
            if done {
                return Ok(finish(*status, framing, &raw[*start..], limit));
            }
        }
        let read = stream.read(&mut chunk)?;
        if read == 0 {
            return match head {
                Some((status, framing, start)) => {
                    if let Framing::Length(length) = framing
                        && raw.len() - start < length.min(limit)
                    {
                        return Err(io::ErrorKind::UnexpectedEof.into());
                    }
                    Ok(finish(status, &framing, &raw[start..], limit))
                }
                None => Err(io::ErrorKind::UnexpectedEof.into()),
            };
        }
        raw.extend_from_slice(&chunk[..read]);
        if head.is_none() {
            if let Some(end) = find(&raw, b"\r\n\r\n") {
                head = Some(parse_head(&raw[..end])?);
                if let Some((_, _, start)) = &mut head {
                    *start = end + 4;
                }
            } else if raw.len() > MAX_HEADER_BYTES {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "header too large",
                ));
            }
        }
    }
}

fn finish(status: u16, framing: &Framing, body: &[u8], limit: usize) -> Response {
    let mut body = match framing {
        Framing::Chunked => dechunk(body).0,
        Framing::Length(length) => body[..body.len().min(*length)].to_vec(),
        Framing::UntilClose => body.to_vec(),
    };
    body.truncate(limit);
    Response { status, body }
}

fn parse_head(head: &[u8]) -> io::Result<(u16, Framing, usize)> {
    let text = String::from_utf8_lossy(head);
    let mut lines = text.split("\r\n");
    let status_line = lines.next().unwrap_or("");
    let mut parts = status_line.split_whitespace();
    let invalid = || io::Error::new(io::ErrorKind::InvalidData, "invalid status line");
    if !parts.next().is_some_and(|v| v.starts_with("HTTP/1.")) {
        return Err(invalid());
    }
    let status: u16 = parts
        .next()
        .and_then(|s| s.parse().ok())
        .ok_or_else(invalid)?;
    let mut framing = Framing::UntilClose;
    for line in lines {
        let Some((name, value)) = line.split_once(':') else {
            continue;
        };
        let value = value.trim();
        if name.trim().eq_ignore_ascii_case("transfer-encoding")
            && value.to_ascii_lowercase().contains("chunked")
        {
            framing = Framing::Chunked;
        } else if name.trim().eq_ignore_ascii_case("content-length")
            && !matches!(framing, Framing::Chunked)
        {
            framing = Framing::Length(value.parse().map_err(|_| invalid())?);
        }
    }
    Ok((status, framing, 0))
}

/// 200 with a JSON body accepted by `check`.
pub fn probe_json(port: u16, route: &str, check: impl Fn(&Value) -> bool) -> bool {
    match get(port, route, MAX_JSON_BYTES) {
        Ok(response) if response.status == 200 => serde_json::from_slice::<Value>(&response.body)
            .map(|value| check(&value))
            .unwrap_or(false),
        _ => false,
    }
}

/// 200 regardless of the body.
pub fn probe_ok(port: u16, route: &str) -> bool {
    matches!(get(port, route, 0), Ok(response) if response.status == 200)
}

/// 200 with a non-blank body within the first 64 KiB.
pub fn probe_meaningful(port: u16, route: &str) -> bool {
    match get(port, route, MEANINGFUL_BYTES) {
        Ok(response) if response.status == 200 => {
            response.body.iter().any(|b| !b.is_ascii_whitespace())
        }
        _ => false,
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use serde_json::json;
    use std::net::TcpListener;
    use std::thread::JoinHandle;

    /// One-shot HTTP server answering with a fixed raw response.
    pub(crate) fn serve(response: Vec<u8>) -> (u16, JoinHandle<String>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let handle = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut request = Vec::new();
            let mut buf = [0u8; 1024];
            while find(&request, b"\r\n\r\n").is_none() {
                let n = stream.read(&mut buf).unwrap();
                if n == 0 {
                    break;
                }
                request.extend_from_slice(&buf[..n]);
            }
            let _ = stream.write_all(&response);
            String::from_utf8_lossy(&request).into_owned()
        });
        (port, handle)
    }

    fn response(status: &str, headers: &str, body: &str) -> Vec<u8> {
        format!("HTTP/1.1 {status}\r\n{headers}Connection: close\r\n\r\n{body}").into_bytes()
    }

    #[test]
    fn json_probe_with_content_length() {
        let body = r#"{"status":"ok","boot_id":"b1"}"#;
        let (port, server) = serve(response(
            "200 OK",
            &format!("Content-Length: {}\r\n", body.len()),
            body,
        ));
        assert!(probe_json(port, "/api/health", |d| d["status"] == "ok"));
        let request = server.join().unwrap();
        assert!(request.starts_with("GET /api/health HTTP/1.1\r\n"));
        assert!(request.contains(&format!("Host: 127.0.0.1:{port}")));
    }

    #[test]
    fn chunked_json_is_decoded() {
        let (port, server) = serve(response(
            "200 OK",
            "Transfer-Encoding: chunked\r\n",
            "7\r\n{\"ready\r\n6\r\n\":true\r\n1\r\n}\r\n0\r\n\r\n",
        ));
        assert!(probe_json(port, "/h", |d| d == &json!({"ready": true})));
        server.join().unwrap();
    }

    #[test]
    fn redirect_and_errors_never_satisfy_readiness() {
        let (port, server) = serve(response(
            "302 Found",
            "Location: /at/login\r\nContent-Length: 0\r\n",
            "",
        ));
        assert!(!probe_ok(port, "/healthz"));
        server.join().unwrap();
        let (port, server) = serve(response("500 Internal", "Content-Length: 2\r\n", "{}"));
        assert!(!probe_json(port, "/h", |_| true));
        server.join().unwrap();
        let (port, server) = serve(response("200 OK", "Content-Length: 8\r\n", "not json"));
        assert!(!probe_json(port, "/h", |_| true));
        server.join().unwrap();
        let closed = TcpListener::bind("127.0.0.1:0")
            .unwrap()
            .local_addr()
            .unwrap()
            .port();
        assert!(!probe_ok(closed, "/healthz"));
    }

    #[test]
    fn meaningful_requires_non_blank_body() {
        let (port, server) = serve(response("200 OK", "", "  \r\n  "));
        assert!(!probe_meaningful(port, "/at/login"));
        server.join().unwrap();
        let (port, server) = serve(response("200 OK", "", "<html>login</html>"));
        assert!(probe_meaningful(port, "/at/login"));
        server.join().unwrap();
    }

    #[test]
    fn dechunk_handles_truncation() {
        assert_eq!(dechunk(b"3\r\nabc\r\n0\r\n\r\n"), (b"abc".to_vec(), true));
        assert_eq!(dechunk(b"5\r\nab"), (b"ab".to_vec(), false));
        assert_eq!(dechunk(b"zz\r\n"), (Vec::new(), false));
    }
}
