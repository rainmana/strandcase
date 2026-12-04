//! Security descriptors are supplied at creation so secrets are never briefly public.
use super::{File, OwnerId, invalid, io};
use std::ffi::c_void;
use std::mem::size_of;
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::path::Path;
use std::ptr::{addr_of, null_mut};
use std::sync::OnceLock;
use windows_sys::Win32::Foundation::{ERROR_INSUFFICIENT_BUFFER, GetLastError, LocalFree};
use windows_sys::Win32::Security::Authorization::{
    ConvertSidToStringSidW, ConvertStringSecurityDescriptorToSecurityDescriptorW, GetSecurityInfo,
    SDDL_REVISION_1, SE_FILE_OBJECT,
};
use windows_sys::Win32::Security::{
    ACCESS_ALLOWED_ACE, ACE_HEADER, CONTAINER_INHERIT_ACE, DACL_SECURITY_INFORMATION, GetAce,
    GetTokenInformation, INHERIT_ONLY_ACE, IsValidAcl, OBJECT_INHERIT_ACE,
    OWNER_SECURITY_INFORMATION, PSID, SECURITY_ATTRIBUTES, TOKEN_QUERY, TOKEN_USER, TokenUser,
};
use windows_sys::Win32::Storage::FileSystem::FILE_ALL_ACCESS;
use windows_sys::Win32::System::Threading::{GetCurrentProcess, OpenProcessToken};

struct Local(*mut c_void);

impl Drop for Local {
    fn drop(&mut self) {
        unsafe { LocalFree(self.0) };
    }
}

pub(super) fn check(result: i32) -> io::Result<()> {
    if result == 0 {
        Err(io::Error::last_os_error())
    } else {
        Ok(())
    }
}

fn sid_string(sid: PSID) -> io::Result<String> {
    let mut output = null_mut();
    unsafe { check(ConvertSidToStringSidW(sid, &mut output))? };
    let _allocation = Local(output.cast());
    // ConvertSidToStringSidW returns a NUL-terminated, allocated, ASCII SID.
    let mut len = 0;
    unsafe {
        while *output.add(len) != 0 {
            len += 1;
        }
        String::from_utf16(std::slice::from_raw_parts(output, len)).map_err(io::Error::other)
    }
}

pub(super) fn current_user() -> io::Result<OwnerId> {
    static USER: OnceLock<String> = OnceLock::new();
    if let Some(user) = USER.get() {
        return Ok(user);
    }
    let mut token = null_mut();
    unsafe {
        check(OpenProcessToken(
            GetCurrentProcess(),
            TOKEN_QUERY,
            &mut token,
        ))?;
    }
    let token = unsafe { OwnedHandle::from_raw_handle(token) };
    let mut size = 0;
    unsafe {
        GetTokenInformation(token.as_raw_handle(), TokenUser, null_mut(), 0, &mut size);
    }
    if unsafe { GetLastError() } != ERROR_INSUFFICIENT_BUFFER || size == 0 {
        return Err(io::Error::last_os_error());
    }
    // TOKEN_USER contains pointers and must be aligned.
    let mut buffer = vec![0usize; (size as usize).div_ceil(size_of::<usize>())];
    let sid = unsafe {
        check(GetTokenInformation(
            token.as_raw_handle(),
            TokenUser,
            buffer.as_mut_ptr().cast(),
            size,
            &mut size,
        ))?;
        sid_string((*buffer.as_ptr().cast::<TOKEN_USER>()).User.Sid)?
    };
    let _ = USER.set(sid);
    Ok(USER.get().expect("initialized process token SID"))
}

pub(super) fn with_security<T>(
    operation: impl FnOnce(*const SECURITY_ATTRIBUTES) -> io::Result<T>,
) -> io::Result<T> {
    let sid = current_user()?;
    let sddl: Vec<u16> = format!("O:{sid}D:P(A;OICI;FA;;;{sid})(A;OICI;FA;;;SY)")
        .encode_utf16()
        .chain([0])
        .collect();
    let mut descriptor = null_mut();
    unsafe {
        check(ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl.as_ptr(),
            SDDL_REVISION_1,
            &mut descriptor,
            null_mut(),
        ))?;
    }
    let _allocation = Local(descriptor);
    let attributes = SECURITY_ATTRIBUTES {
        nLength: size_of::<SECURITY_ATTRIBUTES>() as u32,
        lpSecurityDescriptor: descriptor,
        bInheritHandle: 0,
    };
    operation(&attributes)
}

pub(super) fn private(file: &File, path: &Path, uid: OwnerId, directory: bool) -> io::Result<()> {
    let (mut owner, mut dacl, mut descriptor) = (null_mut(), null_mut(), null_mut());
    let result = unsafe {
        GetSecurityInfo(
            file.as_raw_handle(),
            SE_FILE_OBJECT,
            OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
            &mut owner,
            null_mut(),
            &mut dacl,
            null_mut(),
            &mut descriptor,
        )
    };
    if result != 0 {
        return Err(io::Error::from_raw_os_error(result as i32));
    }
    let _allocation = Local(descriptor);
    if owner.is_null()
        || sid_string(owner)? != uid
        || dacl.is_null()
        || unsafe { IsValidAcl(dacl) } == 0
    {
        return Err(invalid(
            path,
            "expected access restricted to the current account and SYSTEM",
        ));
    }
    let mut owner_access = false;
    for index in 0..u32::from(unsafe { (*dacl).AceCount }) {
        let mut entry = null_mut();
        unsafe { check(GetAce(dacl, index, &mut entry))? };
        let header = unsafe { &*entry.cast::<ACE_HEADER>() };
        // ACCESS_ALLOWED_ACE_TYPE is zero. Refuse callback/object and unknown ACEs.
        if header.AceType != 0 || usize::from(header.AceSize) < size_of::<ACCESS_ALLOWED_ACE>() {
            return Err(invalid(
                path,
                "unexpected access-control entry on private workspace state",
            ));
        }
        let ace = unsafe { &*entry.cast::<ACCESS_ALLOWED_ACE>() };
        let grantee = sid_string(addr_of!(ace.SidStart).cast_mut().cast())?;
        if grantee != uid && grantee != "S-1-5-18" {
            return Err(invalid(path, "workspace grants access to another account"));
        }
        let inherit = (OBJECT_INHERIT_ACE | CONTAINER_INHERIT_ACE) as u8;
        if grantee == uid
            && ace.Mask & FILE_ALL_ACCESS == FILE_ALL_ACCESS
            && header.AceFlags & INHERIT_ONLY_ACE as u8 == 0
            && (!directory || header.AceFlags & inherit == inherit)
        {
            owner_access = true;
        }
    }
    if !owner_access {
        return Err(invalid(
            path,
            "expected inheritable owner access to private workspace state",
        ));
    }
    Ok(())
}
