// SPDX-License-Identifier: Apache-2.0
//! Discover the owner-installed, pinned Linux amd64 ontology agent.
use super::{Options, default_data_dir, ontology};
use crate::Result;
use std::fs;
use std::io;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};

const ADDON: &str = "agents/ontology-agent/0.1.5-linux-amd64/ontology-agent";
const SYSTEM: &str = "/usr/lib/strandcase";

pub(super) fn installed(opts: &Options) -> Result<Option<PathBuf>> {
    if !use_installed(opts) {
        return Ok(None);
    }
    // An explicit --data-dir moves case data only. The optional executable
    // stays under the account's application-data directory across workspaces.
    let workspace = default_data_dir().ok();
    let user_root = workspace.as_deref().and_then(Path::parent);
    let system_uid = fs::metadata("/")?.uid();
    // SAFETY: geteuid takes no arguments and cannot fail.
    let uid = unsafe { libc::geteuid() };
    Ok(find(user_root, Path::new(SYSTEM), uid, system_uid)?)
}

fn use_installed(opts: &Options) -> bool {
    opts.ontology_agent.is_none()
        && opts.draft_model.is_none()
        && !opts.no_ontology_agent
        && opts
            .title_agent_port
            .is_none_or(|port| port.get() != ontology::PORT)
}

fn find(
    user_root: Option<&Path>,
    system_root: &Path,
    uid: u32,
    system_uid: u32,
) -> io::Result<Option<PathBuf>> {
    if let Some(root) = user_root
        && let Some(path) = checked(&root.join(ADDON), uid)?
    {
        return Ok(Some(path));
    }
    checked(&system_root.join(ADDON), system_uid)
}

fn unsafe_path(path: &Path) -> io::Error {
    io::Error::new(
        io::ErrorKind::PermissionDenied,
        format!(
            "unsafe installed ontology agent at {}; check ownership and permissions or pass --no-ontology-agent",
            path.display()
        ),
    )
}

fn checked(path: &Path, owner: u32) -> io::Result<Option<PathBuf>> {
    match fs::symlink_metadata(path) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(e),
        Ok(_) => {}
    }
    let system_uid = fs::metadata("/")?.uid();
    // Check directories from the root down, including the XDG root's parents.
    // A trusted, root-owned sticky directory such as /tmp can hold a private child.
    for dir in path
        .ancestors()
        .skip(1)
        .collect::<Vec<_>>()
        .into_iter()
        .rev()
    {
        let meta = fs::symlink_metadata(dir)?;
        let system = meta.uid() == system_uid || meta.uid() == 0;
        if !meta.is_dir()
            || (!system && meta.uid() != owner)
            || (meta.mode() & 0o022 != 0 && !(system && meta.mode() & 0o1000 != 0))
        {
            return Err(unsafe_path(dir));
        }
    }
    let file = fs::symlink_metadata(path)?;
    if !file.is_file()
        || file.uid() != owner
        || file.mode() & 0o6022 != 0
        || file.mode() & 0o111 == 0
    {
        return Err(unsafe_path(path));
    }
    Ok(Some(path.to_owned()))
}

#[cfg(test)]
mod tests {
    use super::*;
    use clap::Parser;
    use std::os::unix::fs::{PermissionsExt, symlink};

    #[test]
    fn explicit_modes_and_external_ontology_port_skip_discovery() {
        let options = |args: &[&str]| {
            Options::try_parse_from(["workspace"].into_iter().chain(args.iter().copied())).unwrap()
        };
        assert!(use_installed(&options(&[])));
        assert!(use_installed(&options(&["--title-agent-port", "50052"])));
        assert!(use_installed(&options(&["--ollama-model", "title-model"])));
        for args in [
            &["--ontology-agent", "custom"][..],
            &["--draft-model", "model"],
            &["--title-agent-port", "50051"],
            &["--no-ontology-agent"],
            &["--no-ontology-agent", "--ollama-model", "title-model"],
        ] {
            assert!(!use_installed(&options(args)));
        }
        for flag in ["--ontology-agent", "--draft-model"] {
            assert!(
                Options::try_parse_from(["workspace", "--no-ontology-agent", flag, "value"])
                    .is_err()
            );
        }
    }

    #[test]
    fn only_safe_pinned_user_and_system_entries_are_candidates() {
        let tmp = std::env::temp_dir().canonicalize().unwrap().join(format!(
            "strandcase-addon-resolution-{}",
            std::process::id()
        ));
        fs::create_dir(&tmp).unwrap();
        struct Cleanup(PathBuf);
        impl Drop for Cleanup {
            fn drop(&mut self) {
                let _ = fs::remove_dir_all(&self.0);
            }
        }
        let _cleanup = Cleanup(tmp.clone());
        let user = tmp.join("user");
        let system = tmp.join("system");
        let user_file = user.join(ADDON);
        let system_file = system.join(ADDON);
        let owner = fs::metadata(&tmp).unwrap().uid();
        let install = |path: &Path| {
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(path, b"fixture").unwrap();
            fs::set_permissions(path, fs::Permissions::from_mode(0o700)).unwrap();
        };
        // The test process owns both fixture installations. Treat it as the package owner
        // here; separately verify the actual root owner's ancestry on a per-user path.
        let locate = || find(Some(&user), &system, owner, owner);
        install(&tmp.join("PATH/ontology-agent"));
        install(&user.join("agents/ontology-agent/0.2/ontology-agent"));
        assert_eq!(locate().unwrap(), None);
        install(&system_file);
        assert_eq!(locate().unwrap(), Some(system_file.clone()));
        install(&user_file);
        assert_eq!(locate().unwrap(), Some(user_file.clone()));
        assert_eq!(checked(&user_file, owner).unwrap(), Some(user_file.clone()));
        let mode = |p: &Path, m| fs::set_permissions(p, fs::Permissions::from_mode(m)).unwrap();
        mode(&user_file, 0o755);
        assert!(locate().is_ok());
        mode(&user_file, 0o777);
        assert!(locate().is_err());
        mode(&user_file, 0o4755);
        assert!(locate().is_err());
        mode(&user_file, 0o600);
        assert!(locate().is_err());
        mode(&user_file, 0o700);
        let parent = user_file.parent().unwrap();
        mode(parent, 0o777);
        assert!(locate().is_err());
        mode(parent, 0o700);
        let switched = user.join("managed-release");
        fs::rename(parent, &switched).unwrap();
        symlink(&switched, parent).unwrap();
        assert!(locate().is_err());
        fs::remove_file(parent).unwrap();
        fs::rename(&switched, parent).unwrap();
        fs::remove_file(&user_file).unwrap();
        symlink(&system_file, &user_file).unwrap();
        assert!(locate().is_err());
        fs::remove_file(user_file).unwrap();
        assert_eq!(locate().unwrap(), Some(system_file));
    }
}
