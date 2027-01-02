//! Generation store and selection lock of `scripts/build_native_runtime.py`.
//!
//! The launcher owns `switch.lock` (the same 1-byte `LockFileEx` region as
//! `_switch_guard`'s `msvcrt.locking`) while the generation is verified and
//! the child is created. The manifest, source and Web verification is
//! `super::verifier`, checked against the interpreter that runs `main.py`.

use std::path::{Path, PathBuf};

use serde_json::{Map, Value};

use super::Failure;
use super::paths::{check_entry, lexists, safe};
use crate::file_lock::FileLock;

/// `build_native_runtime.LIBRARY` on Windows.
pub const LIBRARY: &str = "aoitalk_native.dll";

const MANAGEMENT_LIMIT: u64 = 4 * 1024 * 1024;

fn lower_hex(value: &str, len: usize) -> bool {
    value.len() == len
        && value
            .bytes()
            .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

/// `build_native_runtime._json`.
pub fn management_json(path: &Path) -> Result<Map<String, Value>, Failure> {
    safe(path, false)?;
    if std::fs::metadata(path)?.len() > MANAGEMENT_LIMIT {
        return Err(Failure::check(
            "世代管理ファイルの大きさが上限を超えています。",
        ));
    }
    let raw = std::fs::read(path)?;
    let unreadable = || Failure::check("世代管理ファイルを読み取れません。");
    let text = String::from_utf8(raw).map_err(|_| unreadable())?;
    match super::verifier::json::loads(&text).map_err(|_| unreadable())? {
        Value::Object(map) => Ok(map),
        _ => Err(Failure::check("世代管理ファイルの形式が不正です。")),
    }
}

pub fn store(root: &Path) -> PathBuf {
    root.join("cache").join("native-runtime")
}

/// The held selection lock (`_switch_guard`).
#[derive(Debug)]
pub struct SwitchGuard {
    _lock: FileLock,
}

pub fn switch_guard(store: &Path) -> Result<SwitchGuard, Failure> {
    safe(store, true)?;
    let path = store.join("switch.lock");
    if lexists(&path) {
        check_entry(&path)?;
    }
    match FileLock::try_lock(&path) {
        Ok(Some(lock)) => Ok(SwitchGuard { _lock: lock }),
        Ok(None) => Err(Failure::check(
            "実行世代の選択を他の処理が変更中です。完了後に再度起動してください。",
        )),
        Err(_) => Err(Failure::other("OSError")),
    }
}

/// One verified generation.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Selected {
    pub generation: String,
    pub revision: String,
    pub library: PathBuf,
    pub static_dir: PathBuf,
}

impl Selected {
    /// The generation at its place in `store`.
    pub fn in_store(store: &Path, generation: &str, revision: &str) -> Self {
        let folder = store.join("generations").join(generation);
        Self {
            generation: generation.to_string(),
            revision: revision.to_string(),
            library: folder.join(LIBRARY),
            static_dir: folder.join("client"),
        }
    }

    /// Accept only a well-formed generation of this checkout's store.
    pub fn check(&self, store: &Path) -> Result<(), Failure> {
        if !lower_hex(&self.generation, 64)
            || !lower_hex(&self.revision, 40)
            || *self != Self::in_store(store, &self.generation, &self.revision)
        {
            return Err(Failure::check("検証済みの実行世代の場所が一致しません。"));
        }
        Ok(())
    }
}
