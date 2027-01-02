//! HTTP and ASGI have different notions of the end of a fixed-length body.
//! Hyper releases the stream when the advertised bytes have been polled.
//! Starlette may still need to close it with one empty ASGI body frame.
use super::Output;
use axum::http::{HeaderMap, Method, StatusCode, header};
use std::sync::Mutex;

#[derive(Default)]
pub(super) struct Receipt(Mutex<End>);

#[derive(Default)]
enum End {
    #[default]
    Open,
    Trailer,
    Head(Option<u64>),
    Closed,
}

impl Receipt {
    /// Called after receiving the response headers. HEAD and status-only
    /// responses deliberately have no wire body, even if a length describes
    /// the corresponding GET representation.
    pub(super) fn begin(
        &self,
        method: &Method,
        status: StatusCode,
        headers: &HeaderMap,
    ) -> Option<u64> {
        let mut lengths = headers.get_all(header::CONTENT_LENGTH).iter();
        let length = lengths
            .next()
            .and_then(|v| v.to_str().ok())
            .filter(|s| s.bytes().all(|b| b.is_ascii_digit()) && lengths.next().is_none())
            .and_then(|s| s.parse::<u64>().ok());
        if *method == Method::HEAD {
            if let Ok(mut state) = self.0.lock() {
                *state = End::Head(length);
            }
            return Some(0);
        }
        if status.is_informational()
            || matches!(status, StatusCode::NO_CONTENT | StatusCode::NOT_MODIFIED)
            || length == Some(0)
        {
            self.delivered();
            return Some(0);
        }
        length
    }

    /// Advance only when Hyper (or an in-process consumer) has taken the
    /// bytes. Queuing a chunk on a producer is not proof of consumption.
    pub(super) fn delivered(&self) {
        if let Ok(mut state) = self.0.lock() {
            *state = End::Trailer;
        }
    }

    pub(super) fn accepts_after_close(&self, frame: &Output) -> bool {
        let Output::Body(bytes, more) = frame else {
            return false;
        };
        let Ok(mut state) = self.0.lock() else {
            return false;
        };
        match &mut *state {
            End::Trailer if !more && bytes.is_empty() => *state = End::Closed,
            // A HEAD handler may emit its GET representation. Discard at
            // most the declared bytes. Do not orphan a lengthless stream.
            End::Head(length) => {
                if *more {
                    let Some(left) = length.and_then(|n| n.checked_sub(bytes.len() as u64)) else {
                        return false;
                    };
                    if bytes.is_empty() {
                        return false;
                    }
                    *length = Some(left);
                } else {
                    if length.is_some_and(|n| n < bytes.len() as u64) {
                        return false;
                    }
                    *state = End::Closed;
                }
            }
            _ => return false,
        }
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn no_ack_for_disconnect_or_an_unfinished_stream() {
        let tail = Output::Body(Default::default(), false);
        for value in [None, Some("10"), Some("not-a-length")] {
            let mut headers = HeaderMap::new();
            if let Some(value) = value {
                headers.insert(
                    header::CONTENT_LENGTH,
                    axum::http::HeaderValue::from_static(value),
                );
            }
            let receipt = Receipt::default();
            receipt.begin(&Method::GET, StatusCode::OK, &headers);
            assert!(!receipt.accepts_after_close(&tail));
        }
    }

    #[test]
    fn only_one_empty_final_frame_is_accepted() {
        let receipt = Receipt::default();
        receipt.delivered();
        assert!(!receipt.accepts_after_close(&Output::Body("late".into(), false)));
        assert!(!receipt.accepts_after_close(&Output::Body(Default::default(), true)));
        assert!(!receipt.accepts_after_close(&Output::Text("not HTTP".into())));
        let tail = Output::Body(Default::default(), false);
        assert!(receipt.accepts_after_close(&tail));
        assert!(!receipt.accepts_after_close(&tail));
    }
}
