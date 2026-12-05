//! Resolve installed sidecars relative to the executable and system tools on PATH.

use crate::Result;
use std::env;
use std::ffi::OsStr;
#[cfg(unix)]
use std::fs;
#[cfg(unix)]
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};

#[cfg(target_os = "macos")]
const HOMEBREW_MYSQL: &str = "/opt/homebrew/opt/mysql@8.4";

#[cfg(target_os = "macos")]
#[derive(Debug)]
pub(super) struct MissingMysql;

#[cfg(target_os = "macos")]
impl std::fmt::Display for MissingMysql {
    fn fmt(&self, fmt: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        fmt.write_str(
            "MySQL 8.4 is required. Run brew install mysql@8.4, or specify --mysqld and --mysql.",
        )
    }
}

#[cfg(target_os = "macos")]
impl std::error::Error for MissingMysql {}

#[cfg(target_os = "macos")]
pub(super) fn homebrew_basedir(mysqld: &Path) -> Option<PathBuf> {
    let keg = Path::new(HOMEBREW_MYSQL).canonicalize().ok()?;
    (keg.join("bin/mysqld").canonicalize().ok()? == mysqld).then_some(keg)
}

pub(super) struct Installation {
    helpers: PathBuf,
    resources: PathBuf,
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
        #[cfg(unix)]
        let prefix = executable
            .parent()
            .and_then(Path::parent)
            .ok_or("cannot locate the Strandcase installation prefix")?;
        #[cfg(unix)]
        let resources = prefix.join("lib/strandcase/workspace");
        #[cfg(windows)]
        let resources = executable
            .parent()
            .ok_or("missing installation directory")?
            .join("workspace");
        let helpers = resources.clone();
        #[cfg(target_os = "macos")]
        let (helpers, resources) = if executable.parent() == Some(prefix.join("MacOS").as_path())
            && prefix.file_name() == Some(OsStr::new("Contents"))
        {
            (prefix.join("Helpers"), prefix.join("Resources/workspace"))
        } else {
            (helpers, resources)
        };
        Ok(Self {
            helpers,
            resources,
            search: env::split_paths(search)
                .filter(|p| !cfg!(windows) || p.is_absolute())
                .collect(),
        })
    }

    pub(super) fn bundled_program(&self, name: &str, explicit: Option<&Path>) -> Result<PathBuf> {
        self.program(
            name,
            explicit,
            Some(self.helpers.join(executable_name(Path::new(name)))),
        )
    }

    pub(super) fn path_program(&self, name: &str, explicit: Option<&Path>) -> Result<PathBuf> {
        self.program(name, explicit, None)
    }

    pub(super) fn has_package(&self) -> bool {
        self.helpers
            .join(executable_name(Path::new("foundry")))
            .is_file()
    }

    #[cfg(all(target_os = "macos", feature = "desktop"))]
    pub(super) fn is_foundry_app(&self) -> bool {
        self.helpers.file_name() == Some(OsStr::new("Helpers")) && self.has_package()
    }

    #[cfg(all(windows, feature = "desktop"))]
    pub(super) fn is_foundry_app(&self) -> bool {
        self.has_package()
    }

    pub(super) fn mysql(
        &self,
        name: &str,
        explicit: Option<&Path>,
        _basedir: Option<&Path>,
    ) -> Result<PathBuf> {
        #[cfg(windows)]
        {
            if let Some(path) = explicit {
                return self.path_program(name, Some(path));
            }
            if let Some(dir) = _basedir {
                return self.path_program(name, Some(&dir.join("bin").join(format!("{name}.exe"))));
            }
            super::windows_mysql::installed(name)
        }
        #[cfg(target_os = "macos")]
        {
            if explicit.is_some() {
                return self.path_program(name, explicit);
            }
            let installed = Path::new(HOMEBREW_MYSQL).join("bin").join(name);
            self.path_program(name, Some(&installed))
                .map_err(|_| MissingMysql.into())
        }
        #[cfg(target_os = "linux")]
        {
            let default = if name == "mysqld" {
                "/usr/sbin/mysqld"
            } else {
                "/usr/bin/mysql"
            };
            self.system_program(default, explicit)
        }
    }

    #[cfg(any(target_os = "linux", all(unix, test)))]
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
        let input = executable_name(explicit.unwrap_or_else(|| Path::new(name)));
        let mut candidates = Vec::new();
        if explicit.is_none() {
            candidates.extend(preferred);
        }
        // A bare explicit name uses PATH. An explicit path (including ./name)
        // is authoritative, even when it is missing.
        if input.file_name() == Some(input.as_os_str()) {
            candidates.extend(self.search.iter().map(|dir| dir.join(&input)));
        } else {
            candidates.push(input.to_owned());
        }
        for path in candidates {
            if is_program(&path) {
                return Ok(path.canonicalize()?);
            }
        }
        Err(format!("missing executable: {}", input.display()).into())
    }

    #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
    pub(super) fn bundled_vm_assets(&self) -> Option<PathBuf> {
        let resources = self.resources.parent()?;
        (self.helpers.file_name()? == "Helpers").then(|| resources.join("strandcase-vm"))
    }

    pub(super) fn site(&self, explicit: Option<&Path>) -> Result<PathBuf> {
        let bundled = self.resources.join("site/server.js");
        let entry = explicit.unwrap_or(&bundled);
        if !entry.is_file() {
            return Err(format!("missing Foundry site at {}; install the full workspace package or pass --site PATH", entry.display()).into());
        }
        Ok(entry.canonicalize()?)
    }
}

fn executable_name(path: &Path) -> PathBuf {
    #[cfg(windows)]
    if path.extension().is_none() {
        return path.with_extension("exe");
    }
    path.to_owned()
}

fn is_program(path: &Path) -> bool {
    #[cfg(windows)]
    return path
        .extension()
        .is_some_and(|e| e.eq_ignore_ascii_case("exe"))
        && path.is_file();
    #[cfg(unix)]
    return fs::metadata(path).is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0);
}

pub(super) fn default_data_dir() -> Result<PathBuf> {
    if let Some(root) = env::var_os("XDG_DATA_HOME")
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
    {
        return Ok(root.join("strandcase/workspace"));
    }
    #[cfg(windows)]
    return env::var_os("LOCALAPPDATA")
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .map(|p| p.join("Strandcase").join("workspace"))
        .ok_or_else(|| "cannot locate local application data; pass --data-dir DIR".into());
    #[cfg(unix)]
    let home = env::home_dir()
        .filter(|p| p.is_absolute())
        .ok_or("cannot locate your local data directory; pass --data-dir DIR")?;
    #[cfg(target_os = "macos")]
    return Ok(home.join("Library/Application Support/Strandcase/workspace"));
    #[cfg(target_os = "linux")]
    return Ok(home.join(".local/share/strandcase/workspace"));
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;

    #[cfg(target_os = "macos")]
    #[test]
    fn relocated_app_separates_signed_helpers_and_site_resources() {
        let contents = Path::new("/Volumes/Disk With Spaces/Strandcase.app/Contents");
        let install =
            Installation::from_executable(&contents.join("MacOS/strandcase"), OsStr::new(""))
                .unwrap();
        assert_eq!(install.helpers, contents.join("Helpers"));
        assert_eq!(install.resources, contents.join("Resources/workspace"));
    }

    #[test]
    fn unpacked_install_is_relocatable_and_explicit_paths_take_precedence() {
        let root = env::temp_dir()
            .canonicalize()
            .unwrap()
            .join(format!("strandcase-install-paths-{}", std::process::id()));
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
