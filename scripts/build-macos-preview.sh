#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail

usage() {
  echo "Usage: ./scripts/build-macos-preview.sh"
  echo "Build the Apple Silicon Strandcase.app and personal DMG in desktop/target/release/bundle."
  echo "Requires Xcode command line tools, CMake, native Node 24 with npm, Python 3.11+, Go and rustup."
}
fail() { echo "Strandcase: $*" >&2; exit 1; }

case "$#:${1:-}" in
  0:) ;;
  1:--help|1:-h) usage; exit 0 ;;
  *) usage >&2; exit 2 ;;
esac

[[ "$(uname -s)" == Darwin && "$(uname -m)" == arm64 ]] ||
  fail "Use a native Terminal on an Apple Silicon Mac. The workspace DMG targets arm64."
for tool in xcrun cmake node npm python3 go git rustup; do
  command -v "$tool" >/dev/null || fail "Missing $tool. See the Apple Silicon build prerequisites in README.md."
done
xcrun --find swiftc >/dev/null || fail "Install the Xcode command line tools with xcode-select --install."
python3 -c 'import platform, sys; sys.exit(sys.version_info < (3, 11) or platform.machine() != "arm64")' ||
  fail "Select a native arm64 Python 3.11 or newer on PATH."
node -e 'process.exit(Number(process.versions.node.split(".")[0]) !== 24 || process.arch !== "arm64" ? 1 : 0)' ||
  fail "Select native arm64 Node 24 on PATH."

unset CDPATH
cd "$(dirname "$0")/.."
root=$(pwd -P)
export CARGO_TARGET_DIR="$root/desktop/target"
mkdir -p "$CARGO_TARGET_DIR"
# Keep a second build in this checkout from replacing the UI, reports or base
# bundle during packaging. The OS releases this lock when its descriptor closes.
exec 9>"$CARGO_TARGET_DIR/.macos-preview.lock"
python3 -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)' ||
  fail "Another personal Mac build is using this checkout."

rust_pin=$(python3 -c 'import tomllib; print(tomllib.load(open("upstream/helix-db/rust-toolchain.toml","rb"))["toolchain"]["channel"])')
go_pin=$(awk '$1 == "go" { print "go" $2; exit }' upstream/foundry/backend/go.mod)
pnpm_spec=$(node -p 'require("./upstream/foundry/package.json").packageManager')
export RUSTUP_TOOLCHAIN="$rust_pin"
if ! rustup which rustc >/dev/null 2>&1; then
  rustup toolchain install "$rust_pin" --profile minimal
fi
rustc_path=$(rustup which rustc)
# The packaging and license tools launch "cargo", "rustc" and "go" themselves.
# Select the same toolchains even alongside Homebrew Rust or a newer system Go.
unset GOROOT
go_root=$(GOTOOLCHAIN="$go_pin" go env GOROOT) ||
  fail "Go could not select $go_pin. Install a current Go toolchain and retry."
export PATH="$(dirname "$rustc_path"):$go_root/bin:$PATH"
export GOTOOLCHAIN=local
[[ "$(go env GOVERSION)" == "$go_pin" && "$(go env GOHOSTARCH)" == arm64 ]] ||
  fail "Select native $go_pin on PATH."
rust_host=$(rustc --print host-tuple)
[[ "$rust_host" == aarch64-apple-darwin ]] || fail "Rust targets $rust_host. Select a native arm64 rustup installation."
export MACOSX_DEPLOYMENT_TARGET
MACOSX_DEPLOYMENT_TARGET=$(node -p 'require("./desktop/tauri.conf.json").bundle.macOS.minimumSystemVersion')
export NEXT_TELEMETRY_DISABLED=1
export npm_config_audit=false npm_config_fund=false

# Keep the pinned pnpm local to build tooling when it isn't already on PATH.
tools_dir="$CARGO_TARGET_DIR/macos-preview-tools"
if [[ "$(pnpm --version 2>/dev/null || true)" != "${pnpm_spec#pnpm@}" ]]; then
  export PATH="$tools_dir/node_modules/.bin:$PATH"
  if [[ "$(pnpm --version 2>/dev/null || true)" != "${pnpm_spec#pnpm@}" ]]; then
    npm install --prefix "$tools_dir" --no-save --no-package-lock --ignore-scripts "$pnpm_spec"
  fi
fi

echo "Building the viewer and native application..."
pnpm --dir upstream/foundry install --frozen-lockfile --ignore-scripts
node desktop/build-ui.mjs
cargo build --locked --release --manifest-path desktop/Cargo.toml

# Generate covered-source archives in a fresh directory on every build. This
# keeps older dependency versions out of a new app while preserving build caches.
work=$(mktemp -d "$CARGO_TARGET_DIR/macos-preview.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
python3 scripts/inventory.py --notices "$work/THIRD-PARTY-NOTICES.txt" \
  --covered-sources "$work/covered-sources" > "$work/license-inventory.json"
mv -f "$work/THIRD-PARTY-NOTICES.txt" "$root/THIRD-PARTY-NOTICES.txt"
mv -f "$work/license-inventory.json" "$root/license-inventory.json"
# Installed-package verification compares the app with this exact directory.
# Preserve a previous, differing set (or an unrelated file at its path).
covered="$CARGO_TARGET_DIR/covered-sources"
if [[ -e "$covered" || -L "$covered" ]]; then
  if [[ -L "$covered" || ! -d "$covered" ]] || ! diff -qr "$work/covered-sources" "$covered" >/dev/null; then
    previous=$(mktemp -d "$CARGO_TARGET_DIR/previous-macos-sources.XXXXXXXX")
    mv "$covered" "$previous/covered-sources"
    echo "Previous covered sources saved in $previous"
  fi
fi
if [[ ! -d "$covered" ]]; then
  mv "$work/covered-sources" "$covered"
fi
resources='{"bundle":{"resources":{"../license-inventory.json":"licenses/dependency-inventory.json","../THIRD-PARTY-NOTICES.txt":"licenses/THIRD-PARTY-NOTICES.txt","target/covered-sources/":"licenses/covered-sources/"}}}'
(
  cd desktop
  npm exec --yes --package=@tauri-apps/cli@2.12.6 -- tauri bundle \
    --ci --no-binary-patching --bundles app --config "$resources"
)

echo "Packaging the local Foundry workspace..."
bundle="$CARGO_TARGET_DIR/release/bundle"
app="$bundle/macos/Strandcase.app"
python3 scripts/packaging/prepare_macos_runtime.py --app "$app" \
  --work-dir "$work/workspace" --cache-dir "$CARGO_TARGET_DIR/macos-preview-inputs"
python3 scripts/packaging/build_macos_dmg.py "$app" "$bundle/dmg"
