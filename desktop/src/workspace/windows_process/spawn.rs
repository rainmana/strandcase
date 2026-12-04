use std::{
    ffi::OsStr,
    fs::File,
    io,
    mem::{size_of, size_of_val},
    os::windows::{
        ffi::OsStrExt,
        io::{AsRawHandle, FromRawHandle, OwnedHandle},
    },
    path::Path,
    process::Command,
    ptr::{null, null_mut},
};
use windows_sys::Win32::{
    Foundation::{DUPLICATE_SAME_ACCESS, DuplicateHandle, HANDLE},
    System::Threading::{
        CREATE_UNICODE_ENVIRONMENT, CreateProcessW, DeleteProcThreadAttributeList,
        EXTENDED_STARTUPINFO_PRESENT, GetCurrentProcess, InitializeProcThreadAttributeList,
        LPPROC_THREAD_ATTRIBUTE_LIST, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
        PROC_THREAD_ATTRIBUTE_JOB_LIST, PROCESS_INFORMATION, STARTF_USESHOWWINDOW,
        STARTF_USESTDHANDLES, STARTUPINFOEXW, UpdateProcThreadAttribute,
    },
};

use super::{RawProcess, check};

fn invalid(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidInput, message)
}

fn wide(value: &OsStr) -> io::Result<Vec<u16>> {
    let units: Vec<_> = value.encode_wide().collect();
    if units.contains(&0) {
        return Err(invalid("embedded NUL in a process parameter"));
    }
    Ok(units)
}

// The C runtime parses argv[1..] using backslash parity before a quote. Always
// quoting also preserves empty arguments. The executable name cannot contain quotes.
fn command_line(command: &Command) -> io::Result<Vec<u16>> {
    let quote = u16::from(b'"');
    let slash = u16::from(b'\\');
    let mut line = vec![quote];
    let program = wide(command.get_program())?;
    if program.contains(&quote) {
        return Err(invalid("invalid executable path"));
    }
    line.extend(program);
    line.push(quote);
    for arg in command.get_args() {
        line.extend([u16::from(b' '), quote]);
        let mut slashes = 0;
        for c in wide(arg)? {
            if c == slash {
                slashes += 1;
                continue;
            }
            let escapes = if c == quote { 2 * slashes + 1 } else { slashes };
            line.extend(std::iter::repeat_n(slash, escapes));
            line.push(c);
            slashes = 0;
        }
        line.extend(std::iter::repeat_n(slash, 2 * slashes));
        line.push(quote);
    }
    line.push(0);
    if line.len() > 32767 {
        return Err(invalid("Windows command line exceeds 32767 UTF-16 units"));
    }
    Ok(line)
}

fn environment(command: &Command) -> io::Result<Vec<u16>> {
    // All supervisor-supplied names are ASCII. Windows sorts its environment
    // case-insensitively. Never forward the supervisor's ambient environment.
    let mut entries = Vec::new();
    for (key, value) in command.get_envs() {
        if let Some(value) = value {
            let key = key
                .to_str()
                .filter(|k| !k.is_empty() && k.is_ascii() && !k.contains(['=', '\0']))
                .ok_or_else(|| invalid("invalid service environment name"))?;
            entries.push((key.to_ascii_uppercase(), key, value));
        }
    }
    entries.sort_unstable_by(|a, b| a.0.cmp(&b.0));
    let mut block = Vec::new();
    for (_, key, value) in entries {
        block.extend(key.encode_utf16());
        block.push(u16::from(b'='));
        block.extend(wide(value)?);
        block.push(0);
    }
    if block.is_empty() {
        block.push(0);
    }
    block.push(0);
    Ok(block)
}

struct Attributes(Vec<usize>);

impl Attributes {
    fn new() -> io::Result<Self> {
        let mut bytes = 0;
        // The sizing call returns false even on success.
        unsafe { InitializeProcThreadAttributeList(null_mut(), 2, 0, &mut bytes) };
        if bytes == 0 {
            return Err(io::Error::last_os_error());
        }
        let mut storage = vec![0usize; bytes.div_ceil(size_of::<usize>())];
        // SAFETY: the backing allocation is pointer-aligned and at least bytes long.
        check(unsafe {
            InitializeProcThreadAttributeList(storage.as_mut_ptr().cast(), 2, 0, &mut bytes)
        })?;
        Ok(Self(storage))
    }

    fn ptr(&mut self) -> LPPROC_THREAD_ATTRIBUTE_LIST {
        self.0.as_mut_ptr().cast()
    }

    // The handle arrays are kept alive through CreateProcessW by our caller.
    fn set(&mut self, attribute: u32, handles: &[HANDLE]) -> io::Result<()> {
        check(unsafe {
            UpdateProcThreadAttribute(
                self.ptr(),
                0,
                attribute as usize,
                handles.as_ptr().cast(),
                size_of_val(handles),
                null_mut(),
                null(),
            )
        })
    }
}

impl Drop for Attributes {
    fn drop(&mut self) {
        unsafe { DeleteProcThreadAttributeList(self.ptr()) }
    }
}

fn inherit(handle: HANDLE, access: Option<u32>) -> io::Result<OwnedHandle> {
    let mut duplicate = null_mut();
    unsafe {
        let here = GetCurrentProcess();
        check(DuplicateHandle(
            here,
            handle,
            here,
            &mut duplicate,
            access.unwrap_or(0),
            1,
            if access.is_none() {
                DUPLICATE_SAME_ACCESS
            } else {
                0
            },
        ))?;
        Ok(OwnedHandle::from_raw_handle(duplicate))
    }
}

pub(super) fn spawn(
    job: &OwnedHandle,
    command: &Command,
    stdin: HANDLE,
    stdin_access: Option<u32>,
    output: &File,
    console: u32,
) -> io::Result<RawProcess> {
    let program = Path::new(command.get_program());
    if !program.is_absolute()
        || !program
            .extension()
            .is_some_and(|e| e.eq_ignore_ascii_case("exe"))
    {
        return Err(invalid("expected an absolute native .exe path"));
    }
    let cwd = command
        .get_current_dir()
        .filter(|p| p.is_absolute())
        .ok_or_else(|| invalid("expected an absolute service working directory"))?;
    let mut program = wide(program.as_os_str())?;
    program.push(0);
    let mut cwd = wide(cwd.as_os_str())?;
    cwd.push(0);
    let mut args = command_line(command)?;
    let env = environment(command)?;
    let input = inherit(stdin, stdin_access)?;
    let out = inherit(output.as_raw_handle(), None)?;
    let jobs = [job.as_raw_handle()];
    let handles = [input.as_raw_handle(), out.as_raw_handle()];
    let mut attrs = Attributes::new()?;
    attrs.set(PROC_THREAD_ATTRIBUTE_JOB_LIST, &jobs)?;
    attrs.set(PROC_THREAD_ATTRIBUTE_HANDLE_LIST, &handles)?;
    let mut startup = STARTUPINFOEXW::default();
    startup.StartupInfo.cb = size_of::<STARTUPINFOEXW>() as u32;
    startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES | STARTF_USESHOWWINDOW;
    startup.StartupInfo.wShowWindow = 0; // SW_HIDE, including new console windows.
    startup.StartupInfo.hStdInput = handles[0];
    startup.StartupInfo.hStdOutput = handles[1];
    startup.StartupInfo.hStdError = handles[1];
    startup.lpAttributeList = attrs.ptr();
    let mut child = PROCESS_INFORMATION::default();
    // Windows applies the job and handle list during creation, before any child
    // instruction can run. A supervisor crash cannot strand even a suspended child.
    unsafe {
        check(CreateProcessW(
            program.as_ptr(),
            args.as_mut_ptr(),
            null(),
            null(),
            1,
            EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT | console,
            env.as_ptr().cast(),
            cwd.as_ptr(),
            &startup.StartupInfo,
            &mut child,
        ))?;
        drop(OwnedHandle::from_raw_handle(child.hThread));
        Ok(RawProcess {
            handle: OwnedHandle::from_raw_handle(child.hProcess),
            id: child.dwProcessId,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn encodes_empty_and_escaped_arguments_and_trailing_slash() {
        let mut cmd = Command::new(r"C:\My Tool\app.exe");
        cmd.args(["", "two words", r#"a\"b"#, "folder\\"]);
        let line = command_line(&cmd).unwrap();
        assert_eq!(
            String::from_utf16(&line[..line.len() - 1]).unwrap(),
            r#""C:\My Tool\app.exe" "" "two words" "a\\\"b" "folder\\""#
        );
    }

    #[test]
    fn explicit_environment_only_in_case_insensitive_order() {
        let mut cmd = Command::new("unused.exe");
        cmd.env("zed", "☃").env("Alpha", "1=2");
        let block = String::from_utf16(&environment(&cmd).unwrap()).unwrap();
        assert_eq!(block, "Alpha=1=2\0zed=☃\0\0");
        assert_eq!(environment(&Command::new("empty")).unwrap(), [0, 0]);
    }
}
