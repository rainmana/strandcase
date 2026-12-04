//! Native workspace ownership, private credentials and crash-safe MySQL initialization.

use super::storage::Backend;
use base64::{Engine, engine::general_purpose::STANDARD};
use std::ffi::CString;
use std::fs::{self, File};
use std::io::{self, ErrorKind, Read, Write};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};

type OwnerId = u32;
type WorkspaceLock = File;
const MYSQL_ACCOUNT_HOST: &str = "localhost";

include!("state_layout.rs");

fn open_root(root: &Path) -> io::Result<(PathBuf, OwnerId, WorkspaceLock)> {
    // SAFETY: geteuid has no arguments or memory-safety preconditions.
    let uid = unsafe { libc::geteuid() };
    // Normalize trailing separators before symlink_metadata (Linux follows a
    // directory symlink if its pathname ends in a slash).
    let requested: PathBuf = std::path::absolute(root)?.components().collect();
    let name = requested
        .file_name()
        .ok_or_else(|| invalid(&requested, "expected a named workspace directory"))?;
    let parent = requested
        .parent()
        .ok_or_else(|| invalid(&requested, "workspace requires a parent directory"))?;
    fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(parent)?;
    // Resolve parents once, before opening the final component. All subsequent
    // operations use this stable path under directories other users cannot replace.
    let parent = parent.canonicalize()?;
    safe_parents(&parent, uid)?;
    let root = parent.join(name);
    match make_dir(&root) {
        Ok(()) => sync_directory(&parent)?,
        Err(e) if e.kind() == ErrorKind::AlreadyExists => {}
        Err(e) => return Err(e),
    }
    private_dir(&root, uid)?;
    let lock = File::options()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_DIRECTORY)
        .open(&root)?;
    lock.try_lock().map_err(|e| {
        io::Error::other(format!(
            "cannot lock workspace {} (is another Strandcase process using it?): {e}",
            root.display()
        ))
    })?;

    Ok((root, uid, lock))
}

fn workspace_lock_entry(_: &Path) -> bool {
    false // The Unix lock is attached to the directory inode.
}

fn write_platform_marker(_: &Path) -> io::Result<()> {
    Ok(()) // Existing Unix workspaces have no platform marker.
}

fn check_platform(secrets: &Path, _: OwnerId) -> io::Result<()> {
    if metadata(&secrets.join("windows-format"))?.is_some() {
        return Err(invalid(
            secrets,
            "use a fresh Unix workspace and migrate data logically from Windows",
        ));
    }
    Ok(())
}

fn runtime_dir(_: &Path, uid: OwnerId) -> io::Result<PathBuf> {
    // Keep the MySQL socket short enough for Unix domain socket paths.
    safe_parents(Path::new("/tmp"), uid)?;
    fresh_dir(Path::new("/tmp"), "strandcase-foundry-")
}

fn valid_mysql_file(path: &Path, uid: OwnerId) -> io::Result<bool> {
    let m = fs::symlink_metadata(path)?;
    Ok(m.is_file() && m.len() != 0 && m.uid() == uid)
}

fn private_dir(path: &Path, uid: u32) -> io::Result<()> {
    let m = fs::symlink_metadata(path)?;
    if !m.is_dir() || m.uid() != uid || m.mode() & 0o7777 != 0o700 {
        return Err(invalid(
            path,
            "expected a real directory owned by this user with mode 0700",
        ));
    }
    Ok(())
}

// A private child is still replaceable when another user controls its parent.
// Sticky system temporary directories may safely hold a user-owned child.
fn safe_parents(parent: &Path, uid: u32) -> io::Result<()> {
    let system_uid = fs::metadata("/")?.uid();
    for path in parent.ancestors() {
        let m = fs::metadata(path)?;
        let trusted_owner = m.uid() == uid || m.uid() == system_uid || m.uid() == 0;
        if !m.is_dir() || !trusted_owner || (m.mode() & 0o022 != 0 && m.mode() & 0o1000 == 0) {
            return Err(invalid(
                path,
                "workspace parent can be replaced by another user",
            ));
        }
    }
    Ok(())
}

fn publish_dir(staged: &Path, target: &Path) -> io::Result<()> {
    let staged = CString::new(staged.as_os_str().as_bytes())?;
    let target = CString::new(target.as_os_str().as_bytes())?;
    // SAFETY: both paths are valid C strings for the duration of the call.
    #[cfg(target_os = "linux")]
    let status = unsafe {
        libc::syscall(
            libc::SYS_renameat2,
            libc::AT_FDCWD,
            staged.as_ptr(),
            libc::AT_FDCWD,
            target.as_ptr(),
            libc::RENAME_NOREPLACE,
        )
    };
    #[cfg(target_os = "macos")]
    // SAFETY: Darwin's exclusive rename atomically refuses an existing destination.
    let status = unsafe {
        libc::renameatx_np(
            libc::AT_FDCWD,
            staged.as_ptr(),
            libc::AT_FDCWD,
            target.as_ptr(),
            libc::RENAME_EXCL,
        )
    };
    if status != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

fn sync_directory(path: &Path) -> io::Result<()> {
    let dir = File::open(path)?;
    #[cfg(target_os = "linux")]
    return dir.sync_all();
    #[cfg(target_os = "macos")]
    {
        use std::os::fd::AsRawFd;
        // Rust's macOS sync_all requests F_FULLFSYNC, intended for file data.
        // Darwin fsync on the parent commits the published directory entry.
        if unsafe { libc::fsync(dir.as_raw_fd()) } != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }
}

fn make_dir(path: &Path) -> io::Result<()> {
    fs::DirBuilder::new().mode(0o700).create(path)?;
    // Only change a directory we just created, including clearing an inherited setgid bit.
    fs::set_permissions(path, fs::Permissions::from_mode(0o700))
}

fn private_file(path: &Path, m: &fs::Metadata, uid: u32) -> io::Result<()> {
    if !m.is_file() || m.uid() != uid || m.mode() & 0o7777 != 0o600 || m.nlink() != 1 {
        return Err(invalid(
            path,
            "expected a private, single-link regular file owned by this user with mode 0600",
        ));
    }
    Ok(())
}

fn write_new(path: &Path, value: &str) -> io::Result<()> {
    let mut file = File::options()
        .create_new(true)
        .write(true)
        .mode(0o600)
        .open(path)?;
    file.set_permissions(fs::Permissions::from_mode(0o600))?;
    file.write_all(value.as_bytes())?;
    file.sync_all()
}

fn random_bytes<const N: usize>() -> io::Result<[u8; N]> {
    let mut bytes = [0; N];
    File::open("/dev/urandom")?.read_exact(&mut bytes)?;
    Ok(bytes)
}

fn read_value(dir: &Path, name: &str, uid: u32) -> io::Result<String> {
    let path = dir.join(name);
    let m = fs::symlink_metadata(&path)?;
    private_file(&path, &m, uid)?;
    if m.len() > 256 {
        return Err(invalid(&path, "unexpected workspace file length"));
    }
    let contents = fs::read_to_string(&path)?;
    Ok(contents.strip_suffix('\n').unwrap_or(&contents).to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::{PermissionsExt, symlink};

    struct Sandbox(PathBuf);

    impl Sandbox {
        fn new() -> Self {
            Self(fresh_dir(Path::new("/tmp"), "strandcase-state-test-").unwrap())
        }
        fn open(&self) -> io::Result<WorkspaceState> {
            WorkspaceState::open(&self.0.join("workspace"), None, || Ok(Backend::Seaweed))
        }
    }

    impl Drop for Sandbox {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.0).unwrap();
        }
    }

    #[test]
    fn opens_private_workspace_once_and_preserves_credentials() {
        let sandbox = Sandbox::new();
        let state = sandbox.open().unwrap();
        assert!(sandbox.open().is_err());
        for dir in [
            &state.root,
            &state.secrets,
            &state.logs,
            &state.objects,
            &state.runtime,
        ] {
            assert_eq!(fs::symlink_metadata(dir).unwrap().mode() & 0o777, 0o700);
        }
        for path in [
            state.secrets.join("site-token"),
            state.runtime.join("bootstrap.sql"),
            state.runtime.join("mysql-client.cnf"),
            state.runtime.join("s3.json"),
        ] {
            assert_eq!(fs::metadata(path).unwrap().mode() & 0o777, 0o600);
        }
        let read_keys = |state: &WorkspaceState| {
            [
                "site-token",
                "mysql-password",
                "mysql-root-password",
                "s3-secret",
                "connector-key",
            ]
            .map(|name| fs::read(state.secrets.join(name)).unwrap())
        };
        let values = read_keys(&state);
        assert_eq!(STANDARD.decode(&values[4]).unwrap().len(), 32);
        for i in 0..4 {
            for j in 0..i {
                assert_ne!(values[i], values[j]);
            }
        }
        let runtime = state.runtime.clone();
        drop(state);
        assert!(!runtime.exists());
        assert_eq!(values, read_keys(&sandbox.open().unwrap()));
    }

    #[test]
    fn refuses_unknown_data_and_public_or_linked_root_without_modifying_it() {
        let sandbox = Sandbox::new();
        let root = sandbox.0.join("workspace");
        make_dir(&root).unwrap();
        fs::set_permissions(&root, fs::Permissions::from_mode(0o755)).unwrap();
        assert!(sandbox.open().is_err());
        assert_eq!(fs::symlink_metadata(&root).unwrap().mode() & 0o777, 0o755);
        fs::set_permissions(&root, fs::Permissions::from_mode(0o700)).unwrap();
        let keep = root.join("existing-data");
        write_new(&keep, "saved").unwrap();
        assert!(sandbox.open().is_err());
        assert_eq!(fs::read_to_string(keep).unwrap(), "saved");
        assert!(!root.join("secrets").exists());
        let alias = sandbox.0.join("symlink");
        symlink(&root, &alias).unwrap();
        assert!(WorkspaceState::open(&alias, None, || Ok(Backend::Seaweed)).is_err());
        assert!(WorkspaceState::open(&alias.join(""), None, || Ok(Backend::Seaweed)).is_err());
    }

    #[test]
    fn store_selection_survives_upgrades_and_rejects_cross_format_reuse() {
        for backend in [Backend::Seaweed, Backend::Versity] {
            let sandbox = Sandbox::new();
            let root = sandbox.0.join("workspace");
            let state = WorkspaceState::open(&root, None, || Ok(backend)).unwrap();
            let contents = state.objects.join("owner-data");
            write_new(&contents, "preserved").unwrap();
            let other = if backend == Backend::Seaweed {
                Backend::Versity
            } else {
                Backend::Seaweed
            };
            drop(state);
            assert!(
                WorkspaceState::open(&root, Some(other), || panic!(
                    "initialized an existing workspace"
                ))
                .is_err()
            );
            assert_eq!(
                WorkspaceState::open(&root, None, || panic!("selected a new store on restart"))
                    .unwrap()
                    .backend,
                backend
            );
            assert_eq!(fs::read_to_string(contents).unwrap(), "preserved");
            if backend == Backend::Versity {
                fs::rename(root.join("s3-metadata"), root.join("saved-meta")).unwrap();
                assert!(WorkspaceState::open(&root, None, || Ok(backend)).is_err());
                assert!(!root.join("s3-metadata").exists());
            }
            // Rewriting the format alone cannot let another backend reinterpret the bytes.
            fs::write(root.join("secrets/format"), other.format()).unwrap();
            assert!(WorkspaceState::open(&root, None, || Ok(other)).is_err());
        }
    }

    #[test]
    fn missing_linked_or_substituted_graph_and_work_dirs_are_never_adopted() {
        let sandbox = Sandbox::new();
        let state = sandbox.open().unwrap();
        let root = state.root.clone();
        drop(state);
        for name in ["graph", "work", "objects"] {
            let path = root.join(name);
            let saved = root.join("original");
            fs::rename(&path, &saved).unwrap();
            assert!(sandbox.open().is_err());
            assert!(!path.exists());
            symlink(&saved, &path).unwrap();
            assert!(sandbox.open().is_err());
            fs::remove_file(&path).unwrap();
            make_dir(&path).unwrap();
            assert!(sandbox.open().is_err());
            assert_eq!(fs::read_dir(&path).unwrap().count(), 0);
            fs::remove_dir(&path).unwrap();
            fs::rename(saved, path).unwrap();
        }
        drop(sandbox.open().unwrap());
    }

    #[test]
    fn corrupted_or_missing_credentials_and_changed_permissions_fail_closed() {
        let sandbox = Sandbox::new();
        let state = sandbox.open().unwrap();
        let key = state.secrets.join("connector-key");
        let original = fs::read(&key).unwrap();
        drop(state);
        fs::write(&key, "not-base64").unwrap();
        assert!(sandbox.open().is_err());
        assert_eq!(fs::read_to_string(&key).unwrap(), "not-base64");
        fs::write(&key, original).unwrap();
        fs::set_permissions(&key, fs::Permissions::from_mode(0o644)).unwrap();
        assert!(sandbox.open().is_err());
        fs::remove_file(&key).unwrap();
        assert!(sandbox.open().is_err());
        assert!(!key.exists());
        symlink(sandbox.0.join("workspace/secrets/site-token"), &key).unwrap();
        assert!(sandbox.open().is_err());
    }

    fn stage_files(stage: &Path) {
        for name in ["auto.cnf", "mysql.ibd", "ibdata1"] {
            write_new(&stage.join(name), "data").unwrap();
        }
    }

    #[test]
    fn interrupted_stages_are_preserved_and_published_mysql_is_never_reinitialized() {
        let sandbox = Sandbox::new();
        let state = sandbox.open().unwrap();
        let failed = state.mysql_init_staging().unwrap().unwrap();
        write_new(&failed.join("partial"), "saved").unwrap();
        assert!(state.publish_mysql(&failed).is_err());
        let stage = state.mysql_init_staging().unwrap().unwrap();
        stage_files(&stage);
        state.publish_mysql(&stage).unwrap();
        assert!(state.mysql_init_staging().unwrap().is_none());
        assert!(state.mysql_needs_bootstrap().unwrap());
        assert_eq!(fs::read_to_string(failed.join("partial")).unwrap(), "saved");
        // Simulate power loss after the rename but before persisting the receipt.
        fs::remove_file(state.root.join(MYSQL_PUBLISHED)).unwrap();
        drop(state);
        let state = sandbox.open().unwrap();
        assert!(state.mysql_init_staging().unwrap().is_none());
        state.finish_mysql_bootstrap().unwrap();
        assert!(!state.mysql_needs_bootstrap().unwrap());
        fs::rename(&state.mysql, state.root.join("saved-mysql")).unwrap();
        assert!(state.mysql_init_staging().is_err());
        assert!(!state.mysql.exists());
    }

    #[test]
    fn refuses_unmarked_or_linked_mysql_and_preserves_its_target() {
        let sandbox = Sandbox::new();
        let state = sandbox.open().unwrap();
        make_dir(&state.mysql).unwrap();
        stage_files(&state.mysql);
        assert!(state.mysql_init_staging().is_err());
        let saved = state.root.join("user-mysql");
        fs::rename(&state.mysql, &saved).unwrap();
        symlink(&saved, &state.mysql).unwrap();
        assert!(state.mysql_init_staging().is_err());
        assert_eq!(fs::read_to_string(saved.join("ibdata1")).unwrap(), "data");
    }

    #[test]
    fn retries_first_launch_after_unpublished_secrets_stage_without_overwriting_it() {
        let sandbox = Sandbox::new();
        let root = sandbox.0.join("workspace");
        make_dir(&root).unwrap();
        let stage = fresh_dir(&root, SECRETS_STAGE).unwrap();
        write_new(&stage.join("site-token"), "partial").unwrap();
        let state = sandbox.open().unwrap();
        assert_eq!(
            fs::read_to_string(stage.join("site-token")).unwrap(),
            "partial"
        );
        assert_ne!(
            fs::read_to_string(state.secrets.join("site-token")).unwrap(),
            "partial"
        );
    }
}
