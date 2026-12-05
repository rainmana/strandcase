# SPDX-License-Identifier: Apache-2.0
import gzip
import hashlib
import io
import json
from pathlib import Path
import stat
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import build_apple_vm_guest as guest


class GuestAssetsTests(unittest.TestCase):
    def test_packed_cpio_is_a_deterministic_linux_root(self):
        with tempfile.TemporaryDirectory() as location:
            first, second = Path(location) / "first", Path(location) / "second"
            files = {"init": (guest.EXECUTABLE, b"guest-init"), "lib/multi/ld": (guest.EXECUTABLE, b"loader"),
                     "lib/interpreter": (stat.S_IFLNK | 0o777, b"multi/ld")}
            guest.write_ramdisk(first, files)
            guest.write_ramdisk(second, dict(reversed(files.items())))
            self.assertEqual(first.read_bytes(), second.read_bytes())
            stream = io.BytesIO(gzip.decompress(first.read_bytes()))
            entries = {}
            while True:
                self.assertEqual(stream.read(6), b"070701")
                fields = [int(stream.read(8), 16) for _ in range(13)]
                _, mode, uid, gid, _, mtime, size, _, _, major, minor, name_size, _ = fields
                name = stream.read(name_size).removesuffix(b"\0").decode()
                stream.read(-stream.tell() % 4)
                body = stream.read(size)
                stream.read(-stream.tell() % 4)
                self.assertEqual((uid, gid, mtime), (0, 0, 0))
                if name == "TRAILER!!!":
                    break
                if (parent := Path(name).parent.as_posix()) != ".":
                    self.assertIn(parent, entries)
                entries[name] = (mode, major, minor, body)
            self.assertEqual(entries["dev/console"], (stat.S_IFCHR | 0o600, 5, 1, b""))
            self.assertEqual(entries["init"], (guest.EXECUTABLE, 0, 0, b"guest-init"))
            self.assertEqual(entries["lib/interpreter"], (stat.S_IFLNK | 0o777, 0, 0, b"multi/ld"))

    def test_checked_tar_members_reject_missing_or_linked_payloads(self):
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w:xz") as output:
            link = tarfile.TarInfo("./usr/lib/member")
            link.type = tarfile.SYMTYPE
            link.linkname = "/elsewhere"
            output.addfile(link)
        for name in ("usr/lib/member", "usr/lib/missing"):
            archive.seek(0)
            with self.assertRaises(ValueError):
                guest.tar_members(archive, [name])

    def test_packaged_init_requires_the_approved_arm64_executable(self):
        with tempfile.TemporaryDirectory() as temp:
            location = Path(temp)
            license_dir = location / "init-licenses"
            license_dir.mkdir()
            for name in ("Go-LICENSE", "Go-PATENTS", "Strandcase-LICENSE"):
                (license_dir / name).write_text("license fixture")
            copies = location / "licenses"
            copies.mkdir()
            binary = location / "strandcase-guest-init"
            elf = bytearray(64)
            elf[:7] = b"\x7fELF\x02\x01\x01"
            elf[16:20] = b"\x02\x00\xb7\x00"
            binary.write_bytes(elf)
            manifest = location / "init-provenance.json"
            manifest.write_text(json.dumps({"sha256": hashlib.sha256(elf).hexdigest(), "go_version": "go1.26.3"}))
            files = {}
            self.assertEqual(guest.packaged_init(location, files, copies), "go1.26.3")
            self.assertEqual(files["init"], (guest.EXECUTABLE, bytes(elf)))
            self.assertEqual(set(p.name for p in copies.iterdir()), set(p.name for p in license_dir.iterdir()))
            binary.write_bytes(elf + b"changed")
            with self.assertRaisesRegex(ValueError, "Invalid packaged"):
                guest.packaged_init(location, {}, copies)
            elf[18:20] = b"\x3e\x00"  # x86-64
            binary.write_bytes(elf)
            manifest.write_text(json.dumps({"sha256": hashlib.sha256(elf).hexdigest(), "go_version": "go1.26.3"}))
            with self.assertRaisesRegex(ValueError, "Invalid packaged"):
                guest.packaged_init(location, {}, copies)

    def test_nonempty_asset_directory_is_preserved_before_any_download(self):
        with tempfile.TemporaryDirectory() as temp:
            keep = Path(temp) / "existing"
            keep.write_bytes(b"installed data")
            with patch.object(guest, "download_deb", side_effect=AssertionError), self.assertRaises(ValueError):
                guest.build(Path(temp))
            self.assertEqual(keep.read_bytes(), b"installed data")


if __name__ == "__main__":
    unittest.main()
