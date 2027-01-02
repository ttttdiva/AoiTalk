//! Console integration: title, Ctrl+C / Ctrl+Break and legacy code pages.

use std::os::windows::ffi::OsStrExt;
use std::sync::atomic::{AtomicBool, Ordering};

use windows_sys::Win32::Globalization::MultiByteToWideChar;
use windows_sys::Win32::System::Console::{
    CTRL_BREAK_EVENT, CTRL_C_EVENT, SetConsoleCtrlHandler, SetConsoleTitleW,
};
use windows_sys::core::BOOL;

/// Console title owned by the scheduled task.
pub const TITLE: &str = "41_AoiTalk - Service Supervisor";

static INTERRUPTED: AtomicBool = AtomicBool::new(false);

unsafe extern "system" fn on_ctrl(kind: u32) -> BOOL {
    if kind == CTRL_C_EVENT || kind == CTRL_BREAK_EVENT {
        INTERRUPTED.store(true, Ordering::SeqCst);
        1
    } else {
        // Close / logoff / shutdown: default handling terminates the
        // process, and the Job Object handles kill the owned services.
        0
    }
}

/// Turn Ctrl+C / Ctrl+Break into a graceful-stop request.
pub fn install_ctrl_handler() -> bool {
    // SAFETY: `on_ctrl` is a valid handler for the process lifetime.
    unsafe { SetConsoleCtrlHandler(Some(on_ctrl), 1) != 0 }
}

/// Take a pending Ctrl+C request.
pub fn take_interrupt() -> bool {
    INTERRUPTED.swap(false, Ordering::SeqCst)
}

/// Simulate Ctrl+C (tests and internal callers).
pub fn request_interrupt() {
    INTERRUPTED.store(true, Ordering::SeqCst);
}

pub fn set_title() {
    let wide: Vec<u16> = std::ffi::OsStr::new(TITLE)
        .encode_wide()
        .chain(std::iter::once(0))
        .collect();
    // SAFETY: NUL-terminated UTF-16 buffer valid for the call.
    unsafe { SetConsoleTitleW(wide.as_ptr()) };
}

/// Decode child output: UTF-8 first, then the Japanese ANSI code page (932).
pub fn decode_line(raw: &[u8]) -> String {
    if let Ok(text) = std::str::from_utf8(raw) {
        return text.to_string();
    }
    let Ok(length) = i32::try_from(raw.len()) else {
        return String::from_utf8_lossy(raw).into_owned();
    };
    // SAFETY: input pointer/length describe `raw`; a null output asks for the size.
    let needed =
        unsafe { MultiByteToWideChar(932, 0, raw.as_ptr(), length, std::ptr::null_mut(), 0) };
    if needed <= 0 {
        return String::from_utf8_lossy(raw).into_owned();
    }
    let mut wide = vec![0u16; needed as usize];
    // SAFETY: `wide` has room for `needed` UTF-16 units.
    let written =
        unsafe { MultiByteToWideChar(932, 0, raw.as_ptr(), length, wide.as_mut_ptr(), needed) };
    if written <= 0 {
        return String::from_utf8_lossy(raw).into_owned();
    }
    String::from_utf16_lossy(&wide[..written as usize])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn decodes_utf8_and_cp932() {
        assert_eq!(decode_line("起動".as_bytes()), "起動");
        // "起動" in Shift_JIS / CP932.
        assert_eq!(decode_line(&[0x8b, 0x4e, 0x93, 0xae]), "起動");
    }

    #[test]
    fn interrupt_flag_is_taken_once() {
        request_interrupt();
        assert!(take_interrupt());
        assert!(!take_interrupt());
    }
}
