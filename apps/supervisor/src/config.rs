//! Unified supervisor settings (`%LOCALAPPDATA%\AoiTalk\supervisor\settings.json`).
//!
//! The schema and validation rules mirror the former `load_config` of
//! `scripts/windows_supervisor.py`; the settings file is shared with the
//! installer (`scripts/install_windows_supervisor.ps1`) and `setup_native.py`.

use std::path::{Path, PathBuf};

use anyhow::{Context, Result, bail};
use serde::{Deserialize, Serialize};

/// Supported settings schema.
const CONFIG_SCHEMA_VERSION: u32 = 1;
/// Default scheduled task that owns the supervisor console.
pub const TASK: &str = "AoiTalk";
/// Fallback task used when the default task ACL cannot be changed.
pub const FALLBACK_TASK: &str = "AoiTalk - Service Supervisor";

/// Services owned by the supervisor, in supervision order.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Svc {
    Backend,
    Gemini,
    Worker,
    SearXNG,
    Plugin,
}

impl Svc {
    /// All services in the order they are ticked and published.
    pub const ALL: [Svc; 5] = [
        Svc::Backend,
        Svc::Gemini,
        Svc::Worker,
        Svc::SearXNG,
        Svc::Plugin,
    ];

    /// Name used in status.json, logs and `--child`.
    pub fn as_str(self) -> &'static str {
        match self {
            Svc::Backend => "Backend",
            Svc::Gemini => "Gemini",
            Svc::Worker => "Worker",
            Svc::SearXNG => "SearXNG",
            Svc::Plugin => "Plugin",
        }
    }

    /// Parse a service name exactly as accepted by `--child`.
    pub fn parse(name: &str) -> Option<Svc> {
        Svc::ALL.into_iter().find(|svc| svc.as_str() == name)
    }
}

/// Validated supervisor configuration.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct SupervisorConfig {
    pub schema: u32,
    /// Checkout that installed these settings; must equal the running root.
    pub root: String,
    pub backend_port: u16,
    pub frontend_port: u16,
    pub gemini_port: u16,
    pub worker_port: u16,
    pub searxng_port: u16,
    pub gateway_root: String,
    pub gemini_state_root: String,
    pub public_origin: String,
    #[serde(default = "default_task_name")]
    pub task_name: String,
}

fn default_task_name() -> String {
    TASK.to_string()
}

/// Read a UTF-8 (optionally BOM-prefixed) JSON document.
pub fn read_json_value(path: &Path) -> Option<serde_json::Value> {
    let bytes = std::fs::read(path).ok()?;
    let text = std::str::from_utf8(&bytes).ok()?;
    serde_json::from_str(text.strip_prefix('\u{feff}').unwrap_or(text)).ok()
}

fn same_path(a: &Path, b: &Path) -> bool {
    match (a.canonicalize(), b.canonicalize()) {
        (Ok(a), Ok(b)) => a
            .to_string_lossy()
            .eq_ignore_ascii_case(&b.to_string_lossy()),
        _ => false,
    }
}

/// `https://[A-Za-z0-9.-]+(?::[0-9]+)?` matched in full.
fn valid_public_origin(origin: &str) -> bool {
    let Some(rest) = origin.strip_prefix("https://") else {
        return false;
    };
    let (host, port) = match rest.split_once(':') {
        Some((host, port)) => (host, Some(port)),
        None => (rest, None),
    };
    !host.is_empty()
        && host
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'.' || b == b'-')
        && port.is_none_or(|port| !port.is_empty() && port.bytes().all(|b| b.is_ascii_digit()))
}

impl SupervisorConfig {
    /// Load and validate the settings for the checkout at `root`.
    pub fn load(path: &Path, root: &Path) -> Result<Self> {
        let bytes = std::fs::read(path)
            .with_context(|| format!("Failed to read config file: {}", path.display()))?;
        let text = std::str::from_utf8(&bytes).context("Config file is not UTF-8")?;
        let text = text.strip_prefix('\u{feff}').unwrap_or(text);
        let value: serde_json::Value =
            serde_json::from_str(text).context("Config file is not valid JSON")?;
        if value.get("schema").and_then(serde_json::Value::as_u64)
            != Some(u64::from(CONFIG_SCHEMA_VERSION))
        {
            bail!("Unified supervisor settings are not installed");
        }
        let config: Self = serde_json::from_value(value).context("Invalid supervisor settings")?;
        config.validate(root)?;
        Ok(config)
    }

    fn validate(&self, root: &Path) -> Result<()> {
        if self.schema != CONFIG_SCHEMA_VERSION {
            bail!("Unified supervisor settings are not installed");
        }
        if !same_path(Path::new(&self.root), root) {
            bail!("Unified supervisor settings belong to another checkout");
        }
        let mut ports = self.ports().to_vec();
        if ports.contains(&0) {
            bail!("Invalid port");
        }
        ports.sort_unstable();
        ports.dedup();
        if ports.len() != 5 {
            bail!("Duplicate configured ports");
        }
        for (key, value) in [
            ("gateway_root", &self.gateway_root),
            ("gemini_state_root", &self.gemini_state_root),
            ("public_origin", &self.public_origin),
        ] {
            if value.is_empty() {
                bail!("Invalid {key}");
            }
        }
        if !Path::new(&self.gateway_root).is_absolute()
            || !Path::new(&self.gemini_state_root).is_absolute()
        {
            bail!("Gateway paths must be absolute");
        }
        if !valid_public_origin(&self.public_origin) {
            bail!("Invalid HTTPS public origin");
        }
        if self.task_name != TASK && self.task_name != FALLBACK_TASK {
            bail!("Invalid supervisor task name");
        }
        Ok(())
    }

    fn ports(&self) -> [u16; 5] {
        [
            self.gemini_port,
            self.worker_port,
            self.searxng_port,
            self.backend_port,
            self.frontend_port,
        ]
    }

    /// Ports whose existing listener blocks a launch and whose owner must be
    /// the service's Job Object. SearXNG and Plugin are not port-owned.
    pub fn managed_ports(&self, svc: Svc) -> Vec<u16> {
        match svc {
            Svc::Backend => vec![self.backend_port, self.frontend_port],
            Svc::Gemini => vec![self.gemini_port],
            Svc::Worker => vec![self.worker_port],
            Svc::SearXNG | Svc::Plugin => vec![],
        }
    }

    /// Command line for a service (`powershell ... -File <script> args`).
    pub fn command_for(&self, svc: Svc, root: &Path) -> Vec<String> {
        let path = |rel: &str| root.join(rel).to_string_lossy().into_owned();
        let (script, args): (String, Vec<String>) = match svc {
            Svc::Backend => (
                path("scripts\\start_aoitalk_native.ps1"),
                vec![
                    "-UnifiedConsole".into(),
                    "-BackendPort".into(),
                    self.backend_port.to_string(),
                    "-FrontendPort".into(),
                    self.frontend_port.to_string(),
                ],
            ),
            Svc::Gemini | Svc::Worker => {
                let (service, port) = if svc == Svc::Gemini {
                    ("gemini", self.gemini_port)
                } else {
                    ("worker", self.worker_port)
                };
                let mut args = vec![
                    "-Service".into(),
                    service.into(),
                    "-Port".into(),
                    port.to_string(),
                    "-GatewayRoot".into(),
                    self.gateway_root.clone(),
                ];
                if svc == Svc::Gemini {
                    args.extend([
                        "-StateRoot".into(),
                        self.gemini_state_root.clone(),
                        "-PublicOrigin".into(),
                        self.public_origin.clone(),
                    ]);
                }
                (path("scripts\\start_aoitalk_gateway_http.ps1"), args)
            }
            Svc::SearXNG => (path("scripts\\start_searxng.ps1"), vec![]),
            Svc::Plugin => (
                path("plugins\\AoiTalk_Plugin\\scripts\\connect_tunnel.ps1"),
                vec!["-Watch".into()],
            ),
        };
        let mut command = powershell_file(&script);
        command.extend(args);
        command
    }
}

/// `powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File <script>`.
pub fn powershell_file(script: &str) -> Vec<String> {
    vec![
        powershell_exe().to_string_lossy().into_owned(),
        "-NoProfile".into(),
        "-NonInteractive".into(),
        "-ExecutionPolicy".into(),
        "Bypass".into(),
        "-File".into(),
        script.into(),
    ]
}

/// Windows PowerShell 5.1 shipped with the OS.
pub fn powershell_exe() -> PathBuf {
    let system_root = std::env::var_os("SystemRoot").unwrap_or_else(|| "C:\\Windows".into());
    PathBuf::from(system_root).join("System32\\WindowsPowerShell\\v1.0\\powershell.exe")
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use tempfile::tempdir;

    fn valid_config(root: &Path) -> SupervisorConfig {
        SupervisorConfig {
            schema: CONFIG_SCHEMA_VERSION,
            root: root.to_string_lossy().into_owned(),
            backend_port: 3000,
            frontend_port: 3002,
            gemini_port: 8777,
            worker_port: 8768,
            searxng_port: 8888,
            gateway_root: "C:\\Gateway".to_string(),
            gemini_state_root: "C:\\State".to_string(),
            public_origin: "https://example.com".to_string(),
            task_name: TASK.to_string(),
        }
    }

    fn write(dir: &Path, value: &serde_json::Value) -> PathBuf {
        let path = dir.join("settings.json");
        fs::write(&path, serde_json::to_vec(value).unwrap()).unwrap();
        path
    }

    fn load(dir: &Path, mutate: impl FnOnce(&mut serde_json::Value)) -> Result<SupervisorConfig> {
        let mut value = serde_json::to_value(valid_config(dir)).unwrap();
        mutate(&mut value);
        SupervisorConfig::load(&write(dir, &value), dir)
    }

    #[test]
    fn valid_config_passes_with_bom_and_default_task() {
        let dir = tempdir().unwrap();
        let mut value = serde_json::to_value(valid_config(dir.path())).unwrap();
        value.as_object_mut().unwrap().remove("task_name");
        let path = dir.path().join("settings.json");
        let mut bytes = "\u{feff}".as_bytes().to_vec();
        bytes.extend(serde_json::to_vec(&value).unwrap());
        fs::write(&path, bytes).unwrap();
        let loaded = SupervisorConfig::load(&path, dir.path()).unwrap();
        assert_eq!(loaded.backend_port, 3000);
        assert_eq!(loaded.task_name, TASK);
    }

    #[test]
    fn invalid_settings_are_rejected() {
        let dir = tempdir().unwrap();
        type Mutation = Box<dyn FnOnce(&mut serde_json::Value)>;
        let cases: Vec<Mutation> = vec![
            Box::new(|v| v["schema"] = 2.into()),
            Box::new(|v| v["worker_port"] = 3000.into()),
            Box::new(|v| v["worker_port"] = 0.into()),
            Box::new(|v| v["worker_port"] = 70000.into()),
            Box::new(|v| v["worker_port"] = true.into()),
            Box::new(|v| v["worker_port"] = "8768".into()),
            Box::new(|v| v["public_origin"] = "http://example.com".into()),
            Box::new(|v| v["public_origin"] = "https://example.com/path".into()),
            Box::new(|v| v["public_origin"] = "https://example.com:".into()),
            Box::new(|v| v["public_origin"] = "https://ex_ample.com".into()),
            Box::new(|v| v["gateway_root"] = "relative\\path".into()),
            Box::new(|v| v["gemini_state_root"] = "".into()),
            Box::new(|v| v["task_name"] = "Other".into()),
            Box::new(|v| v["task_name"] = serde_json::Value::Null),
            Box::new(|v| v["root"] = "C:\\definitely\\another\\checkout".into()),
            Box::new(|v| {
                v.as_object_mut().unwrap().remove("searxng_port");
            }),
        ];
        for (index, mutate) in cases.into_iter().enumerate() {
            assert!(load(dir.path(), mutate).is_err(), "case {index} accepted");
        }
        assert!(
            load(dir.path(), |v| v["public_origin"] =
                "https://a-b.example:8443".into())
            .is_ok()
        );
        assert!(load(dir.path(), |v| v["task_name"] = FALLBACK_TASK.into()).is_ok());
    }

    #[test]
    fn managed_ports_match_python_contract() {
        let config = valid_config(Path::new("C:\\"));
        assert_eq!(config.managed_ports(Svc::Backend), vec![3000, 3002]);
        assert_eq!(config.managed_ports(Svc::Gemini), vec![8777]);
        assert_eq!(config.managed_ports(Svc::Worker), vec![8768]);
        assert!(config.managed_ports(Svc::SearXNG).is_empty());
        assert!(config.managed_ports(Svc::Plugin).is_empty());
    }

    /// Port of `test_commands_preserve_separate_gateways_and_oauth_state`.
    #[test]
    fn commands_preserve_separate_gateways_and_oauth_state() {
        let config = valid_config(Path::new("D:\\Root"));
        let root = Path::new("D:\\Root");
        let value_after = |command: &[String], flag: &str| {
            let index = command.iter().position(|a| a == flag).unwrap();
            command[index + 1].clone()
        };
        let gemini = config.command_for(Svc::Gemini, root);
        let worker = config.command_for(Svc::Worker, root);
        assert_eq!(value_after(&gemini, "-Port"), "8777");
        assert_eq!(value_after(&worker, "-Port"), "8768");
        assert_eq!(value_after(&gemini, "-StateRoot"), config.gemini_state_root);
        assert!(!worker.iter().any(|a| a == "-StateRoot"));
        assert!(
            config
                .command_for(Svc::Backend, root)
                .iter()
                .any(|a| a == "-UnifiedConsole")
        );
        assert!(
            config
                .command_for(Svc::Plugin, root)
                .iter()
                .any(|a| a == "-Watch")
        );
        assert_eq!(
            value_after(&worker, "-File"),
            "D:\\Root\\scripts\\start_aoitalk_gateway_http.ps1"
        );
        assert_eq!(
            &gemini[1..6],
            [
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File"
            ]
        );
    }

    #[test]
    fn service_names_round_trip() {
        for svc in Svc::ALL {
            assert_eq!(Svc::parse(svc.as_str()), Some(svc));
        }
        assert_eq!(Svc::parse("Frontend"), None);
    }
}
