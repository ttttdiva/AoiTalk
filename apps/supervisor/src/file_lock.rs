//! File locking using LockFileEx on Windows.
//!
//! Provides exclusive, non-blocking file locks for coordination between
//! supervisor instances and other processes.

use std::fs::File;
use std::io;
use std::os::windows::io::AsRawHandle;
use std::path::Path;

use anyhow::{Context, Result};
use windows_sys::Win32::Foundation::{HANDLE, INVALID_HANDLE_VALUE};
use windows_sys::Win32::Storage::FileSystem::{
    LOCKFILE_EXCLUSIVE_LOCK, LOCKFILE_FAIL_IMMEDIATELY, LockFileEx, UnlockFileEx,
};
use windows_sys::Win32::System::IO::OVERLAPPED;

/// A file lock that automatically releases on drop.
#[derive(Debug)]
pub struct FileLock {
    handle: HANDLE,
    _file: File, // Keep file alive
}

impl FileLock {
    /// Attempt to acquire an exclusive, non-blocking lock on a file.
    /// Creates the file if it doesn't exist.
    pub fn try_lock<P: AsRef<Path>>(path: P) -> Result<Option<Self>> {
        let path = path.as_ref();
        let file = std::fs::OpenOptions::new()
            .create(true)
            .truncate(false)
            .write(true)
            .read(true)
            .open(path)
            .with_context(|| format!("Failed to open lock file: {}", path.display()))?;

        let handle = file.as_raw_handle() as HANDLE;
        if handle == INVALID_HANDLE_VALUE {
            return Err(io::Error::last_os_error().into());
        }

        let mut overlapped: OVERLAPPED = unsafe { std::mem::zeroed() };
        // Use a unique offset to avoid conflicts with other lock regions

        // Try to acquire exclusive, non-blocking lock
        let result = unsafe {
            LockFileEx(
                handle,
                LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY,
                0,
                1, // Lock 1 byte
                0,
                &mut overlapped,
            )
        };

        if result == 0 {
            let error = io::Error::last_os_error();
            // ERROR_LOCK_VIOLATION = 33, ERROR_SHARING_VIOLATION = 32
            if error.raw_os_error() == Some(33) || error.raw_os_error() == Some(32) {
                return Ok(None); // Lock already held
            }
            return Err(error.into());
        }

        Ok(Some(Self {
            handle,
            _file: file,
        }))
    }
}

impl Drop for FileLock {
    fn drop(&mut self) {
        if self.handle != INVALID_HANDLE_VALUE {
            let mut overlapped: OVERLAPPED = unsafe { std::mem::zeroed() };
            unsafe {
                UnlockFileEx(self.handle, 0, 1, 0, &mut overlapped);
            }
            // Don't close handle - it's owned by _file
        }
    }
}

/// RAII lock guard for a specific byte range.
#[derive(Debug)]
pub struct LockGuard {
    handle: HANDLE,
    offset: u64,
    length: u64,
}

impl LockGuard {
    /// Acquire an exclusive lock on a byte range of an open file.
    pub fn lock_range(file: &File, offset: u64, length: u64) -> Result<Option<Self>> {
        let handle = file.as_raw_handle() as HANDLE;
        if handle == INVALID_HANDLE_VALUE {
            return Err(io::Error::last_os_error().into());
        }

        let mut overlapped: OVERLAPPED = unsafe { std::mem::zeroed() };
        overlapped.Anonymous.Anonymous.Offset = offset as u32;
        overlapped.Anonymous.Anonymous.OffsetHigh = (offset >> 32) as u32;

        let result = unsafe {
            LockFileEx(
                handle,
                LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY,
                0,
                length as u32,
                (length >> 32) as u32,
                &mut overlapped,
            )
        };

        if result == 0 {
            let error = io::Error::last_os_error();
            if error.raw_os_error() == Some(33) || error.raw_os_error() == Some(32) {
                return Ok(None);
            }
            return Err(error.into());
        }

        Ok(Some(Self {
            handle,
            offset,
            length,
        }))
    }
}

impl Drop for LockGuard {
    fn drop(&mut self) {
        let mut overlapped: OVERLAPPED = unsafe { std::mem::zeroed() };
        overlapped.Anonymous.Anonymous.Offset = self.offset as u32;
        overlapped.Anonymous.Anonymous.OffsetHigh = (self.offset >> 32) as u32;
        unsafe {
            UnlockFileEx(
                self.handle,
                0,
                self.length as u32,
                (self.length >> 32) as u32,
                &mut overlapped,
            );
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use tempfile::tempdir;

    #[test]
    fn test_file_lock_acquire_and_release() {
        let dir = tempdir().unwrap();
        let path = dir.path().join("test.lock");

        let lock = FileLock::try_lock(&path).unwrap();
        assert!(lock.is_some());

        // Lock should be released on drop
        drop(lock);

        // Should be able to acquire again
        let lock2 = FileLock::try_lock(&path).unwrap();
        assert!(lock2.is_some());
    }

    #[test]
    fn test_file_lock_exclusive() {
        let dir = tempdir().unwrap();
        let path = dir.path().join("exclusive.lock");

        let lock1 = FileLock::try_lock(&path).unwrap();
        assert!(lock1.is_some());

        // Second attempt should fail (non-blocking)
        let lock2 = FileLock::try_lock(&path).unwrap();
        assert!(lock2.is_none());

        drop(lock1);

        // Now should succeed
        let lock3 = FileLock::try_lock(&path).unwrap();
        assert!(lock3.is_some());
    }

    #[test]
    fn test_lock_guard_range() {
        let dir = tempdir().unwrap();
        let path = dir.path().join("range.lock");
        fs::write(&path, vec![0u8; 100]).unwrap();

        let file = std::fs::OpenOptions::new()
            .read(true)
            .write(true)
            .open(&path)
            .unwrap();

        // Lock first 10 bytes
        let guard1 = LockGuard::lock_range(&file, 0, 10).unwrap();
        assert!(guard1.is_some());

        // Try to lock overlapping range - should fail
        let guard2 = LockGuard::lock_range(&file, 5, 10).unwrap();
        assert!(guard2.is_none());

        // Non-overlapping range should succeed
        let guard3 = LockGuard::lock_range(&file, 20, 10).unwrap();
        assert!(guard3.is_some());

        drop(guard1);
        drop(guard3);

        // Now overlapping should work
        let guard4 = LockGuard::lock_range(&file, 5, 10).unwrap();
        assert!(guard4.is_some());
    }
}
