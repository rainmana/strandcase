//! Resolve installed sidecars relative to the executable and system tools on PATH.

use crate::Result;
use std::env;
use std::ffi::OsStr;
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};

pub(super) struct Installation {
    workspace: PathBuf,
    search: Vec<PathBuf>,
}

impl Installation {
    pub(super) fn current() -> Result<Self> {
        Self::from_executable(
            &env::current_exe()?,
            &env::var_os("PATH").unwrap_or_default(),
        )
    }

    fn from_executable(executable: &Path, search: &OsStr) -> Result<Self> {
        let prefix = executable
            .parent()
            .and_then(Path::parent)
            .ok_or("cannot locate the Strandcase installation prefix")?;
        Ok(Self {
            workspace: prefix.join("lib/strandcase/workspace"),
            search: env::split_paths(search).collect(),
        })
    }

    pub(super) fn bundled_program(&self, name: &str, explicit: Option<&Path>) -> Result<PathBuf> {
        self.program(name, explicit, Some(self.workspace.join(name)))
    }

    pub(super) fn path_program(&self, name: &str, explicit: Option<&Path>) -> Result<PathBuf> {
        self.program(name, explicit, None)
    }

    pub(super) fn has_package(&self) -> bool {
        self.workspace.join("foundry").is_file()
    }

    pub(super) fn system_program(
        &self,
        system_path: &str,
        explicit: Option<&Path>,
    ) -> Result<PathBuf> {
        let default = Path::new(system_path);
        let name = default
            .file_name()
            .and_then(OsStr::to_str)
            .ok_or("invalid system executable name")?;
        self.program(name, explicit, Some(default.to_owned()))
    }

    fn program(
        &self,
        name: &str,
        explicit: Option<&Path>,
        preferred: Option<PathBuf>,
    ) -> Result<PathBuf> {
        let input = explicit.unwrap_or_else(|| Path::new(name));
        let mut candidates = Vec::new();
        if explicit.is_none() {
            candidates.extend(preferred);
        }
        // A bare explicit name uses PATH. An explicit path (including ./name)
        // is authoritative, even when it is missing.
        if input.file_name() == Some(input.as_os_str()) {
            candidates.extend(self.search.iter().map(|dir| dir.join(input)));
        } else {
            candidates.push(input.to_owned());
        }
        for path in candidates {
            if fs::metadata(&path).is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0)
            {
                return Ok(path.canonicalize()?);
            }
        }
        Err(format!("missing executable: {}", input.display()).into())
    }

    pub(super) fn site(&self, explicit: Option<&Path>) -> Result<PathBuf> {
        let bundled = self.workspace.join("site/server.js");
        let entry = explicit.unwrap_or(&bundled);
        if !entry.is_file() {
            return Err(format!("missing Foundry site at {}; install the full workspace package or pass --site PATH", entry.display()).into());
        }
        Ok(entry.canonicalize()?)
    }
}

pub(super) fn default_data_dir() -> Result<PathBuf> {
    let root = env::var_os("XDG_DATA_HOME")
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .or_else(|| {
            env::home_dir()
                .filter(|p| p.is_absolute())
                .map(|p| p.join(".local/share"))
        })
        .ok_or("cannot locate your local data directory; pass --data-dir DIR")?;
    Ok(root.join("strandcase/workspace"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unpacked_install_is_relocatable_and_explicit_paths_take_precedence() {
        let root = env::temp_dir().join(format!("strandcase-install-paths-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        struct Cleanup(PathBuf);
        impl Drop for Cleanup {
            fn drop(&mut self) {
                let _ = fs::remove_dir_all(&self.0);
            }
        }
        let _cleanup = Cleanup(root.clone());
        let prefix = root.join("installation with spaces/usr");
        let bundled = prefix.join("lib/strandcase/workspace");
        let search = root.join("custom-bin");
        fs::create_dir_all(bundled.join("site")).unwrap();
        fs::create_dir(&search).unwrap();
        for path in [
            bundled.join("foundry"),
            bundled.join("weed"),
            search.join("foundry"),
            search.join("mysqld"),
            search.join("node"),
        ] {
            fs::write(&path, "").unwrap();
            fs::set_permissions(path, fs::Permissions::from_mode(0o700)).unwrap();
        }
        let site = bundled.join("site/server.js");
        fs::write(&site, "").unwrap();
        let install =
            Installation::from_executable(&prefix.join("bin/strandcase"), search.as_os_str())
                .unwrap();
        assert_eq!(
            install.bundled_program("foundry", None).unwrap(),
            bundled.join("foundry")
        );
        assert_eq!(
            install
                .bundled_program("foundry", Some(Path::new("foundry")))
                .unwrap(),
            search.join("foundry")
        );
        assert!(
            install
                .bundled_program("foundry", Some(&root.join("missing")))
                .is_err()
        );
        assert_eq!(
            install.bundled_program("node", None).unwrap(),
            search.join("node")
        );
        assert_eq!(
            install
                .system_program("/uninstalled/sbin/mysqld", None)
                .unwrap(),
            search.join("mysqld")
        );
        assert!(install.has_package());
        // A stale weed file in an installation must never become the automatic service.
        assert!(install.path_program("weed", None).is_err());
        assert_eq!(install.site(None).unwrap(), site);
        let explicit = search.join("custom.js");
        fs::write(&explicit, "").unwrap();
        assert_eq!(install.site(Some(&explicit)).unwrap(), explicit);
        assert!(install.site(Some(&root)).is_err());
    }
}
