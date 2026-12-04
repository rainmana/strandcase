//! Windows filesystem state, with the same durable layout as the Unix supervisor.
use super::storage::Backend;
use base64::{Engine, engine::general_purpose::STANDARD};
use std::ffi::{OsStr, OsString};
use std::fs::{self, File};
use std::io::{self, ErrorKind, Read, Write};
use std::os::windows::ffi::OsStrExt;
use std::os::windows::fs::MetadataExt;
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::path::{Component, Path, PathBuf, Prefix};
use std::ptr::{null, null_mut};
use windows_sys::Win32::Foundation::{
    ERROR_ALREADY_EXISTS, GENERIC_READ, GENERIC_WRITE, GetLastError, INVALID_HANDLE_VALUE,
    SetLastError,
};
use windows_sys::Win32::Security::{
    Cryptography::{BCRYPT_USE_SYSTEM_PREFERRED_RNG, BCryptGenRandom},
    SECURITY_ATTRIBUTES,
};
use windows_sys::Win32::Storage::FileSystem::*;
use windows_sys::Win32::System::Threading::CreateMutexW;

#[path = "windows_acl.rs"]
mod acl;

type OwnerId = &'static str;
const MYSQL_ACCOUNT_HOST: &str = "127.0.0.1";
const LOCK_NAME: &str = ".strandcase-lock";
const RUNTIME_PREFIX: &str = ".strandcase-runtime-";
const SHARE: u32 = FILE_SHARE_READ | FILE_SHARE_WRITE;
const INSPECT: u32 = FILE_READ_ATTRIBUTES | READ_CONTROL;

struct WorkspaceLock {
    _sentinel: File,
    _parents: Vec<File>,
}

include!("state_layout.rs");

fn wide(value: &OsStr) -> io::Result<Vec<u16>> {
    let mut value: Vec<u16> = value.encode_wide().collect();
    if value.contains(&0) {
        return Err(io::Error::new(
            ErrorKind::InvalidInput,
            "NUL in Windows path",
        ));
    }
    value.push(0);
    Ok(value)
}

// A known absolute local path can use the extended DOS path syntax, even on
// systems that have disabled the process-wide Win32 long path policy.
fn file_name(path: &Path) -> io::Result<Vec<u16>> {
    if path.is_absolute()
        && matches!(path.components().next(), Some(Component::Prefix(p)) if matches!(p.kind(), Prefix::Disk(_)))
    {
        let mut name = OsString::from(r"\\?\");
        name.push(path);
        return wide(&name);
    }
    wide(path.as_os_str())
}

fn file_at(
    path: &Path,
    access: u32,
    share: u32,
    disposition: u32,
    flags: u32,
    security: *const SECURITY_ATTRIBUTES,
) -> io::Result<File> {
    let name = file_name(path)?;
    let handle = unsafe {
        CreateFileW(
            name.as_ptr(),
            access,
            share,
            security,
            disposition,
            flags | FILE_FLAG_OPEN_REPARSE_POINT,
            null_mut(),
        )
    };
    if handle == INVALID_HANDLE_VALUE {
        return Err(io::Error::last_os_error());
    }
    Ok(unsafe { File::from_raw_handle(handle) })
}

fn inspect(file: &File, path: &Path, directory: bool) -> io::Result<()> {
    let mut info = BY_HANDLE_FILE_INFORMATION::default();
    unsafe {
        acl::check(GetFileInformationByHandle(file.as_raw_handle(), &mut info))?;
    }
    if info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT != 0
        || (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY != 0) != directory
        || (!directory && info.nNumberOfLinks != 1)
    {
        return Err(invalid(
            path,
            "refusing reparse points, hard-linked files or the wrong file type",
        ));
    }
    Ok(())
}

fn delete_on_close(file: &File) -> io::Result<()> {
    let disposition = FILE_DISPOSITION_INFO { DeleteFile: true };
    unsafe {
        acl::check(SetFileInformationByHandle(
            file.as_raw_handle(),
            FileDispositionInfo,
            (&raw const disposition).cast(),
            size_of::<FILE_DISPOSITION_INFO>() as u32,
        ))
    }
}

fn directory_handle(path: &Path, access: u32, share: u32) -> io::Result<File> {
    let file = file_at(
        path,
        access,
        share,
        OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS,
        null(),
    )?;
    inspect(&file, path, true)?;
    Ok(file)
}

fn private_dir(path: &Path, uid: OwnerId) -> io::Result<()> {
    acl::private(&directory_handle(path, INSPECT, SHARE)?, path, uid, true)
}

fn make_dir(path: &Path) -> io::Result<()> {
    let name = file_name(path)?;
    acl::with_security(|attrs| unsafe { acl::check(CreateDirectoryW(name.as_ptr(), attrs)) })
}

fn ensure_dir(path: &Path) -> io::Result<()> {
    match make_dir(path) {
        Ok(()) => Ok(()),
        Err(e) if e.kind() == ErrorKind::AlreadyExists => Ok(()),
        Err(e) => Err(e),
    }
}

fn managed_path(input: &Path) -> io::Result<PathBuf> {
    let path = std::path::absolute(input)?;
    if !matches!(path.components().next(), Some(Component::Prefix(p)) if matches!(p.kind(), Prefix::Disk(_) | Prefix::VerbatimDisk(_)))
        || path.file_name().is_none()
    {
        return Err(invalid(
            &path,
            "choose a named workspace on a local Windows drive",
        ));
    }
    for part in input.components().chain(path.components()) {
        if let Component::Normal(part) = part {
            let s = part.to_string_lossy();
            let stem = s
                .split('.')
                .next()
                .unwrap_or("")
                .trim_end()
                .to_ascii_uppercase();
            let port = stem
                .strip_prefix("COM")
                .or_else(|| stem.strip_prefix("LPT"));
            if matches!(
                stem.as_str(),
                "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$"
            ) || matches!(
                port,
                Some("1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" | "9" | "¹" | "²" | "³")
            ) || s.ends_with(['.', ' '])
                || s.contains([':', '*', '?', '<', '>', '|', '"'])
                || s.chars().any(char::is_control)
            {
                return Err(invalid(&path, "ambiguous Windows workspace path"));
            }
        } else if part == Component::ParentDir || part == Component::CurDir {
            return Err(invalid(&path, "ambiguous Windows workspace path"));
        }
    }
    Ok(path)
}

fn open_root(input: &Path) -> io::Result<(PathBuf, OwnerId, WorkspaceLock)> {
    let root = managed_path(input)?;
    let uid = acl::current_user()?;
    // Hold each opened ancestor without FILE_SHARE_DELETE for the lifetime of the
    // workspace. A writable parent cannot redirect us by renaming a checked directory.
    let mut parents = Vec::new();
    for path in root.ancestors().collect::<Vec<_>>().into_iter().rev() {
        let volume = path.parent().is_none();
        if !volume {
            ensure_dir(path)?;
        }
        let access = if path == root {
            INSPECT
        } else {
            FILE_READ_ATTRIBUTES
        };
        let share = if volume {
            SHARE | FILE_SHARE_DELETE
        } else {
            SHARE
        };
        // An attribute-only open does not participate in all NT share checks.
        let file = directory_handle(path, access | FILE_TRAVERSE, share)?;
        if path == root {
            acl::private(&file, path, uid, true)?;
        }
        parents.push(file);
    }
    let lock_path = root.join(LOCK_NAME);
    // A filesystem snapshot can retain a previous instance’s sentinel. The
    // exclusive handle provides the lock; a leftover filename doesn't own it.
    let lock =
        acl::with_security(|attrs| file_at(&lock_path, DELETE | INSPECT, 0, OPEN_ALWAYS, 0, attrs))
            .map_err(|e| {
                io::Error::new(
                    e.kind(),
                    format!("cannot lock workspace {}: {e}", root.display()),
                )
            })?;
    inspect(&lock, &lock_path, false)?;
    acl::private(&lock, &lock_path, uid, false)?;
    if lock.metadata()?.len() != 0 {
        return Err(invalid(&lock_path, "unexpected workspace lock contents"));
    }
    delete_on_close(&lock)?;
    if metadata(&root.join("secrets"))?.is_some() {
        verify_entries(&root)?;
    }
    Ok((
        root,
        uid,
        WorkspaceLock {
            _sentinel: lock,
            _parents: parents,
        },
    ))
}

// Reject redirected service paths before opening an existing workspace. Reparse points
// include ordinary junctions and mount points, which are not all reported as symlinks.
fn verify_entries(root: &Path) -> io::Result<()> {
    let mut pending = vec![root.to_owned()];
    while let Some(dir) = pending.pop() {
        for entry in fs::read_dir(&dir)? {
            let path = entry?.path();
            if dir == root && workspace_lock_entry(&path) {
                continue;
            }
            let meta = fs::symlink_metadata(&path)?;
            if meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
                return Err(invalid(
                    &path,
                    "refusing a reparse point inside the workspace",
                ));
            }
            if meta.is_dir() {
                pending.push(path);
            }
        }
    }
    Ok(())
}

fn workspace_lock_entry(path: &Path) -> bool {
    path.file_name() == Some(OsStr::new(LOCK_NAME))
}

fn write_platform_marker(staging: &Path) -> io::Result<()> {
    write_new(&staging.join("windows-format"), "windows-mysql84-tcp-v1")
}

fn check_platform(secrets: &Path, uid: OwnerId) -> io::Result<()> {
    if metadata(&secrets.join("windows-format"))?.is_none()
        || read_value(secrets, "windows-format", uid)? != "windows-mysql84-tcp-v1"
    {
        return Err(invalid(
            secrets,
            "use a fresh Windows workspace and migrate data logically",
        ));
    }
    Ok(())
}

fn runtime_dir(root: &Path, _: OwnerId) -> io::Result<PathBuf> {
    fresh_dir(root, RUNTIME_PREFIX)
}

// A forced process exit bypasses Drop. Remove matching configuration (including
// an interrupted write) from our previous runs without adopting unrelated files.
fn clean_stale_credentials(state: &WorkspaceState) -> io::Result<()> {
    let mut expected = Vec::new();
    for name in ["bootstrap.sql", "mysql-client.cnf", "s3.json"] {
        if metadata(&state.runtime.join(name))?.is_some() {
            expected.push((name, fs::read(state.runtime.join(name))?));
        }
    }
    for entry in fs::read_dir(&state.root)? {
        let dir = entry?.path();
        if dir == state.runtime || !stage_name(&dir, RUNTIME_PREFIX) {
            continue;
        }
        // Keep the verified directory in place through every file operation.
        let handle = directory_handle(&dir, DELETE | INSPECT | FILE_TRAVERSE, SHARE)?;
        acl::private(&handle, &dir, state.uid, true)?;
        for (name, expected) in &expected {
            let path = dir.join(name);
            let file = match file_at(
                &path,
                GENERIC_READ | DELETE | INSPECT,
                0,
                OPEN_EXISTING,
                0,
                null(),
            ) {
                Ok(file) => file,
                Err(e) if e.kind() == ErrorKind::NotFound => continue,
                Err(e) => return Err(e),
            };
            inspect(&file, &path, false)?;
            acl::private(&file, &path, state.uid, false)?;
            let mut contents = Vec::new();
            (&file)
                .take(expected.len() as u64 + 1)
                .read_to_end(&mut contents)?;
            if expected.starts_with(&contents) {
                delete_on_close(&file)?;
            }
        }
        if fs::read_dir(&dir)?.next().transpose()?.is_none() {
            delete_on_close(&handle)?;
        }
    }
    Ok(())
}

fn publish_dir(staged: &Path, target: &Path) -> io::Result<()> {
    let staged = file_name(staged)?;
    let target = file_name(target)?;
    unsafe {
        acl::check(MoveFileExW(
            staged.as_ptr(),
            target.as_ptr(),
            MOVEFILE_WRITE_THROUGH,
        ))
    }
}

fn sync_directory(_: &Path) -> io::Result<()> {
    // Win32 directory handles cannot be flushed as ordinary files. We flush every
    // new file and use a write-through, same-volume rename for directory publication.
    Ok(())
}

fn verified_file(path: &Path, uid: OwnerId, access: u32) -> io::Result<File> {
    let file = file_at(path, access | INSPECT, SHARE, OPEN_EXISTING, 0, null())?;
    inspect(&file, path, false)?;
    acl::private(&file, path, uid, false)?;
    Ok(file)
}

fn private_file(path: &Path, _: &fs::Metadata, uid: OwnerId) -> io::Result<()> {
    verified_file(path, uid, 0).map(drop)
}

fn valid_mysql_file(path: &Path, _: OwnerId) -> io::Result<bool> {
    // mysqld writes these beneath the owner-only staged data directory. Its token
    // can use Administrators as the default owner when the launcher is elevated.
    let file = file_at(path, FILE_READ_ATTRIBUTES, SHARE, OPEN_EXISTING, 0, null())?;
    inspect(&file, path, false)?;
    Ok(file.metadata()?.len() != 0)
}

fn write_new(path: &Path, value: &str) -> io::Result<()> {
    let mut file = acl::with_security(|attrs| {
        file_at(
            path,
            GENERIC_WRITE,
            0,
            CREATE_NEW,
            FILE_FLAG_WRITE_THROUGH,
            attrs,
        )
    })?;
    file.write_all(value.as_bytes())?;
    file.sync_all()
}

fn random_bytes<const N: usize>() -> io::Result<[u8; N]> {
    let mut bytes = [0; N];
    let status = unsafe {
        BCryptGenRandom(
            null_mut(),
            bytes.as_mut_ptr(),
            N as u32,
            BCRYPT_USE_SYSTEM_PREFERRED_RNG,
        )
    };
    if status < 0 {
        return Err(io::Error::other(format!(
            "system random generator failed ({status})"
        )));
    }
    Ok(bytes)
}

fn read_value(dir: &Path, name: &str, uid: OwnerId) -> io::Result<String> {
    let path = dir.join(name);
    let file = verified_file(&path, uid, GENERIC_READ)?;
    let mut value = String::new();
    file.take(257).read_to_string(&mut value)?;
    if value.len() > 256 {
        return Err(invalid(&path, "unexpected workspace file length"));
    }
    Ok(value.strip_suffix('\n').unwrap_or(&value).to_owned())
}

pub(super) fn open_log(path: &Path) -> io::Result<File> {
    let uid = acl::current_user()?;
    let parent = path
        .parent()
        .ok_or_else(|| invalid(path, "missing log directory"))?;
    private_dir(parent, uid)?;
    let file = acl::with_security(|attrs| {
        file_at(
            path,
            FILE_APPEND_DATA | INSPECT | SYNCHRONIZE,
            SHARE,
            OPEN_ALWAYS,
            0,
            attrs,
        )
    })?;
    inspect(&file, path, false)?;
    acl::private(&file, path, uid, false)?;
    Ok(file)
}

pub(super) fn port_guard() -> io::Result<OwnedHandle> {
    let name = wide(OsStr::new(r"Global\Strandcase.Foundry.WorkspacePorts.v1"))?;
    acl::with_security(|attrs| {
        unsafe {
            SetLastError(0);
        }
        let handle = unsafe { CreateMutexW(attrs, 0, name.as_ptr()) };
        if handle.is_null() {
            return Err(io::Error::last_os_error());
        }
        let already_exists = unsafe { GetLastError() } == ERROR_ALREADY_EXISTS;
        let guard = unsafe { OwnedHandle::from_raw_handle(handle) };
        if already_exists {
            return Err(io::Error::new(
                ErrorKind::AddrInUse,
                "another Strandcase workspace owns the native service ports",
            ));
        }
        Ok(guard)
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Sandbox(PathBuf);
    impl Sandbox {
        fn new() -> Self {
            Self(fresh_dir(&std::env::temp_dir(), "strandcase-win-state-test-").unwrap())
        }
        fn open(&self) -> io::Result<WorkspaceState> {
            WorkspaceState::open(&self.0.join("workspace"), None, || Ok(Backend::Versity))
        }
    }
    impl Drop for Sandbox {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn reopens_a_restored_private_lock_but_preserves_unexpected_files() {
        let sandbox = Sandbox::new();
        let state = sandbox.open().unwrap();
        let lock = state.root.join(LOCK_NAME);
        let token = state.secrets.join("site-token");
        drop(state);
        write_new(&lock, "").unwrap();
        let restored = sandbox.open().unwrap();
        assert!(sandbox.open().is_err());
        drop(restored);
        assert!(!lock.exists());

        write_new(&lock, "saved data").unwrap();
        assert!(sandbox.open().is_err());
        assert_eq!(fs::read(&lock).unwrap(), b"saved data");
        fs::remove_file(&lock).unwrap();
        fs::hard_link(&token, &lock).unwrap();
        assert!(sandbox.open().is_err());
        assert_eq!(fs::read(&lock).unwrap(), fs::read(&token).unwrap());
    }

    #[test]
    fn cleans_crashed_runtime_credentials_without_removing_unrecognized_data() {
        let sandbox = Sandbox::new();
        let state = sandbox.open().unwrap();
        let empty = fresh_dir(&state.root, RUNTIME_PREFIX).unwrap();
        let interrupted = fresh_dir(&state.root, RUNTIME_PREFIX).unwrap();
        let sql = fs::read_to_string(state.runtime.join("bootstrap.sql")).unwrap();
        write_new(&empty.join("bootstrap.sql"), &sql).unwrap();
        write_new(&interrupted.join("bootstrap.sql"), &sql[..80]).unwrap();
        write_new(&interrupted.join("mysql-client.cnf"), "saved data").unwrap();
        write_new(&interrupted.join("notes"), "keep").unwrap();
        drop(state);

        let reopened = sandbox.open().unwrap();
        assert!(reopened.runtime.join("bootstrap.sql").is_file());
        assert!(!empty.exists());
        assert!(!interrupted.join("bootstrap.sql").exists());
        assert_eq!(
            fs::read(interrupted.join("mysql-client.cnf")).unwrap(),
            b"saved data"
        );
        assert_eq!(fs::read(interrupted.join("notes")).unwrap(), b"keep");
    }

    #[test]
    fn preserves_private_identity_and_mysql_publication_across_restarts() {
        let sandbox = Sandbox::new();
        let state = sandbox.open().unwrap();
        assert!(sandbox.open().is_err());
        assert!(fs::rename(&sandbox.0, sandbox.0.with_extension("moved")).is_err());
        let token = read_value(&state.secrets, "site-token", state.uid).unwrap();
        let sql = read_value(&state.runtime, "mysql-client.cnf", state.uid).unwrap();
        assert!(sql.contains("user=foundry\n"));
        assert!(
            fs::read_to_string(state.runtime.join("bootstrap.sql"))
                .unwrap()
                .contains("'foundry'@'127.0.0.1'")
        );
        let staging = state.mysql_init_staging().unwrap().unwrap();
        for name in ["auto.cnf", "mysql.ibd", "ibdata1"] {
            write_new(&staging.join(name), "fixture").unwrap();
        }
        state.publish_mysql(&staging).unwrap();
        assert!(state.mysql_needs_bootstrap().unwrap());
        state.finish_mysql_bootstrap().unwrap();
        let old_runtime = state.runtime.clone();
        drop(state);
        assert!(!old_runtime.exists());
        let reopened = sandbox.open().unwrap();
        assert_eq!(
            read_value(&reopened.secrets, "site-token", reopened.uid).unwrap(),
            token
        );
        assert!(!reopened.mysql_needs_bootstrap().unwrap());
        assert!(reopened.mysql_init_staging().unwrap().is_none());
    }

    #[test]
    fn rejects_hardlinked_logs_and_foreign_workspace_formats() {
        let sandbox = Sandbox::new();
        let state = sandbox.open().unwrap();
        let token = state.secrets.join("site-token");
        let log = state.logs.join("example.log");
        open_log(&log).unwrap().write_all(b"first\n").unwrap();
        open_log(&log).unwrap().write_all(b"second\n").unwrap();
        assert_eq!(fs::read(&log).unwrap(), b"first\nsecond\n");
        let linked = state.logs.join("redirect.log");
        fs::hard_link(&token, &linked).unwrap();
        assert!(open_log(&linked).is_err());
        drop(state);
        assert!(sandbox.open().is_err());
        fs::remove_file(linked).unwrap();
        fs::remove_file(sandbox.0.join("workspace/secrets/windows-format")).unwrap();
        assert!(sandbox.open().is_err());
        assert!(token.exists());
    }

    #[test]
    fn refuses_a_junction_in_the_tree_and_in_a_workspace_parent() {
        use std::process::Command;
        let sandbox = Sandbox::new();
        let state = sandbox.open().unwrap();
        let dir = sandbox.0.join("external");
        make_dir(&dir).unwrap();
        let junction = state.objects.join("redirect");
        drop(state);
        assert!(
            Command::new("cmd.exe")
                .args(["/d", "/c", "mklink", "/J"])
                .arg(&junction)
                .arg(&dir)
                .output()
                .unwrap()
                .status
                .success()
        );
        assert!(sandbox.open().is_err());
        assert!(
            WorkspaceState::open(&junction.join("child"), None, || Ok(Backend::Versity)).is_err()
        );
        assert!(!dir.join("child").exists());
        fs::remove_dir(&junction).unwrap();
    }

    #[test]
    fn denies_access_to_another_account_and_refuses_widened_acls() {
        use std::process::Command;
        let sandbox = Sandbox::new();
        let state = sandbox.open().unwrap();
        let token = state.secrets.join("site-token");
        drop(state);
        // S-1-1-0 is Everyone, independent of the Windows display language.
        assert!(
            Command::new("icacls.exe")
                .arg(&token)
                .args(["/grant", "*S-1-1-0:R"])
                .output()
                .unwrap()
                .status
                .success()
        );
        assert!(sandbox.open().is_err());
    }

    #[test]
    fn guards_the_shared_service_port_set_until_handle_drop() {
        let guard = port_guard().unwrap();
        assert!(port_guard().is_err());
        drop(guard);
        assert!(port_guard().is_ok());
    }
}
