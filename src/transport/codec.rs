use std::io::{self, ErrorKind};
use tokio::io::{AsyncBufRead, AsyncBufReadExt, AsyncReadExt};

const MAX_HEADER: usize = 16 * 1024;

#[derive(Debug)]
pub struct Frame {
    pub bytes: Vec<u8>,
    body_start: usize,
    length_range: std::ops::Range<usize>,
}

impl Frame {
    pub fn body(&self) -> &[u8] {
        &self.bytes[self.body_start..]
    }

    pub fn replace_body(&mut self, body: Vec<u8>) {
        let length = body.len().to_string();
        self.bytes.truncate(self.body_start);
        self.bytes.splice(self.length_range.clone(), length.bytes());
        // A different digit count shifts the body and changes the next splice range.
        self.length_range.end = self.length_range.start + length.len();
        self.body_start = self.bytes.len();
        self.bytes.extend_from_slice(&body);
    }
}

fn invalid(reason: &'static str) -> io::Error {
    io::Error::new(ErrorKind::InvalidData, reason)
}

// Keep the complete wire representation, including extra headers and JSON whitespace.
pub async fn read_frame(reader: &mut (impl AsyncBufRead + Unpin)) -> io::Result<Option<Frame>> {
    let mut bytes = Vec::new();
    let mut length = None;
    loop {
        let start = bytes.len();
        let count = reader
            .take((MAX_HEADER + 1 - start) as u64)
            .read_until(b'\n', &mut bytes)
            .await?;
        if count == 0 && start == 0 {
            return Ok(None);
        }
        if bytes.len() > MAX_HEADER {
            return Err(invalid("LSP header too long"));
        }
        let line = bytes[start..]
            .strip_suffix(b"\r\n")
            .ok_or_else(|| invalid("incomplete LSP header"))?;
        if line.is_empty() {
            break;
        }
        let (name, value) = std::str::from_utf8(line)
            .ok()
            .and_then(|s| s.split_once(':'))
            .ok_or_else(|| invalid("invalid LSP header"))?;
        if name.eq_ignore_ascii_case("Content-Length") {
            if length.is_some() {
                return Err(invalid("duplicate Content-Length"));
            }
            let offset = start + line.len() - value.trim_start().len();
            let digits = value.trim();
            length = Some((
                digits
                    .parse::<u64>()
                    .map_err(|_| invalid("invalid Content-Length"))?,
                offset..offset + digits.len(),
            ));
        }
    }

    let (length, length_range) = length.ok_or_else(|| invalid("missing Content-Length"))?;
    let body_start = bytes.len();
    // Grow with the actual input instead of preallocating a peer-supplied length.
    let count = reader.take(length).read_to_end(&mut bytes).await?;
    if count as u64 != length {
        return Err(io::Error::new(
            ErrorKind::UnexpectedEof,
            "incomplete LSP body",
        ));
    }
    Ok(Some(Frame {
        bytes,
        body_start,
        length_range,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::BufReader;

    #[tokio::test]
    async fn fragmented_headers_and_utf8_are_forwarded_verbatim() {
        let first = "Content-Type: application/vscode-jsonrpc; charset=utf-8\r\ncontent-length: 8\r\n\r\n\"中文\"";
        let second = "Content-Length: 2\r\n\r\n{}";
        let wire = format!("{first}{second}");
        for capacity in [1, 5, 8192] {
            let mut reader = BufReader::with_capacity(capacity, wire.as_bytes());
            let frame = read_frame(&mut reader).await.unwrap().unwrap();
            assert_eq!(frame.body(), "\"中文\"".as_bytes());
            assert_eq!(frame.bytes, first.as_bytes());
            assert_eq!(
                read_frame(&mut reader).await.unwrap().unwrap().bytes,
                second.as_bytes()
            );
            assert!(read_frame(&mut reader).await.unwrap().is_none());
        }
    }

    #[tokio::test]
    async fn rejects_invalid_or_truncated_frames() {
        for input in [
            "Content-Length: 4\r\n\r\n{}",
            "Content-Length: 2\r\n",
            "Content-Length: 2\r\nContent-Length: 2\r\n\r\n{}",
            "Content-Length: -1\r\n\r\n",
            "Other: 1\r\n\r\n",
            &"x".repeat(MAX_HEADER + 1),
        ] {
            assert!(read_frame(&mut input.as_bytes()).await.is_err());
        }
    }
}
