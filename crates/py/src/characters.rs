//! Python supplies an authorized transcript and structured observations.
//! Do not expose the private projection as an unauthenticated HTTP operation.
use aoitalk_core::character::{Change, PreparedAnalysis, ProjectionRequest, project};
use pyo3::{exceptions::PyValueError, prelude::*};

fn decode(request: &str) -> PyResult<ProjectionRequest> {
    serde_json::from_str(request)
        .map_err(|_| PyValueError::new_err("会話履歴の形式を確認してください"))
}

#[pyfunction]
pub(super) fn project_character(py: Python<'_>, request: String) -> PyResult<String> {
    py.detach(move || {
        let state =
            project(&decode(&request)?).map_err(|err| PyValueError::new_err(err.to_string()))?;
        serde_json::to_string(&state).map_err(|_| PyValueError::new_err("状態を出力できません"))
    })
}

#[pyfunction]
pub(super) fn vellium_character(py: Python<'_>, request: String) -> PyResult<String> {
    py.detach(move || {
        let input = serde_json::from_str(&request)
            .map_err(|_| PyValueError::new_err("invalid engine input"))?;
        let result = aoitalk_core::vellium::runtime::run(input).map_err(PyValueError::new_err)?;
        serde_json::to_string(&result).map_err(|_| PyValueError::new_err("invalid engine output"))
    })
}

#[pyfunction]
pub(super) fn vellium_instructions(request: String) -> PyResult<String> {
    let card = serde_json::from_str(&request)
        .map_err(|_| PyValueError::new_err("invalid character card"))?;
    Ok(aoitalk_core::vellium::prompt::speaker_instructions(&card))
}

/// LoreBook conversions of Vellium server/domain/lorebooks.ts. `None` means the
/// source has no usable entry (the original's null). Never touches storage.
#[pyfunction]
pub(super) fn vellium_lorebook(op: &str, input: &str) -> PyResult<Option<String>> {
    use aoitalk_core::vellium::lorebooks as lore;
    let value: serde_json::Value =
        serde_json::from_str(input).map_err(|_| PyValueError::new_err("invalid lorebook input"))?;
    let result = match op {
        "normalize" => Some(serde_json::Value::from(lore::normalize_lore_book_entries(
            &value,
        ))),
        "card" => lore::parse_character_lore_book(&value),
        "world_info" => lore::parse_silly_tavern_world_info(&value),
        "export_world_info" => Some(lore::serialize_silly_tavern_world_info(&value)),
        "export_card" => Some(lore::serialize_character_book(&value)),
        _ => return Err(PyValueError::new_err("unknown lorebook operation")),
    };
    Ok(result.map(|value| value.to_string()))
}

#[pyfunction]
pub(super) fn vellium_fit_speaker(
    system: &str,
    dialogue: &str,
    window: usize,
    reserve: usize,
    without_memory: Option<&str>,
) -> PyResult<Option<(usize, bool)>> {
    let messages: Vec<serde_json::Value> = serde_json::from_str(dialogue)
        .map_err(|_| PyValueError::new_err("invalid speaker messages"))?;
    Ok(aoitalk_core::vellium::chat_context::fit_speaker_window(
        system,
        without_memory,
        &messages,
        window,
        reserve,
    ))
}

/// Opaque ticket held by the application, never serialized into an LLM prompt.
#[pyclass]
pub(super) struct AnalysisTicket {
    pending: Option<PreparedAnalysis>,
}

#[pymethods]
impl AnalysisTicket {
    #[getter]
    fn sources(&self) -> PyResult<Vec<(String, u64)>> {
        Ok(self
            .pending
            .as_ref()
            .ok_or_else(consumed)?
            .sources()
            .map(|s| (s.message_id.clone(), s.revision))
            .collect())
    }

    /// Inspect individual records without consuming the source ticket.
    fn valid_changes(&self, changes: String) -> PyResult<String> {
        let rows: Vec<serde_json::Value> =
            serde_json::from_str(&changes).map_err(|_| PyValueError::new_err("invalid records"))?;
        let accepted: Vec<_> = rows
            .into_iter()
            .filter_map(|value| serde_json::from_value::<Change>(value).ok())
            .filter(Change::valid)
            .take(64)
            .collect();
        serde_json::to_string(&accepted).map_err(|_| PyValueError::new_err("invalid changes"))
    }

    /// Use a fresh authorized snapshot inside the writer's transaction.
    /// Return only the new observation, not the original conversation or other speakers.
    fn accept(
        &mut self,
        py: Python<'_>,
        request: String,
        generation: u64,
        changes: String,
    ) -> PyResult<String> {
        let ticket = self.pending.take().ok_or_else(consumed)?;
        py.detach(move || {
            let mut input = decode(&request)?;
            let observations: Vec<Change> = serde_json::from_str(&changes)
                .map_err(|_| PyValueError::new_err("分析結果を読み取れません"))?;
            input
                .accept_analysis(generation, ticket, observations)
                .map_err(|err| PyValueError::new_err(err.to_string()))?;
            let record = input
                .turns
                .last()
                .and_then(|t| t.analyses.last())
                .ok_or_else(|| PyValueError::new_err("分析対象がありません"))?;
            serde_json::to_string(record)
                .map_err(|_| PyValueError::new_err("分析結果を出力できません"))
        })
    }
}

fn consumed() -> PyErr {
    PyValueError::new_err("処理済みの分析です")
}

#[pyfunction]
pub(super) fn prepare_character_analysis(
    py: Python<'_>,
    request: String,
    generation: u64,
    prior_limit: usize,
) -> PyResult<AnalysisTicket> {
    py.detach(move || {
        let ticket = decode(&request)?
            .prepare_analysis(generation, prior_limit)
            .map_err(|err| PyValueError::new_err(err.to_string()))?;
        Ok(AnalysisTicket {
            pending: Some(ticket),
        })
    })
}
