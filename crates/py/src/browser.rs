//! The browser driver never receives the Python session, credentials, or the model client.
use aoitalk_server::browser::{BrowserError, BrowserTask, ManagedBrowser, ProfileBarrier};
use pyo3::{
    exceptions::{PyRuntimeError, PyValueError},
    prelude::*,
};
use pyo3_async_runtimes::{
    TaskLocals, into_future_with_locals,
    tokio::{future_into_py, get_current_loop},
};
use serde_json::Value;
use std::{path::PathBuf, sync::Arc};
use tokio::sync::Notify;
use uuid::Uuid;

#[pyclass]
#[derive(Default, Clone)]
pub(crate) struct ManagedBrowserStop(Arc<Notify>);

#[pymethods]
impl ManagedBrowserStop {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    fn request_stop(&self) {
        self.0.notify_one();
    }
}

#[pyclass]
struct ManagedProfileBarrier(Option<ProfileBarrier>);

#[pymethods]
impl ManagedProfileBarrier {
    fn close(&mut self) {
        self.0.take();
    }
}

#[pyfunction]
pub(crate) fn lock_managed_profiles(
    py: Python<'_>,
    data: PathBuf,
    owner: &str,
) -> PyResult<Py<PyAny>> {
    let owner = Uuid::parse_str(owner).map_err(|_| code(BrowserError::Invalid))?;
    let guard = ProfileBarrier::acquire(&data, owner).map_err(|_| code(BrowserError::Busy))?;
    Ok(Py::new(py, ManagedProfileBarrier(Some(guard)))?.into_any())
}

struct Relay {
    callback: Py<PyAny>,
    context: TaskLocals,
}

impl Relay {
    async fn ask(self: Arc<Self>, input: Value) -> Result<Value, BrowserError> {
        let request = serde_json::to_string(&input).map_err(|_| BrowserError::Denied)?;
        let pending = Python::attach(|py| {
            let coroutine = self.callback.bind(py).call1((request,))?;
            into_future_with_locals(&self.context, coroutine)
        })
        .map_err(|_| BrowserError::Denied)?;
        let output = pending.await.map_err(|_| BrowserError::Denied)?;
        let reply =
            Python::attach(|py| output.extract::<String>(py)).map_err(|_| BrowserError::Denied)?;
        serde_json::from_str(&reply).map_err(|_| BrowserError::Denied)
    }
}

fn code(error: BrowserError) -> PyErr {
    PyRuntimeError::new_err(match error {
        BrowserError::Invalid => "browser_managed_invalid",
        BrowserError::Busy => "browser_managed_busy",
        BrowserError::Denied => "browser_managed_denied",
        BrowserError::Timeout => "browser_timeout",
        BrowserError::Worker => "browser_managed_worker_failed",
        BrowserError::ExitUnknown => "browser_managed_exit_unknown",
        BrowserError::Diagnostic {
            phase,
            cause,
            confirmed,
        } => {
            let code = if confirmed {
                "browser_managed_worker_failed"
            } else {
                "browser_managed_exit_unknown"
            };
            let phase = serde_json::json!(phase);
            let cause = serde_json::json!(cause);
            return PyRuntimeError::new_err(format!(
                "{code}:{}:{}",
                phase.as_str().unwrap_or("bootstrap"),
                cause.as_str().unwrap_or("failed")
            ));
        }
    })
}

#[pyfunction]
#[pyo3(signature = (worker, profiles, owner, origin, request, relay, stop=None))]
#[allow(clippy::too_many_arguments)]
pub(crate) fn run_managed_browser<'py>(
    py: Python<'py>,
    worker: PathBuf,
    profiles: PathBuf,
    owner: &str,
    origin: String,
    request: &str,
    relay: Py<PyAny>,
    stop: Option<PyRef<'py, ManagedBrowserStop>>,
) -> PyResult<Bound<'py, PyAny>> {
    let invalid = || PyValueError::new_err("browser_managed_invalid");
    let owner = Uuid::parse_str(owner).map_err(|_| invalid())?;
    let task: BrowserTask = serde_json::from_str(request).map_err(|_| invalid())?;
    // Deployment state belongs to the checkout, even when code runs from a snapshot.
    // Do not accept a cache location in the tool request.
    let home = py
        .import("src.runtime_paths")
        .and_then(|paths| paths.getattr("HOME_ROOT"))
        .and_then(|root| root.extract::<PathBuf>())
        .map_err(|_| invalid())?;
    let engine = ManagedBrowser::new(worker, profiles, origin, home).map_err(code)?;
    // Copy the current TurnContext and privacy context, not just the event loop.
    // A callback into the wrong context would lose both authority and usage attribution.
    let relay = Arc::new(Relay {
        callback: relay,
        context: TaskLocals::new(get_current_loop(py)?).copy_context(py)?,
    });
    let stop = stop.as_deref().cloned().unwrap_or_default();
    future_into_py(py, async move {
        // Dropping the Python future closes the command channel, but must
        // not drop the owner of the profile lock while the child is alive.
        struct OnDrop(ManagedBrowserStop);
        impl Drop for OnDrop {
            fn drop(&mut self) {
                self.0.request_stop();
            }
        }
        let _guard = OnDrop(stop.clone());
        let result = tokio::spawn(async move {
            engine
                .run(owner, task, &stop.0, |input| Arc::clone(&relay).ask(input))
                .await
        })
        .await
        .map_err(|_| code(BrowserError::ExitUnknown))?
        .map_err(code)?;
        serde_json::to_string(&result).map_err(|_| code(BrowserError::Worker))
    })
}
