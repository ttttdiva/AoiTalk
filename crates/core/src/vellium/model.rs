//! Vellium 49be0c0 characterEngine/model.ts. The host supplies only authorized
//! provider metadata and a monotonic clock. This module performs no network I/O.
use super::lifecycle::{AbortSignal, Helper, Lifecycle};
use super::settings::{js_string, trim_js};
use serde_json::{Value, json};
use std::{cell::RefCell, rc::Rc, sync::Arc, task::Poll};

/// Locality and provider type are classified by the existing provider registry,
/// never inferred from an untrusted model setting.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Provider {
    pub id: String,
    pub local: bool,
    pub full_local_only: bool,
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ResolvedModel {
    pub provider: Provider,
    pub model_id: String,
}

pub fn resolve_character_state_model(
    settings: &Value,
    providers: &[Provider],
) -> Option<ResolvedModel> {
    let value = |key: &str| {
        let v = &settings[key];
        if v == false || v.as_f64() == Some(0.0) {
            String::new()
        } else {
            js_string(v)
        }
    };
    let active = value("activeProviderId");
    let (provider_id, model_id) = [
        ("characterStateProviderId", "characterStateModel"),
        ("compressProviderId", "compressModel"),
        ("activeProviderId", "activeModel"),
    ]
    .into_iter()
    .find_map(|(provider_key, model_key)| {
        let provider = trim_js(&value(provider_key)).to_owned();
        if provider.is_empty() {
            return None;
        }
        let mut model = trim_js(&value(model_key)).to_owned();
        if model.is_empty() && provider == active {
            model = trim_js(&value("activeModel")).to_owned();
        }
        (!model.is_empty()).then_some((provider, model))
    })?;
    // Do not silently fall back if the selected role is unavailable or forbidden.
    let provider = providers.iter().find(|p| p.id == provider_id)?;
    if !provider.local && (settings["fullLocalMode"] == true || provider.full_local_only) {
        return None;
    }
    Some(ResolvedModel {
        provider: provider.clone(),
        model_id,
    })
}

#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum HelperError {
    #[error("No character_state model is configured")]
    Unavailable,
    #[error("Character engine work was superseded")]
    Aborted,
    #[error("Character engine helper timed out")]
    Timeout,
    #[error("{0}")]
    Backend(String),
}

#[derive(Default)]
struct LaneState {
    lifecycle: Lifecycle,
    calls: u64,
}

/// One host-owned helper queue. The host drives pending calls on backend,
/// deadline, validity and queue changes, including during local cancellation.
#[derive(Clone, Default)]
pub struct HelperLane(Rc<RefCell<LaneState>>);

impl HelperLane {
    pub fn calls(&self) -> u64 {
        self.0.borrow().calls
    }

    pub fn enqueue(
        &self,
        params: &Value,
        providers: &[Provider],
        signal: &AbortSignal,
        current: bool,
        now_ms: u64,
    ) -> Result<HelperCall, HelperError> {
        if signal.aborted() || !current {
            return Err(HelperError::Aborted);
        }
        let settings = &params["settings"];
        let model =
            resolve_character_state_model(settings, providers).ok_or(HelperError::Unavailable)?;
        let max_tokens = if params["maxTokens"].is_null() {
            &params["engine"]["analysisMaxTokens"]
        } else {
            &params["maxTokens"]
        };
        let request = json!({"providerId":model.provider.id,"modelId":model.model_id,
            "messages":[{"role":"system","content":params["system"]},{"role":"user","content":params["user"]}],
            "samplerConfig":{"temperature":params["engine"]["analysisTemperature"],"maxTokens":max_tokens},
            "apiParamPolicy":settings["apiParamPolicy"]});
        let timeout = params["timeoutMs"].as_f64().unwrap_or(120000.0).max(1.0) as u64;
        let transport = AbortSignal::default();
        let ticket = self
            .0
            .borrow_mut()
            .lifecycle
            .acquire_helper_slot(&transport)
            .map_err(|_| HelperError::Aborted)?;
        Ok(HelperCall {
            lane: self.clone(),
            ticket,
            signal: signal.clone(),
            transport,
            request,
            deadline: now_ms.saturating_add(timeout),
            local: model.provider.local,
            started: false,
            finished: false,
        })
    }
}

pub struct HelperCall {
    lane: HelperLane,
    ticket: Arc<Helper>,
    signal: AbortSignal,
    transport: AbortSignal,
    request: Value,
    deadline: u64,
    local: bool,
    started: bool,
    finished: bool,
}

impl HelperCall {
    fn release(&mut self) {
        if self.finished {
            return;
        }
        let mut lane = self.lane.0.borrow_mut();
        if !self.started {
            self.transport.abort();
            // poll_helper removes aborted waiters without disturbing the owner.
            let _ = lane.lifecycle.poll_helper(&self.ticket);
        }
        lane.lifecycle.release_helper(&self.ticket);
        self.finished = true;
    }

    /// The host reads the text records before returning them. The callback polls the same single provider operation on each invocation.
    /// The clock is independent of the backend, so a never-ready reply can time out.
    pub fn poll(
        &mut self,
        now_ms: u64,
        current: impl Fn() -> bool,
        backend: impl FnOnce(&Value, &AbortSignal) -> Poll<Result<Value, HelperError>>,
    ) -> Poll<Result<Value, HelperError>> {
        if self.finished {
            return Poll::Ready(Err(HelperError::Aborted));
        }
        if now_ms >= self.deadline {
            self.transport.abort();
            self.release();
            return Poll::Ready(Err(HelperError::Timeout));
        }
        if (!self.started && (!current() || self.signal.aborted()))
            || (!self.local && self.signal.aborted())
        {
            self.transport.abort();
            self.release();
            return Poll::Ready(Err(HelperError::Aborted));
        }
        if !self.started {
            let mut lane = self.lane.0.borrow_mut();
            match lane.lifecycle.poll_helper(&self.ticket) {
                Poll::Pending => return Poll::Pending,
                Poll::Ready(Err(_)) => return Poll::Ready(Err(HelperError::Aborted)),
                Poll::Ready(Ok(())) => {}
            }
            self.started = true;
            lane.calls += 1;
        }
        let Poll::Ready(reply) = backend(&self.request, &self.transport) else {
            return Poll::Pending;
        };
        self.release();
        let reply = reply?;
        if self.signal.aborted() || !current() {
            return Poll::Ready(Err(HelperError::Aborted));
        }
        Poll::Ready(Ok(reply))
    }
}
impl Drop for HelperCall {
    fn drop(&mut self) {
        self.release();
    }
}
