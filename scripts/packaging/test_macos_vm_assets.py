"""Exercise guest-free and opt-in Mac packaging without booting a virtual machine."""

import gzip
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from prepare_macos_runtime import (INSTALLER, VM, install_agent_installer, install_vm_assets,
                                  recipe_hashes, verify_agent_installer, vm_inventory)


class MacGuestPackaging(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.assets = self.root / "assets"
        (self.assets / "licenses" / "kernel").mkdir(parents=True)
        (self.assets / "licenses" / "kernel" / "copyright").write_text("Test notice\n")
        # Identifiable synthetic headers. These fixtures exercise packaging only.
        (self.assets / "Image").write_bytes(bytes(56) + b"ARM\x64" + bytes(4))
        (self.assets / "initramfs.cpio.gz").write_bytes(gzip.compress(b"070701test fixture", mtime=0))
        sums = {name: hashlib.sha256((self.assets / name).read_bytes()).hexdigest()
                for name in ("Image", "initramfs.cpio.gz")}
        (self.assets / "provenance.json").write_text(json.dumps({"sha256": sums}))
        self.target = self.root / "Resources" / "strandcase-vm"
        self.target.parent.mkdir()

    def test_only_selected_images_metadata_and_notices_are_installed(self):
        (self.assets / "build.log").write_text("build input outside the payload")
        expected = install_vm_assets(self.assets, self.target)
        self.assertEqual(set(expected), {"Image", "initramfs.cpio.gz", "provenance.json", "licenses/kernel/copyright"})
        self.assertEqual(expected, vm_inventory(self.target))
        self.assertFalse((self.target / "build.log").exists())
        (self.target / "Image").write_bytes((self.target / "Image").read_bytes() + b"altered")
        with self.assertRaisesRegex(ValueError, "hashes"):
            vm_inventory(self.target)

    def test_partial_release_does_not_replace_existing_guest(self):
        expected = install_vm_assets(self.assets, self.target)
        (self.assets / "initramfs.cpio.gz").unlink()
        with self.assertRaisesRegex(ValueError, "regular guest asset"):
            install_vm_assets(self.assets, self.target)
        self.assertEqual(expected, vm_inventory(self.target))

    def test_rejects_external_notice_links(self):
        link = self.assets / "licenses" / "external"
        link.symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "links"):
            install_vm_assets(self.assets, self.target)
        self.assertFalse(self.target.exists())

    def test_compiled_recipe_help_preserves_sealed_resources_without_go(self):
        recipe = self.root / INSTALLER.name
        install_agent_installer(recipe)
        verify_agent_installer(recipe)
        before = recipe_hashes(recipe)
        self.assertFalse({"Image", "initramfs.cpio.gz", "ontology-agent", "extract", "ingest-mapped"}
                         & {Path(name).name for name in before})
        env = {**os.environ, "PATH": ""}
        env.pop("PYTHONDONTWRITEBYTECODE", None)
        env.pop("PYTHONPYCACHEPREFIX", None)
        subprocess.run([sys.executable, recipe / "build_apple_vm_guest.py", "--help"],
                       cwd=self.root, env=env, check=True, stdout=subprocess.DEVNULL)
        self.assertEqual(before, recipe_hashes(recipe))
        (recipe / "strandcase-guest-init").write_bytes(b"wrong image")
        with self.assertRaisesRegex(ValueError, "resources differ"):
            verify_agent_installer(recipe)

    @unittest.skipUnless(sys.platform == "darwin" and os.getenv("STRANDCASE_TEST_APP"),
                         "set STRANDCASE_TEST_APP on macOS to exercise the signed package")
    def test_signed_optional_application(self):
        stock = Path(os.environ["STRANDCASE_TEST_APP"]).resolve(strict=True)
        self.assertFalse(os.path.lexists(stock / "Contents" / VM), "Default application includes a guest")
        # Run the same command available to the owner in a clean directory.
        # The Mac job only uploads the original guest-free installer.
        recipe = stock / "Contents" / INSTALLER
        before = recipe_hashes(recipe)
        assets = self.root / "personal-assets"
        env = {**os.environ, "PATH": ""}
        env.pop("PYTHONDONTWRITEBYTECODE", None)
        env.pop("PYTHONPYCACHEPREFIX", None)
        subprocess.run([sys.executable, recipe / "build_apple_vm_guest.py", "--output", assets],
                       cwd=self.root, env=env, check=True)
        self.assertEqual(before, recipe_hashes(recipe))
        subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", stock], check=True)
        personal = self.root / stock.name
        subprocess.run(["/usr/bin/ditto", stock, personal], check=True)
        packager = [sys.executable, Path(__file__).with_name("prepare_macos_runtime.py"), "--app", personal]
        subprocess.run([*packager, "--vm-assets", assets], check=True)
        subprocess.run([*packager, "--verify", "--vm-assets", assets], check=True)
        self.assertEqual(vm_inventory(assets), vm_inventory(personal / "Contents" / VM))


if __name__ == "__main__":
    unittest.main()
