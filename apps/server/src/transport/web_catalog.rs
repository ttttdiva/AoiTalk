//! Serve a mutable checkout's Web generations directly from Axum.
//!
//! `scripts/build_native_runtime.py` builds, verifies and switches the
//! generations under one lock. This catalog only reads that store: the
//! selected Web release, its unexpired history and, for seven days after a
//! backend switch, the `/assets/` of retired backends. Every listed file is
//! checked against its manifest digest before the table is exchanged, and
//! no path outside a manifest can be served.
use serde_json::{Map, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, HashMap},
    fs, io,
    path::{Component, Path, PathBuf},
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    time::{SystemTime, UNIX_EPOCH},
};
use tokio::sync::{Mutex, watch};

const SCHEMA: &str = "aoitalk-native-runtime/v1";
const JSON_LIMIT: u64 = 4 * 1024 * 1024;
/// Only these non-asset files come from the selected release, never history.
const ENTRY_FILES: [&str; 3] = ["/index.html", "/aoitalk.svg", "/notifications-sw.js"];
/// Non-asset files an optional module adds. They come from the selected release
/// only, never history, and only the listed paths are served.
const EXTRA_FILES: &[&[&str]] = &[
    // edition:personal begin character
    #[cfg(feature = "characters")]
    &super::companion_front::FILES,
    // edition:personal end character
];
/// Extra files that only a signed-in user may read, with their public aliases.
const MEMBER_ROUTES: &[fn(&str) -> Option<&'static str>] = &[
    // edition:personal begin character
    #[cfg(feature = "characters")]
    super::companion_front::member_file,
    // edition:personal end character
];

pub(super) fn extra_file(path: &str) -> bool {
    EXTRA_FILES.iter().any(|files| files.contains(&path))
}

pub(super) fn member_file(path: &str) -> Option<&'static str> {
    MEMBER_ROUTES.iter().find_map(|route| route(path))
}

fn entry_file(path: &str) -> bool {
    ENTRY_FILES.contains(&path) || extra_file(path)
}

#[derive(Clone, Debug, PartialEq)]
struct Entry {
    file: PathBuf,
    expires: Option<i64>,
}

#[derive(Default)]
struct Selection {
    pointer: Option<Map<String, Value>>,
    current: String,
    entries: HashMap<String, Entry>,
}

struct Base {
    generation: String,
    store: PathBuf,
    client: PathBuf,
    metadata: Map<String, Value>,
}

pub(super) struct Catalog {
    base: Base,
    /// `None` until the retired backends have been verified after startup.
    retired: watch::Sender<Option<Arc<HashMap<String, Entry>>>>,
    retired_started: AtomicBool,
    selection: Mutex<Selection>,
}

pub(super) struct Resolved {
    pub file: PathBuf,
    pub generation: String,
}

fn now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| i64::try_from(d.as_secs()).unwrap_or(i64::MAX))
}

/// Byte-identical to Python `json.dumps(sort_keys=True, separators=(",", ":"),
/// ensure_ascii=False)`, which names every generation.
fn canonical(value: &Value, out: &mut Vec<u8>) {
    match value {
        Value::Object(map) => {
            let mut keys: Vec<&String> = map.keys().collect();
            keys.sort();
            out.push(b'{');
            for (index, key) in keys.into_iter().enumerate() {
                if index > 0 {
                    out.push(b',');
                }
                canonical(&Value::String(key.clone()), out);
                out.push(b':');
                canonical(&map[key], out);
            }
            out.push(b'}');
        }
        Value::Array(items) => {
            out.push(b'[');
            for (index, item) in items.iter().enumerate() {
                if index > 0 {
                    out.push(b',');
                }
                canonical(item, out);
            }
            out.push(b']');
        }
        // Scalars and string escapes match Python for the manifest's types.
        other => out.extend(serde_json::to_vec(other).unwrap_or_default()),
    }
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn digest(value: &Map<String, Value>) -> String {
    let mut bytes = Vec::new();
    canonical(&Value::Object(value.clone()), &mut bytes);
    hex(&Sha256::digest(&bytes))
}

fn name(value: Option<&Value>) -> anyhow::Result<&str> {
    match value.and_then(Value::as_str) {
        Some(text)
            if text.len() == 64 && text.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')) =>
        {
            Ok(text)
        }
        _ => anyhow::bail!("ビルド世代の ID が不正です"),
    }
}

fn check_entry(path: &Path) -> io::Result<fs::Metadata> {
    let info = fs::symlink_metadata(path)?;
    #[cfg(windows)]
    let reparse = {
        use std::os::windows::fs::MetadataExt;
        info.file_attributes() & 0x400 != 0
    };
    #[cfg(not(windows))]
    let reparse = false;
    if info.file_type().is_symlink() || reparse {
        return Err(io::Error::other("リンクされた配信物を利用できません"));
    }
    if !(info.is_dir() || info.is_file()) {
        return Err(io::Error::other("通常ファイルまたはディレクトリが必要です"));
    }
    Ok(info)
}

/// Walk before opening. Never follow a junction or symbolic link in the store.
fn safe(path: &Path) -> io::Result<fs::Metadata> {
    if !path.is_absolute() || path.components().any(|c| c == Component::ParentDir) {
        return Err(io::Error::other("正規化済みの絶対パスが必要です"));
    }
    let mut cursor = PathBuf::new();
    let mut last = None;
    for part in path.components() {
        cursor.push(part);
        if matches!(part, Component::Normal(_)) {
            last = Some(check_entry(&cursor)?);
        }
    }
    last.ok_or_else(|| io::Error::other("配信物のパスが不正です"))
}

fn read_json(path: &Path) -> anyhow::Result<Map<String, Value>> {
    let info = safe(path)?;
    anyhow::ensure!(info.is_file(), "世代管理ファイルが必要です");
    anyhow::ensure!(
        info.len() <= JSON_LIMIT,
        "世代管理ファイルの大きさが上限を超えています"
    );
    match serde_json::from_slice(&fs::read(path)?)? {
        Value::Object(map) => Ok(map),
        _ => anyhow::bail!("世代管理ファイルの形式が不正です"),
    }
}

fn file_digest(path: &Path) -> io::Result<String> {
    use io::Read;
    let mut hasher = Sha256::new();
    let mut file = fs::File::open(path)?;
    let mut buffer = vec![0_u8; 64 * 1024];
    loop {
        let count = file.read(&mut buffer)?;
        if count == 0 {
            break;
        }
        hasher.update(&buffer[..count]);
    }
    Ok(hex(&hasher.finalize()))
}

/// Mirrors `_inventory`: links, environment files, source maps and keys fail.
fn inventory(directory: &Path) -> anyhow::Result<BTreeMap<String, String>> {
    fn visit(
        root: &Path,
        folder: &Path,
        files: &mut BTreeMap<String, String>,
    ) -> anyhow::Result<()> {
        for item in fs::read_dir(folder)? {
            let path = item?.path();
            if check_entry(&path)?.is_dir() {
                visit(root, &path, files)?;
                continue;
            }
            let filename = path
                .file_name()
                .and_then(|n| n.to_str())
                .ok_or_else(|| anyhow::anyhow!("配信物の名前が不正です"))?
                .to_lowercase();
            anyhow::ensure!(
                !(filename == ".env"
                    || filename.starts_with(".env.")
                    || filename.ends_with(".env")),
                "環境ファイルは配信できません"
            );
            anyhow::ensure!(
                ![".map", ".pem", ".p12", ".key", ".jks"]
                    .iter()
                    .any(|suffix| filename.ends_with(suffix)),
                "実行時に不要な機密情報やソースマップは配布できません"
            );
            let relative = path
                .strip_prefix(root)?
                .components()
                .map(|c| c.as_os_str().to_str().map(str::to_owned))
                .collect::<Option<Vec<_>>>()
                .ok_or_else(|| anyhow::anyhow!("配信物の名前が不正です"))?
                .join("/");
            files.insert(relative, file_digest(&path)?);
        }
        Ok(())
    }
    anyhow::ensure!(safe(directory)?.is_dir(), "配信物のディレクトリが必要です");
    let mut files = BTreeMap::new();
    visit(directory, directory, &mut files)?;
    Ok(files)
}

/// The client tree must equal the manifest's `client/` subset exactly.
fn verify_client(client: &Path, metadata: &Map<String, Value>) -> anyhow::Result<()> {
    let expected = metadata
        .get("files")
        .and_then(Value::as_object)
        .ok_or_else(|| anyhow::anyhow!("マニフェストにファイル一覧がありません"))?
        .iter()
        .filter(|(key, _)| key.starts_with("client/"))
        .map(|(key, value)| Some((key.clone(), value.as_str()?.to_owned())))
        .collect::<Option<BTreeMap<_, _>>>()
        .ok_or_else(|| anyhow::anyhow!("マニフェストのファイル一覧が不正です"))?;
    let actual = inventory(client)?
        .into_iter()
        .map(|(key, value)| (format!("client/{key}"), value))
        .collect::<BTreeMap<_, _>>();
    anyhow::ensure!(
        actual == expected,
        "Web ファイルがマニフェストと一致しません"
    );
    Ok(())
}

fn under(folder: &Path, relative: &str) -> PathBuf {
    let mut path = folder.to_path_buf();
    path.extend(relative.split('/'));
    path
}

impl Base {
    /// `static_dir` is `<store>/generations/<generation>/client`, already
    /// fully verified by `resolve_runtime` before this process loaded it.
    fn open(static_dir: &Path, generation: &str) -> anyhow::Result<Self> {
        let generation = name(Some(&Value::String(generation.to_owned())))?.to_owned();
        let folder = static_dir.parent();
        let generations = folder.and_then(Path::parent);
        anyhow::ensure!(
            static_dir.file_name().is_some_and(|n| n == "client")
                && folder
                    .and_then(Path::file_name)
                    .is_some_and(|n| n == generation.as_str())
                && generations
                    .and_then(Path::file_name)
                    .is_some_and(|n| n == "generations"),
            "Web 配信先が実行世代の配置と一致しません"
        );
        let store = generations
            .and_then(Path::parent)
            .ok_or_else(|| anyhow::anyhow!("世代の保存先がありません"))?
            .to_path_buf();
        let metadata = read_json(&static_dir.with_file_name("manifest.json"))?;
        anyhow::ensure!(
            metadata.get("schema").and_then(Value::as_str) == Some(SCHEMA)
                && digest(&metadata) == generation,
            "実行世代が一致しません"
        );
        Ok(Self {
            generation,
            store,
            client: static_dir.to_path_buf(),
            metadata,
        })
    }

    fn pointer_path(&self) -> PathBuf {
        self.store.join(format!("web-{}.json", self.generation))
    }

    /// Mirrors `read_web`: the default selects the backend's own client.
    fn read_web(&self) -> anyhow::Result<Map<String, Value>> {
        let path = self.pointer_path();
        match fs::symlink_metadata(&path) {
            Err(error) if error.kind() == io::ErrorKind::NotFound => {
                let mut pointer = Map::new();
                pointer.insert("current".into(), Value::String(self.generation.clone()));
                pointer.insert("history".into(), Value::Object(Map::new()));
                pointer.insert("previous".into(), Value::Null);
                pointer.insert(
                    "accepted_source".into(),
                    self.metadata.get("source").cloned().unwrap_or(Value::Null),
                );
                return Ok(pointer);
            }
            Err(error) => return Err(error.into()),
            Ok(_) => (),
        }
        let pointer = read_json(&path)?;
        name(pointer.get("current"))?;
        name(pointer.get("accepted_source"))?;
        let history = pointer
            .get("history")
            .and_then(Value::as_object)
            .ok_or_else(|| anyhow::anyhow!("Web 保持期限が不正です"))?;
        for (key, expires) in history {
            name(Some(&Value::String(key.clone())))?;
            anyhow::ensure!(expires.is_i64(), "Web 保持期限が不正です");
        }
        Ok(pointer)
    }

    /// Mirrors `inspect_web` and returns the release's client directory.
    fn inspect_web(&self, release: &str) -> anyhow::Result<(PathBuf, Map<String, Value>)> {
        if release == self.generation {
            verify_client(&self.client, &self.metadata)?;
            return Ok((self.client.clone(), self.metadata.clone()));
        }
        let folder = self.store.join("web").join(release);
        let metadata = read_json(&folder.join("manifest.json"))?;
        anyhow::ensure!(
            digest(&metadata) == release
                && metadata.get("base").and_then(Value::as_str) == Some(self.generation.as_str())
                && metadata.get("public") == self.metadata.get("public"),
            "Web 世代の配備先が一致しません"
        );
        let client = folder.join("client");
        verify_client(&client, &metadata)?;
        Ok((client, metadata))
    }

    /// The selected release first, then unexpired history, newest first.
    fn load(&self, pointer: &Map<String, Value>) -> anyhow::Result<HashMap<String, Entry>> {
        let active = name(pointer.get("current"))?;
        let mut releases = vec![(active.to_owned(), None)];
        let mut history = pointer
            .get("history")
            .and_then(Value::as_object)
            .map(|items| {
                items
                    .iter()
                    .filter_map(|(key, value)| Some((key.clone(), Some(value.as_i64()?))))
                    .collect::<Vec<_>>()
            })
            .unwrap_or_default();
        history.sort_by_key(|(_, expires)| std::cmp::Reverse(*expires));
        releases.extend(history);
        let mut entries = HashMap::new();
        let time = now();
        for (release, expires) in releases {
            if expires.is_some_and(|t| t <= time) {
                continue;
            }
            let (client, metadata) = match self.inspect_web(&release) {
                Ok(value) => value,
                Err(error) if release == active => return Err(error),
                Err(_) => continue,
            };
            let Some(files) = metadata.get("files").and_then(Value::as_object) else {
                continue;
            };
            for key in files.keys() {
                let Some(relative) = key.strip_prefix("client/") else {
                    continue;
                };
                let path = format!("/{relative}");
                if !path.starts_with("/assets/") && (expires.is_some() || !entry_file(&path)) {
                    continue;
                }
                entries.entry(path).or_insert_with(|| Entry {
                    file: under(&client, relative),
                    expires,
                });
            }
        }
        Ok(entries)
    }

    /// Assets of backends switched away from within seven days. HTML and the
    /// notification worker never cross a backend boundary.
    fn load_retired(&self) -> HashMap<String, Entry> {
        let mut retired = HashMap::new();
        let path = self.store.join("retired-web.json");
        if fs::symlink_metadata(&path).is_err() {
            return retired;
        }
        let Ok(list) = read_json(&path) else {
            return retired;
        };
        let mut list = list
            .into_iter()
            .filter_map(|(key, value)| Some((key, value.as_i64()?)))
            .collect::<Vec<_>>();
        list.sort_by_key(|(_, expires)| std::cmp::Reverse(*expires));
        let time = now();
        for (generation, expiry) in list {
            if generation == self.generation || expiry <= time {
                continue;
            }
            let Ok(old) = self.retired_base(&generation) else {
                continue;
            };
            let Ok(entries) = old.read_web().and_then(|pointer| old.load(&pointer)) else {
                continue;
            };
            for (key, entry) in entries {
                if key.starts_with("/assets/") {
                    retired.entry(key).or_insert(Entry {
                        file: entry.file,
                        expires: Some(entry.expires.map_or(expiry, |until| until.min(expiry))),
                    });
                }
            }
        }
        retired
    }

    /// Same schema, ABI and public settings as the running backend. The
    /// library is not loaded or served, so only the client tree is hashed.
    fn retired_base(&self, generation: &str) -> anyhow::Result<Self> {
        let generation = name(Some(&Value::String(generation.to_owned())))?.to_owned();
        let folder = self.store.join("generations").join(&generation);
        let metadata = read_json(&folder.join("manifest.json"))?;
        anyhow::ensure!(
            metadata.get("schema").and_then(Value::as_str) == Some(SCHEMA)
                && digest(&metadata) == generation
                && metadata.get("abi") == self.metadata.get("abi")
                && metadata.get("public") == self.metadata.get("public"),
            "実行世代のマニフェストが一致しません"
        );
        Ok(Self {
            generation,
            store: self.store.clone(),
            client: folder.join("client"),
            metadata,
        })
    }
}

impl Catalog {
    /// Blocking. Fails startup when the selected release cannot be verified.
    pub(super) fn open(static_dir: &Path, generation: &str) -> anyhow::Result<Self> {
        let base = Base::open(static_dir, generation)?;
        let pointer = base.read_web()?;
        let entries = base.load(&pointer)?;
        let current = name(pointer.get("current"))?.to_owned();
        Ok(Self {
            base,
            retired: watch::channel(None).0,
            retired_started: AtomicBool::new(false),
            selection: Mutex::new(Selection {
                pointer: Some(pointer),
                current,
                entries,
            }),
        })
    }

    /// Hash the retired backends' assets once, off the startup path. The
    /// server calls this after its listeners are up; a request that needs a
    /// retired asset starts it too, so it can never wait on nothing.
    pub(super) fn start_retired(self: &Arc<Self>) {
        if self.retired_started.swap(true, Ordering::AcqRel) {
            return;
        }
        let catalog = self.clone();
        // A spawned task: a disconnected request cannot cancel the work that
        // other clients are waiting for.
        tokio::spawn(async move {
            let worker = catalog.clone();
            let loaded = tokio::task::spawn_blocking(move || worker.base.load_retired())
                .await
                .unwrap_or_default();
            catalog.retired.send_replace(Some(Arc::new(loaded)));
        });
    }

    async fn retired(self: &Arc<Self>) -> Arc<HashMap<String, Entry>> {
        self.start_retired();
        let mut ready = self.retired.subscribe();
        let loaded = ready
            .wait_for(Option::is_some)
            .await
            .ok()
            .and_then(|value| value.clone());
        loaded.unwrap_or_default()
    }

    /// Re-read the selection on every request, as the deploy probe expects,
    /// and exchange the table only after the new release has been verified.
    pub(super) async fn resolve(self: &Arc<Self>, path: &str) -> anyhow::Result<Option<Resolved>> {
        let mut selection = self.selection.lock().await;
        let catalog = self.clone();
        let known = selection.pointer.clone();
        let changed = tokio::task::spawn_blocking(move || {
            let pointer = catalog.base.read_web()?;
            if known.as_ref() == Some(&pointer) {
                return Ok(None);
            }
            let entries = catalog.base.load(&pointer)?;
            Ok::<_, anyhow::Error>(Some((pointer, entries)))
        })
        .await??;
        if let Some((pointer, entries)) = changed {
            selection.current = name(pointer.get("current"))?.to_owned();
            selection.pointer = Some(pointer);
            selection.entries = entries;
        }
        let mut entry = selection.entries.get(path).cloned();
        let generation = selection.current.clone();
        drop(selection);
        // Only a miss under /assets/ waits for the retired table; the current
        // release, HTML and unknown paths answer without it.
        if entry.is_none() && path.starts_with("/assets/") {
            entry = self.retired().await.get(path).cloned();
        }
        let time = now();
        let Some(entry) = entry.filter(|entry| entry.expires.is_none_or(|t| t > time)) else {
            return Ok(None);
        };
        let file = tokio::task::spawn_blocking(move || {
            anyhow::ensure!(
                safe(&entry.file)?.is_file(),
                "配信物が通常ファイルではありません"
            );
            Ok::<_, anyhow::Error>(entry.file)
        })
        .await??;
        Ok(Some(Resolved { file, generation }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    struct Store(PathBuf);

    impl Drop for Store {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn object(value: Value) -> Map<String, Value> {
        match value {
            Value::Object(map) => map,
            _ => unreachable!(),
        }
    }

    fn write(folder: &Path, files: &[(&str, &str)]) -> Map<String, Value> {
        let mut listed = Map::new();
        for (relative, body) in files {
            let path = under(folder, relative);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(&path, body).unwrap();
            listed.insert(
                format!("client/{relative}"),
                Value::String(hex(&Sha256::digest(body.as_bytes()))),
            );
        }
        listed
    }

    fn generation(store: &Path, files: &[(&str, &str)], public: &Value) -> String {
        let stage = store.join("generations").join("stage");
        let listed = write(&stage.join("client"), files);
        let metadata = object(json!({
            "schema": SCHEMA, "source": "s".repeat(64), "abi": {"python": "cp312"},
            "public": public, "files": listed,
        }));
        let id = digest(&metadata);
        fs::write(
            stage.join("manifest.json"),
            serde_json::to_vec(&metadata).unwrap(),
        )
        .unwrap();
        fs::rename(&stage, store.join("generations").join(&id)).unwrap();
        id
    }

    fn web(store: &Path, base: &str, files: &[(&str, &str)], public: &Value) -> String {
        let stage = store.join("web").join("stage");
        let listed = write(&stage.join("client"), files);
        let metadata = object(json!({"base": base, "public": public, "files": listed}));
        let id = digest(&metadata);
        fs::write(
            stage.join("manifest.json"),
            serde_json::to_vec(&metadata).unwrap(),
        )
        .unwrap();
        fs::rename(&stage, store.join("web").join(&id)).unwrap();
        id
    }

    fn store() -> Store {
        let path = std::env::temp_dir().join(format!("web-catalog-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(path.join("generations")).unwrap();
        fs::create_dir_all(path.join("web")).unwrap();
        Store(path)
    }

    fn client(store: &Path, id: &str) -> PathBuf {
        store.join("generations").join(id).join("client")
    }

    #[test]
    fn canonical_digest_matches_python_generation_names() {
        // build_native_runtime._digest of the same document.
        let value = object(
            json!({"b": 1, "a": "日本", "c": [1, {"z": "\n\u{1}"}], "d": null, "e": true, "f": -3}),
        );
        assert_eq!(
            digest(&value),
            "e5f3984338b6e53aa67cd6f86133ce99b847260f9377c48f98b7489f0dd4fd76"
        );
    }

    #[tokio::test]
    async fn serves_selected_release_history_assets_and_retired_assets_only() {
        let root = store();
        let public = json!({"port": 3002});
        let old = generation(
            &root.0,
            &[("index.html", "old"), ("assets/retired.js", "r")],
            &public,
        );
        let base = generation(
            &root.0,
            &[
                ("index.html", "base"),
                ("aoitalk.svg", "svg"),
                ("notifications-sw.js", "w"),
                ("assets/base.js", "b"),
                ("front/index.html", "front"),
                ("front/other.js", "no"),
                ("front3d/model.js", "model"),
                ("front3d/other.js", "no"),
                ("other.txt", "x"),
            ],
            &public,
        );
        let future = now() + 3600;
        fs::write(
            root.0.join("retired-web.json"),
            json!({ &old: future }).to_string(),
        )
        .unwrap();
        let catalog = Arc::new(Catalog::open(&client(&root.0, &base), &base).unwrap());
        let found = catalog.resolve("/index.html").await.unwrap().unwrap();
        assert_eq!(
            (
                fs::read_to_string(&found.file).unwrap(),
                found.generation.as_str()
            ),
            ("base".into(), base.as_str())
        );
        assert!(catalog.resolve("/other.txt").await.unwrap().is_none());
        // edition:personal begin character
        #[cfg(feature = "characters")]
        {
            let found = catalog.resolve("/front/index.html").await.unwrap().unwrap();
            assert_eq!(fs::read_to_string(&found.file).unwrap(), "front");
            assert!(catalog.resolve("/front/plates.js").await.unwrap().is_none());
            assert!(catalog.resolve("/front/other.js").await.unwrap().is_none());
            let found = catalog.resolve("/front3d/model.js").await.unwrap().unwrap();
            assert_eq!(fs::read_to_string(&found.file).unwrap(), "model");
            assert!(
                catalog
                    .resolve("/front3d/other.js")
                    .await
                    .unwrap()
                    .is_none()
            );
        }
        // edition:personal end character
        assert!(
            catalog
                .resolve("/assets/missing.js")
                .await
                .unwrap()
                .is_none()
        );
        assert!(
            catalog
                .resolve("/assets/retired.js")
                .await
                .unwrap()
                .is_some()
        );

        // A Web-only switch keeps the previous assets but not its HTML.
        let next = web(
            &root.0,
            &base,
            &[("index.html", "next"), ("assets/next.js", "n")],
            &public,
        );
        let pointer = json!({"current": next, "previous": base, "history": {&base: future}, "accepted_source": "a".repeat(64)});
        fs::write(root.0.join(format!("web-{base}.json")), pointer.to_string()).unwrap();
        let found = catalog.resolve("/index.html").await.unwrap().unwrap();
        assert_eq!(
            (
                fs::read_to_string(&found.file).unwrap(),
                found.generation.as_str()
            ),
            ("next".into(), next.as_str())
        );
        assert!(catalog.resolve("/aoitalk.svg").await.unwrap().is_none());
        // Front files never come from history either.
        assert!(
            catalog
                .resolve("/front/index.html")
                .await
                .unwrap()
                .is_none()
        );
        assert!(catalog.resolve("/assets/base.js").await.unwrap().is_some());
        assert!(catalog.resolve("/assets/next.js").await.unwrap().is_some());

        // Expired history is no longer served.
        let pointer = json!({"current": next, "previous": base, "history": {&base: now() - 1}, "accepted_source": "a".repeat(64)});
        fs::write(root.0.join(format!("web-{base}.json")), pointer.to_string()).unwrap();
        assert!(catalog.resolve("/assets/base.js").await.unwrap().is_none());

        // A tampered selection is rejected instead of being served.
        fs::write(
            root.0.join("web").join(&next).join("client/assets/next.js"),
            "evil",
        )
        .unwrap();
        let pointer = json!({"current": next, "previous": base, "history": {}, "accepted_source": "a".repeat(64)});
        fs::write(root.0.join(format!("web-{base}.json")), pointer.to_string()).unwrap();
        assert!(catalog.resolve("/index.html").await.is_err());
    }

    #[tokio::test]
    async fn startup_and_current_files_do_not_wait_for_retired_assets() {
        let root = store();
        let public = json!({"port": 3002});
        let old = generation(&root.0, &[("assets/old.js", "old")], &public);
        let base = generation(&root.0, &[("index.html", "current")], &public);
        fs::write(
            root.0.join("retired-web.json"),
            json!({ &old: now() + 60 }).to_string(),
        )
        .unwrap();
        let catalog = Arc::new(Catalog::open(&client(&root.0, &base), &base).unwrap());
        // Opening verifies only the selected release.
        assert!(!catalog.retired_started.load(Ordering::Acquire));
        assert!(catalog.retired.borrow().is_none());
        let found = catalog.resolve("/index.html").await.unwrap().unwrap();
        assert_eq!(fs::read_to_string(&found.file).unwrap(), "current");
        assert!(catalog.resolve("/missing").await.unwrap().is_none());
        assert!(!catalog.retired_started.load(Ordering::Acquire));
        // An /assets/ miss starts the retired check and waits for it.
        let found = catalog.resolve("/assets/old.js").await.unwrap().unwrap();
        assert_eq!(fs::read_to_string(&found.file).unwrap(), "old");
        assert!(
            catalog
                .resolve("/assets/unknown.js")
                .await
                .unwrap()
                .is_none()
        );
    }

    #[test]
    fn startup_rejects_mismatched_layout_manifest_or_files() {
        let root = store();
        let public = json!({"port": 3002});
        let base = generation(&root.0, &[("index.html", "base")], &public);
        let dir = client(&root.0, &base);
        assert!(Catalog::open(&dir, &"0".repeat(64)).is_err());
        assert!(Catalog::open(&root.0.join("web"), &base).is_err());
        fs::write(dir.join("extra.js"), "x").unwrap();
        assert!(Catalog::open(&dir, &base).is_err());
        fs::remove_file(dir.join("extra.js")).unwrap();
        assert!(Catalog::open(&dir, &base).is_ok());
        fs::write(dir.join("index.html"), "changed").unwrap();
        assert!(Catalog::open(&dir, &base).is_err());
    }
}
