//! State machine tests: ports of `tests/test_windows_supervisor.py` plus the
//! remaining transitions of the former Python `Supervisor`.

use std::cell::{Cell, RefCell};
use std::io;
use std::rc::Rc;
use std::time::Duration;

use serde_json::{Value, json};

use crate::config::{SupervisorConfig, Svc};
use crate::supervisor::{
    BACKEND_START_FAILURE_LIMIT, GracefulStop, ManagedChild, Platform, Supervisor, Target,
};

#[derive(Debug)]
struct FakeChild {
    pid: u32,
    exit: Rc<Cell<Option<i64>>>,
    closed: Rc<Cell<u32>>,
    exit_on_wait: Option<i64>,
}

impl ManagedChild for FakeChild {
    fn pid(&self) -> u32 {
        self.pid
    }
    fn poll(&mut self) -> Option<i64> {
        self.exit.get()
    }
    fn owns_pid(&self, pid: u32) -> bool {
        pid == self.pid
    }
    fn close(&mut self) {
        self.closed.set(self.closed.get() + 1);
    }
    fn wait_exit(&mut self, _: Duration, interrupted: &mut dyn FnMut() -> bool) -> Option<i64> {
        if self.exit_on_wait.is_none() {
            let _ = interrupted();
        }
        self.exit_on_wait
    }
}

/// Handles to a child created by a test (or by the fake launcher).
#[derive(Clone, Default)]
struct ChildHandles {
    exit: Rc<Cell<Option<i64>>>,
    closed: Rc<Cell<u32>>,
}

fn child(pid: u32, exit: Option<i64>) -> (FakeChild, ChildHandles) {
    let handles = ChildHandles::default();
    handles.exit.set(exit);
    (
        FakeChild {
            pid,
            exit: Rc::clone(&handles.exit),
            closed: Rc::clone(&handles.closed),
            exit_on_wait: Some(0),
        },
        handles,
    )
}

struct Fake {
    now: Cell<f64>,
    wall: Cell<f64>,
    tcp_open: Cell<bool>,
    launches: RefCell<Vec<Svc>>,
    launch_error: Cell<bool>,
    listener_owned: Cell<bool>,
    ready: Cell<bool>,
    frontend_ready: Cell<bool>,
    request: RefCell<Option<Value>>,
    statuses: RefCell<Vec<Value>>,
    write_error: Cell<Option<io::ErrorKind>>,
    notes: RefCell<Vec<(String, String)>>,
    interrupts: Cell<u32>,
    graceful: Cell<GracefulStop>,
    graceful_calls: Cell<u32>,
    plugin_stops: Cell<u32>,
    exit_on_wait: Cell<Option<i64>>,
}

impl Default for Fake {
    fn default() -> Self {
        Self {
            now: Cell::new(1_000.0),
            wall: Cell::new(1_766_000_000.0),
            tcp_open: Cell::new(false),
            launches: RefCell::new(Vec::new()),
            launch_error: Cell::new(false),
            listener_owned: Cell::new(true),
            ready: Cell::new(false),
            frontend_ready: Cell::new(false),
            request: RefCell::new(None),
            statuses: RefCell::new(Vec::new()),
            write_error: Cell::new(None),
            notes: RefCell::new(Vec::new()),
            interrupts: Cell::new(0),
            graceful: Cell::new(GracefulStop::Accepted),
            graceful_calls: Cell::new(0),
            plugin_stops: Cell::new(0),
            exit_on_wait: Cell::new(Some(0)),
        }
    }
}

impl Platform for Fake {
    type Child = FakeChild;
    fn monotonic(&self) -> f64 {
        self.now.get()
    }
    fn wall_time(&self) -> f64 {
        self.wall.get()
    }
    fn tcp_open(&self, _: u16) -> bool {
        self.tcp_open.get()
    }
    fn launch(&self, svc: Svc) -> anyhow::Result<FakeChild> {
        self.launches.borrow_mut().push(svc);
        if self.launch_error.get() {
            anyhow::bail!("test");
        }
        let (mut child, _) = child(100 + self.launches.borrow().len() as u32, None);
        child.exit_on_wait = self.exit_on_wait.get();
        Ok(child)
    }
    fn listener_owned(&self, _: u16, _: &FakeChild) -> bool {
        self.listener_owned.get()
    }
    fn ready(&self, target: Target, _: Option<&FakeChild>) -> bool {
        match target {
            Target::Frontend => self.frontend_ready.get(),
            Target::Service(_) => self.ready.get(),
        }
    }
    fn read_request(&self) -> Option<Value> {
        self.request.borrow().clone()
    }
    fn write_status(&self, status: &Value) -> io::Result<()> {
        if let Some(kind) = self.write_error.get() {
            return Err(kind.into());
        }
        self.statuses.borrow_mut().push(status.clone());
        Ok(())
    }
    fn note(&self, name: &str, message: &str) {
        self.notes.borrow_mut().push((name.into(), message.into()));
    }
    fn new_epoch(&self) -> String {
        format!("epoch-{}", self.launches.borrow().len())
    }
    fn set_title(&self) {}
    fn interrupted(&self) -> bool {
        let pending = self.interrupts.get();
        if pending > 0 {
            self.interrupts.set(pending - 1);
        }
        pending > 0
    }
    fn graceful_backend_stop(&self) -> GracefulStop {
        self.graceful_calls.set(self.graceful_calls.get() + 1);
        self.graceful.get()
    }
    fn stop_plugin(&self) -> anyhow::Result<i64> {
        self.plugin_stops.set(self.plugin_stops.get() + 1);
        Ok(0)
    }
    fn sleep(&self, duration: Duration) {
        self.now.set(self.now.get() + duration.as_secs_f64());
    }
}

fn config() -> SupervisorConfig {
    SupervisorConfig {
        schema: 1,
        root: "C:\\unused".into(),
        backend_port: 3000,
        frontend_port: 3002,
        gemini_port: 8777,
        worker_port: 8768,
        searxng_port: 8888,
        gateway_root: "D:\\Gateway".into(),
        gemini_state_root: "D:\\State".into(),
        public_origin: "https://example.com".into(),
        task_name: "AoiTalk".into(),
    }
}

fn supervisor() -> Supervisor<Fake> {
    Supervisor::new(Fake::default(), config(), 1_765_999_000.5)
}

fn attach(v: &mut Supervisor<Fake>, svc: Svc, exit: Option<i64>) -> ChildHandles {
    let (child, handles) = child(42, exit);
    v.service_mut(svc).child = Some(child);
    handles
}

fn noted(v: &Supervisor<Fake>, name: &str, message: &str) -> bool {
    v.platform
        .notes
        .borrow()
        .iter()
        .any(|(n, m)| n == name && m == message)
}

#[test]
fn graceful_backend_exit_stays_stopped() {
    let mut v = supervisor();
    let handles = attach(&mut v, Svc::Backend, Some(0));
    v.tick(Svc::Backend);
    let service = v.service(Svc::Backend);
    assert!(!service.desired);
    assert_eq!(service.state, "stopped");
    assert_eq!(service.last_exit, Some(0));
    assert!(service.epoch.is_none());
    assert_eq!(handles.closed.get(), 1);
    assert!(v.platform.launches.borrow().is_empty());
    assert!(noted(&v, "Backend", "process exited code=0"));
}

#[test]
fn backend_restart_code_and_worker_crash_retry() {
    for (svc, code, delay) in [(Svc::Backend, 42, 1.0), (Svc::Worker, 1, 2.0)] {
        let mut v = supervisor();
        let handles = attach(&mut v, svc, Some(code));
        v.tick(svc);
        let service = v.service(svc);
        assert!(service.desired);
        assert_eq!(service.state, "retrying");
        assert!(service.next_start > 0.0);
        assert_eq!(service.next_start, 1_000.0 + delay);
        assert_eq!(handles.closed.get(), 1);
        assert!(v.platform.launches.borrow().is_empty());
        // Nothing relaunches before the back-off expires.
        v.platform.now.set(1_000.0 + delay - 0.1);
        v.tick(svc);
        assert!(v.platform.launches.borrow().is_empty());
        v.platform.now.set(1_000.0 + delay);
        v.tick(svc);
        assert_eq!(*v.platform.launches.borrow(), vec![svc]);
    }
}

#[test]
fn worker_backoff_grows_and_caps_at_sixty_seconds() {
    let mut v = supervisor();
    let mut delays = Vec::new();
    for _ in 0..8 {
        attach(&mut v, Svc::Worker, Some(1));
        v.tick(Svc::Worker);
        delays.push(v.service(Svc::Worker).next_start - v.platform.now.get());
    }
    assert_eq!(delays, [2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0, 60.0]);
    assert_eq!(v.service(Svc::Worker).state, "retrying");
    assert!(
        v.service(Svc::Worker).desired,
        "only Backend has a failure limit"
    );
}

#[test]
fn existing_listener_blocks_launch_not_killed() {
    let mut v = supervisor();
    v.platform.tcp_open.set(true);
    v.tick(Svc::Worker);
    assert_eq!(v.service(Svc::Worker).state, "blocked");
    assert_eq!(v.service(Svc::Worker).next_start, 1_005.0);
    assert!(v.platform.launches.borrow().is_empty());
    assert!(noted(
        &v,
        "Worker",
        "BLOCKED existing listener on [8768]; no process killed"
    ));
    // SearXNG and Plugin own no ports and are never blocked.
    v.tick(Svc::SearXNG);
    assert_eq!(*v.platform.launches.borrow(), vec![Svc::SearXNG]);
}

#[test]
fn backend_request_reactivates_stopped_backend() {
    let mut v = supervisor();
    v.service_mut(Svc::Backend).desired = false;
    let wall = v.platform.wall.get();
    *v.platform.request.borrow_mut() = Some(json!({"id": "request", "created": wall}));
    v.consume_request();
    assert!(v.service(Svc::Backend).desired);
    assert_eq!(v.last_request.as_deref(), Some("request"));
    assert!(noted(&v, "Supervisor", "Backend start requested"));
    v.service_mut(Svc::Backend).desired = false;
    v.consume_request();
    assert!(
        !v.service(Svc::Backend).desired,
        "the same request id is applied once"
    );
}

#[test]
fn stale_request_does_not_wake_stopped_backend() {
    let wall = Fake::default().wall.get();
    for request in [
        json!({"id": "old", "created": 0}),
        json!({"id": "missing-created"}),
        json!({"id": "null-created", "created": null}),
        json!({"id": "future", "created": wall + 6.0}),
        json!({"id": "expired", "created": wall - 301.0}),
        json!({"id": 7, "created": wall}),
        json!(["id", "created"]),
    ] {
        let mut v = supervisor();
        v.service_mut(Svc::Backend).desired = false;
        *v.platform.request.borrow_mut() = Some(request.clone());
        v.consume_request();
        assert!(!v.service(Svc::Backend).desired, "{request}");
    }
    let mut v = supervisor();
    v.service_mut(Svc::Backend).desired = false;
    *v.platform.request.borrow_mut() =
        Some(json!({"id": "s", "created": (wall - 299.0).to_string()}));
    v.consume_request();
    assert!(
        v.service(Svc::Backend).desired,
        "numeric strings are accepted like float()"
    );
}

#[test]
fn ready_probe_cannot_adopt_unrelated_worker() {
    let mut v = supervisor();
    attach(&mut v, Svc::Worker, None);
    v.service_mut(Svc::Worker).started = v.platform.now.get();
    v.platform.listener_owned.set(false);
    v.platform.ready.set(true);
    v.tick(Svc::Worker);
    assert_ne!(v.service(Svc::Worker).state, "ready");
    assert_eq!(v.service(Svc::Worker).state, "starting");
}

#[test]
fn ready_requires_ownership_and_probe_then_degrades_without_killing() {
    let mut v = supervisor();
    v.tick(Svc::Worker);
    assert_eq!(v.service(Svc::Worker).epoch.as_deref(), Some("epoch-1"));
    assert_eq!(v.service(Svc::Worker).state, "starting");
    v.platform.ready.set(true);
    v.service_mut(Svc::Worker).failures = 3;
    v.tick(Svc::Worker);
    assert_eq!(v.service(Svc::Worker).state, "ready");
    assert_eq!(v.service(Svc::Worker).failures, 0);
    v.platform.ready.set(false);
    v.tick(Svc::Worker);
    assert_eq!(v.service(Svc::Worker).state, "degraded");
    assert!(
        v.service(Svc::Worker).child.is_some(),
        "a probe timeout never kills"
    );
    assert_eq!(v.platform.launches.borrow().len(), 1);
}

#[test]
fn never_ready_service_degrades_after_startup_grace() {
    let mut v = supervisor();
    v.tick(Svc::Gemini);
    v.platform.now.set(1_000.0 + 179.0);
    v.tick(Svc::Gemini);
    assert_eq!(v.service(Svc::Gemini).state, "starting");
    v.platform.now.set(1_000.0 + 180.0);
    v.tick(Svc::Gemini);
    assert_eq!(v.service(Svc::Gemini).state, "degraded");
}

#[test]
fn backend_crash_after_ready_does_not_count_toward_limit() {
    let mut v = supervisor();
    let handles = attach(&mut v, Svc::Backend, None);
    v.platform.ready.set(true);
    v.tick(Svc::Backend);
    assert!(v.service(Svc::Backend).ready_once);
    handles.exit.set(Some(1));
    v.tick(Svc::Backend);
    let service = v.service(Svc::Backend);
    assert_eq!(service.failures, 0);
    assert_eq!(service.state, "retrying");
    assert_eq!(service.next_start, 1_001.0);
    assert!(!service.ready_once);
}

#[test]
fn backend_startup_failures_stop_after_limit_and_explicit_start_rearms() {
    let mut v = supervisor();
    for _ in 0..BACKEND_START_FAILURE_LIMIT {
        attach(&mut v, Svc::Backend, Some(1));
        v.tick(Svc::Backend);
        assert!(v.platform.launches.borrow().is_empty());
    }
    assert_eq!(v.service(Svc::Backend).state, "failed");
    assert!(!v.service(Svc::Backend).desired);
    assert!(noted(
        &v,
        "Backend",
        "FAILED startup retries exhausted; explicit start required"
    ));
    v.platform.now.set(10_000.0);
    v.tick(Svc::Backend);
    assert!(v.platform.launches.borrow().is_empty());
    assert_eq!(v.service(Svc::Backend).state, "failed");
    let wall = v.platform.wall.get();
    *v.platform.request.borrow_mut() = Some(json!({"id": "new-start", "created": wall}));
    v.consume_request();
    let service = v.service(Svc::Backend);
    assert!(service.desired && service.failures == 0);
    assert_eq!(service.next_start, 0.0);
    v.tick(Svc::Backend);
    assert_eq!(*v.platform.launches.borrow(), vec![Svc::Backend]);
}

#[test]
fn backend_launch_errors_are_also_bounded() {
    let mut v = supervisor();
    v.platform.launch_error.set(true);
    for _ in 0..BACKEND_START_FAILURE_LIMIT {
        v.service_mut(Svc::Backend).next_start = 0.0;
        v.tick(Svc::Backend);
    }
    let service = v.service(Svc::Backend);
    assert!(service.state == "failed" && !service.desired);
    assert_eq!(
        v.platform.launches.borrow().len(),
        BACKEND_START_FAILURE_LIMIT as usize
    );
    assert!(noted(&v, "Backend", "launch failed: test"));
}

#[test]
fn worker_launch_error_retries_with_backoff() {
    let mut v = supervisor();
    v.platform.launch_error.set(true);
    v.tick(Svc::Worker);
    let service = v.service(Svc::Worker);
    assert_eq!(service.state, "retrying");
    assert_eq!(service.failures, 1);
    assert_eq!(service.next_start, 1_002.0);
    assert!(service.desired);
}

#[test]
fn tick_all_publishes_python_compatible_status() {
    let mut v = supervisor();
    let wall = v.platform.wall.get();
    *v.platform.request.borrow_mut() = Some(json!({"id": "r1", "created": wall}));
    v.platform.ready.set(true);
    v.platform.frontend_ready.set(true);
    v.tick_all();
    let status = v.platform.statuses.borrow().last().cloned().unwrap();
    assert_eq!(status["schema"], 1);
    assert_eq!(status["pid"], std::process::id());
    assert_eq!(status["created"], 1_765_999_000.5);
    assert_eq!(status["updated"], wall);
    assert_eq!(status["request"], "r1");
    for svc in Svc::ALL {
        let entry = &status["services"][svc.as_str()];
        assert_eq!(entry["state"], "ready", "{svc:?}");
        assert_eq!(entry["desired"], true);
        assert!(
            entry["epoch"]
                .as_str()
                .is_some_and(|e| e.starts_with("epoch-"))
        );
        assert!(entry["pid"].as_u64().is_some());
        assert_eq!(entry["last_exit"], Value::Null);
    }
    assert_eq!(
        status["services"]["Frontend"],
        json!({"state": "ready", "desired": true})
    );
    let summary = "Backend=READY | Gemini=READY | Worker=READY | SearXNG=READY | Plugin=READY | Frontend=READY";
    assert!(noted(&v, "Supervisor", summary));
    v.tick_all();
    let summaries = v
        .platform
        .notes
        .borrow()
        .iter()
        .filter(|(n, m)| n == "Supervisor" && m == summary)
        .count();
    assert_eq!(summaries, 1, "unchanged summary is logged once");
}

#[test]
fn frontend_state_follows_backend() {
    let mut v = supervisor();
    v.platform.launch_error.set(true);
    v.tick_all();
    assert_eq!(v.frontend, "starting");
    v.platform.launch_error.set(false);
    v.platform.now.set(2_000.0);
    v.tick_all();
    assert_eq!(v.frontend, "starting", "not ready yet");
    v.platform.ready.set(true);
    v.tick_all();
    assert_eq!(
        v.frontend, "degraded",
        "backend ready, frontend probe failing"
    );
    v.platform.frontend_ready.set(true);
    v.tick_all();
    assert_eq!(v.frontend, "ready");
    v.platform.listener_owned.set(false);
    v.tick_all();
    assert_eq!(
        v.frontend, "degraded",
        "unowned frontend listener is not ready"
    );

    let mut v = supervisor();
    v.service_mut(Svc::Backend).desired = false;
    v.tick_all();
    assert_eq!(v.frontend, "stopped");
    v.service_mut(Svc::Backend).state = "failed";
    v.tick_all();
    assert_eq!(v.frontend, "failed");
    assert_eq!(
        v.platform.statuses.borrow().last().unwrap()["services"]["Frontend"]["desired"],
        false
    );
}

#[test]
fn busy_status_file_is_retried_later() {
    let mut v = supervisor();
    v.platform
        .write_error
        .set(Some(io::ErrorKind::PermissionDenied));
    v.publish();
    assert!(noted(
        &v,
        "Supervisor",
        "Status file temporarily busy; will retry"
    ));
}

#[test]
fn graceful_stop_requires_owned_listener_and_acceptance() {
    let mut v = supervisor();
    assert!(v.stop_backend_gracefully(), "no backend child");

    let handles = attach(&mut v, Svc::Backend, Some(0));
    assert!(v.stop_backend_gracefully(), "already exited");
    handles.exit.set(None);

    v.platform.listener_owned.set(false);
    assert!(!v.stop_backend_gracefully());
    assert!(noted(
        &v,
        "Supervisor",
        "Backend is still starting or ownership cannot be verified; stop deferred."
    ));
    assert_eq!(v.platform.graceful_calls.get(), 0);

    v.platform.listener_owned.set(true);
    v.platform.graceful.set(GracefulStop::Refused);
    assert!(!v.stop_backend_gracefully());
    v.platform.graceful.set(GracefulStop::Unavailable);
    assert!(!v.stop_backend_gracefully());
    assert!(v.service(Svc::Backend).desired);

    v.platform.graceful.set(GracefulStop::Accepted);
    v.service_mut(Svc::Backend)
        .child
        .as_mut()
        .unwrap()
        .exit_on_wait = None;
    assert!(!v.stop_backend_gracefully(), "accepted but still running");
    assert!(!v.service(Svc::Backend).desired);
    v.platform.interrupts.set(1);
    assert!(v.stop_backend_gracefully(), "second Ctrl+C closes the jobs");

    v.service_mut(Svc::Backend)
        .child
        .as_mut()
        .unwrap()
        .exit_on_wait = Some(0);
    assert!(v.stop_backend_gracefully());
}

#[test]
fn close_stops_plugin_first_and_everything_after() {
    let mut v = supervisor();
    let plugin = attach(&mut v, Svc::Plugin, None);
    let backend = attach(&mut v, Svc::Backend, None);
    v.service_mut(Svc::Backend).epoch = Some("e".into());
    v.close();
    assert_eq!(v.platform.plugin_stops.get(), 1);
    assert!(noted(&v, "Plugin", "verified stop command exit=0"));
    assert_eq!((plugin.closed.get(), backend.closed.get()), (1, 1));
    for svc in Svc::ALL {
        let service = v.service(svc);
        assert!(service.child.is_none() && service.epoch.is_none() && !service.desired);
        assert_eq!(service.state, "stopped");
    }
    let status = v.platform.statuses.borrow().last().cloned().unwrap();
    assert_eq!(status["services"]["Frontend"]["state"], "stopped");
    assert!(v.stopping);

    let mut v = supervisor();
    attach(&mut v, Svc::Plugin, Some(1));
    v.close();
    assert_eq!(
        v.platform.plugin_stops.get(),
        0,
        "exited plugin needs no stop command"
    );
}

#[test]
fn run_loop_stops_on_interrupt_after_graceful_backend_exit() {
    let mut v = supervisor();
    v.platform.interrupts.set(1);
    v.run();
    assert_eq!(v.platform.graceful_calls.get(), 1);
    assert!(noted(&v, "Supervisor", "Graceful stop requested"));
    assert_eq!(v.platform.launches.borrow().len(), 5);
    for svc in Svc::ALL {
        assert_eq!(v.service(svc).state, "stopped");
    }
}

#[test]
fn refused_stop_keeps_services_supervised() {
    let mut v = supervisor();
    v.platform.graceful.set(GracefulStop::Refused);
    v.tick_all();
    assert!(!v.stop_backend_gracefully());
    assert!(v.service(Svc::Backend).desired);
    assert!(v.service(Svc::Backend).child.is_some());
    assert!(!v.stopping);
    // The next Ctrl+C, once accepted, ends the loop and closes everything.
    v.platform.graceful.set(GracefulStop::Accepted);
    v.platform.interrupts.set(1);
    v.run();
    assert_eq!(v.platform.graceful_calls.get(), 2);
    assert!(v.stopping);
}
