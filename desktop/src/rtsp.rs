use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::time::Duration;

pub enum ProbeOutcome {
    Ok(String),
    AuthFailed,
    Unreachable,
    NoStream,
}

fn md5_hex(s: &str) -> String {
    format!("{:x}", md5::compute(s.as_bytes()))
}

fn url_escape(s: &str) -> String {
    let mut out = String::new();
    for b in s.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                out.push(b as char)
            }
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

pub fn rtsp_url(host: &str, user: &str, pass: &str, path: &str) -> String {
    format!(
        "rtsp://{}:{}@{}:554{}",
        url_escape(user),
        url_escape(pass),
        host,
        path
    )
}

pub fn build_stream_url(host: &str, user: &str, pass: &str, path: &str) -> String {
    let windows_drive = path.as_bytes().get(1) == Some(&b':');
    if path.starts_with("rtsp://") || path.starts_with("http://") || windows_drive {
        return path.to_string();
    }
    rtsp_url(host, user, pass, path)
}

fn base64_encode(data: &[u8]) -> String {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::new();
    for chunk in data.chunks(3) {
        let b0 = chunk[0] as u32;
        let b1 = *chunk.get(1).unwrap_or(&0) as u32;
        let b2 = *chunk.get(2).unwrap_or(&0) as u32;
        let n = (b0 << 16) | (b1 << 8) | b2;
        out.push(TABLE[((n >> 18) & 63) as usize] as char);
        out.push(TABLE[((n >> 12) & 63) as usize] as char);
        out.push(if chunk.len() > 1 {
            TABLE[((n >> 6) & 63) as usize] as char
        } else {
            '='
        });
        out.push(if chunk.len() > 2 {
            TABLE[(n & 63) as usize] as char
        } else {
            '='
        });
    }
    out
}

struct Challenge {
    digest: bool,
    realm: String,
    nonce: String,
    qop: Option<String>,
}

fn parse_kv(rest: &str, key: &str) -> Option<String> {
    for part in rest.split(',') {
        let part = part.trim();
        let mut it = part.splitn(2, '=');
        let k = it.next()?.trim().to_lowercase();
        if k == key {
            return Some(it.next()?.trim().trim_matches('"').to_string());
        }
    }
    None
}

fn parse_challenge(headers: &str) -> Option<Challenge> {
    for line in headers.lines() {
        let lower = line.to_lowercase();
        if !lower.starts_with("www-authenticate:") {
            continue;
        }
        let value = line["www-authenticate:".len()..].trim();
        let digest = value.to_lowercase().starts_with("digest");
        let rest = value
            .split_once(' ')
            .map(|(_, r)| r.trim())
            .unwrap_or(value);
        return Some(Challenge {
            digest,
            realm: parse_kv(rest, "realm").unwrap_or_default(),
            nonce: parse_kv(rest, "nonce").unwrap_or_default(),
            qop: parse_kv(rest, "qop"),
        });
    }
    None
}

fn auth_header(user: &str, pass: &str, ch: &Challenge, method: &str, uri: &str) -> String {
    if ch.digest {
        let ha1 = md5_hex(&format!("{user}:{}:{}", ch.realm, pass));
        let ha2 = md5_hex(&format!("{method}:{uri}"));
        let cnonce = md5_hex(&format!(
            "{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.subsec_nanos())
                .unwrap_or(0)
        ));
        let response = if ch.qop.is_some() {
            md5_hex(&format!("{ha1}:{}:00000001:{cnonce}:auth:{ha2}", ch.nonce))
        } else {
            md5_hex(&format!("{ha1}:{}:{}", ch.nonce, ha2))
        };
        let mut h = format!(
            "Digest username=\"{user}\", realm=\"{}\", nonce=\"{}\", uri=\"{uri}\", response=\"{response}\"",
            ch.realm, ch.nonce
        );
        if ch.qop.is_some() {
            h.push_str(&format!(
                ", qop=auth, nc=00000001, cnonce=\"{cnonce}\", algorithm=MD5"
            ));
        }
        h
    } else {
        format!(
            "Basic {}",
            base64_encode(format!("{user}:{pass}").as_bytes())
        )
    }
}

fn rtsp_send(stream: &mut TcpStream, req: &str) -> Result<(u16, String), String> {
    stream
        .write_all(req.as_bytes())
        .map_err(|e| format!("gửi: {e}"))?;
    let mut buf: Vec<u8> = vec![];
    let mut chunk = [0u8; 1024];
    loop {
        let n = stream.read(&mut chunk).map_err(|e| format!("đọc: {e}"))?;
        if n == 0 {
            break;
        }
        buf.extend_from_slice(&chunk[..n]);
        if buf.windows(4).any(|w| w == b"\r\n\r\n") || buf.len() > 16 * 1024 {
            break;
        }
    }
    let text = String::from_utf8_lossy(&buf).to_string();
    let status = text
        .lines()
        .next()
        .and_then(|line| line.split_whitespace().nth(1))
        .and_then(|c| c.parse::<u16>().ok())
        .ok_or_else(|| "phản hồi RTSP không hợp lệ".to_string())?;
    Ok((status, text))
}

fn describe_exchange(
    host: &str,
    path: &str,
    user: &str,
    pass: &str,
) -> Result<(u16, String), String> {
    let addr: SocketAddr = format!("{host}:554")
        .parse()
        .map_err(|_| format!("IP không hợp lệ: {host}"))?;
    let mut stream = TcpStream::connect_timeout(&addr, Duration::from_secs(2))
        .map_err(|e| format!("kết nối: {e}"))?;
    let _ = stream.set_read_timeout(Some(Duration::from_secs(3)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(3)));
    let uri = format!("rtsp://{host}:554{path}");
    let (code, headers) = rtsp_send(
        &mut stream,
        &format!("DESCRIBE {uri} RTSP/1.0\r\nCSeq: 1\r\nAccept: application/sdp\r\n\r\n"),
    )?;
    if code != 401 {
        return Ok((code, headers));
    }
    let Some(ch) = parse_challenge(&headers) else {
        return Ok((code, headers));
    };
    let auth = auth_header(user, pass, &ch, "DESCRIBE", &uri);
    rtsp_send(&mut stream, &format!("DESCRIBE {uri} RTSP/1.0\r\nCSeq: 2\r\nAccept: application/sdp\r\nAuthorization: {auth}\r\n\r\n"))
}

pub fn check_path(host: &str, path: &str, user: &str, pass: &str) -> bool {
    matches!(probe_path(host, path, user, pass), ProbeOutcome::Ok(_))
}

pub fn probe_path(host: &str, path: &str, user: &str, pass: &str) -> ProbeOutcome {
    match describe_exchange(host, path, user, pass) {
        Ok((200, _)) => ProbeOutcome::Ok(path.into()),
        Ok((401, _)) => ProbeOutcome::AuthFailed,
        Ok(_) => ProbeOutcome::NoStream,
        Err(_) => ProbeOutcome::Unreachable,
    }
}

pub fn probe_camera(host: &str, user: &str, pass: &str) -> ProbeOutcome {
    let paths: Vec<String> = [
        "/Streaming/Channels/101",
        "/cam/realmonitor?channel=1&subtype=0",
        "/stream1",
        "/h264/ch1/main/av_stream",
        "/live/ch00_0",
        "/",
    ]
    .iter()
    .map(|s| s.to_string())
    .collect();

    for path in &paths {
        let (code, _) = match describe_exchange(host, path, user, pass) {
            Ok(r) => r,
            Err(_) => return ProbeOutcome::Unreachable,
        };
        match code {
            200 => return ProbeOutcome::Ok(path.clone()),
            401 => return ProbeOutcome::AuthFailed,
            _ => continue,
        }
    }
    ProbeOutcome::NoStream
}
