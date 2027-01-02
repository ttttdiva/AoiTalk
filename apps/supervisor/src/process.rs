//! Win32 process primitives: Job Objects, resuming suspended children and
//! process identity (creation time / image path).
//!
//! Children are spawned with `std::process::Command` and
//! `CREATE_SUSPENDED`; they are enrolled in a Job Object before their first
//! instruction runs and then resumed. All `unsafe` FFI is confined here.

use std::ffi::OsString;
use std::io;
use std::os::windows::ffi::OsStringExt;
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle, RawHandle};
use std::path::PathBuf;
use std::process::Child;

use windows_sys::Win32::Foundation::{FILETIME, HANDLE, INVALID_HANDLE_VALUE};
use windows_sys::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, PROCESSENTRY32W, Process32FirstW, Process32NextW, TH32CS_SNAPPROCESS,
    TH32CS_SNAPTHREAD, THREADENTRY32, Thread32First, Thread32Next,
};
use windows_sys::Win32::System::JobObjects::{
    AssignProcessToJobObject, CreateJobObjectW, IsProcessInJob, JOB_OBJECT_LIMIT_BREAKAWAY_OK,
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
    JobObjectExtendedLimitInformation, SetInformationJobObject,
};
use windows_sys::Win32::System::Threading::{
    GetCurrentProcess, GetProcessTimes, OpenProcess, OpenThread, PROCESS_NAME_WIN32,
    PROCESS_QUERY_LIMITED_INFORMATION, QueryFullProcessImageNameW, ResumeThread,
    THREAD_SUSPEND_RESUME,
};

/// `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW` used for every hidden child.
pub const HIDDEN_GROUP: u32 = windows_sys::Win32::System::Threading::CREATE_NEW_PROCESS_GROUP
    | windows_sys::Win32::System::Threading::CREATE_NO_WINDOW;
/// `CREATE_NO_WINDOW`.
pub const HIDDEN: u32 = windows_sys::Win32::System::Threading::CREATE_NO_WINDOW;
/// `CREATE_SUSPENDED`.
pub const SUSPENDED: u32 = windows_sys::Win32::System::Threading::CREATE_SUSPENDED;

fn owned(handle: HANDLE) -> io::Result<OwnedHandle> {
    if handle.is_null() || handle == INVALID_HANDLE_VALUE {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: the handle was just returned by a successful Win32 call and is
    // owned exclusively by the caller.
    Ok(unsafe { OwnedHandle::from_raw_handle(handle as RawHandle) })
}

fn raw(handle: &OwnedHandle) -> HANDLE {
    handle.as_raw_handle() as HANDLE
}

fn open_process(pid: u32) -> io::Result<OwnedHandle> {
    // SAFETY: plain Win32 call; failure is reported through a null handle.
    owned(unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) })
}

/// A Job Object that kills every enrolled process when the handle closes.
///
/// `JOB_OBJECT_LIMIT_BREAKAWAY_OK` lets shared brokers opt out explicitly
/// with `CREATE_BREAKAWAY_FROM_JOB`; silent breakaway is deliberately not
/// enabled, so ordinary descendants stay owned by the job.
#[derive(Debug)]
pub struct JobObject {
    handle: OwnedHandle,
}

impl JobObject {
    pub fn new() -> io::Result<Self> {
        // SAFETY: anonymous job with default security.
        let handle = owned(unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) })?;
        // SAFETY: an all-zero JOBOBJECT_EXTENDED_LIMIT_INFORMATION is valid.
        let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = unsafe { std::mem::zeroed() };
        info.BasicLimitInformation.LimitFlags =
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK;
        // SAFETY: `info` lives for the call and its size is passed exactly.
        let ok = unsafe {
            SetInformationJobObject(
                raw(&handle),
                JobObjectExtendedLimitInformation,
                (&raw const info).cast(),
                std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            )
        };
        if ok == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(Self { handle })
    }

    /// Enroll a (typically suspended) child process.
    pub fn assign(&self, child: &Child) -> io::Result<()> {
        // SAFETY: both handles are valid for the duration of the call.
        let ok =
            unsafe { AssignProcessToJobObject(raw(&self.handle), child.as_raw_handle() as HANDLE) };
        if ok == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }

    /// Whether the live process `pid` belongs to this job (or a nested job).
    pub fn contains_pid(&self, pid: u32) -> bool {
        let Ok(process) = open_process(pid) else {
            return false;
        };
        let mut result = 0;
        // SAFETY: both handles are valid; `result` is a local out-parameter.
        let ok = unsafe { IsProcessInJob(raw(&process), raw(&self.handle), &mut result) };
        ok != 0 && result != 0
    }
}

fn snapshot(flags: u32) -> io::Result<OwnedHandle> {
    // SAFETY: plain Win32 call; failure is INVALID_HANDLE_VALUE.
    owned(unsafe { CreateToolhelp32Snapshot(flags, 0) })
}

/// Resume every thread of a process created with `CREATE_SUSPENDED`.
/// Returns the number of resumed threads (an error if none was found).
pub fn resume_process(pid: u32) -> io::Result<usize> {
    let snap = snapshot(TH32CS_SNAPTHREAD)?;
    // SAFETY: zeroed THREADENTRY32 with dwSize set is the documented input.
    let mut entry: THREADENTRY32 = unsafe { std::mem::zeroed() };
    entry.dwSize = std::mem::size_of::<THREADENTRY32>() as u32;
    let mut resumed = 0;
    // SAFETY: `snap` is a valid snapshot and `entry` is correctly sized.
    let mut more = unsafe { Thread32First(raw(&snap), &mut entry) } != 0;
    while more {
        if entry.th32OwnerProcessID == pid {
            // SAFETY: plain Win32 call; null on failure.
            let thread =
                owned(unsafe { OpenThread(THREAD_SUSPEND_RESUME, 0, entry.th32ThreadID) })?;
            // SAFETY: valid thread handle with THREAD_SUSPEND_RESUME access.
            if unsafe { ResumeThread(raw(&thread)) } == u32::MAX {
                return Err(io::Error::last_os_error());
            }
            resumed += 1;
        }
        // SAFETY: as above.
        more = unsafe { Thread32Next(raw(&snap), &mut entry) } != 0;
    }
    if resumed == 0 {
        return Err(io::Error::new(
            io::ErrorKind::NotFound,
            format!("no thread found for suspended pid {pid}"),
        ));
    }
    Ok(resumed)
}

/// Direct children of `pid` (diagnostics and tests).
pub fn child_pids(pid: u32) -> io::Result<Vec<u32>> {
    let snap = snapshot(TH32CS_SNAPPROCESS)?;
    // SAFETY: zeroed PROCESSENTRY32W with dwSize set is the documented input.
    let mut entry: PROCESSENTRY32W = unsafe { std::mem::zeroed() };
    entry.dwSize = std::mem::size_of::<PROCESSENTRY32W>() as u32;
    let mut children = Vec::new();
    // SAFETY: `snap` is a valid snapshot and `entry` is correctly sized.
    let mut more = unsafe { Process32FirstW(raw(&snap), &mut entry) } != 0;
    while more {
        if entry.th32ParentProcessID == pid && entry.th32ProcessID != pid {
            children.push(entry.th32ProcessID);
        }
        // SAFETY: as above.
        more = unsafe { Process32NextW(raw(&snap), &mut entry) } != 0;
    }
    Ok(children)
}

/// FILETIME (100 ns since 1601) to Unix seconds.
fn filetime_to_unix(time: FILETIME) -> f64 {
    let ticks = (u64::from(time.dwHighDateTime) << 32) | u64::from(time.dwLowDateTime);
    (ticks as f64 / 10_000_000.0) - 11_644_473_600.0
}

fn creation_time(process: HANDLE) -> Option<f64> {
    let zero = FILETIME {
        dwLowDateTime: 0,
        dwHighDateTime: 0,
    };
    let (mut created, mut exited, mut kernel, mut user) = (zero, zero, zero, zero);
    // SAFETY: valid process handle and local out-parameters.
    let ok = unsafe { GetProcessTimes(process, &mut created, &mut exited, &mut kernel, &mut user) };
    (ok != 0).then(|| filetime_to_unix(created))
}

/// Creation time (Unix seconds) of the current process.
pub fn current_creation_time() -> f64 {
    // SAFETY: the pseudo handle of the current process is always valid.
    creation_time(unsafe { GetCurrentProcess() }).unwrap_or(0.0)
}

/// Creation time (Unix seconds) of a live process.
pub fn process_creation_time(pid: u32) -> Option<f64> {
    let process = open_process(pid).ok()?;
    creation_time(raw(&process))
}

/// Full image path of a live process.
pub fn process_image(pid: u32) -> Option<PathBuf> {
    let process = open_process(pid).ok()?;
    let mut buffer = vec![0u16; 32_768];
    let mut size = buffer.len() as u32;
    // SAFETY: `buffer` holds `size` UTF-16 units for the duration of the call.
    let ok = unsafe {
        QueryFullProcessImageNameW(
            raw(&process),
            PROCESS_NAME_WIN32,
            buffer.as_mut_ptr(),
            &mut size,
        )
    };
    (ok != 0).then(|| PathBuf::from(OsString::from_wide(&buffer[..size as usize])))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::windows::process::CommandExt;
    use std::process::{Command, Stdio};
    use std::time::{Duration, Instant};

    fn suspended(args: &[&str]) -> Child {
        Command::new("cmd.exe")
            .args(args)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .creation_flags(HIDDEN_GROUP | SUSPENDED)
            .spawn()
            .unwrap()
    }

    fn wait(child: &mut Child, timeout: Duration) -> Option<i32> {
        let deadline = Instant::now() + timeout;
        while Instant::now() < deadline {
            if let Some(status) = child.try_wait().unwrap() {
                return status.code();
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        None
    }

    #[test]
    fn suspended_child_runs_only_after_resume() {
        let job = JobObject::new().unwrap();
        let mut child = suspended(&["/c", "exit 42"]);
        job.assign(&child).unwrap();
        std::thread::sleep(Duration::from_millis(200));
        assert!(
            child.try_wait().unwrap().is_none(),
            "suspended child already ran"
        );
        assert!(job.contains_pid(child.id()));
        assert!(!job.contains_pid(std::process::id()));
        assert_eq!(resume_process(child.id()).unwrap(), 1);
        assert_eq!(wait(&mut child, Duration::from_secs(10)), Some(42));
    }

    #[test]
    fn job_close_kills_descendants_without_breakaway() {
        let job = JobObject::new().unwrap();
        let mut child = suspended(&["/c", "cmd /c ping -n 60 127.0.0.1 >nul"]);
        job.assign(&child).unwrap();
        resume_process(child.id()).unwrap();
        let deadline = Instant::now() + Duration::from_secs(10);
        let grandchild = loop {
            if let Some(&pid) = child_pids(child.id()).unwrap().first() {
                break pid;
            }
            assert!(Instant::now() < deadline, "grandchild did not start");
            std::thread::sleep(Duration::from_millis(50));
        };
        assert!(job.contains_pid(grandchild), "descendant escaped the job");
        drop(job);
        assert!(wait(&mut child, Duration::from_secs(5)).is_some());
        let deadline = Instant::now() + Duration::from_secs(5);
        while process_creation_time(grandchild).is_some() && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(50));
        }
        assert!(
            process_image(grandchild).is_none(),
            "grandchild survived job close"
        );
    }

    #[test]
    fn process_identity_of_current_process() {
        let created = current_creation_time();
        let observed = process_creation_time(std::process::id()).unwrap();
        assert!((created - observed).abs() < 0.01);
        assert!(created > 1_600_000_000.0);
        let image = process_image(std::process::id()).unwrap();
        assert_eq!(image, std::env::current_exe().unwrap());
    }
}
