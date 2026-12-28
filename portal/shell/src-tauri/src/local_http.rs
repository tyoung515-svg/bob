//! A small HTTP/1.1 client for talking to model servers on this PC's loopback address
//! (Ollama, LM Studio, llama-server, llama-swap). Loopback only: it refuses any other host,
//! so nothing here can be pointed at the network.

use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::time::Duration;

#[derive(Debug)]
pub struct Response {
    pub status: u16,
    pub body: Vec<u8>,
}

impl Response {
    pub fn json(&self) -> Option<serde_json::Value> {
        serde_json::from_slice(&self.body).ok()
    }
}

/// "http://127.0.0.1:11434" or "http://localhost:1234/v1" -> (port, path prefix).
pub fn loopback_base(url: &str) -> Result<(u16, String), String> {
    let rest = url.strip_prefix("http://").ok_or_else(|| format!("only http:// on this PC is supported: {url}"))?;
    let (authority, path) = rest.split_once('/').map(|(a, p)| (a, format!("/{p}"))).unwrap_or((rest, String::new()));
    let (host, port) = authority.rsplit_once(':').ok_or_else(|| format!("no port in {url}"))?;
    if !matches!(host, "127.0.0.1" | "localhost" | "[::1]") {
        return Err(format!("not an address on this PC: {host}"));
    }
    let port: u16 = port.parse().map_err(|_| format!("bad port in {url}"))?;
    Ok((port, path.trim_end_matches('/').to_string()))
}

pub fn request(
    base_url: &str,
    method: &str,
    path: &str,
    body: Option<&[u8]>,
    timeout: Duration,
) -> Result<Response, String> {
    let (port, prefix) = loopback_base(base_url)?;
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let mut stream = TcpStream::connect_timeout(&addr, timeout.min(Duration::from_secs(2))).map_err(|e| format!("cannot reach port {port}: {e}"))?;
    stream.set_read_timeout(Some(timeout)).ok();
    stream.set_write_timeout(Some(timeout)).ok();
    let body = body.unwrap_or(&[]);
    let mut head = format!(
        "{method} {prefix}{path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAccept: application/json\r\nConnection: close\r\nContent-Length: {}\r\n",
        body.len()
    );
    if !body.is_empty() {
        head.push_str("Content-Type: application/json\r\n");
    }
    head.push_str("\r\n");
    stream.write_all(head.as_bytes()).map_err(|e| e.to_string())?;
    stream.write_all(body).map_err(|e| e.to_string())?;
    let mut raw = Vec::new();
    stream.take(64 << 20).read_to_end(&mut raw).map_err(|e| format!("port {port}: {e}"))?;
    parse_response(&raw)
}

pub fn get(base_url: &str, path: &str, timeout: Duration) -> Result<Response, String> {
    request(base_url, "GET", path, None, timeout)
}

pub fn parse_response(raw: &[u8]) -> Result<Response, String> {
    let split = raw.windows(4).position(|w| w == b"\r\n\r\n").ok_or("incomplete HTTP response")?;
    let head = String::from_utf8_lossy(&raw[..split]);
    let mut lines = head.split("\r\n");
    let status_line = lines.next().unwrap_or_default();
    let status: u16 = status_line.split_whitespace().nth(1).and_then(|s| s.parse().ok()).ok_or("bad HTTP status line")?;
    let chunked = lines.any(|l| {
        let l = l.to_ascii_lowercase();
        l.starts_with("transfer-encoding:") && l.contains("chunked")
    });
    let rest = &raw[split + 4..];
    let body = if chunked { dechunk(rest)? } else { rest.to_vec() };
    Ok(Response { status, body })
}

fn dechunk(mut data: &[u8]) -> Result<Vec<u8>, String> {
    let mut out = Vec::new();
    loop {
        let eol = data.windows(2).position(|w| w == b"\r\n").ok_or("bad chunked body")?;
        let size_text = String::from_utf8_lossy(&data[..eol]);
        let size = usize::from_str_radix(size_text.split(';').next().unwrap_or("").trim(), 16).map_err(|_| "bad chunk size")?;
        data = &data[eol + 2..];
        if size == 0 {
            return Ok(out);
        }
        if data.len() < size {
            return Err("truncated chunk".into());
        }
        out.extend_from_slice(&data[..size]);
        data = data.get(size + 2..).unwrap_or(&[]);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_loopback_addresses() {
        assert_eq!(loopback_base("http://127.0.0.1:11434").unwrap(), (11434, String::new()));
        assert_eq!(loopback_base("http://localhost:1234/v1/").unwrap(), (1234, "/v1".into()));
        assert!(loopback_base("http://192.168.1.35:11434").is_err());
        assert!(loopback_base("https://127.0.0.1:1").is_err());
        assert!(loopback_base("http://example.com:80").is_err());
    }

    #[test]
    fn plain_and_chunked_bodies() {
        let plain = parse_response(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}").unwrap();
        assert_eq!((plain.status, plain.body.as_slice()), (200, b"{}".as_slice()));
        let chunked = parse_response(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n4\r\n{\"a\"\r\n3\r\n:1}\r\n0\r\n\r\n").unwrap();
        assert_eq!(chunked.json().unwrap()["a"], 1);
        assert!(parse_response(b"garbage").is_err());
    }

    #[test]
    fn talks_to_a_server_on_loopback() {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let server = std::thread::spawn(move || {
            let (mut s, _) = listener.accept().unwrap();
            let mut buf = [0u8; 1024];
            let n = s.read(&mut buf).unwrap();
            let req = String::from_utf8_lossy(&buf[..n]).to_string();
            s.write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 27\r\n\r\n{\"data\":[{\"id\":\"qwen3:4b\"}]}").unwrap();
            req
        });
        let r = get(&format!("http://127.0.0.1:{port}"), "/v1/models", Duration::from_secs(2)).unwrap();
        assert_eq!(r.json().unwrap()["data"][0]["id"], "qwen3:4b");
        assert!(server.join().unwrap().starts_with("GET /v1/models HTTP/1.1\r\n"));
    }
}

/// Sends one request and hands the response to the caller as it arrives (for streamed
/// chat replies). `on_head` gets the status and content type; `on_data` gets each piece of
/// the body (chunked encoding removed) and returns false to stop early.
pub fn stream(
    base_url: &str,
    method: &str,
    path: &str,
    body: &[u8],
    timeout: Duration,
    on_head: &mut dyn FnMut(u16, String),
    on_data: &mut dyn FnMut(&[u8]) -> bool,
) -> Result<(), String> {
    let (port, prefix) = loopback_base(base_url)?;
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let mut stream = TcpStream::connect_timeout(&addr, Duration::from_secs(2)).map_err(|e| format!("cannot reach port {port}: {e}"))?;
    stream.set_read_timeout(Some(timeout)).ok();
    stream.set_write_timeout(Some(Duration::from_secs(30))).ok();
    let mut head = format!(
        "{method} {prefix}{path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAccept: */*\r\nConnection: close\r\nContent-Length: {}\r\n",
        body.len()
    );
    if !body.is_empty() {
        head.push_str("Content-Type: application/json\r\n");
    }
    head.push_str("\r\n");
    stream.write_all(head.as_bytes()).map_err(|e| e.to_string())?;
    stream.write_all(body).map_err(|e| e.to_string())?;
    let mut reader = std::io::BufReader::new(stream);
    let mut buf = Vec::new();
    // Head
    loop {
        let mut line = Vec::new();
        let n = std::io::BufRead::read_until(&mut reader, b'\n', &mut line).map_err(|e| format!("port {port}: {e}"))?;
        if n == 0 {
            return Err(format!("port {port} closed the connection before answering"));
        }
        let done = line == b"\r\n" || line == b"\n";
        buf.extend_from_slice(&line);
        if done {
            break;
        }
        if buf.len() > 64 * 1024 {
            return Err("response head too large".into());
        }
    }
    let head = String::from_utf8_lossy(&buf).to_string();
    let mut lines = head.lines();
    let status: u16 = lines.next().and_then(|l| l.split_whitespace().nth(1)).and_then(|s| s.parse().ok()).ok_or("bad HTTP status line")?;
    let mut chunked = false;
    let mut length: Option<usize> = None;
    let mut ctype = "application/json".to_string();
    for l in lines {
        let Some((k, v)) = l.split_once(':') else { continue };
        let (k, v) = (k.trim().to_ascii_lowercase(), v.trim());
        match k.as_str() {
            "transfer-encoding" => chunked = v.to_ascii_lowercase().contains("chunked"),
            "content-length" => length = v.parse().ok(),
            "content-type" => ctype = v.to_string(),
            _ => {}
        }
    }
    on_head(status, ctype);
    let mut piece = vec![0u8; 16 * 1024];
    if chunked {
        loop {
            let mut size_line = String::new();
            if std::io::BufRead::read_line(&mut reader, &mut size_line).map_err(|e| e.to_string())? == 0 {
                return Ok(());
            }
            let size = usize::from_str_radix(size_line.trim().split(';').next().unwrap_or(""), 16).map_err(|_| "bad chunk size")?;
            if size == 0 {
                return Ok(());
            }
            let mut left = size;
            while left > 0 {
                let n = reader.read(&mut piece[..left.min(16 * 1024)]).map_err(|e| e.to_string())?;
                if n == 0 {
                    return Err("truncated chunk".into());
                }
                if !on_data(&piece[..n]) {
                    return Ok(());
                }
                left -= n;
            }
            let mut crlf = [0u8; 2];
            reader.read_exact(&mut crlf).map_err(|e| e.to_string())?;
        }
    }
    let mut left = length.unwrap_or(usize::MAX);
    while left > 0 {
        let n = reader.read(&mut piece[..left.min(16 * 1024)]).map_err(|e| e.to_string())?;
        if n == 0 {
            break;
        }
        if !on_data(&piece[..n]) {
            break;
        }
        left = left.saturating_sub(n);
    }
    Ok(())
}

#[cfg(test)]
mod stream_tests {
    use super::*;

    fn serve(reply: &'static [u8]) -> u16 {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        std::thread::spawn(move || {
            let (mut s, _) = listener.accept().unwrap();
            let mut buf = [0u8; 4096];
            let _ = s.read(&mut buf);
            s.write_all(reply).unwrap();
        });
        port
    }

    #[test]
    fn streams_chunked_and_plain_bodies() {
        let port = serve(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n6\r\ndata: \r\n3\r\n{}\n\r\n0\r\n\r\n");
        let (mut status, mut ctype, mut got) = (0, String::new(), Vec::new());
        stream(&format!("http://127.0.0.1:{port}"), "POST", "/v1/chat/completions", b"{}", Duration::from_secs(2),
            &mut |s, c| { status = s; ctype = c; }, &mut |d| { got.extend_from_slice(d); true }).unwrap();
        assert_eq!((status, ctype.as_str(), got.as_slice()), (200, "text/event-stream", b"data: {}\n".as_slice()));
        let port = serve(b"HTTP/1.1 404 Not Found\r\nContent-Length: 2\r\n\r\n{}");
        let mut got = Vec::new();
        stream(&format!("http://127.0.0.1:{port}"), "GET", "/x", b"", Duration::from_secs(2), &mut |s, _| assert_eq!(s, 404), &mut |d| { got.extend_from_slice(d); true }).unwrap();
        assert_eq!(got, b"{}");
    }
}
