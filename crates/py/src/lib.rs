//! The in-process extension that the Python application imports.
mod browser;
mod listener;
// edition:personal begin character
#[cfg(feature = "characters")]
mod archive;
#[cfg(feature = "characters")]
mod character_tools;
#[cfg(feature = "characters")]
mod characters;
#[cfg(feature = "characters")]
mod chat_context;
// edition:personal end character

use pyo3::prelude::*;

#[pyfunction]
fn workspace_schema() -> String {
    aoitalk_server::http_contract().to_string()
}

#[pymodule]
mod aoitalk_native {
    #[pymodule_export]
    use super::browser::{ManagedBrowserStop, lock_managed_profiles, run_managed_browser};
    #[pymodule_export]
    use super::listener::{NativeListener, bind_http};
    #[pymodule_export]
    use super::workspace_schema;
    // edition:personal begin character
    #[cfg(feature = "characters")]
    #[pymodule_export]
    use super::archive::vellium_archive;
    #[cfg(feature = "characters")]
    #[pymodule_export]
    use super::character_tools::{
        CharacterToolTurn, vellium_admit_delegation, vellium_replay_tools, vellium_take_delegation,
        vellium_tool_guides, vellium_worker_result,
    };
    #[cfg(feature = "characters")]
    #[pymodule_export]
    use super::characters::{
        AnalysisTicket, prepare_character_analysis, project_character, vellium_character,
        vellium_fit_speaker, vellium_instructions, vellium_lorebook,
    };
    #[cfg(feature = "characters")]
    #[pymodule_export]
    use super::chat_context::vellium_chat_context;
    // edition:personal end character
}
