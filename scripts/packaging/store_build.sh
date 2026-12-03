#!/usr/bin/env bash
# Build the community S3 gateway and its redistribution materials for a native workspace.
set -euo pipefail

if [[ $# -lt 2 || $# -gt 3 ]]; then
  echo "Usage: $0 SOURCE_CHECKOUT STAGED_PACKAGE_ROOT [linux-amd64|darwin-arm64]" >&2
  exit 2
fi
scripts=$(cd -- "$(dirname -- "$0")" && pwd -P)
source_dir=$(python3 -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).resolve())' "$1")
mkdir -p -- "$2"
stage=$(cd -- "$2" && pwd -P)
case "${3:-linux-amd64}" in
  linux-amd64) export GOOS=linux GOARCH=amd64 GOAMD64=v1 ;;
  darwin-arm64) export GOOS=darwin GOARCH=arm64 GOARM64=v8.0 ;;
  *) echo "Unsupported workspace target: $3" >&2; exit 2 ;;
esac
tag=v1.11.0
revision=e42ae7ab8107201e64e52ee024824e8cab3683b3
repository=https://github.com/versity/versitygw.git
runtime="$stage/usr/lib/strandcase/workspace"
docs="$stage/usr/share/doc/strandcase/versitygw"

if [[ ! -e "$source_dir" ]]; then
  git clone --quiet --depth 1 --branch "$tag" "$repository" "$source_dir"
fi
cd -- "$source_dir"
if [[ $(git rev-parse --show-toplevel) != "$source_dir" ||
      $(git rev-parse HEAD) != "$revision" ||
      $(git rev-parse --verify "$tag^{commit}") != "$revision" ||
      -n $(git status --porcelain --ignored --untracked-files=all) ]]; then
  echo "Expected a clean VersityGW $tag checkout at $revision" >&2
  exit 1
fi

export GOENV=off GOWORK=off GOTOOLCHAIN=local CGO_ENABLED=0
export GOFLAGS= GOEXPERIMENT=
if [[ $(go env GOVERSION) != go1.26.3 ]]; then
  echo "Use the Foundry build toolchain, Go 1.26.3, to build the workspace gateway" >&2
  exit 1
fi
mkdir -p -- "$runtime" "$(dirname -- "$docs")"
if [[ -e "$docs" || -e "$runtime/versitygw" ]]; then
  echo "Use a fresh staging destination for the VersityGW component" >&2
  exit 1
fi
work=$(mktemp -d "$stage/.versitygw.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
go build -mod=readonly -buildvcs=true -trimpath \
  -ldflags "-s -w -X=main.Build=$revision -X=main.Version=${tag#v}" \
  -o "$work/versitygw" ./cmd/versitygw
if [[ $GOOS == darwin && $(uname -s) == Darwin ]]; then
  /usr/bin/codesign --force --sign - --timestamp=none --identifier io.github.rainmana.strandcase.versitygw "$work/versitygw"
fi
mkdir -p -- "$work/docs"
python3 "$scripts/foundry_licenses.py" --module-dir "$source_dir" --entry ./cmd/versitygw \
  --binary "$work/versitygw" --output "$work/docs/go"
install -m 0644 LICENSE NOTICE "$work/docs/"
install -m 0644 webui/web/assets/LICENSES.txt "$work/docs/WEB-ASSET-LICENSES.txt"
install -m 0644 "$scripts/store_asset_notices.txt" "$work/docs/ADDITIONAL-NOTICES.txt"
printf 'VersityGW %s\nSource: https://github.com/versity/versitygw/tree/%s\nTarget: %s/%s, CGO_ENABLED=0\n' \
  "$tag" "$revision" "$GOOS" "$GOARCH" > "$work/docs/SOURCE.txt"
mv -- "$work/docs" "$docs"
mv -- "$work/versitygw" "$runtime/versitygw"
