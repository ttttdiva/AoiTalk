//! Supervisor log: console plus `logs/supervisor/supervisor.log`.
//!
//! Format and rotation follow the former Python handler:
//! `HH:MM:SS [Name] message`, 8 MB per file, three backups.

use std::fs::{File, OpenOptions};
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};

use windows_sys::Win32::Foundation::SYSTEMTIME;
use windows_sys::Win32::System::SystemInformation::GetLocalTime;

const MAX_BYTES: u64 = 8_000_000;
const BACKUPS: u32 = 3;

struct RotatingFile {
    path: PathBuf,
    file: Option<File>,
    size: u64,
}

impl RotatingFile {
    fn open(path: PathBuf) -> io::Result<Self> {
        let file = OpenOptions::new().create(true).append(true).open(&path)?;
        let size = file.metadata().map(|m| m.len()).unwrap_or(0);
        Ok(Self {
            path,
            file: Some(file),
            size,
        })
    }

    fn backup(&self, index: u32) -> PathBuf {
        let mut name = self.path.as_os_str().to_owned();
        name.push(format!(".{index}"));
        PathBuf::from(name)
    }

    fn rotate(&mut self) {
        self.file = None;
        let _ = std::fs::remove_file(self.backup(BACKUPS));
        for index in (1..BACKUPS).rev() {
            let _ = std::fs::rename(self.backup(index), self.backup(index + 1));
        }
        let _ = std::fs::rename(&self.path, self.backup(1));
        self.size = 0;
        self.file = OpenOptions::new()
            .create(true)
            .append(true)
            .open(&self.path)
            .ok();
    }

    fn write(&mut self, line: &[u8]) {
        if self.size > 0 && self.size + line.len() as u64 >= MAX_BYTES {
            self.rotate();
        }
        if let Some(file) = &mut self.file
            && file.write_all(line).is_ok()
        {
            let _ = file.flush();
            self.size += line.len() as u64;
        }
    }
}

static FILE: OnceLock<Mutex<Option<RotatingFile>>> = OnceLock::new();

fn sink() -> &'static Mutex<Option<RotatingFile>> {
    FILE.get_or_init(|| Mutex::new(None))
}

/// Start writing to `<root>\logs\supervisor\supervisor.log` as well.
pub fn configure(root: &Path) -> io::Result<()> {
    let dir = root.join("logs").join("supervisor");
    std::fs::create_dir_all(&dir)?;
    let file = RotatingFile::open(dir.join("supervisor.log"))?;
    if let Ok(mut guard) = sink().lock() {
        *guard = Some(file);
    }
    Ok(())
}

/// Local wall-clock `HH:MM:SS`.
pub fn clock() -> String {
    // SAFETY: an all-zero SYSTEMTIME is a valid out-parameter.
    let mut now: SYSTEMTIME = unsafe { std::mem::zeroed() };
    // SAFETY: `now` is a valid out-parameter.
    unsafe { GetLocalTime(&mut now) };
    format!("{:02}:{:02}:{:02}", now.wHour, now.wMinute, now.wSecond)
}

/// Format one record exactly like the Python handler.
pub fn format_record(clock: &str, name: &str, message: &str) -> String {
    format!("{clock} [{name}] {message}\n")
}

/// Log `[name] message` to the console and, once configured, the file.
pub fn note(name: &str, message: &str) {
    let record = format_record(&clock(), name, message);
    // Hold the lock across both writes so lines from reader threads never interleave.
    let mut guard = sink().lock().ok();
    {
        let mut out = io::stdout().lock();
        let _ = out.write_all(record.as_bytes());
        let _ = out.flush();
    }
    if let Some(Some(file)) = guard.as_deref_mut() {
        file.write(record.as_bytes());
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn record_format_matches_python_handler() {
        assert_eq!(
            format_record("04:05:06", "Backend", "READY"),
            "04:05:06 [Backend] READY\n"
        );
        let clock = clock();
        assert_eq!(clock.len(), 8);
        assert_eq!(clock.as_bytes()[2], b':');
    }

    #[test]
    fn rotation_keeps_three_backups() {
        let dir = tempdir().unwrap();
        let mut file = RotatingFile::open(dir.path().join("supervisor.log")).unwrap();
        let line = vec![b'x'; 3_000_000];
        // Two lines fit per file: ten writes force four rotations.
        for _ in 0..10 {
            file.write(&line);
        }
        drop(file);
        let mut names: Vec<String> = std::fs::read_dir(dir.path())
            .unwrap()
            .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
            .collect();
        names.sort();
        assert_eq!(
            names,
            [
                "supervisor.log",
                "supervisor.log.1",
                "supervisor.log.2",
                "supervisor.log.3"
            ]
        );
        for name in names {
            let size = std::fs::metadata(dir.path().join(name)).unwrap().len();
            assert!(size < MAX_BYTES);
        }
    }
}
