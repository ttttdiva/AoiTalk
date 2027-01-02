//! A private, observation-only Job Object for one stdin-gated browser worker.
#![cfg(windows)]

use std::io;
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use tokio::process::Child;
use windows_sys::Win32::System::JobObjects::{
    AssignProcessToJobObject, CreateJobObjectW, JOBOBJECT_BASIC_ACCOUNTING_INFORMATION,
    JobObjectBasicAccountingInformation, QueryInformationJobObject,
};

/// Compare local SIDs without resolving account names or changing any ACL.
pub fn owner_sid(path: &std::path::Path) -> io::Result<Vec<u8>> {
    use std::{os::windows::ffi::OsStrExt, ptr::null_mut};
    use windows_sys::Win32::{
        Foundation::{ERROR_SUCCESS, LocalFree},
        Security::{
            Authorization::{GetNamedSecurityInfoW, SE_FILE_OBJECT},
            GetLengthSid, IsValidSid, OWNER_SECURITY_INFORMATION,
        },
    };

    let name: Vec<_> = path.as_os_str().encode_wide().chain([0]).collect();
    let (mut sid, mut descriptor) = (null_mut(), null_mut());
    // SAFETY: the owner points into the returned descriptor. Copy the validated
    // SID before freeing that descriptor, including on an invalid owner.
    unsafe {
        let error = GetNamedSecurityInfoW(
            name.as_ptr(),
            SE_FILE_OBJECT,
            OWNER_SECURITY_INFORMATION,
            &mut sid,
            null_mut(),
            null_mut(),
            null_mut(),
            &mut descriptor,
        );
        if error != ERROR_SUCCESS {
            return Err(io::Error::from_raw_os_error(error as i32));
        }
        let result = if sid.is_null() || IsValidSid(sid) == 0 {
            Err(io::ErrorKind::InvalidData.into())
        } else {
            Ok(std::slice::from_raw_parts(sid.cast::<u8>(), GetLengthSid(sid) as usize).to_vec())
        };
        LocalFree(descriptor);
        result
    }
}

pub struct WorkerJob(OwnedHandle);

impl WorkerJob {
    pub fn attach(child: &Child) -> io::Result<Self> {
        let process = child.raw_handle().ok_or(io::ErrorKind::NotFound)?;
        // SAFETY: anonymous, non-inheritable, default limits (neither breakaway
        // nor kill-on-close). No other invocation can join via a job name.
        let raw = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
        if raw.is_null() {
            return Err(io::Error::last_os_error());
        }
        // SAFETY: take ownership exactly once. The borrowed Child keeps the
        // spawned process handle valid through assignment, without a PID lookup.
        let job = Self(unsafe { OwnedHandle::from_raw_handle(raw) });
        if unsafe { AssignProcessToJobObject(raw, process) } == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(job)
    }

    pub fn empty(&self) -> io::Result<bool> {
        let mut info = JOBOBJECT_BASIC_ACCOUNTING_INFORMATION::default();
        // SAFETY: the handle is owned and the output matches the requested class.
        let ok = unsafe {
            QueryInformationJobObject(
                self.0.as_raw_handle(),
                JobObjectBasicAccountingInformation,
                (&raw mut info).cast(),
                std::mem::size_of_val(&info) as u32,
                std::ptr::null_mut(),
            )
        };
        if ok == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(info.TotalProcesses > 0 && info.ActiveProcesses == 0)
    }
}
