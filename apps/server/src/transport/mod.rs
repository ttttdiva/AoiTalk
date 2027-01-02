//! Axum owns sockets, upgrades, request routing and flow control.
//! The in-process application owns authenticated business operations.
//! Public static files are served from the verified Web generation catalog.
// edition:personal begin character
#[cfg(feature = "characters")]
mod companion_front;
// edition:personal end character
mod index;
// edition:personal begin sns
mod media_oauth;
// edition:personal end sns
mod receipt;
mod socket;
mod static_ui;
mod web_catalog;

use axum::{
    Router,
    body::{Body, Bytes, HttpBody},
    extract::{ConnectInfo, FromRequestParts, Request, State, WebSocketUpgrade},
    http::{HeaderMap, HeaderName, HeaderValue, Method, StatusCode, Uri, Version, header},
    response::{IntoResponse, Response},
};
use axum_server::{
    Handle,
    tls_rustls::{RustlsAcceptor, RustlsConfig},
};
use percent_encoding::percent_decode_str;
use socket2::{Domain, Protocol, Socket, Type};
use std::{
    future::Future, io, net::SocketAddr, path::PathBuf, pin::Pin, sync::Arc, time::Duration,
};
use tokio::sync::{Mutex, mpsc, watch};

use crate::handoff;
use index::Index;
use receipt::Receipt;

pub type Headers = Vec<(Vec<u8>, Vec<u8>)>;
pub type Completion = Pin<Box<dyn Future<Output = anyhow::Result<()>> + Send>>;
pub type Registration = (usize, String, String);

pub trait Application: Send + Sync + 'static {
    fn dispatch(&self, scope: Scope, channel: Channel) -> Completion;
}

#[derive(Clone)]
pub struct Scope {
    pub websocket: bool,
    pub web_port: bool,
    pub method: Method,
    pub version: &'static str,
    pub tls: bool,
    pub server: SocketAddr,
    pub client: SocketAddr,
    pub uri: Uri,
    pub path: String,
    pub original_uri: String,
    pub gateway_entry: Option<&'static str>,
    pub headers: HeaderMap,
    pub operation: Option<usize>,
    pub navigation: bool,
}

pub enum Input {
    Body(Bytes, bool),
    Disconnect,
    Connect,
    Text(String),
    Binary(Bytes),
    Close(u16, String),
}

pub enum Output {
    Start(u16, Headers),
    Body(Bytes, bool),
    Accept(Option<String>, Headers),
    Text(String),
    Binary(Bytes),
    Close(u16, String),
}

enum Reader {
    Http(Option<Body>),
    Socket(mpsc::Receiver<Input>),
}

pub struct Channel {
    input: Mutex<Reader>,
    output: mpsc::Sender<Output>,
    receipt: Option<Arc<Receipt>>,
}

impl Channel {
    /// Read the next network chunk only when the application is ready. This
    /// bounds memory independently of upload size, even with a slow writer.
    pub async fn receive(&self) -> Input {
        let mut input = self.input.lock().await;
        match &mut *input {
            Reader::Http(Some(body)) => {
                let value = tokio::select! {
                    _=self.output.closed()=>return Input::Disconnect,
                    value=next_data(body)=>value,
                };
                if !matches!(value, Input::Body(_, true)) {
                    *input = Reader::Http(None);
                }
                value
            }
            Reader::Http(None) => {
                self.output.closed().await;
                Input::Disconnect
            }
            Reader::Socket(rx) => rx
                .recv()
                .await
                .unwrap_or_else(|| Input::Close(1006, String::new())),
        }
    }

    pub async fn send(&self, output: Output) -> Result<(), std::io::Error> {
        match self.output.send(output).await {
            Ok(()) => Ok(()),
            Err(err)
                if self
                    .receipt
                    .as_ref()
                    .is_some_and(|r| r.accepts_after_close(&err.0)) =>
            {
                Ok(())
            }
            Err(_) => Err(std::io::ErrorKind::BrokenPipe.into()),
        }
    }
}

async fn next_data(body: &mut Body) -> Input {
    let Some(data) = std::future::poll_fn(|cx| std::pin::Pin::new(&mut *body).poll_frame(cx)).await
    else {
        return Input::Body(Bytes::new(), false);
    };
    match data {
        Ok(frame) => Input::Body(frame.into_data().unwrap_or_default(), !body.is_end_stream()),
        Err(_) => Input::Disconnect,
    }
}

/// Needed for detached work after a response: sending the last body chunk
/// terminates the response, not a background task or its transaction.
#[derive(Clone)]
pub(crate) struct Runtime {
    application: Arc<dyn Application>,
    operations: Arc<Index>,
    pub(crate) static_dir: Option<Arc<PathBuf>>,
    web_catalog: Option<Arc<web_catalog::Catalog>>,
    pub(crate) prefix: Arc<str>,
    secret: Option<Arc<str>>,
    pub(crate) local: SocketAddr,
    pub(crate) tls: bool,
    web_port: bool,
    // edition:personal begin sns
    media_oauth: bool,
    // edition:personal end sns
    workspace: bool,
    closing: watch::Receiver<bool>,
}

impl Runtime {
    fn start(
        &self,
        mut scope: Scope,
        reader: Reader,
        receipt: Option<Arc<Receipt>>,
    ) -> mpsc::Receiver<Output> {
        let (output, rx) = mpsc::channel(4);
        if !scope.navigation {
            scope.operation = self.operations.lookup(&scope);
        }
        let task = self.application.dispatch(
            scope,
            Channel {
                input: Mutex::new(reader),
                output,
                receipt,
            },
        );
        tokio::spawn(async move {
            // Domain exceptions are logged at the application's redaction boundary.
            if task.await.is_err() {
                tracing::warn!("アプリケーション処理が完了しませんでした");
            }
        });
        rx
    }

    pub(crate) async fn execute(&self, scope: Scope, body: Body) -> Response {
        let receipt = Arc::new(Receipt::default());
        let method = scope.method.clone();
        let mut frames = self.start(scope, Reader::Http(Some(body)), Some(receipt.clone()));
        let Some(Output::Start(code, headers)) = frames.recv().await else {
            return StatusCode::INTERNAL_SERVER_ERROR.into_response();
        };
        let Ok(status) = StatusCode::from_u16(code) else {
            return StatusCode::INTERNAL_SERVER_ERROR.into_response();
        };
        let Ok(headers) = response_headers(headers) else {
            return StatusCode::INTERNAL_SERVER_ERROR.into_response();
        };
        let length = receipt.begin(&method, status, &headers);
        let body = if length == Some(0) {
            Body::empty()
        } else {
            Body::from_stream(futures_util::stream::unfold(
                Some((frames, length, receipt)),
                |pending| async move {
                    let (mut frames, remaining, receipt) = pending?;
                    let Some(Output::Body(bytes, more)) = frames.recv().await else {
                        return Some((
                            Err(std::io::Error::from(std::io::ErrorKind::UnexpectedEof)),
                            None,
                        ));
                    };
                    let left = match remaining {
                        None => None,
                        Some(n) => match n.checked_sub(bytes.len() as u64) {
                            None => {
                                return Some((
                                    Err(std::io::Error::from(std::io::ErrorKind::InvalidData)),
                                    None,
                                ));
                            }
                            Some(n) if n != 0 && !more => {
                                return Some((
                                    Err(std::io::Error::from(std::io::ErrorKind::UnexpectedEof)),
                                    None,
                                ));
                            }
                            value => value,
                        },
                    };
                    if more && left == Some(0) {
                        receipt.delivered();
                    }
                    let next = (more && left != Some(0)).then_some((frames, left, receipt));
                    Some((Ok(bytes), next))
                },
            ))
        };
        let mut response = Response::new(body);
        *response.status_mut() = status;
        *response.headers_mut() = headers;
        response
    }
}

fn response_headers(raw: Headers) -> anyhow::Result<HeaderMap> {
    let mut headers = HeaderMap::with_capacity(raw.len().min(256));
    for (name, value) in raw {
        let name = HeaderName::from_bytes(&name)?;
        if matches!(
            name,
            header::TRANSFER_ENCODING | header::CONNECTION | header::UPGRADE
        ) {
            continue;
        }
        let mut value = HeaderValue::from_bytes(&value)?;
        if name == header::SET_COOKIE {
            value.set_sensitive(true)
        }
        headers.try_append(name, value)?;
    }
    Ok(headers)
}

fn stripped<'a>(path: &'a str, prefix: &str) -> &'a str {
    if prefix.is_empty() {
        return path;
    }
    match path.strip_prefix(prefix) {
        Some("") => "/",
        Some(rest) if rest.starts_with('/') => rest,
        _ => path,
    }
}

async fn entry(
    State(host): State<Runtime>,
    ConnectInfo(remote): ConnectInfo<SocketAddr>,
    request: Request,
) -> Response {
    let (mut parts, body) = request.into_parts();
    let gateway_entry = match handoff::verify_ingress(
        &parts.method,
        &parts.uri,
        &parts.headers,
        host.secret.as_deref(),
    ) {
        Ok(proof) => proof,
        Err(response) => return response,
    };
    let raw = stripped(parts.uri.path(), &host.prefix);
    let Ok(decoded) = percent_decode_str(raw).decode_utf8() else {
        return StatusCode::BAD_REQUEST.into_response();
    };
    if !decoded.starts_with('/')
        || decoded.starts_with("//")
        || decoded.contains(['\0', '\r', '\n', '\\'])
    {
        return StatusCode::BAD_REQUEST.into_response();
    }
    let path = decoded.into_owned();
    if host.web_port && (path == "/internal" || path.starts_with("/internal/")) {
        return StatusCode::NOT_FOUND.into_response();
    }
    let Ok(uri) = match parts.uri.query() {
        Some(q) => format!("{raw}?{q}"),
        None => raw.to_owned(),
    }
    .parse::<Uri>() else {
        return StatusCode::BAD_REQUEST.into_response();
    };
    let websocket = parts
        .headers
        .get(header::UPGRADE)
        .is_some_and(|v| v.as_bytes().eq_ignore_ascii_case(b"websocket"));
    let scope = Scope {
        path,
        uri,
        websocket,
        method: parts.method.clone(),
        version: match parts.version {
            Version::HTTP_10 => "1.0",
            Version::HTTP_2 => "2",
            _ => "1.1",
        },
        web_port: host.web_port,
        tls: host.tls || gateway_entry.is_some(),
        server: host.local,
        client: remote,
        original_uri: parts
            .uri
            .path_and_query()
            .map_or("/", |p| p.as_str())
            .to_owned(),
        gateway_entry,
        headers: parts.headers.clone(),
        operation: None,
        navigation: false,
    };
    if websocket {
        if !host.workspace {
            return StatusCode::NOT_FOUND.into_response();
        }
        let upgrade = match WebSocketUpgrade::from_request_parts(&mut parts, &()).await {
            Ok(upgrade) => upgrade,
            Err(rejection) => return rejection.into_response(),
        };
        return socket::upgrade(host, scope, upgrade).await;
    }
    if host.workspace && scope.path == "/api/v2/health" && scope.method == Method::GET {
        return axum::Json(serde_json::json!({"service":"aoitalk","alive":true})).into_response();
    }
    if host.workspace && scope.path.starts_with("/api/v2/workspace/") {
        return crate::workspace(host, scope, body).await;
    }
    let has_ui = host.web_catalog.is_some() || host.static_dir.is_some();
    // edition:personal begin sns
    if scope.path == "/operations/media/oauth/callback" && has_ui {
        if !host.media_oauth {
            return StatusCode::NOT_FOUND.into_response();
        }
        return if scope.method == Method::GET {
            media_oauth::callback(&scope)
        } else {
            StatusCode::METHOD_NOT_ALLOWED.into_response()
        };
    }
    // edition:personal end sns
    if has_ui && static_ui::matches(&scope) {
        return static_ui::serve(&host, scope).await;
    }
    host.execute(scope, body).await
}

pub struct Options {
    pub api: SocketAddr,
    pub web: Option<SocketAddr>,
    /// Serve `<store>/generations/<id>/client` and its Web releases by generation.
    pub web_generation: Option<String>,
    pub tls: Option<(PathBuf, PathBuf)>,
    pub static_dir: Option<PathBuf>,
    pub prefix: String,
    pub secret: Option<String>,
    /// Job and video listeners must expose only their own registered operations.
    pub workspace: bool,
}

// Unix permits two not-yet-listening sockets to bind to the same address
// with SO_REUSEADDR. Serialize the short option transitions within this
// process. The bound socket itself owns the reservation across the lifespan.
#[cfg(unix)]
fn socket_transition() -> io::Result<std::sync::MutexGuard<'static, ()>> {
    static TRANSITION: std::sync::Mutex<()> = std::sync::Mutex::new(());
    TRANSITION
        .lock()
        .map_err(|_| io::Error::other("socket transition failed"))
}

fn reserve(addr: SocketAddr) -> io::Result<Socket> {
    let socket = Socket::new(Domain::for_address(addr), Type::STREAM, Some(Protocol::TCP))?;
    #[cfg(windows)]
    socket.set_exclusive_address(true)?;
    #[cfg(unix)]
    let _transition = socket_transition()?;
    let address = addr.into();
    match socket.bind(&address) {
        Ok(()) => (),
        #[cfg(unix)]
        Err(error) if error.kind() == io::ErrorKind::AddrInUse => {
            // Reclaim a previous listener's TIME_WAIT port without leaving
            // the reservation shareable while the application initializes.
            socket.set_reuse_address(true)?;
            socket.bind(&address)?;
            socket.set_reuse_address(false)?;
        }
        Err(error) => return Err(error),
    }
    Ok(socket)
}

struct Listener {
    socket: Socket,
    runtime: Runtime,
    tls: Option<RustlsConfig>,
    handle: Handle<SocketAddr>,
}

impl Listener {
    fn listen(&self) -> io::Result<()> {
        #[cfg(unix)]
        {
            let _transition = socket_transition()?;
            // Linux checks TIME_WAIT again at listen, before accepting.
            self.socket.set_reuse_address(true)?;
            self.socket.listen(128)
        }
        #[cfg(not(unix))]
        self.socket.listen(128)
    }

    fn prepare(self) -> io::Result<impl Future<Output = io::Result<()>> + Send + 'static> {
        let router = Router::new()
            .fallback(entry)
            .with_state(self.runtime)
            .into_make_service_with_connect_info::<SocketAddr>();
        let server = axum_server::from_tcp(self.socket.into())?.handle(self.handle);
        Ok(async move {
            match self.tls {
                None => server.serve(router).await,
                Some(config) => {
                    server
                        .acceptor(RustlsAcceptor::new(config))
                        .serve(router)
                        .await
                }
            }
        })
    }
}

pub struct BoundServer {
    listeners: Vec<Listener>,
    closing: watch::Sender<bool>,
}

#[derive(Clone)]
pub struct Control {
    handles: Vec<Handle<SocketAddr>>,
    closing: watch::Sender<bool>,
}

impl Control {
    pub fn shutdown(&self) {
        self.shutdown_after(Duration::from_secs(5));
    }
    pub fn shutdown_after(&self, timeout: Duration) {
        self.closing.send_replace(true);
        for handle in &self.handles {
            handle.graceful_shutdown(Some(timeout))
        }
    }
}

impl BoundServer {
    pub async fn bind(
        options: Options,
        application: Arc<dyn Application>,
        table: Vec<Registration>,
    ) -> anyhow::Result<Self> {
        let tls = match options.tls {
            Some((cert, key)) => Some(RustlsConfig::from_pem_file(cert, key).await?),
            None => None,
        };
        let web_catalog = match (options.web_generation, &options.static_dir) {
            (Some(generation), Some(dir)) => {
                let dir = dir.clone();
                let catalog = tokio::task::spawn_blocking(move || {
                    web_catalog::Catalog::open(&dir, &generation)
                })
                .await??;
                Some(Arc::new(catalog))
            }
            (Some(_), None) => anyhow::bail!("Web世代の配信先がありません"),
            (None, _) => None,
        };
        let dir = if let Some(path) = options.static_dir.filter(|_| web_catalog.is_none()) {
            let dir = path.canonicalize()?;
            anyhow::ensure!(
                dir.join("index.html").is_file() && dir.join("assets").is_dir(),
                "Solidクライアントが見つかりません"
            );
            Some(Arc::new(dir))
        } else {
            None
        };
        // edition:personal begin sns
        let media_oauth = table.iter().any(|(_, method, path)| {
            method == "POST" && path == "/api/operations/media/oauth/callback"
        });
        // edition:personal end sns
        let index = Arc::new(Index::new(table));
        let prefix: Arc<str> = Arc::from(options.prefix.trim_end_matches('/'));
        let secret: Option<Arc<str>> = options.secret.map(Arc::from);
        let (closing, rx) = watch::channel(false);
        let mut listeners = Vec::new();
        for (web_port, addr) in [(false, Some(options.api)), (true, options.web)] {
            let Some(addr) = addr else { continue };
            if web_port {
                anyhow::ensure!(
                    web_catalog.is_some() || dir.is_some(),
                    "Webポートに配信するクライアントがありません"
                );
            }
            let socket = reserve(addr)?;
            let runtime = Runtime {
                application: application.clone(),
                operations: index.clone(),
                web_catalog: web_catalog.clone(),
                static_dir: dir.clone(),
                prefix: prefix.clone(),
                secret: secret.clone(),
                local: socket
                    .local_addr()?
                    .as_socket()
                    .ok_or_else(|| io::Error::other("missing TCP address"))?,
                tls: tls.is_some() && !web_port,
                web_port,
                // edition:personal begin sns
                media_oauth,
                // edition:personal end sns
                workspace: options.workspace,
                closing: rx.clone(),
            };
            listeners.push(Listener {
                socket,
                runtime,
                tls: if web_port { None } else { tls.clone() },
                handle: Handle::new(),
            });
        }
        Ok(Self { listeners, closing })
    }

    pub fn addresses(&self) -> Vec<SocketAddr> {
        self.listeners
            .iter()
            .map(|listener| listener.runtime.local)
            .collect()
    }
    pub fn control(&self) -> Control {
        Control {
            closing: self.closing.clone(),
            handles: self
                .listeners
                .iter()
                .map(|listener| listener.handle.clone())
                .collect(),
        }
    }
    /// This synchronous boundary runs after application startup. The caller
    /// may publish readiness only after every listen has succeeded. A failure
    /// drops all reservations without starting a single request handler.
    pub fn listen(self) -> io::Result<impl Future<Output = anyhow::Result<()>> + Send + 'static> {
        if !*self.closing.borrow() {
            for listener in &self.listeners {
                listener.listen()?;
            }
        }
        Ok(self.run())
    }

    pub fn serve(self) -> impl Future<Output = anyhow::Result<()>> + Send + 'static {
        let serving = self.listen();
        async move { serving?.await }
    }

    async fn run(self) -> anyhow::Result<()> {
        if *self.closing.borrow() {
            return Ok(());
        }
        let control = self.control();
        // Every listen succeeded, so readiness is published: only now verify
        // the retired backends' assets, which can take long on a full store.
        if let Some(catalog) = self
            .listeners
            .iter()
            .find_map(|listener| listener.runtime.web_catalog.as_ref())
        {
            catalog.start_retired();
        }
        // Register both sockets with Tokio before polling either accept loop.
        let pending = self
            .listeners
            .into_iter()
            .map(Listener::prepare)
            .collect::<io::Result<Vec<_>>>()?;
        let mut servers = tokio::task::JoinSet::new();
        for server in pending {
            servers.spawn(server);
        }
        let result = servers.join_next().await;
        control.shutdown();
        while let Some(other) = servers.join_next().await {
            other??;
        }
        if let Some(result) = result {
            result??;
        }
        Ok(())
    }
}

#[cfg(test)]
mod startup_tests {
    use super::*;

    struct NoRequests;
    impl Application for NoRequests {
        fn dispatch(&self, _: Scope, _: Channel) -> Completion {
            panic!("partially started listener dispatched a request")
        }
    }

    #[tokio::test]
    async fn failed_second_listen_drops_every_socket_before_dispatch() -> anyhow::Result<()> {
        let mut server = BoundServer::bind(
            Options {
                api: "127.0.0.1:0".parse()?,
                web: None,
                tls: None,
                web_generation: None,
                static_dir: None,
                prefix: String::new(),
                secret: None,
                workspace: false,
            },
            Arc::new(NoRequests),
            vec![],
        )
        .await?;
        let api = server.addresses()[0];
        // A datagram descriptor cannot transition to listening. This injects a
        // real OS error after the first successful listen, before any accept.
        server.listeners.push(Listener {
            socket: Socket::new(Domain::IPV4, Type::DGRAM, Some(Protocol::UDP))?,
            runtime: server.listeners[0].runtime.clone(),
            tls: None,
            handle: Handle::new(),
        });
        assert!(server.listen().is_err());
        assert_eq!(std::net::TcpListener::bind(api)?.local_addr()?, api);
        Ok(())
    }
}
