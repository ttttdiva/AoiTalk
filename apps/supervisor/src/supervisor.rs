//! Service state machine of the unified Windows supervisor.
//!
//! Semantics are a line-by-line port of `Supervisor` in the former
//! `scripts/windows_supervisor.py`:
//!
//! * Backend exit 0 is an intentional stop (stays stopped until a fresh
//!   `start-backend.json` request); exit 42 restarts after one second.
//! * Other exits back off `min(60, 2**min(failures, 6))` seconds.
//! * Backend start failures stop after [`BACKEND_START_FAILURE_LIMIT`]
//!   attempts until an explicit start request re-arms it.
//! * An existing listener on a managed port blocks the launch; no unrelated
//!   process is ever killed.
//! * READY requires both the probe and Job Object ownership of every managed
//!   listener (except the frontend port, reported separately).
//!
//! Side effects go through [`Platform`] so the transitions are testable.

use std::io;
use std::time::Duration;

use serde_json::{Value, json};

use crate::config::{SupervisorConfig, Svc};
use crate::status::as_float;

/// Consecutive Backend start failures before an explicit start is required.
pub const BACKEND_START_FAILURE_LIMIT: u32 = 3;
/// A service that never became ready is DEGRADED after this many seconds.
pub const STARTUP_GRACE_SECONDS: f64 = 180.0;
/// Main loop period.
pub const TICK: Duration = Duration::from_secs(2);

/// Readiness targets; Frontend is served by the Backend process tree.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Target {
    Service(Svc),
    Frontend,
}

/// A running child as seen by the state machine.
pub trait ManagedChild {
    fn pid(&self) -> u32;
    /// Exit code once exited.
    fn poll(&mut self) -> Option<i64>;
    fn owns_pid(&self, pid: u32) -> bool;
    /// Close the Job Object and reap the child.
    fn close(&mut self);
    /// Wait for exit; `None` on timeout or a second interrupt.
    fn wait_exit(
        &mut self,
        timeout: Duration,
        interrupted: &mut dyn FnMut() -> bool,
    ) -> Option<i64>;
}

/// Outcome of the authenticated graceful Backend shutdown helper.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum GracefulStop {
    Accepted,
    Refused,
    Unavailable,
}

/// Every side effect of the state machine.
pub trait Platform {
    type Child: ManagedChild;
    /// Monotonic seconds.
    fn monotonic(&self) -> f64;
    /// Unix seconds.
    fn wall_time(&self) -> f64;
    fn tcp_open(&self, port: u16) -> bool;
    fn launch(&self, svc: Svc) -> anyhow::Result<Self::Child>;
    fn listener_owned(&self, port: u16, child: &Self::Child) -> bool;
    fn ready(&self, target: Target, child: Option<&Self::Child>) -> bool;
    fn read_request(&self) -> Option<Value>;
    fn write_status(&self, status: &Value) -> io::Result<()>;
    fn note(&self, name: &str, message: &str);
    fn new_epoch(&self) -> String;
    fn set_title(&self);
    /// Take a pending Ctrl+C.
    fn interrupted(&self) -> bool;
    fn graceful_backend_stop(&self) -> GracefulStop;
    /// Run the verified plugin stop command; returns its exit code.
    fn stop_plugin(&self) -> anyhow::Result<i64>;
    fn sleep(&self, duration: Duration);
}

/// Supervision state of one service.
#[derive(Debug)]
pub struct Service<C> {
    pub svc: Svc,
    pub desired: bool,
    pub child: Option<C>,
    pub epoch: Option<String>,
    pub state: &'static str,
    pub started: f64,
    pub next_start: f64,
    pub failures: u32,
    pub ready_once: bool,
    pub last_exit: Option<i64>,
}

impl<C> Service<C> {
    fn new(svc: Svc) -> Self {
        Self {
            svc,
            desired: true,
            child: None,
            epoch: None,
            state: "starting",
            started: 0.0,
            next_start: 0.0,
            failures: 0,
            ready_once: false,
            last_exit: None,
        }
    }
}

fn backoff(failures: u32) -> f64 {
    f64::from(2u32.pow(failures.min(6))).min(60.0)
}

/// The supervisor: five services plus the derived Frontend state.
pub struct Supervisor<P: Platform> {
    pub platform: P,
    pub config: SupervisorConfig,
    pub services: Vec<Service<P::Child>>,
    pub last_request: Option<String>,
    pub frontend: &'static str,
    pub stopping: bool,
    pub created: f64,
    last_summary: Option<Vec<(String, String)>>,
}

impl<P: Platform> Supervisor<P> {
    pub fn new(platform: P, config: SupervisorConfig, created: f64) -> Self {
        Self {
            platform,
            config,
            services: Svc::ALL.into_iter().map(Service::new).collect(),
            last_request: None,
            frontend: "starting",
            stopping: false,
            created,
            last_summary: None,
        }
    }

    fn index(svc: Svc) -> usize {
        Svc::ALL.iter().position(|s| *s == svc).unwrap_or(0)
    }

    pub fn service(&self, svc: Svc) -> &Service<P::Child> {
        &self.services[Self::index(svc)]
    }

    pub fn service_mut(&mut self, svc: Svc) -> &mut Service<P::Child> {
        &mut self.services[Self::index(svc)]
    }

    fn transition(&mut self, svc: Svc, state: &'static str, detail: &str) {
        let service = &mut self.services[Self::index(svc)];
        if service.state != state {
            service.state = state;
            let message = if detail.is_empty() {
                state.to_ascii_uppercase()
            } else {
                format!("{} {detail}", state.to_ascii_uppercase())
            };
            self.platform.note(svc.as_str(), &message);
        }
    }

    /// Status document (see [`crate::status`]).
    pub fn status_document(&self) -> Value {
        let mut services = serde_json::Map::new();
        for s in &self.services {
            services.insert(
                s.svc.as_str().to_string(),
                json!({
                    "state": s.state,
                    "desired": s.desired,
                    "epoch": s.epoch,
                    "pid": s.child.as_ref().map(ManagedChild::pid),
                    "last_exit": s.last_exit,
                }),
            );
        }
        services.insert(
            "Frontend".into(),
            json!({"state": self.frontend, "desired": self.service(Svc::Backend).desired}),
        );
        json!({
            "schema": 1,
            "pid": std::process::id(),
            "created": self.created,
            "updated": self.platform.wall_time(),
            "request": self.last_request,
            "services": Value::Object(services),
        })
    }

    pub fn publish(&mut self) {
        let document = self.status_document();
        if let Err(error) = self.platform.write_status(&document) {
            if error.kind() == io::ErrorKind::PermissionDenied {
                self.platform
                    .note("Supervisor", "Status file temporarily busy; will retry");
            } else {
                self.platform
                    .note("Supervisor", &format!("Status file write failed: {error}"));
            }
        }
        let mut summary: Vec<(String, String)> = self
            .services
            .iter()
            .map(|s| (s.svc.as_str().to_string(), s.state.to_string()))
            .collect();
        summary.push(("Frontend".into(), self.frontend.to_string()));
        if self.last_summary.as_ref() != Some(&summary) {
            let line = summary
                .iter()
                .map(|(name, state)| format!("{name}={}", state.to_ascii_uppercase()))
                .collect::<Vec<_>>()
                .join(" | ");
            self.platform.note("Supervisor", &line);
            self.last_summary = Some(summary);
        }
    }

    /// Apply a fresh `start-backend.json` request once per id.
    pub fn consume_request(&mut self) {
        let Some(Value::Object(request)) = self.platform.read_request() else {
            return;
        };
        let Some(Value::String(id)) = request.get("id") else {
            return;
        };
        if self.last_request.as_deref() == Some(id.as_str()) {
            return;
        }
        self.last_request = Some(id.clone());
        // The file can remain after a crash; requests older than five
        // minutes must not wake a deliberately stopped application.
        let created = request.get("created").map_or(Some(0.0), as_float);
        let fresh = created.is_some_and(|created| {
            let age = self.platform.wall_time() - created;
            (-5.0..=300.0).contains(&age)
        });
        if fresh {
            let service = self.service(Svc::Backend);
            if !service.desired || service.child.is_none() {
                self.platform.note("Supervisor", "Backend start requested");
            }
            let service = self.service_mut(Svc::Backend);
            if !service.desired {
                service.failures = 0;
            }
            service.desired = true;
            service.next_start = 0.0;
        }
    }

    fn fail_backend(&mut self) {
        let service = self.service_mut(Svc::Backend);
        service.desired = false;
        service.ready_once = false;
        self.transition(
            Svc::Backend,
            "failed",
            "startup retries exhausted; explicit start required",
        );
    }

    /// One supervision step for one service.
    pub fn tick(&mut self, svc: Svc) {
        let now = self.platform.monotonic();
        let i = Self::index(svc);
        let backend = svc == Svc::Backend;

        let exited = match self.services[i].child.as_mut() {
            Some(child) => child.poll(),
            None => None,
        };
        if let Some(code) = exited {
            let service = &mut self.services[i];
            if let Some(mut child) = service.child.take() {
                child.close();
            }
            service.last_exit = Some(code);
            service.epoch = None;
            self.platform
                .note(svc.as_str(), &format!("process exited code={code}"));
            let service = &mut self.services[i];
            if backend && code == 0 {
                service.desired = false;
            }
            if service.ready_once {
                service.failures = 0;
            }
            if !backend || !service.ready_once {
                service.failures += 1;
            }
            if backend && service.desired && service.failures >= BACKEND_START_FAILURE_LIMIT {
                self.fail_backend();
                return;
            }
            let service = &mut self.services[i];
            service.next_start = now
                + if backend && code == 42 {
                    1.0
                } else {
                    backoff(service.failures)
                };
            service.ready_once = false;
            let state = if service.desired {
                "retrying"
            } else {
                "stopped"
            };
            self.transition(svc, state, "");
        }

        if !self.services[i].desired {
            if self.services[i].state != "failed" {
                self.transition(svc, "stopped", "");
            }
            return;
        }

        if self.services[i].child.is_none() {
            if now < self.services[i].next_start {
                return;
            }
            let occupied: Vec<u16> = self
                .config
                .managed_ports(svc)
                .into_iter()
                .filter(|port| self.platform.tcp_open(*port))
                .collect();
            if !occupied.is_empty() {
                self.transition(
                    svc,
                    "blocked",
                    &format!("existing listener on {occupied:?}; no process killed"),
                );
                self.services[i].next_start = now + 5.0;
                return;
            }
            match self.platform.launch(svc) {
                Ok(child) => {
                    let pid = child.pid();
                    let epoch = self.platform.new_epoch();
                    let service = &mut self.services[i];
                    service.child = Some(child);
                    service.epoch = Some(epoch);
                    service.started = now;
                    service.ready_once = false;
                    self.transition(svc, "starting", &format!("pid={pid}"));
                    self.platform
                        .note(svc.as_str(), &format!("launched pid={pid}"));
                }
                Err(error) => {
                    self.services[i].failures += 1;
                    self.platform
                        .note(svc.as_str(), &format!("launch failed: {error:#}"));
                    if backend && self.services[i].failures >= BACKEND_START_FAILURE_LIMIT {
                        self.services[i].desired = false;
                        self.transition(
                            svc,
                            "failed",
                            "startup retries exhausted; explicit start required",
                        );
                        return;
                    }
                    let service = &mut self.services[i];
                    service.next_start = now + backoff(service.failures);
                    self.transition(svc, "retrying", "LaunchError");
                    return;
                }
            }
        }

        let frontend_port = self.config.frontend_port;
        let owned = {
            let service = &self.services[i];
            let child = service.child.as_ref();
            child.is_some_and(|child| {
                self.config
                    .managed_ports(svc)
                    .into_iter()
                    .filter(|port| *port != frontend_port)
                    .all(|port| self.platform.listener_owned(port, child))
                    && self.platform.ready(Target::Service(svc), Some(child))
            })
        };
        if owned {
            let service = &mut self.services[i];
            service.ready_once = true;
            service.failures = 0;
            self.transition(svc, "ready", "");
        } else if self.services[i].ready_once
            || now - self.services[i].started >= STARTUP_GRACE_SECONDS
        {
            // Do not kill a live worker merely because a probe timed out:
            // there may be in-flight requests. Exits are recovered separately.
            self.transition(svc, "degraded", "");
        } else {
            self.transition(svc, "starting", "");
        }
    }

    pub fn tick_all(&mut self) {
        self.consume_request();
        for svc in Svc::ALL {
            self.tick(svc);
        }
        let backend = self.service(Svc::Backend);
        self.frontend = match backend.child.as_ref() {
            None if backend.desired => "starting",
            None if backend.state == "failed" => "failed",
            None => "stopped",
            Some(child) => {
                if self
                    .platform
                    .listener_owned(self.config.frontend_port, child)
                    && self.platform.ready(Target::Frontend, None)
                {
                    "ready"
                } else if backend.ready_once {
                    "degraded"
                } else {
                    "starting"
                }
            }
        };
        self.platform.set_title();
        self.publish();
    }

    /// Ask the Backend to stop through its authenticated admin API.
    /// Returns `true` when the supervisor may exit.
    pub fn stop_backend_gracefully(&mut self) -> bool {
        let i = Self::index(Svc::Backend);
        let Some(child) = self.services[i].child.as_mut() else {
            return true;
        };
        if child.poll().is_some() {
            return true;
        }
        let owned = self.services[i].child.as_ref().is_some_and(|child| {
            self.platform
                .listener_owned(self.config.backend_port, child)
        });
        if !owned {
            self.platform.note(
                "Supervisor",
                "Backend is still starting or ownership cannot be verified; stop deferred.",
            );
            return false;
        }
        match self.platform.graceful_backend_stop() {
            GracefulStop::Accepted => {}
            GracefulStop::Unavailable => {
                self.platform.note(
                    "Supervisor",
                    "Graceful backend shutdown unavailable; no process was terminated.",
                );
                return false;
            }
            GracefulStop::Refused => {
                self.platform.note(
                    "Supervisor",
                    "Backend refused graceful shutdown (busy or unavailable); supervisor remains running.",
                );
                return false;
            }
        }
        self.services[i].desired = false;
        let platform = &self.platform;
        let mut forced = false;
        let mut interrupted = || {
            forced = forced || platform.interrupted();
            forced
        };
        let exited = self.services[i]
            .child
            .as_mut()
            .and_then(|child| child.wait_exit(Duration::from_secs(60), &mut interrupted));
        if exited.is_some() {
            return true;
        }
        if forced {
            // A second Ctrl+C while waiting closes the owned jobs (the former
            // KeyboardInterrupt escaping the wait did the same).
            self.platform
                .note("Supervisor", "Second interrupt; closing owned services");
            return true;
        }
        self.platform.note(
            "Supervisor",
            "Backend accepted shutdown but has not exited; supervisor remains running.",
        );
        false
    }

    /// Stop everything: verified plugin stop first, then close every job.
    pub fn close(&mut self) {
        self.stopping = true;
        let plugin_alive = self
            .service_mut(Svc::Plugin)
            .child
            .as_mut()
            .is_some_and(|child| child.poll().is_none());
        if plugin_alive {
            match self.platform.stop_plugin() {
                Ok(code) => self
                    .platform
                    .note("Plugin", &format!("verified stop command exit={code}")),
                Err(error) => self
                    .platform
                    .note("Plugin", &format!("stop command failed: {error:#}")),
            }
        }
        for service in self.services.iter_mut().rev() {
            if let Some(mut child) = service.child.take() {
                child.close();
            }
            service.epoch = None;
            service.state = "stopped";
            service.desired = false;
        }
        self.frontend = "stopped";
        self.publish();
    }

    /// Main loop: tick every two seconds; Ctrl+C requests a graceful stop.
    pub fn run(&mut self) {
        self.platform.set_title();
        self.platform.note(
            "Supervisor",
            "Starting all AoiTalk services in one console; Ctrl+C requests graceful shutdown.",
        );
        'outer: loop {
            self.tick_all();
            let mut waited = Duration::ZERO;
            while waited < TICK {
                if self.platform.interrupted() {
                    self.platform.note("Supervisor", "Graceful stop requested");
                    if self.stop_backend_gracefully() {
                        break 'outer;
                    }
                    break;
                }
                let step = Duration::from_millis(100);
                self.platform.sleep(step);
                waited += step;
            }
        }
        self.close();
    }
}
