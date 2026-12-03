//! Native workspace ownership, private credentials and crash-safe MySQL initialization.

use super::storage::Backend;
use base64::{Engine, engine::general_purpose::STANDARD};
use std::ffi::CString;
use std::fs::{self, File};
use std::io::{self, ErrorKind, Read, Write};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};

const SECRETS_STAGE: &str = ".strandcase-secrets-";
const MYSQL_STAGE: &str = ".strandcase-mysql-";
const LAYOUT_READY: &str = ".strandcase-layout-ready";
const MYSQL_PUBLISHED: &str = ".strandcase-mysql-published";
const MYSQL_BOOTSTRAPPED: &str = ".strandcase-mysql-bootstrapped";

pub(super) struct WorkspaceState {
    pub root: PathBuf,
    pub logs: PathBuf,
    pub objects: PathBuf,
    pub backend: Backend,
    pub s3_secret: String,
    object_marker: String,
    pub secrets: PathBuf,
    pub mysql: PathBuf,
    pub runtime: PathBuf,
    workspace_id: String,
    uid: u32,
    // Linux flock on the directory inode. Never unlink a live process's lock.
    _lock: File,
}

fn invalid(path: &Path, reason: &str) -> io::Error {
    io::Error::new(
        ErrorKind::InvalidData,
        format!("{}: {reason}", path.display()),
    )
}

fn metadata(path: &Path) -> io::Result<Option<fs::Metadata>> {
    match fs::symlink_metadata(path) {
        Ok(value) => Ok(Some(value)),
        Err(err) if err.kind() == ErrorKind::NotFound => Ok(None),
        Err(err) => Err(err),
    }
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

fn random_hex<const N: usize>() -> io::Result<String> {
    use std::fmt::Write;
    let mut value = String::with_capacity(N * 2);
    for byte in random_bytes::<N>()? {
        write!(value, "{byte:02x}").expect("writing into a String");
    }
    Ok(value)
}

fn is_hex(value: &str, len: usize) -> bool {
    value.len() == len
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn fresh_dir(parent: &Path, prefix: &str) -> io::Result<PathBuf> {
    loop {
        let path = parent.join(format!("{prefix}{}", random_hex::<16>()?));
        match make_dir(&path) {
            Ok(()) => return Ok(path),
            Err(err) if err.kind() == ErrorKind::AlreadyExists => continue,
            Err(err) => return Err(err),
        }
    }
}

fn stage_name(path: &Path, prefix: &str) -> bool {
    path.file_name()
        .and_then(|s| s.to_str())
        .and_then(|s| s.strip_prefix(prefix))
        .is_some_and(|s| is_hex(s, 32))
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

fn hex_value(dir: &Path, name: &str, uid: u32, length: usize) -> io::Result<String> {
    let value = read_value(dir, name, uid)?;
    if !is_hex(&value, length) {
        return Err(invalid(
            &dir.join(name),
            "invalid stored workspace value; restore it from backup",
        ));
    }
    Ok(value)
}

fn create_secrets(root: &Path, secrets: &Path, uid: u32, backend: Backend) -> io::Result<()> {
    // A failed first launch may have left an unpublished stage. It has never been
    // used by a service. Preserve it, and never adopt an unrelated nonempty root.
    for entry in fs::read_dir(root)? {
        let path = entry?.path();
        if !stage_name(&path, SECRETS_STAGE) || private_dir(&path, uid).is_err() {
            return Err(invalid(
                root,
                "not an empty or recognized Strandcase workspace; choose another directory or restore the original secrets",
            ));
        }
    }
    let staging = fresh_dir(root, SECRETS_STAGE)?;
    write_new(&staging.join("format"), backend.format())?;
    write_new(&staging.join("workspace-id"), &random_hex::<16>()?)?;
    for name in [
        "site-token",
        "s3-secret",
        "mysql-password",
        "mysql-root-password",
    ] {
        write_new(&staging.join(name), &random_hex::<32>()?)?;
    }
    let key = STANDARD.encode(random_bytes::<32>()?);
    write_new(&staging.join("connector-key"), &key)?;
    sync_directory(&staging)?;
    publish_dir(&staging, secrets)?;
    sync_directory(root)
}

fn has_receipt(path: &Path, uid: u32) -> io::Result<bool> {
    let Some(m) = metadata(path)? else {
        return Ok(false);
    };
    private_file(path, &m, uid)?;
    if m.len() != 0 {
        return Err(invalid(path, "invalid workspace receipt"));
    }
    Ok(true)
}

fn receipt(parent: &Path, name: &str, uid: u32) -> io::Result<()> {
    let path = parent.join(name);
    if !has_receipt(&path, uid)? {
        write_new(&path, "")?;
        sync_directory(parent)?;
    }
    Ok(())
}

impl WorkspaceState {
    pub(super) fn open(
        root: &Path,
        requested_backend: Option<Backend>,
        new_backend: impl FnOnce() -> io::Result<Backend>,
    ) -> io::Result<Self> {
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

        let secrets = root.join("secrets");
        if metadata(&secrets)?.is_none() {
            create_secrets(&root, &secrets, uid, new_backend()?)?;
        }
        private_dir(&secrets, uid)?;
        let format = read_value(&secrets, "format", uid)?;
        let backend = [Backend::Seaweed, Backend::Versity]
            .into_iter()
            .find(|b| b.format() == format)
            .ok_or_else(|| invalid(&secrets, "unsupported workspace format"))?;
        if requested_backend.is_some_and(|requested| requested != backend) {
            return Err(invalid(
                &root,
                &format!(
                    "this workspace uses {}. Start it with its original object store; to use another format, migrate via S3 to a separate workspace",
                    backend.name()
                ),
            ));
        }
        let workspace_id = hex_value(&secrets, "workspace-id", uid, 32)?;
        hex_value(&secrets, "site-token", uid, 64)?;
        let s3_secret = hex_value(&secrets, "s3-secret", uid, 64)?;
        let mysql_password = hex_value(&secrets, "mysql-password", uid, 64)?;
        let root_password = hex_value(&secrets, "mysql-root-password", uid, 64)?;
        let key = read_value(&secrets, "connector-key", uid)?;
        if STANDARD.decode(key).map_or(true, |bytes| bytes.len() != 32) {
            return Err(invalid(
                &secrets.join("connector-key"),
                "invalid 32-byte connector key; restore it from backup",
            ));
        }

        let logs = root.join("logs");
        let objects = root.join("objects");
        let mysql = root.join("mysql");
        let layout_ready = has_receipt(&root.join(LAYOUT_READY), uid)?;
        if !layout_ready && metadata(&mysql)?.is_some() {
            return Err(invalid(
                &root,
                "workspace layout receipt missing with existing MySQL data",
            ));
        }
        let marker = format!(".strandcase-{workspace_id}");
        let object_marker = match backend {
            Backend::Seaweed => marker.clone(),
            Backend::Versity => format!("{marker}-posix-data"),
        };
        let mut stores = vec![
            (logs.clone(), marker.clone()),
            (objects.clone(), object_marker.clone()),
            (root.join("graph"), marker.clone()),
            (root.join("work"), marker.clone()),
        ];
        if backend == Backend::Versity {
            stores.push((root.join("s3-metadata"), format!("{marker}-posix-metadata")));
        }
        for (path, marker) in &stores {
            if !layout_ready && metadata(path)?.is_none() {
                make_dir(path)?;
            }
            private_dir(path, uid)?;
            if !has_receipt(&path.join(marker), uid)? {
                if layout_ready || fs::read_dir(path)?.next().transpose()?.is_some() {
                    return Err(invalid(
                        path,
                        "directory does not belong to this workspace; restore from backup",
                    ));
                }
                receipt(path, marker, uid)?;
            }
        }
        receipt(&root, LAYOUT_READY, uid)?;

        // Linux filesystem sockets have a 108-byte address field. Keep the socket
        // and service credentials private even when the durable root is long.
        safe_parents(Path::new("/tmp"), uid)?;
        let runtime = fresh_dir(Path::new("/tmp"), "strandcase-foundry-")?;
        let state = Self {
            backend,
            s3_secret,
            object_marker,
            root,
            logs,
            objects,
            secrets,
            mysql,
            runtime,
            uid,
            workspace_id,
            _lock: lock,
        };
        // Values interpolated into the service config files were strictly validated as hex.
        if state.backend == Backend::Seaweed {
            let s3_secret = &state.s3_secret;
            let s3_config = format!(
                r#"{{"identities":[{{"name":"foundry","credentials":[{{"accessKey":"foundry","secretKey":"{s3_secret}"}}],"actions":["Admin","Read","Write","List","Tagging"]}}]}}"#
            );
            write_new(&state.runtime.join("s3.json"), &s3_config)?;
        }
        write_new(
            &state.runtime.join("mysql-client.cnf"),
            &format!("[client]\nuser=foundry\npassword={mysql_password}\n"),
        )?;
        let sql = format!(
            "ALTER USER 'root'@'localhost' IDENTIFIED BY '{root_password}';\n\
             CREATE DATABASE IF NOT EXISTS foundry;\n\
             CREATE USER IF NOT EXISTS 'foundry'@'localhost' IDENTIFIED BY '{mysql_password}';\n\
             GRANT ALL PRIVILEGES ON foundry.* TO 'foundry'@'localhost';\n"
        );
        write_new(&state.runtime.join("bootstrap.sql"), &sql)?;
        Ok(state)
    }

    fn store_marker(&self) -> String {
        format!(".strandcase-{}", self.workspace_id)
    }

    fn verify_mysql_files(&self, data: &Path) -> io::Result<()> {
        private_dir(data, self.uid)?;
        for name in ["auto.cnf", "mysql.ibd", "ibdata1"] {
            let path = data.join(name);
            let m = fs::symlink_metadata(&path)?;
            if !m.is_file() || m.len() == 0 || m.uid() != self.uid {
                return Err(invalid(
                    &path,
                    "incomplete or unrecognized MySQL data; restore from backup",
                ));
            }
        }
        Ok(())
    }

    pub(super) fn mysql_init_staging(&self) -> io::Result<Option<PathBuf>> {
        let published = has_receipt(&self.root.join(MYSQL_PUBLISHED), self.uid)?;
        if metadata(&self.mysql)?.is_none() {
            let marker = &self.object_marker;
            let mut existing_objects = false;
            for entry in fs::read_dir(&self.objects)? {
                if entry?.file_name().as_bytes() != marker.as_bytes() {
                    existing_objects = true;
                    break;
                }
            }
            if published
                || has_receipt(&self.root.join(MYSQL_BOOTSTRAPPED), self.uid)?
                || existing_objects
            {
                return Err(invalid(
                    &self.mysql,
                    "published MySQL data is missing; restore from backup",
                ));
            }
            return fresh_dir(&self.root, MYSQL_STAGE).map(Some);
        }
        self.verify_mysql_files(&self.mysql)?;
        if !has_receipt(&self.mysql.join(self.store_marker()), self.uid)? {
            return Err(invalid(
                &self.mysql,
                "existing MySQL data does not belong to this workspace",
            ));
        }
        // Recover a power loss between publishing the directory and its independent
        // receipt. The receipt makes deletion of a previously used datadir an error.
        receipt(&self.root, MYSQL_PUBLISHED, self.uid)?;
        Ok(None)
    }

    pub(super) fn publish_mysql(&self, staging: &Path) -> io::Result<()> {
        if staging.parent() != Some(self.root.as_path()) || !stage_name(staging, MYSQL_STAGE) {
            return Err(invalid(staging, "unrecognized MySQL staging directory"));
        }
        if metadata(&self.mysql)?.is_some()
            || has_receipt(&self.root.join(MYSQL_PUBLISHED), self.uid)?
        {
            return Err(invalid(
                &self.mysql,
                "refusing to replace published MySQL data",
            ));
        }
        self.verify_mysql_files(staging)?;
        receipt(staging, &self.store_marker(), self.uid)?;
        publish_dir(staging, &self.mysql)?;
        sync_directory(&self.root)?;
        receipt(&self.root, MYSQL_PUBLISHED, self.uid)
    }

    pub(super) fn mysql_needs_bootstrap(&self) -> io::Result<bool> {
        Ok(!has_receipt(&self.root.join(MYSQL_BOOTSTRAPPED), self.uid)?)
    }

    pub(super) fn finish_mysql_bootstrap(&self) -> io::Result<()> {
        if !has_receipt(&self.root.join(MYSQL_PUBLISHED), self.uid)? {
            return Err(invalid(
                &self.mysql,
                "cannot complete bootstrap before publishing MySQL",
            ));
        }
        receipt(&self.root, MYSQL_BOOTSTRAPPED, self.uid)
    }
}

impl Drop for WorkspaceState {
    fn drop(&mut self) {
        // This uniquely allocated directory holds only per-run files. The caller
        // has already stopped its children. Never remove durable workspace data.
        let _ = fs::remove_dir_all(&self.runtime);
    }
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
