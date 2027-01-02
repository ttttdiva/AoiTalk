//! Bridge the asyncio domain process and Axum without an HTTP round trip.
//! The domain event loop is captured once, each invocation gets its own task.
use aoitalk_server::transport::{
    Application, BoundServer, Channel, Completion, Control, Headers, Input, Options, Output,
    Registration, Scope,
};
use pyo3::{
    exceptions::{PyOSError, PyRuntimeError, PyValueError},
    prelude::*,
    types::{PyBytes, PyDict, PyList},
};
use pyo3_async_runtimes::{
    TaskLocals, into_future_with_locals,
    tokio::{future_into_py, get_current_loop},
};
use std::{
    net::SocketAddr,
    path::PathBuf,
    sync::{Arc, Mutex},
};

struct Domain {
    handler: Py<PyAny>,
    event_loop: TaskLocals,
}

fn endpoint(addr: SocketAddr) -> (String, u16) {
    (addr.ip().to_string(), addr.port())
}

fn to_scope<'py>(py: Python<'py>, scope: Scope) -> PyResult<Bound<'py, PyDict>> {
    let state = PyDict::new(py);
    let asgi = PyDict::new(py);
    asgi.set_item("version", "3.0")?;
    asgi.set_item("spec_version", "2.4")?;
    state.set_item("asgi", asgi)?;
    state.set_item("http_version", scope.version)?;
    state.set_item("server", endpoint(scope.server))?;
    state.set_item("client", endpoint(scope.client))?;
    state.set_item(
        "scheme",
        match (scope.websocket, scope.tls) {
            (true, true) => "wss",
            (true, false) => "ws",
            (false, true) => "https",
            (false, false) => "http",
        },
    )?;
    if scope.websocket {
        state.set_item("type", "websocket")?;
        let protocols: Vec<&str> = scope
            .headers
            .get_all("sec-websocket-protocol")
            .iter()
            .filter_map(|v| v.to_str().ok())
            .flat_map(|v| v.split(','))
            .map(str::trim)
            .filter(|v| !v.is_empty())
            .collect();
        state.set_item("subprotocols", protocols)?;
    } else {
        state.set_item("type", "http")?;
        state.set_item("method", scope.method.as_str())?;
    }
    state.set_item("path", scope.path)?;
    state.set_item("raw_path", PyBytes::new(py, scope.uri.path().as_bytes()))?;
    state.set_item(
        "query_string",
        PyBytes::new(py, scope.uri.query().unwrap_or_default().as_bytes()),
    )?;
    state.set_item("root_path", "")?;
    let headers = PyList::empty(py);
    for (k, v) in &scope.headers {
        headers.append((
            PyBytes::new(py, k.as_str().as_bytes()),
            PyBytes::new(py, v.as_bytes()),
        ))?;
    }
    state.set_item("headers", headers)?;
    let extensions = PyDict::new(py);
    if let Some(index) = scope.operation {
        extensions.set_item("aoitalk.operation_index", index)?
    }
    state.set_item("extensions", extensions)?;
    state.set_item("aoitalk.web_port", scope.web_port)?;
    state.set_item("aoitalk.gateway_entry", scope.gateway_entry)?;
    state.set_item("aoitalk.original_uri", scope.original_uri)?;
    state.set_item("aoitalk.navigation", scope.navigation)?;
    Ok(state)
}

impl Application for Domain {
    fn dispatch(&self, scope: Scope, channel: Channel) -> Completion {
        let scheduled = Python::attach(|py| -> PyResult<_> {
            let request = to_scope(py, scope)?;
            let pipe = Py::new(
                py,
                Exchange {
                    channel: Arc::new(channel),
                },
            )?;
            let receive = pipe.bind(py).getattr("receive")?;
            let send = pipe.bind(py).getattr("send")?;
            let coro = self.handler.bind(py).call1((request, receive, send))?;
            into_future_with_locals(&self.event_loop, coro)
        });
        Box::pin(async move {
            scheduled?.await?;
            Ok(())
        })
    }
}

#[pyclass(frozen)]
struct Exchange {
    channel: Arc<Channel>,
}

fn to_event(py: Python<'_>, event: Input) -> PyResult<Py<PyDict>> {
    let msg = PyDict::new(py);
    let kind = match event {
        Input::Body(data, more) => {
            msg.set_item("body", PyBytes::new(py, &data))?;
            msg.set_item("more_body", more)?;
            "http.request"
        }
        Input::Connect => "websocket.connect",
        Input::Disconnect => "http.disconnect",
        Input::Text(text) => {
            msg.set_item("text", text)?;
            "websocket.receive"
        }
        Input::Binary(data) => {
            msg.set_item("bytes", PyBytes::new(py, &data))?;
            "websocket.receive"
        }
        Input::Close(code, reason) => {
            msg.set_item("code", code)?;
            msg.set_item("reason", reason)?;
            "websocket.disconnect"
        }
    };
    msg.set_item("type", kind)?;
    Ok(msg.unbind())
}

fn from_event(msg: &Bound<'_, PyDict>) -> PyResult<Output> {
    fn headers(msg: &Bound<'_, PyDict>) -> PyResult<Headers> {
        match msg.get_item("headers")? {
            Some(value) => value.extract(),
            None => Ok(Vec::new()),
        }
    }
    match msg
        .get_item("type")?
        .ok_or_else(|| PyValueError::new_err("イベント種別がありません"))?
        .extract::<String>()?
        .as_str()
    {
        "http.response.start" => Ok(Output::Start(
            msg.get_item("status")?
                .ok_or_else(|| PyValueError::new_err("応答コードがありません"))?
                .extract()?,
            headers(msg)?,
        )),
        "http.response.body" => {
            let data = msg
                .get_item("body")?
                .map(|v| v.extract::<Vec<u8>>())
                .transpose()?
                .unwrap_or_default();
            let more = msg
                .get_item("more_body")?
                .map(|v| v.extract::<bool>())
                .transpose()?
                .unwrap_or(false);
            Ok(Output::Body(data.into(), more))
        }
        "websocket.accept" => Ok(Output::Accept(
            msg.get_item("subprotocol")?
                .map(|v| v.extract())
                .transpose()?
                .flatten(),
            headers(msg)?,
        )),
        "websocket.send" => {
            if let Some(text) = msg.get_item("text")?.filter(|s| !s.is_none()) {
                return Ok(Output::Text(text.extract()?));
            }
            let data = msg
                .get_item("bytes")?
                .ok_or_else(|| PyValueError::new_err("メッセージがありません"))?
                .extract::<Vec<u8>>()?;
            Ok(Output::Binary(data.into()))
        }
        "websocket.close" => Ok(Output::Close(
            msg.get_item("code")?
                .map(|v| v.extract())
                .transpose()?
                .unwrap_or(1000),
            msg.get_item("reason")?
                .filter(|s| !s.is_none())
                .map(|v| v.extract())
                .transpose()?
                .unwrap_or_default(),
        )),
        _ => Err(PyValueError::new_err("未対応のフレームです")),
    }
}

#[pymethods]
impl Exchange {
    fn receive<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let channel = self.channel.clone();
        future_into_py(py, async move {
            let event = channel.receive().await;
            Python::attach(|py| to_event(py, event))
        })
    }

    fn send<'py>(
        &self,
        py: Python<'py>,
        message: &Bound<'py, PyDict>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let event = from_event(message)?;
        let channel = self.channel.clone();
        future_into_py(py, async move {
            channel
                .send(event)
                .await
                .map_err(|_| PyOSError::new_err("クライアントが切断されました"))
        })
    }
}

#[pyclass(frozen)]
pub struct NativeListener {
    addresses: Vec<(String, u16)>,
    server: Mutex<Option<BoundServer>>,
    control: Control,
}

#[pymethods]
impl NativeListener {
    #[getter]
    fn addresses(&self) -> Vec<(String, u16)> {
        self.addresses.clone()
    }

    fn serve<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let server = self
            .server
            .lock()
            .map_err(|_| PyRuntimeError::new_err("サーバー状態が不正です"))?
            .take()
            .ok_or_else(|| PyRuntimeError::new_err("サーバーは既に開始または終了しています"))?;
        // AxumHost sets started immediately on receiving the awaitable.
        let serving = server
            .listen()
            .map_err(|e| PyOSError::new_err(e.to_string()))?;
        future_into_py(py, async move {
            serving.await.map_err(|e| PyOSError::new_err(e.to_string()))
        })
    }

    #[pyo3(signature=(seconds=5.0))]
    fn shutdown(&self, seconds: f64) -> PyResult<()> {
        let duration = std::time::Duration::try_from_secs_f64(seconds)
            .map_err(|_| PyValueError::new_err("終了待機時間が不正です"))?;
        self.control.shutdown_after(duration);
        // An exception traceback can retain this Python object after a failed
        // lifespan. Release unserved reservations without waiting for GC.
        self.server
            .lock()
            .map_err(|_| PyRuntimeError::new_err("サーバー状態が不正です"))?
            .take();
        Ok(())
    }
}

#[derive(FromPyObject)]
#[pyo3(from_item_all)]
pub struct Binding {
    api: String,
    web: Option<String>,
    #[pyo3(default)]
    web_generation: Option<String>,
    static_dir: Option<PathBuf>,
    tls: Option<(PathBuf, PathBuf)>,
    prefix: String,
    secret: Option<String>,
    workspace: bool,
}

#[pyfunction]
pub fn bind_http(
    py: Python<'_>,
    handler: Py<PyAny>,
    table: Vec<Registration>,
    binding: Binding,
) -> PyResult<Bound<'_, PyAny>> {
    let Binding {
        api,
        web,
        web_generation,
        static_dir,
        tls,
        prefix,
        secret,
        workspace,
    } = binding;
    let address = |s: String| {
        s.parse::<SocketAddr>()
            .map_err(|_| PyValueError::new_err("listen address must be an IP and port"))
    };
    let options = Options {
        api: address(api)?,
        web: web.map(address).transpose()?,
        web_generation,
        tls,
        static_dir,
        prefix,
        secret,
        workspace,
    };
    let app = Arc::new(Domain {
        handler,
        event_loop: TaskLocals::new(get_current_loop(py)?),
    });
    future_into_py(py, async move {
        let server = BoundServer::bind(options, app, table)
            .await
            .map_err(|err| PyOSError::new_err(err.to_string()))?;
        let listener = NativeListener {
            addresses: server.addresses().into_iter().map(endpoint).collect(),
            control: server.control(),
            server: Mutex::new(Some(server)),
        };
        Ok(listener)
    })
}
