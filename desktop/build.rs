use std::{env, path::PathBuf, process::Command};

fn xcrun(tool: &str, arguments: &[&std::ffi::OsStr]) {
    let status = Command::new("xcrun")
        .args(["--sdk", "macosx", tool])
        .args(arguments)
        .status()
        .expect("could not run xcrun from the macOS developer tools");
    assert!(status.success(), "xcrun {tool} failed with {status}");
}

fn build_apple_vm() {
    use std::ffi::OsStr;

    println!("cargo:rerun-if-changed=macos/vz_agent.m");
    println!("cargo:rerun-if-changed=macos/vz_agent.h");
    let output = PathBuf::from(env::var_os("OUT_DIR").expect("Cargo build output directory"));
    let object = output.join("vz_agent.o");
    let archive = output.join("libstrandcase_vz.a");
    let mut arguments: Vec<&OsStr> = [
        "-target",
        "arm64-apple-macos13.5",
        "-fobjc-arc",
        "-fblocks",
        "-Wall",
        "-Wextra",
        "-c",
        "macos/vz_agent.m",
        "-o",
    ]
    .iter()
    .map(OsStr::new)
    .collect();
    arguments.push(object.as_os_str());
    xcrun("clang", &arguments);
    xcrun(
        "ar",
        &[OsStr::new("rcs"), archive.as_os_str(), object.as_os_str()],
    );
    println!("cargo:rustc-link-search=native={}", output.display());
    println!("cargo:rustc-link-lib=static=strandcase_vz");
    println!("cargo:rustc-link-lib=framework=Virtualization");
    println!("cargo:rustc-link-lib=framework=Foundation");
    println!("cargo:rustc-link-lib=dylib=objc");
}

fn main() {
    if env::var("TARGET").as_deref() == Ok("aarch64-apple-darwin")
        && env::var_os("CARGO_FEATURE_DATABASE").is_some()
    {
        build_apple_vm();
    }
    #[cfg(feature = "desktop")]
    tauri_build::build();
}
