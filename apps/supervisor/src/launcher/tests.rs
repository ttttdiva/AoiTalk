//! Launcher tests: ports of the gate, lease, environment and spawn-order
//! cases of `tests/test_native_supervisor.py`. The end-to-end launch with the
//! real Python verifier stays in that file.

use std::cell::{Cell, RefCell};
use std::ffi::OsString;
use std::fs;
use std::path::{Path, PathBuf};
use std::rc::Rc;
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::json;
use tempfile::TempDir;

use super::env::{Env, from_os, launch_environment};
use super::gate::{self, Clock, GRACE_SECONDS, LEASE, active, backup_start_gate, gate_path};
use super::runtime::{Selected, store, switch_guard};
use super::verifier::Rejection;
use super::{Failure, Host, Request, Running, dotenv, launch, parse_args};
use crate::file_lock::FileLock;

const REVISION: &str = "1111111111111111111111111111111111111111";
const GENERATION: &str = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";

fn now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs_f64()
}

fn lease(now: f64, overrides: serde_json::Value) -> Vec<u8> {
    let mut doc = json!({
        "schema_version": 1,
        "service": "at",
        "owner": uuid::Uuid::new_v4().to_string(),
        "generation": uuid::Uuid::new_v4().to_string(),
        "heartbeat_at": now,
        "expires_at": now + 60.0,
    });
    for (key, value) in overrides.as_object().unwrap() {
        doc[key] = value.clone();
    }
    serde_json::to_vec(&doc).unwrap()
}

struct Deployment {
    _dir: TempDir,
    root: PathBuf,
    gateway: PathBuf,
}

fn deployment() -> Deployment {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path().join("tree with spaces").join("41_AoiTalk");
    let gateway = root.parent().unwrap().join("85_CaddyGateway");
    fs::create_dir_all(root.join("scripts")).unwrap();
    fs::create_dir_all(&gateway).unwrap();
    let source = root.join(".local/runtime").join(REVISION);
    fs::create_dir_all(&source).unwrap();
    fs::write(source.join("main.py"), "print('synthetic')\n").unwrap();
    fs::write(root.join("python.exe"), "").unwrap();
    Deployment {
        _dir: dir,
        root,
        gateway,
    }
}

fn supplied() -> Env {
    from_os(
        [
            ("aoitalk_public_base_path", "/at"),
            ("AOITALK_NEXT_PORT", "3002"),
            ("AOITALK_BROWSER_TITLE", "AoiTalk"),
            ("AOITALK_BROWSER_ICON", "https://example.test/icon.svg"),
            ("AOITALK_BROWSER_BRANDING_ORIGINS", "https://example.test"),
            ("AOITALK_UNIFIED_CONSOLE", "1"),
            ("=C:", "C:\\"),
        ]
        .map(|(k, v)| (OsString::from(k), OsString::from(v))),
    )
}

fn request(d: &Deployment, verify_only: bool) -> Request {
    Request {
        root: d.root.clone(),
        revision: REVISION.to_string(),
        python: d.root.join("python.exe"),
        backend: 3000,
        frontend: 3002,
        verify_only,
    }
}

fn value<'a>(env: &'a Env, key: &str) -> Option<&'a str> {
    env.get(key).and_then(|v| v.to_str())
}

// ---------------------------------------------------------------- lease

#[test]
fn lease_rejects_expired_future_and_different_service() {
    let now = 1_800_000_000.0;
    assert_eq!(active(&lease(now, json!({})), now), Some(true));
    assert_eq!(
        active(
            &lease(
                now,
                json!({"heartbeat_at": now - 60.0, "expires_at": now + 65.0})
            ),
            now
        ),
        Some(true)
    );
    for signed in [
        json!({"heartbeat_at": now - 61.0}),
        json!({"heartbeat_at": now + 6.0}),
        json!({"expires_at": now}),
        json!({"expires_at": now + 66.0}),
        json!({"service": "other"}),
        json!({"owner": "not-an-owner"}),
        json!({"generation": null}),
        json!({"schema_version": 2}),
    ] {
        assert_eq!(
            active(&lease(now, signed.clone()), now),
            Some(false),
            "{signed}"
        );
    }
    assert_eq!(
        active(&lease(now, json!({"expires_at": "invalid"})), now),
        None
    );
    assert_eq!(
        active(&lease(now, json!({"heartbeat_at": true})), now),
        None
    );
    assert_eq!(active(b"partial", now), None);
    assert_eq!(active(b"[1]", now), None);
    let mut bom = "\u{feff}".as_bytes().to_vec();
    bom.extend(lease(now, json!({})));
    assert_eq!(active(&bom, now), Some(true));
    // Python renders `True == 1` and integer owners with str().
    assert_eq!(
        active(&lease(now, json!({"schema_version": true})), now),
        Some(true)
    );
    assert_eq!(
        active(&lease(now, json!({"schema_version": 1.0})), now),
        Some(true)
    );
}

// ------------------------------------------------------------ environment

#[test]
fn wrong_owner_or_presentation_is_rejected_before_any_lock() {
    let d = deployment();
    let changes: [(&str, &str); 5] = [
        ("AOITALK_PUBLIC_BASE_PATH", "/other"),
        ("AOITALK_NEXT_PORT", "3000"),
        ("AOITALK_BROWSER_TITLE", ""),
        ("GATEWAY_AOITALK_ROOT", "../other"),
        ("GATEWAY_AOITALK_WORKING_DIRECTORY", "C:\\outside"),
    ];
    for (key, changed) in changes {
        let mut env = supplied();
        env.insert(key.into(), changed.into());
        let mut host = FakeHost::new(&d);
        let failure = launch(&request(&d, false), &env, &mut host).unwrap_err();
        assert!(matches!(failure, Failure::Check(_)), "{key}: {failure:?}");
        assert_eq!(host.verified.get(), 0);
        assert!(!d.gateway.join("runtime").exists(), "{key}");
    }
    for (backend, frontend) in [(3002, 3002), (0, 3002), (3000, 65536)] {
        assert!(launch_environment(&d.root, &supplied(), backend, frontend).is_err());
    }
}

#[test]
fn registered_root_may_name_the_same_checkout() {
    let d = deployment();
    let mut env = supplied();
    let same = d.root.to_string_lossy().to_uppercase().replace('\\', "/");
    env.insert("GATEWAY_AOITALK_ROOT".into(), same.into());
    assert!(launch_environment(&d.root, &env, 3000, 3002).is_ok());
}

#[test]
fn launch_environment_cleans_untrusted_overrides_and_pins_the_listeners() {
    let d = deployment();
    let mut env = supplied();
    for (key, v) in [
        ("APP_ADDR", "0.0.0.0:5000"),
        ("AOITALK_NATIVE_LIBRARY", "untrusted"),
        ("AOITALK_NATIVE_PROFILE", "debug"),
        ("AOITALK_UPSTREAM", "stale"),
        ("PYTHONPATH", "elsewhere"),
        ("AOITALK_HEADLESS", "true"),
    ] {
        env.insert(key.into(), v.into());
    }
    let result = launch_environment(&d.root, &env, 3000, 3002).unwrap();
    for key in [
        "AOITALK_NATIVE_LIBRARY",
        "AOITALK_NATIVE_PROFILE",
        "APP_ADDR",
        "AOITALK_UPSTREAM",
        "PYTHONPATH",
    ] {
        assert!(!result.contains_key(key), "{key}");
    }
    assert_eq!(value(&env, "AOITALK_NATIVE_LIBRARY"), Some("untrusted"));
    assert!(!result.keys().any(|k| k.starts_with('=')));
    for (key, expected) in [
        ("AOITALK_SUPERVISED_STARTUP", "true"),
        ("AOITALK_HEADLESS", "false"),
        ("AOITALK_SKIP_CADDY", "true"),
        ("AOITALK_WEB_AUTO_OPEN", "false"),
        ("AOITALK_WEB_HOST", "127.0.0.1"),
        ("AOITALK_WEB_PORT", "3000"),
        ("WEB_PORT", "3000"),
        ("NEXT_PORT", "3002"),
        ("BASE_PATH", "/at"),
        ("AOITALK_PUBLIC_BASE_PATH", "/at"),
        ("PYTHONIOENCODING", "utf-8"),
    ] {
        assert_eq!(value(&result, key), Some(expected), "{key}");
    }
}

#[test]
fn only_public_profile_selectors_are_read_from_dotenv() {
    let d = deployment();
    for selector in ["AOITALK_PROFILE", "AIVTUBER_ENV"] {
        fs::write(
            d.root.join(".env"),
            format!("{selector}=enterprise\nDONOTLOAD=private\n"),
        )
        .unwrap();
        let env = launch_environment(&d.root, &supplied(), 3000, 3002).unwrap();
        assert_eq!(value(&env, selector), Some("enterprise"));
        assert!(!env.contains_key("DONOTLOAD"));
        // The process environment wins over the file.
        let mut given = supplied();
        given.insert(selector.into(), "personal".into());
        let env = launch_environment(&d.root, &given, 3000, 3002).unwrap();
        assert_eq!(value(&env, selector), Some("personal"));
    }
    fs::write(d.root.join(".env"), "AOITALK_PROFILE=${OTHER}\n").unwrap();
    assert!(matches!(
        launch_environment(&d.root, &supplied(), 3000, 3002),
        Err(Failure::Check(_))
    ));
    fs::remove_file(d.root.join(".env")).unwrap();
    fs::create_dir(d.root.join(".env")).unwrap();
    assert!(matches!(
        launch_environment(&d.root, &supplied(), 3000, 3002),
        Err(Failure::Check(_))
    ));
}

#[test]
fn dotenv_grammar_matches_python_dotenv() {
    let text = concat!(
        "# comment\n",
        "\n",
        "  export AOITALK_PROFILE = enterprise # trailing\n",
        "AIVTUBER_ENV='single # kept'\n",
        "QUOTED=\"line\\nnext\"\n",
        "MULTI=\"first\n",
        "AOITALK_PROFILE=hidden-in-a-value\n",
        "\"\n",
        "BARE\n",
        "EMPTY=\n",
        "BROKEN=\"open\" junk\n",
        "'KEY WITH SPACE'=v\r\n",
        "LAST=a\n",
        "LAST=b",
    );
    let values = dotenv::values(text);
    let get = |k: &str| values.get(k).cloned();
    assert_eq!(get("AOITALK_PROFILE"), Some(Some("enterprise".into())));
    assert_eq!(get("AIVTUBER_ENV"), Some(Some("single # kept".into())));
    assert_eq!(get("QUOTED"), Some(Some("line\nnext".into())));
    assert_eq!(
        get("MULTI"),
        Some(Some("first\nAOITALK_PROFILE=hidden-in-a-value\n".into()))
    );
    assert_eq!(get("BARE"), Some(None));
    assert_eq!(get("EMPTY"), Some(Some(String::new())));
    assert_eq!(get("BROKEN"), None);
    assert_eq!(get("KEY WITH SPACE"), Some(Some("v".into())));
    assert_eq!(get("LAST"), Some(Some("b".into())));
    // Results of python-dotenv 1.2.4 `dotenv_values(stream=..., interpolate=False)`.
    let cases: [(&str, &[(&str, &str)]); 6] = [
        ("A='x\\'\nB=1\n", &[("B", "1")]),
        ("A='x\\'", &[]),
        ("A='x\\' y'\nB=1", &[("A", "x' y"), ("B", "1")]),
        ("A=\"x\\\"\nB=1", &[("B", "1")]),
        ("A=\"a\\\\\" b\"\n", &[]),
        (
            "\u{feff}AOITALK_PROFILE=enterprise\nK= # comment\nN=#novalue\nS='a\\qb'\n",
            &[
                ("AOITALK_PROFILE", "enterprise"),
                ("K", ""),
                ("N", "#novalue"),
                ("S", "a\\qb"),
            ],
        ),
    ];
    for (text, expected) in cases {
        let expected: std::collections::HashMap<String, Option<String>> = expected
            .iter()
            .map(|(k, v)| (k.to_string(), Some(v.to_string())))
            .collect();
        assert_eq!(dotenv::values(text), expected, "{text:?}");
    }
}

// -------------------------------------------------------------- the gate

struct TestClock<'a> {
    on_sleep: Box<dyn Fn(f64) + 'a>,
    sleeps: Cell<u32>,
    monotonic: Cell<f64>,
}

impl<'a> TestClock<'a> {
    fn new(on_sleep: impl Fn(f64) + 'a) -> Self {
        Self {
            on_sleep: Box::new(on_sleep),
            sleeps: Cell::new(0),
            monotonic: Cell::new(0.0),
        }
    }
}

impl Clock for TestClock<'_> {
    fn time(&self) -> f64 {
        now()
    }
    fn monotonic(&self) -> f64 {
        self.monotonic.get()
    }
    fn sleep(&self, seconds: f64) {
        self.sleeps.set(self.sleeps.get() + 1);
        self.monotonic.set(self.monotonic.get() + seconds);
        (self.on_sleep)(seconds);
    }
}

fn never_sleeps() -> TestClock<'static> {
    TestClock::new(|_| panic!("the gate should be free"))
}

fn shared_open(path: &Path) -> std::io::Result<fs::File> {
    fs::OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(path)
}

#[test]
fn gate_excludes_the_backup_owner_in_both_directions() {
    let d = deployment();
    let path = gate_path(&d.gateway).unwrap();
    fs::write(&path, b"0").unwrap();
    {
        // 85/58 hold an open handle (and a byte lock) of the same file.
        let _owner = FileLock::try_lock(&path).unwrap().unwrap();
        match gate::open(&path, true) {
            Err(Failure::Io(e)) => assert!(matches!(e.raw_os_error(), Some(32 | 33)), "{e}"),
            other => panic!("{other:?}"),
        }
    }
    let held = backup_start_gate(&d.gateway, &never_sleeps()).unwrap();
    assert_eq!(
        shared_open(&path).unwrap_err().raw_os_error(),
        Some(32),
        "an open gate handle is exclusive"
    );
    drop(held);
    assert_eq!(fs::read(&path).unwrap(), b"0");
    shared_open(&path).unwrap();
}

#[test]
fn wait_for_live_or_unreadable_lease_releases_gate_between_reads() {
    for invalid in [false, true] {
        let d = deployment();
        let path = gate_path(&d.gateway).unwrap();
        let request = path
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .join(LEASE)
            .join("request.json");
        fs::create_dir(request.parent().unwrap()).unwrap();
        let content = |at: f64| {
            if invalid {
                b"partial".to_vec()
            } else {
                lease(at, json!({}))
            }
        };
        fs::write(&request, content(now())).unwrap();
        let clock = TestClock::new(|interval| {
            assert_eq!(interval, 0.25);
            // The gate is released while waiting.
            shared_open(&path).unwrap();
            let overdue = now() - 70.0;
            fs::write(&request, content(overdue)).unwrap();
            let file = fs::OpenOptions::new().write(true).open(&request).unwrap();
            let when = UNIX_EPOCH + std::time::Duration::from_secs_f64(overdue);
            file.set_modified(when).unwrap();
        });
        let held = backup_start_gate(&d.gateway, &clock).unwrap();
        assert_eq!(clock.sleeps.get(), 1, "invalid={invalid}");
        drop(held);
        assert!(request.is_file());
    }
}

#[test]
fn invalid_lease_path_aborts_and_missing_lease_never_blocks() {
    let d = deployment();
    let path = gate_path(&d.gateway).unwrap();
    let lease_dir = path.parent().unwrap().parent().unwrap().join(LEASE);
    fs::create_dir(&lease_dir).unwrap();
    // A directory in place of the lease: unreadable, and rejected as a link
    // or an invalid path by the modification-time fallback.
    fs::create_dir(lease_dir.join("request.json")).unwrap();
    assert!(matches!(
        backup_start_gate(&d.gateway, &never_sleeps()),
        Err(Failure::Check(_))
    ));
    fs::remove_dir(lease_dir.join("request.json")).unwrap();
    // A missing lease directory or file never blocks.
    backup_start_gate(&d.gateway, &never_sleeps()).unwrap();
    fs::remove_dir(&lease_dir).unwrap();
    backup_start_gate(&d.gateway, &never_sleeps()).unwrap();
    const { assert!(GRACE_SECONDS == 65.0) };
}

// ------------------------------------------------------- generation store

#[test]
fn switch_guard_is_exclusive_and_creates_the_store() {
    let d = deployment();
    let folder = store(&d.root);
    let held = switch_guard(&folder).unwrap();
    assert!(folder.join("switch.lock").is_file());
    assert!(
        FileLock::try_lock(folder.join("switch.lock"))
            .unwrap()
            .is_none()
    );
    assert!(matches!(switch_guard(&folder), Err(Failure::Check(_))));
    drop(held);
    assert!(
        FileLock::try_lock(folder.join("switch.lock"))
            .unwrap()
            .is_some()
    );
}

#[test]
fn verified_generation_must_be_in_this_store_and_failures_keep_their_lines() {
    let folder = PathBuf::from("C:\\x\\cache\\native-runtime");
    let good = Selected::in_store(&folder, GENERATION, REVISION);
    good.check(&folder).unwrap();
    let mut moved = good.clone();
    moved.library = PathBuf::from("C:\\elsewhere\\aoitalk_native.dll");
    assert!(moved.check(&folder).is_err());
    assert!(
        Selected::in_store(&folder, "ABC", REVISION)
            .check(&folder)
            .is_err()
    );
    assert!(
        Selected::in_store(&folder, GENERATION, "../home")
            .check(&folder)
            .is_err()
    );
    // The same stderr lines as with `build_native_runtime.py verify`.
    let line = |rejection: Rejection| rejection.into_failure().message();
    assert_eq!(
        line(Rejection::Build("マニフェストが一致しません。".into())),
        "起動前の照合に失敗しました。マニフェストが一致しません。"
    );
    assert_eq!(
        line(Rejection::Caught("FileNotFoundError".into())),
        "起動前の照合に失敗しました。FileNotFoundError"
    );
    assert_eq!(
        line(Rejection::Uncaught("AttributeError".into())),
        "起動を完了できませんでした。VerifierError"
    );
}

// --------------------------------------------------------------- launch

struct FakeChild {
    on_wait: Box<dyn FnOnce() -> i64>,
}

impl Running for FakeChild {
    fn pid(&self) -> u32 {
        234
    }
    fn wait(self: Box<Self>) -> Result<i64, Failure> {
        Ok((self.on_wait)())
    }
}

struct FakeHost {
    clock: TestClock<'static>,
    root: PathBuf,
    gateway: PathBuf,
    verified: Rc<Cell<u32>>,
    fail_verify: bool,
    spawned: Rc<RefCell<Option<Env>>>,
    lines: Vec<String>,
}

impl FakeHost {
    fn new(d: &Deployment) -> Self {
        Self {
            clock: never_sleeps(),
            root: d.root.clone(),
            gateway: d.gateway.clone(),
            verified: Rc::new(Cell::new(0)),
            fail_verify: false,
            spawned: Rc::new(RefCell::new(None)),
            lines: Vec::new(),
        }
    }
}

fn gate_is_held(gateway: &Path) -> bool {
    let path = gate_path(gateway).unwrap();
    shared_open(&path).is_err()
}

fn selection_is_held(root: &Path) -> bool {
    let lock = store(root).join("switch.lock");
    FileLock::try_lock(lock).unwrap().is_none()
}

impl Host for FakeHost {
    fn clock(&self) -> &dyn Clock {
        &self.clock
    }

    fn verify(&mut self, _: &Request, env: &Env) -> Result<Selected, Failure> {
        self.verified.set(self.verified.get() + 1);
        assert!(!env.contains_key("AOITALK_NATIVE_LIBRARY"));
        if self.fail_verify {
            return Err(Failure::check(
                "実行ライブラリまたは Web 成果物の内容が一致しません。",
            ));
        }
        Ok(Selected::in_store(&store(&self.root), GENERATION, REVISION))
    }

    fn spawn(
        &mut self,
        request: &Request,
        main: &Path,
        env: &Env,
    ) -> Result<Box<dyn Running>, Failure> {
        assert_eq!(
            main,
            request
                .root
                .join(".local/runtime")
                .join(REVISION)
                .join("main.py")
        );
        // Both locks are held while the child is created.
        assert!(gate_is_held(&self.gateway));
        assert!(selection_is_held(&self.root));
        *self.spawned.borrow_mut() = Some(env.clone());
        let (gateway, root) = (self.gateway.clone(), self.root.clone());
        Ok(Box::new(FakeChild {
            on_wait: Box::new(move || {
                // ...and both are released before waiting for it.
                assert!(!gate_is_held(&gateway));
                assert!(!selection_is_held(&root));
                42
            }),
        }))
    }

    fn say(&mut self, line: &str) {
        self.lines.push(line.to_string());
    }
}

#[test]
fn spawn_holds_both_locks_only_until_child_exists() {
    let d = deployment();
    let mut host = FakeHost::new(&d);
    assert_eq!(
        launch(&request(&d, false), &supplied(), &mut host).unwrap(),
        42
    );
    let env = host.spawned.borrow().clone().unwrap();
    let folder = store(&d.root).join("generations").join(GENERATION);
    assert_eq!(value(&env, "AOITALK_NATIVE_GENERATION"), Some(GENERATION));
    assert_eq!(
        PathBuf::from(value(&env, "AOITALK_NATIVE_LIBRARY").unwrap()),
        folder.join("aoitalk_native.dll")
    );
    assert_eq!(
        PathBuf::from(value(&env, "AOITALK_NATIVE_STATIC_DIR").unwrap()),
        folder.join("client")
    );
    assert_eq!(
        value(&env, "AOITALK_NATIVE_WEB_ADDR"),
        Some("127.0.0.1:3002")
    );
    assert_eq!(value(&env, "AOITALK_UNIFIED_CONSOLE"), Some("1"));
    assert!(host.lines[0].contains(GENERATION) && host.lines[0].contains("PID 234"));
}

#[test]
fn verify_only_takes_no_lock_and_starts_nothing() {
    let d = deployment();
    let mut host = FakeHost::new(&d);
    let mut env = supplied();
    env.remove("AOITALK_UNIFIED_CONSOLE");
    assert_eq!(launch(&request(&d, true), &env, &mut host).unwrap(), 0);
    assert_eq!(host.verified.get(), 1);
    assert!(host.spawned.borrow().is_none());
    assert!(!d.gateway.join("runtime").exists());
    assert!(!d.root.join("cache").exists());
    assert!(host.lines[0].contains(GENERATION));
}

#[test]
fn missing_snapshot_never_uses_checkout_main() {
    let d = deployment();
    fs::remove_file(d.root.join(".local/runtime").join(REVISION).join("main.py")).unwrap();
    fs::write(d.root.join("main.py"), "print('wrong revision')").unwrap();
    let mut host = FakeHost::new(&d);
    for verify_only in [true, false] {
        assert!(launch(&request(&d, verify_only), &supplied(), &mut host).is_err());
    }
    assert!(host.spawned.borrow().is_none());
}

#[test]
fn supervised_launch_requires_the_unified_console() {
    let d = deployment();
    let mut host = FakeHost::new(&d);
    let mut env = supplied();
    env.remove("AOITALK_UNIFIED_CONSOLE");
    assert!(matches!(
        launch(&request(&d, false), &env, &mut host),
        Err(Failure::Check(_))
    ));
    assert!(!d.gateway.join("runtime").exists());
    assert_eq!(host.verified.get(), 0);
}

#[test]
fn corrupt_selection_never_spawns_and_releases_both_locks() {
    let d = deployment();
    let mut host = FakeHost::new(&d);
    host.fail_verify = true;
    let failure = launch(&request(&d, false), &supplied(), &mut host).unwrap_err();
    assert!(
        failure
            .message()
            .starts_with("起動前の照合に失敗しました。")
    );
    assert!(host.spawned.borrow().is_none());
    assert!(!gate_is_held(&d.gateway));
    assert!(!selection_is_held(&d.root));
}

#[test]
fn a_running_backup_delays_the_spawn() {
    let d = deployment();
    let path = gate_path(&d.gateway).unwrap();
    let owner = RefCell::new(Some(shared_open(&path).unwrap()));
    let mut host = FakeHost::new(&d);
    host.clock = TestClock::new(move |interval| {
        assert_eq!(interval, 0.1);
        // 85 finishes its operation and closes the gate.
        owner.borrow_mut().take();
    });
    assert_eq!(
        launch(&request(&d, false), &supplied(), &mut host).unwrap(),
        42
    );
    assert_eq!(host.clock.sleeps.get(), 1);
}

#[test]
fn stale_launcher_never_spawns_a_different_revision() {
    let d = deployment();
    let mut host = FakeHost::new(&d);
    let mut request = request(&d, false);
    request.revision = "0".repeat(40);
    assert_eq!(
        launch(&request, &supplied(), &mut host).unwrap(),
        super::RESELECT_LAUNCHER
    );
    assert!(host.spawned.borrow().is_none());
    assert!(!gate_is_held(&d.gateway));
    assert!(!selection_is_held(&d.root));
}

#[test]
fn command_line() {
    let args = [
        "--root",
        "C:\\r",
        "--revision",
        REVISION,
        "--python",
        "C:\\r\\venv\\Scripts\\python.exe",
        "--backend-port",
        "3000",
        "--frontend-port",
        "3002",
        "--verify-only",
    ];
    let parsed = parse_args(args.map(OsString::from)).unwrap();
    assert_eq!(parsed.root, PathBuf::from("C:\\r"));
    assert_eq!(
        (parsed.backend, parsed.frontend, parsed.verify_only),
        (3000, 3002, true)
    );
    assert!(parse_args(["--root", "C:\\r"].map(OsString::from)).is_err());
    assert!(parse_args(["--backend-port", "x"].map(OsString::from)).is_err());
    assert!(parse_args(["--other"].map(OsString::from)).is_err());
}
