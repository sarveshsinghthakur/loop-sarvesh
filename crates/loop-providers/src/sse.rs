//! Minimal Server-Sent-Events buffer.
//!
//! Bytes arrive in arbitrary pieces, so text is held until a full line is
//! ready. Only `data:` payloads are returned; comments and blank lines are
//! dropped, as the SSE specification says.

#[derive(Default)]
pub struct SseBuffer {
    pending: String,
}

impl SseBuffer {
    pub fn new() -> Self {
        Self::default()
    }

    /// Add bytes and return every complete event payload now available.
    pub fn push(&mut self, bytes: &[u8]) -> Vec<String> {
        self.pending.push_str(&String::from_utf8_lossy(bytes));
        let mut events = Vec::new();
        while let Some(index) = self.pending.find('\n') {
            let line = self.pending[..index].trim_end_matches('\r').to_string();
            self.pending.drain(..=index);
            if let Some(data) = payload(&line) {
                events.push(data);
            }
        }
        events
    }

    /// Return the last payload when the stream ends without a newline.
    pub fn finish(&mut self) -> Vec<String> {
        let rest = self.pending.trim_end_matches('\r').to_string();
        self.pending.clear();
        payload(&rest).into_iter().collect()
    }
}

fn payload(line: &str) -> Option<String> {
    let rest = line.strip_prefix("data:")?;
    Some(rest.trim_start().to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn splits_events_across_chunks() {
        let mut buffer = SseBuffer::new();
        assert!(buffer.push(b"data: {\"a\":").is_empty());
        let events = buffer.push(b"1}\n\ndata: [DONE]\n");
        assert_eq!(events, vec!["{\"a\":1}".to_string(), "[DONE]".to_string()]);
        assert!(buffer.finish().is_empty());
    }

    #[test]
    fn handles_crlf_and_comments() {
        let mut buffer = SseBuffer::new();
        let events = buffer.push(b": ping\r\ndata: hello\r\n");
        assert_eq!(events, vec!["hello".to_string()]);
    }
}
