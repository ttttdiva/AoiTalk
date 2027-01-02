//! `build_native_runtime._abi()` of the interpreter that runs `main.py`,
//! read from its installation without executing Python.
//!
//! The interpreter's base directory is the `home` of its `pyvenv.cfg` (next
//! to the executable or one level up, as CPython's `getpath` finds it), or
//! the executable's own directory. Its single `python3XY[t].dll` gives
//! `sys.implementation.cache_tag` and, through the PE header, the pointer
//! size. `platform.machine()` is the native machine of this Windows.
//! `sysconfig.get_config_var("SOABI")` is `None` up to Python 3.12 on
//! Windows and `cp3XY[t]-<platform tag>` from 3.13.

use std::fs;
use std::path::{Path, PathBuf};

use serde_json::{Value, json};

use super::Rejection;

const IMAGE_FILE_MACHINE_I386: u16 = 0x014c;
const IMAGE_FILE_MACHINE_ARMNT: u16 = 0x01c4;
const IMAGE_FILE_MACHINE_AMD64: u16 = 0x8664;
const IMAGE_FILE_MACHINE_ARM64: u16 = 0xaa64;

fn unknown() -> Rejection {
    Rejection::Build("起動する Python の ABI を判定できません。".to_string())
}

/// `home` of a `pyvenv.cfg`, as `getpath` reads it.
fn cfg_value(text: &str, wanted: &str) -> Option<String> {
    text.lines().find_map(|line| {
        let (key, value) = line.split_once('=')?;
        (key.trim().eq_ignore_ascii_case(wanted)).then(|| value.trim().to_string())
    })
}

/// The base installation directory and whether the executable is the
/// free-threaded `python3.XYt.exe`.
fn installation(python: &Path) -> Result<(PathBuf, bool), Rejection> {
    let exe_dir = python.parent().ok_or_else(unknown)?;
    let mut executable = python.to_path_buf();
    let mut base = exe_dir.to_path_buf();
    for folder in [Some(exe_dir), exe_dir.parent()].into_iter().flatten() {
        let cfg = folder.join("pyvenv.cfg");
        if let Ok(raw) = fs::read(&cfg) {
            let text = String::from_utf8_lossy(&raw);
            base = PathBuf::from(cfg_value(&text, "home").ok_or_else(unknown)?);
            if let Some(value) = cfg_value(&text, "executable") {
                executable = PathBuf::from(value);
            }
            break;
        }
    }
    let stem = executable
        .file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or_default()
        .to_ascii_lowercase();
    let threaded = stem.starts_with("python3.") && stem.ends_with('t');
    Ok((base, threaded))
}

/// `(minor, free-threaded, dll path)` of the runtime DLL in `base`.
fn runtime_dll(base: &Path, threaded: bool) -> Result<(u32, PathBuf), Rejection> {
    let mut found = Vec::new();
    for entry in fs::read_dir(base).map_err(|_| unknown())? {
        let entry = entry.map_err(|_| unknown())?;
        let name = entry.file_name().to_string_lossy().to_ascii_lowercase();
        let Some(tag) = name
            .strip_prefix("python3")
            .and_then(|n| n.strip_suffix(".dll"))
        else {
            continue;
        };
        let (digits, is_threaded) = match tag.strip_suffix('t') {
            Some(digits) => (digits, true),
            None => (tag, false),
        };
        if is_threaded != threaded
            || digits.is_empty()
            || !digits.bytes().all(|b| b.is_ascii_digit())
        {
            continue;
        }
        let minor: u32 = digits.parse().map_err(|_| unknown())?;
        found.push((minor, entry.path()));
    }
    match found.len() {
        1 => Ok(found.remove(0)),
        _ => Err(unknown()),
    }
}

/// The COFF machine of a PE image.
pub fn pe_machine(path: &Path) -> Result<u16, Rejection> {
    let raw = fs::read(path).map_err(|_| unknown())?;
    let word = |at: usize| {
        raw.get(at..at + 2)
            .map(|b| u16::from_le_bytes([b[0], b[1]]))
    };
    if raw.get(..2) != Some(b"MZ") {
        return Err(unknown());
    }
    let offset = raw
        .get(0x3c..0x40)
        .map(|b| u32::from_le_bytes([b[0], b[1], b[2], b[3]]) as usize)
        .ok_or_else(unknown)?;
    if raw.get(offset..offset + 4) != Some(b"PE\0\0") {
        return Err(unknown());
    }
    word(offset + 4).ok_or_else(unknown)
}

/// `platform.machine()`: the WMI processor architecture of this Windows.
fn native_machine() -> Result<&'static str, Rejection> {
    use windows_sys::Win32::System::Threading::{GetCurrentProcess, IsWow64Process2};
    let mut process = 0u16;
    let mut native = 0u16;
    // SAFETY: both pointers refer to live locals for the duration of the call.
    let ok = unsafe { IsWow64Process2(GetCurrentProcess(), &mut process, &mut native) };
    if ok == 0 {
        return Err(unknown());
    }
    machine_name(native)
}

fn machine_name(machine: u16) -> Result<&'static str, Rejection> {
    Ok(match machine {
        IMAGE_FILE_MACHINE_AMD64 => "amd64",
        IMAGE_FILE_MACHINE_ARM64 => "arm64",
        IMAGE_FILE_MACHINE_I386 => "x86",
        IMAGE_FILE_MACHINE_ARMNT => "arm",
        _ => return Err(unknown()),
    })
}

fn describe(
    minor: u32,
    threaded: bool,
    dll_machine: u16,
    native: &str,
) -> Result<Value, Rejection> {
    let (bits, platform_tag) = match dll_machine {
        IMAGE_FILE_MACHINE_AMD64 => (64, "win_amd64"),
        IMAGE_FILE_MACHINE_ARM64 => (64, "win_arm64"),
        IMAGE_FILE_MACHINE_I386 => (32, "win32"),
        IMAGE_FILE_MACHINE_ARMNT => (32, "win_arm32"),
        _ => return Err(unknown()),
    };
    let soabi = if minor >= 13 {
        Value::String(format!(
            "cp3{minor}{}-{platform_tag}",
            if threaded { "t" } else { "" }
        ))
    } else {
        Value::Null
    };
    Ok(json!({
        "platform": "win32",
        "machine": native,
        "architecture": bits,
        "python": format!("cpython-3{minor}"),
        "soabi": soabi,
    }))
}

/// `_abi()` as `python` would report it.
pub fn interpreter_abi(python: &Path) -> Result<Value, Rejection> {
    let (base, threaded) = installation(python)?;
    let (minor, dll) = runtime_dll(&base, threaded)?;
    describe(minor, threaded, pe_machine(&dll)?, native_machine()?)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn describes_like_python_on_windows() {
        assert_eq!(
            describe(12, false, IMAGE_FILE_MACHINE_AMD64, "amd64").unwrap(),
            json!({"platform": "win32", "machine": "amd64", "architecture": 64,
                   "python": "cpython-312", "soabi": null})
        );
        assert_eq!(
            describe(13, true, IMAGE_FILE_MACHINE_ARM64, "arm64").unwrap()["soabi"],
            "cp313t-win_arm64"
        );
        assert!(describe(12, false, 0x1234, "amd64").is_err());
    }

    #[test]
    fn reads_the_home_of_a_venv() {
        let cfg = "home = C:\\Python312\ninclude-system-site-packages = false\nversion = 3.12.10\n";
        assert_eq!(cfg_value(cfg, "home").as_deref(), Some("C:\\Python312"));
        assert_eq!(cfg_value(cfg, "HOME").as_deref(), Some("C:\\Python312"));
        assert_eq!(cfg_value(cfg, "executable"), None);
    }

    #[test]
    fn this_process_runs_on_a_known_machine() {
        assert!(native_machine().is_ok());
        let exe = std::env::current_exe().unwrap();
        assert!(machine_name(pe_machine(&exe).unwrap()).is_ok());
    }
}
