"""Check the pnpm layouts produced by Next's standalone trace on Windows."""
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from site_stage import flatten_windows_packages, linked


def directory_link(path, target):
    if os.name == "nt":
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(path), str(target)],
                       check=True, stdout=subprocess.DEVNULL)
    else:
        path.symlink_to(target, target_is_directory=True)


class StandalonePackageTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.standalone = base / "standalone"
        self.source = base / "source/node_modules"
        self.site = base / "site"
        rel = Path(".pnpm/@next+env@1/node_modules/@next/env")
        self.traced = self.standalone / "node_modules" / rel
        self.original = self.source / rel
        for package in (self.traced, self.original):
            package.mkdir(parents=True)
            (package / "index.js").write_bytes(b"traced")
        (self.original / "extra.js").write_bytes(b"not in the trace")
        parent = self.standalone / "node_modules/.pnpm/next@1/node_modules"
        (parent / "next").mkdir(parents=True)
        self.alias = parent / "@next/env"
        self.alias.parent.mkdir()

    def flatten(self):
        return flatten_windows_packages(self.standalone, self.site, self.source)

    def test_build_checkout_junction_only_ships_the_traced_files(self):
        directory_link(self.alias, self.original)
        self.flatten()
        installed = self.site / "node_modules/@next/env"
        self.assertFalse(linked(installed))
        self.assertEqual([p.name for p in installed.iterdir()], ["index.js"])
        self.assertEqual((installed / "index.js").read_bytes(), b"traced")

    def test_rejects_another_peer_and_a_changed_traced_file(self):
        other = self.source / ".pnpm/@next+env@2/node_modules/@next/env"
        other.mkdir(parents=True)
        directory_link(self.alias, other)
        with self.assertRaisesRegex(ValueError, "Unexpected package target"):
            self.flatten()
        if os.name == "nt":
            self.alias.rmdir()
        else:
            self.alias.unlink()
        directory_link(self.alias, self.original)
        (self.traced / "index.js").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "differs from its locked package"):
            self.flatten()


if __name__ == "__main__":
    unittest.main()
