// Shared durable layout, credentials, receipts and publication rules.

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
    uid: OwnerId,
    // Retain the platform’s workspace lock until every service has stopped.
    _lock: WorkspaceLock,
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

fn hex_value(dir: &Path, name: &str, uid: OwnerId, length: usize) -> io::Result<String> {
    let value = read_value(dir, name, uid)?;
    if !is_hex(&value, length) {
        return Err(invalid(
            &dir.join(name),
            "invalid stored workspace value; restore it from backup",
        ));
    }
    Ok(value)
}

fn create_secrets(root: &Path, secrets: &Path, uid: OwnerId, backend: Backend) -> io::Result<()> {
    // A failed first launch may have left an unpublished stage. It has never been
    // used by a service. Preserve it, and never adopt an unrelated nonempty root.
    for entry in fs::read_dir(root)? {
        let path = entry?.path();
        if workspace_lock_entry(&path) {
            continue;
        }
        if !stage_name(&path, SECRETS_STAGE) || private_dir(&path, uid).is_err() {
            return Err(invalid(
                root,
                "not an empty or recognized Strandcase workspace; choose another directory or restore the original secrets",
            ));
        }
    }
    let staging = fresh_dir(root, SECRETS_STAGE)?;
    write_platform_marker(&staging)?;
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

fn has_receipt(path: &Path, uid: OwnerId) -> io::Result<bool> {
    let Some(m) = metadata(path)? else {
        return Ok(false);
    };
    private_file(path, &m, uid)?;
    if m.len() != 0 {
        return Err(invalid(path, "invalid workspace receipt"));
    }
    Ok(true)
}

fn receipt(parent: &Path, name: &str, uid: OwnerId) -> io::Result<()> {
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
        let (root, uid, lock) = open_root(root)?;
        let secrets = root.join("secrets");
        if metadata(&secrets)?.is_none() {
            create_secrets(&root, &secrets, uid, new_backend()?)?;
        }
        private_dir(&secrets, uid)?;
        check_platform(&secrets, uid)?;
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

        let runtime = runtime_dir(&root, uid)?;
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
        let account_host = MYSQL_ACCOUNT_HOST;
        let sql = format!(
            "ALTER USER 'root'@'localhost' IDENTIFIED BY '{root_password}';\n\
             CREATE DATABASE IF NOT EXISTS foundry;\n\
             CREATE USER IF NOT EXISTS 'foundry'@'{account_host}' IDENTIFIED BY '{mysql_password}';\n\
             GRANT ALL PRIVILEGES ON foundry.* TO 'foundry'@'{account_host}';\n"
        );
        write_new(&state.runtime.join("bootstrap.sql"), &sql)?;
        #[cfg(windows)]
        clean_stale_credentials(&state)?;
        Ok(state)
    }

    fn store_marker(&self) -> String {
        format!(".strandcase-{}", self.workspace_id)
    }

    fn verify_mysql_files(&self, data: &Path) -> io::Result<()> {
        private_dir(data, self.uid)?;
        for name in ["auto.cnf", "mysql.ibd", "ibdata1"] {
            let path = data.join(name);
            if !valid_mysql_file(&path, self.uid)? {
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
                if entry?.file_name() != std::ffi::OsStr::new(marker) {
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
