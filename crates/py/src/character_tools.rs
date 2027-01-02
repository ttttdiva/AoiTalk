//! Character tools for one authorized speaker response. Python runs the
//! existing read-only search and Job infrastructure; Rust decides which calls,
//! results and requests may cross the character boundary.
use aoitalk_core::vellium::tooling::{SEARCH_GUIDE, SearchTurn, expand_prior_tool_history};
use aoitalk_core::vellium::tools::{
    DELEGATION_GUIDE, DelegationLedger, DelegationPolicy, Denied, MockTools, Origin, Policy,
    SearchSummary, admit_delegation, parse_worker_result, take_delegation_request,
};
use pyo3::{exceptions::PyValueError, prelude::*};
use serde_json::{Value, json};

fn reason(denied: Denied) -> &'static str {
    match denied {
        Denied::WrongOrigin => "wrong_origin",
        Denied::ForbiddenTool => "forbidden_tool",
        Denied::InvalidData => "invalid_data",
        Denied::NotApproved => "not_approved",
        Denied::Budget => "budget",
        Denied::Frequency => "frequency",
        Denied::NotPending => "not_pending",
    }
}

fn denied(denied: Denied) -> PyErr {
    PyValueError::new_err(reason(denied))
}

fn invalid() -> PyErr {
    PyValueError::new_err("invalid_data")
}

fn origin(owner: String, character: String, chat: String, branch: String) -> Origin {
    Origin {
        owner_id: owner,
        character_id: character,
        chat_id: chat,
        branch_id: branch,
    }
}

fn tools(origin: &Origin, allow_web_search: bool) -> MockTools {
    MockTools::new(
        origin.owner_id.clone(),
        origin.character_id.clone(),
        Policy {
            allow_web_search,
            ..Policy::default()
        },
    )
}

/// One response's search allowance. The limit stays the original default.
#[pyclass]
pub struct CharacterToolTurn {
    origin: Origin,
    tools: MockTools,
    turn: SearchTurn,
}

#[pymethods]
impl CharacterToolTurn {
    #[new]
    fn new(
        owner: String,
        character: String,
        chat: String,
        branch: String,
        allow_web_search: bool,
    ) -> Self {
        let origin = origin(owner, character, chat, branch);
        Self {
            tools: tools(&origin, allow_web_search),
            origin,
            turn: SearchTurn::new(None),
        }
    }

    /// Visible text and the queries to fetch. Nothing is spent.
    fn requests(&self, assistant: &str) -> PyResult<(String, Vec<String>)> {
        let value: Value = serde_json::from_str(assistant).map_err(|_| invalid())?;
        self.turn.requests(&value).map_err(denied)
    }

    /// Apply one pass with one summarized fixture per call.
    fn apply(&mut self, assistant: &str, fixtures: &str) -> PyResult<String> {
        let value: Value = serde_json::from_str(assistant).map_err(|_| invalid())?;
        let fixtures: Vec<SearchSummary> = serde_json::from_str(fixtures).map_err(|_| invalid())?;
        let pass = self
            .turn
            .apply(&self.tools, &self.origin, &value, fixtures)
            .map_err(denied)?;
        Ok(json!({
            "visible_content": pass.visible_content,
            "messages": pass.messages,
            "exhausted": pass.exhausted,
            "tool_history": pass.tool_history,
        })
        .to_string())
    }
}

#[pyfunction]
pub fn vellium_tool_guides() -> (&'static str, &'static str) {
    (SEARCH_GUIDE, DELEGATION_GUIDE)
}

/// Replay a speaker- and branch-filtered timeline under the current policy.
#[pyfunction]
pub fn vellium_replay_tools(
    owner: String,
    character: String,
    chat: String,
    branch: String,
    allow_web_search: bool,
    messages: &str,
) -> PyResult<String> {
    let messages: Vec<Value> = serde_json::from_str(messages).map_err(|_| invalid())?;
    let origin = origin(owner, character, chat, branch);
    let expanded = expand_prior_tool_history(&tools(&origin, allow_web_search), &origin, messages);
    serde_json::to_string(&expanded).map_err(|_| invalid())
}

/// Visible text, the request and the name of a rejection.
#[pyfunction]
pub fn vellium_take_delegation(text: &str) -> (String, Option<String>, Option<&'static str>) {
    let (visible, request) = take_delegation_request(text);
    match request {
        Ok(work) => (visible, work, None),
        Err(err) => (visible, None, Some(reason(err))),
    }
}

/// The reserved cost of one request, or a `ValueError` naming the limit.
#[pyfunction]
pub fn vellium_admit_delegation(policy: &str, ledger: &str, now_secs: u64) -> PyResult<u64> {
    let policy: DelegationPolicy = serde_json::from_str(policy).map_err(|_| invalid())?;
    let ledger: DelegationLedger = serde_json::from_str(ledger).map_err(|_| invalid())?;
    admit_delegation(&policy, &ledger, now_secs).map_err(denied)
}

#[pyfunction]
pub fn vellium_worker_result(raw: &str) -> PyResult<String> {
    parse_worker_result(raw).map_err(denied)
}
