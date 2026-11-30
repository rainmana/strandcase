#!/usr/bin/env bash
# Extract CI fixtures alongside the runner's packaged Strandcase. Nothing here is bundled.
set -euo pipefail

stage="${RUNNER_TEMP:?}/workspace-sidecars"
mkdir -p "$stage"
cd "$stage"

# Ubuntu noble-updates Packages SHA256 (amd64, mysql-8.0), and the digest on
# https://github.com/seaweedfs/seaweedfs/releases/expanded_assets/4.47.
mysql_version=8.0.46-0ubuntu0.24.04.5
download() {
  curl --fail --location --silent --show-error --retry 3 "$1" -o "$2"
}
for package in server client; do
  archive_path="pool/main/m/mysql-8.0/mysql-${package}-core-8.0_${mysql_version}_amd64.deb"
  # Ordinary mirrors eventually drop superseded Ubuntu package revisions.
  download "https://archive.ubuntu.com/ubuntu/$archive_path" "$package.deb" ||
    download "https://snapshot.ubuntu.com/ubuntu/20261129T120000Z/$archive_path" "$package.deb"
done
download https://github.com/seaweedfs/seaweedfs/releases/download/4.47/linux_amd64.tar.gz weed.tar.gz
sha256sum --check <<'CHECKSUMS'
dcdaa64514e05f6c1f4e19767d094392c37495f2917d7c3384f21fd90ff7e8dd  server.deb
2169302de2db7d832bad5428d34492af558b806b8d91ffbc4536da62ab714743  client.deb
31fb804858885f9e7f18b6d3b1da09e824baac3e6a55b5a62c3c4c77e6ed6d7d  weed.tar.gz
CHECKSUMS

# Leave the runner's installed MySQL, system service and AppArmor policy alone.
dpkg-deb --extract server.deb mysql
dpkg-deb --extract client.deb mysql
tar --extract --gzip --file weed.tar.gz weed
