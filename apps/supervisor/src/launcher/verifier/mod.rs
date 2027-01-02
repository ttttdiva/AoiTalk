//! `build_native_runtime.resolve_runtime` in Rust: validate the selected
//! immutable generation (pointer, manifest, Python ABI, public settings,
//! library and Web files and the Web generation)
//! without installing or loading anything.
//!
//! Every outcome is fixed against the Python builder by
//! `tests/fixtures/build/verifier_parity.json`
//! (`tests/test_native_verifier_parity.py` checks it is Python's outcome,
//! `tests/verifier_parity.rs` that it is this module's). A rejection carries
//! what `build_native_runtime.main` printed: the `BuildError` text, the
//! class name of a caught `OSError`/`KeyError`/`ValueError`, or (for an
//! error the CLI did not catch) only that the verifier failed.

pub mod abi;
pub mod html;
pub mod json;
pub mod settings;
pub mod text;
pub mod url;

#[rustfmt::skip]
mod pytables;

use std::fs::File;
use std::io;
use std::path::Path;

use serde::Deserialize;
use serde::de::{Deserializer, MapAccess, Visitor};
use serde_json::{Map, Value};

use self::json::{digest, get_eq, py_eq, sha256_hex};
use self::settings::{Settings, public_settings};
use super::Failure;
use super::env::Env;
use super::paths::{check_entry, lexists, safe};
use super::runtime::{LIBRARY, Selected, management_json, store};

/// `build_native_runtime.SCHEMA`.
pub const SCHEMA: &str = "aoitalk-native-runtime/v1";

/// Why `resolve_runtime` refused, as `build_native_runtime.main` reported it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Rejection {
    /// A `BuildError` and its operator-safe text.
    Build(String),
    /// The class name of a caught `OSError`, `KeyError` or `ValueError`.
    Caught(String),
    /// An exception the CLI did not catch (it exited with a traceback).
    Uncaught(String),
}

impl Rejection {
    fn build(message: &str) -> Self {
        Self::Build(message.to_string())
    }

    fn key_error() -> Self {
        Self::Caught("KeyError".to_string())
    }

    /// The launcher's failure: the same line as with the Python verifier.
    pub fn into_failure(self) -> Failure {
        match self {
            Self::Build(reason) | Self::Caught(reason) => Failure::Check(reason),
            Self::Uncaught(_) => Failure::other("VerifierError"),
        }
    }
}

/// Python's exception class for an OS error.
pub fn os_error_name(error: &io::Error) -> &'static str {
    match error.kind() {
        io::ErrorKind::NotFound => "FileNotFoundError",
        io::ErrorKind::PermissionDenied => "PermissionError",
        io::ErrorKind::AlreadyExists => "FileExistsError",
        io::ErrorKind::IsADirectory => "IsADirectoryError",
        io::ErrorKind::NotADirectory => "NotADirectoryError",
        _ => "OSError",
    }
}

impl From<io::Error> for Rejection {
    fn from(error: io::Error) -> Self {
        Self::Caught(os_error_name(&error).to_string())
    }
}

impl From<Failure> for Rejection {
    fn from(failure: Failure) -> Self {
        match failure {
            Failure::Check(reason) => Self::Build(reason),
            Failure::Io(error) => error.into(),
            Failure::Other(kind) => Self::Caught(kind),
        }
    }
}

fn verify_name(value: Option<&Value>) -> Result<String, Rejection> {
    match value {
        Some(Value::String(name))
            if name.len() == 64 && name.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')) =>
        {
            Ok(name.clone())
        }
        _ => Err(Rejection::build("ビルド世代の ID が不正です。")),
    }
}

/// `_verify_name(data[key])`: a missing key is a `KeyError`.
fn verify_member(data: &Map<String, Value>, key: &str) -> Result<String, Rejection> {
    verify_name(Some(data.get(key).ok_or_else(Rejection::key_error)?))
}

fn file_digest(path: &Path) -> Result<String, Rejection> {
    Ok(sha256_hex(&mut File::open(path)?)?)
}

/// `str.endswith`/`startswith` on `str.casefold()` of a file name.
fn forbidden(name: &str) -> Result<(), Rejection> {
    let folded = text::casefold(name);
    if folded == ".env" || folded.starts_with(".env.") || folded.ends_with(".env") {
        return Err(Rejection::build(
            "環境ファイルはコンパイル対象ディレクトリの外で管理してください。",
        ));
    }
    if [".map", ".pem", ".p12", ".key", ".jks"]
        .iter()
        .any(|s| folded.ends_with(s))
    {
        return Err(Rejection::build(
            "実行時に不要な機密情報やソースマップは配布できません。",
        ));
    }
    Ok(())
}

/// `_inventory(directory)`, in `os.scandir` order.
pub fn inventory(directory: &Path) -> Result<Vec<(String, String)>, Rejection> {
    fn visit(
        folder: &Path,
        prefix: &str,
        files: &mut Vec<(String, String)>,
    ) -> Result<(), Rejection> {
        for entry in std::fs::read_dir(folder)? {
            let entry = entry?;
            let name = entry
                .file_name()
                .into_string()
                .map_err(|_| Rejection::Caught("UnicodeEncodeError".to_string()))?;
            let path = folder.join(&name);
            let meta = check_entry(&path)?;
            let relative = format!("{prefix}{name}");
            if meta.is_dir() {
                visit(&path, &format!("{relative}/"), files)?;
                continue;
            }
            forbidden(&name)?;
            files.push((relative, file_digest(&path)?));
        }
        Ok(())
    }

    safe(directory, false)?;
    let mut files = Vec::new();
    visit(directory, "", &mut files)?;
    Ok(files)
}

/// `_pointer(root)["current"]`; `None` without a `current.json`.
fn current(store: &Path) -> Result<Option<String>, Rejection> {
    let path = store.join("current.json");
    if !lexists(&path) {
        return Ok(None);
    }
    let data = management_json(&path)?;
    if data.len() != 2 || !data.contains_key("current") || !data.contains_key("previous") {
        return Err(Rejection::build("現在の世代情報が不正です。"));
    }
    let name = verify_name(data.get("current"))?;
    if !data.get("previous").is_some_and(Value::is_null) {
        verify_name(data.get("previous"))?;
    }
    Ok(Some(name))
}

/// One inspected generation (`NativeRuntime`).
struct Inspected {
    selected: Selected,
    metadata: Map<String, Value>,
}

fn files_value<'a>(files: impl Iterator<Item = &'a (String, String)>) -> Value {
    Value::Object(
        files
            .map(|(k, v)| (k.clone(), Value::String(v.clone())))
            .collect(),
    )
}

/// `_inspect(folder, name, settings)`.
fn inspect(
    store: &Path,
    name: &str,
    settings: &Settings,
    abi: &Value,
) -> Result<Inspected, Rejection> {
    let folder = store.join("generations").join(name);
    let metadata = management_json(&folder.join("manifest.json"))?;
    if metadata.get("schema").and_then(Value::as_str) != Some(SCHEMA)
        || digest(&Value::Object(metadata.clone())) != name
    {
        return Err(Rejection::build("実行世代のマニフェストが一致しません。"));
    }
    if !get_eq(metadata.get("abi"), abi) {
        return Err(Rejection::build(
            "OS または Python ABI がビルドと一致しません。",
        ));
    }
    if !get_eq(metadata.get("public"), &settings.to_value()) {
        return Err(Rejection::build(
            "プロファイル・公開パス・ポート・ブランド設定がビルドと一致しません。",
        ));
    }
    let actual: Vec<(String, String)> = inventory(&folder)?
        .into_iter()
        .filter(|(k, _)| k != "manifest.json")
        .collect();
    if !actual.iter().any(|(k, _)| k == LIBRARY)
        || !get_eq(metadata.get("files"), &files_value(actual.iter()))
    {
        return Err(Rejection::build(
            "実行ライブラリまたは Web 成果物の内容が一致しません。",
        ));
    }
    let keys: Vec<String> = actual.into_iter().map(|(k, _)| k).collect();
    html::check_web(&folder.join("client"), &keys, settings)?;
    Ok(Inspected {
        selected: Selected::in_store(
            store,
            name,
            metadata
                .get("revision")
                .and_then(Value::as_str)
                .unwrap_or_default(),
        ),
        metadata,
    })
}

/// The keys of an object member in file order, a repeated key keeping its
/// first position with its last value (Python `dict` from `json.loads`).
#[derive(Debug, Default)]
struct Ordered(Option<Result<Vec<(String, Value)>, ()>>);

impl<'de> Deserialize<'de> for Ordered {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct Entries;
        impl<'de> Visitor<'de> for Entries {
            type Value = Result<Vec<(String, Value)>, ()>;

            fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
                f.write_str("any JSON value")
            }

            fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Self::Value, A::Error> {
                let mut entries: Vec<(String, Value)> = Vec::new();
                while let Some((key, value)) = map.next_entry::<String, Value>()? {
                    match entries.iter_mut().find(|(k, _)| *k == key) {
                        Some(entry) => entry.1 = value,
                        None => entries.push((key, value)),
                    }
                }
                Ok(Ok(entries))
            }

            fn visit_seq<A: serde::de::SeqAccess<'de>>(
                self,
                mut seq: A,
            ) -> Result<Self::Value, A::Error> {
                while seq.next_element::<serde::de::IgnoredAny>()?.is_some() {}
                Ok(Err(()))
            }

            fn visit_str<E>(self, _: &str) -> Result<Self::Value, E> {
                Ok(Err(()))
            }

            fn visit_bool<E>(self, _: bool) -> Result<Self::Value, E> {
                Ok(Err(()))
            }

            fn visit_i64<E>(self, _: i64) -> Result<Self::Value, E> {
                Ok(Err(()))
            }

            fn visit_u64<E>(self, _: u64) -> Result<Self::Value, E> {
                Ok(Err(()))
            }

            fn visit_f64<E>(self, _: f64) -> Result<Self::Value, E> {
                Ok(Err(()))
            }

            fn visit_unit<E>(self) -> Result<Self::Value, E> {
                Ok(Err(()))
            }
        }
        deserializer
            .deserialize_any(Entries)
            .map(|e| Ordered(Some(e)))
    }
}

/// The `history` member of a Web pointer, the last one winning.
#[derive(Debug, Default)]
struct History(Ordered);

impl<'de> Deserialize<'de> for History {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct Top;
        impl<'de> Visitor<'de> for Top {
            type Value = History;

            fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
                f.write_str("a JSON object")
            }

            fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<History, A::Error> {
                let mut history = History::default();
                while let Some(key) = map.next_key::<String>()? {
                    if key == "history" {
                        history = History(map.next_value::<Ordered>()?);
                    } else {
                        map.next_value::<serde::de::IgnoredAny>()?;
                    }
                }
                Ok(history)
            }
        }
        deserializer.deserialize_map(Top)
    }
}

/// `read_web(root, base)["current"]` for an existing pointer.
fn read_web(path: &Path) -> Result<String, Rejection> {
    let data = management_json(path)?;
    let current = verify_member(&data, "current")?;
    verify_member(&data, "accepted_source")?;
    if !data.contains_key("history") {
        return Err(Rejection::key_error());
    }
    // `management_json` already accepted the document; read the history
    // again to keep its member order.
    let text = std::fs::read_to_string(path)?;
    let ordered = serde_json::from_str::<History>(&json::python_numbers(&text))
        .map_err(|_| Rejection::build("世代管理ファイルを読み取れません。"))?;
    let entries = match ordered.0.0 {
        Some(Ok(entries)) => entries,
        _ => return Err(Rejection::Uncaught("AttributeError".to_string())),
    };
    for (name, expires) in entries {
        verify_name(Some(&Value::String(name)))?;
        if !(expires.is_i64() || expires.is_u64()) {
            return Err(Rejection::build("Web 保持期限が不正です。"));
        }
    }
    Ok(current)
}

/// `inspect_web(root, base, name)`.
fn inspect_web(
    store: &Path,
    base: &Inspected,
    name: &str,
    settings: &Settings,
) -> Result<(), Rejection> {
    let (metadata, client) = if name == base.selected.generation {
        (base.metadata.clone(), base.selected.static_dir.clone())
    } else {
        let folder = store.join("web").join(name);
        let meta = management_json(&folder.join("manifest.json"))?;
        let generation = Value::String(base.selected.generation.clone());
        let base_public = base.metadata.get("public").cloned().unwrap_or(Value::Null);
        if digest(&Value::Object(meta.clone())) != name
            || !py_eq(
                meta.get("base").ok_or_else(Rejection::key_error)?,
                &generation,
            )
            || !py_eq(
                meta.get("public").ok_or_else(Rejection::key_error)?,
                &base_public,
            )
        {
            return Err(Rejection::build("Web 世代の配備先が一致しません。"));
        }
        (meta, folder.join("client"))
    };
    let files: Vec<(String, String)> = inventory(&client)?
        .into_iter()
        .map(|(k, v)| (format!("client/{k}"), v))
        .collect();
    let expected = match metadata.get("files").ok_or_else(Rejection::key_error)? {
        Value::Object(map) => Value::Object(
            map.iter()
                .filter(|(k, _)| k.starts_with("client/"))
                .map(|(k, v)| (k.clone(), v.clone()))
                .collect(),
        ),
        _ => return Err(Rejection::Uncaught("AttributeError".to_string())),
    };
    if !py_eq(&files_value(files.iter()), &expected) {
        return Err(Rejection::build(
            "Web ファイルがマニフェストと一致しません。",
        ));
    }
    let keys: Vec<String> = files.into_iter().map(|(k, _)| k).collect();
    html::check_web(&client, &keys, settings)
}

fn exists(path: &Path) -> Result<bool, Rejection> {
    match std::fs::metadata(path) {
        Ok(_) => Ok(true),
        Err(error)
            if matches!(
                error.kind(),
                io::ErrorKind::NotFound | io::ErrorKind::NotADirectory
            ) =>
        {
            Ok(false)
        }
        Err(error) => Err(error.into()),
    }
}

/// Inspect the native and Web artifacts independently of the moving checkout.
pub fn resolve(
    root: &Path,
    generation: Option<&str>,
    env: &Env,
    abi: &Value,
) -> Result<Selected, Rejection> {
    safe(root, false)?;
    let name = match generation {
        Some(name) => verify_name(Some(&Value::String(name.to_string())))?,
        None => current(&store(root))?
            .ok_or_else(|| Rejection::build("使用するビルドが未選択です。"))?,
    };
    let settings = public_settings(env)?;
    let folder = store(root);
    let selected = inspect(&folder, &name, &settings, abi)?;
    let pointer = folder.join(format!("web-{name}.json"));
    if exists(&pointer)? {
        inspect_web(&folder, &selected, &read_web(&pointer)?, &settings)?;
    }
    Ok(selected.selected)
}

/// The launcher's verification of the selected generation for `python`.
pub fn verify_launch(python: &Path, root: &Path, env: &Env) -> Result<Selected, Failure> {
    let abi = abi::interpreter_abi(python).map_err(Rejection::into_failure)?;
    resolve(root, None, env, &abi).map_err(Rejection::into_failure)
}
