// SPDX-License-Identifier: Apache-2.0
use std::ffi::OsStr;
use std::os::windows::ffi::OsStrExt;
use windows_sys::Win32::System::Console::{GetConsoleProcessList, GetConsoleWindow};
use windows_sys::Win32::UI::WindowsAndMessaging::{
    MB_ICONERROR, MB_OK, MessageBoxW, SW_HIDE, ShowWindow,
};

pub(super) fn hide_own_console() -> bool {
    let mut process = [0u32; 2];
    // Launching the console-capable binary via its shortcut creates a new console.
    // A command typed in a terminal shares its existing console with the shell.
    unsafe {
        let count = GetConsoleProcessList(process.as_mut_ptr(), process.len() as u32);
        if count == 0 {
            return true;
        }
        if count != 1 || process[0] != std::process::id() {
            return false;
        }
        let window = GetConsoleWindow();
        if !window.is_null() {
            ShowWindow(window, SW_HIDE);
        }
        true
    }
}

pub(super) fn startup_error(error: &(dyn std::error::Error + Send + Sync)) {
    let message: Vec<u16> = OsStr::new(&error.to_string())
        .encode_wide()
        .chain(Some(0))
        .collect();
    let title: Vec<u16> = "Strandcase could not open the workspace"
        .encode_utf16()
        .chain(Some(0))
        .collect();
    // Both buffers are NUL-terminated UTF-16 and live through the modal call.
    unsafe {
        MessageBoxW(
            std::ptr::null_mut(),
            message.as_ptr(),
            title.as_ptr(),
            MB_ICONERROR | MB_OK,
        );
    }
}
