//! Physical-path checks shared by the launch gate, the profile selectors and
//! the generation store (`start_native._plain` and
//! `build_native_runtime._check_entry` / `_safe`).

use std::fs::{self, Metadata};
use std::io;
use std::os::windows::fs::MetadataExt;
use std::path::{Component, Path, PathBuf};

use super::Failure;

const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x400;

pub(crate) fn is_reparse(meta: &Metadata) -> bool {
    meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0
}

fn normal_absolute(path: &Path) -> bool {
    path.is_absolute() && !path.components().any(|c| matches!(c, Component::ParentDir))
}

/// Whether anything (including a dangling link) exists at `path`.
pub(crate) fn lexists(path: &Path) -> bool {
    fs::symlink_metadata(path).is_ok()
}

/// `start_native._plain`: every existing component of a boot input is a
/// physical directory (the last one a regular file unless `directory`).
pub fn plain(path: &Path, directory: bool) -> Result<(), Failure> {
    if !normal_absolute(path) {
        return Err(Failure::check("起動パスを確認できません。"));
    }
    let parts: Vec<&Path> = path.ancestors().collect();
    for (index, part) in parts.iter().rev().enumerate() {
        let meta = fs::symlink_metadata(part)?;
        let last = index + 1 == parts.len();
        let expected = if directory || !last {
            meta.is_dir()
        } else {
            meta.is_file()
        };
        if !expected || is_reparse(&meta) {
            return Err(Failure::check(
                "起動領域内のリンクまたは不正なパスを拒否しました。",
            ));
        }
    }
    Ok(())
}

/// `build_native_runtime._check_entry`.
pub fn check_entry(path: &Path) -> Result<Metadata, Failure> {
    let meta = fs::symlink_metadata(path)?;
    let name = path
        .file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_default();
    if meta.file_type().is_symlink() || is_reparse(&meta) {
        return Err(Failure::Check(format!(
            "リンクされた入力・出力を利用できません。{name}"
        )));
    }
    if !(meta.is_dir() || meta.is_file()) {
        return Err(Failure::Check(format!(
            "通常ファイルまたはディレクトリが必要です。{name}"
        )));
    }
    Ok(meta)
}

/// `build_native_runtime._safe`: walk before resolving, never follow a link.
pub fn safe(path: &Path, create: bool) -> Result<(), Failure> {
    if !normal_absolute(path) {
        return Err(Failure::check("正規化済みの絶対パスを指定してください。"));
    }
    let mut cursor = PathBuf::new();
    for component in path.components() {
        cursor.push(component.as_os_str());
        if !matches!(component, Component::Normal(_)) {
            continue;
        }
        match check_entry(&cursor) {
            Ok(_) => {}
            Err(Failure::Io(error)) if create && error.kind() == io::ErrorKind::NotFound => {
                match fs::create_dir(&cursor) {
                    Ok(()) => {}
                    Err(e) if e.kind() == io::ErrorKind::AlreadyExists => {}
                    Err(e) => return Err(e.into()),
                }
                check_entry(&cursor)?;
            }
            Err(other) => return Err(other),
        }
    }
    Ok(())
}

/// `PureWindowsPath` equality: separators and case do not matter.
pub fn same_path(a: &Path, b: &Path) -> bool {
    fn key(path: &Path) -> Vec<String> {
        path.components()
            .map(|c| c.as_os_str().to_string_lossy().to_lowercase())
            .collect()
    }
    key(a) == key(b)
}
