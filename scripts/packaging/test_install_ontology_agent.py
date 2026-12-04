# SPDX-License-Identifier: Apache-2.0
import hashlib
import io
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import install_ontology_agent as agent


class InstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.dest = self.base / "agent"
        self.body = b"fixture"
        self.digest = hashlib.sha256(self.body).hexdigest()
        files = {"ontology-agent": ("usr/local/bin/ontology-agent", len(self.body), self.digest)}
        self.enterContext(patch.dict(agent.FILES, files, clear=True))

    def write_release(self, directory):
        executable = directory / "ontology-agent"
        executable.write_bytes(self.body)
        executable.chmod(0o700)
        (directory / "SOURCE.json").write_bytes(agent.source_metadata())
        (directory / "SOURCE.json").chmod(0o600)

    def test_repeat_is_offline_and_detects_edits(self):
        with patch.object(agent, "download", side_effect=self.write_release) as fetch:
            agent.install(self.dest)
            original = (self.dest / "ontology-agent").stat()
            agent.install(self.dest)
            self.assertEqual((self.dest / "ontology-agent").stat().st_ino, original.st_ino)
            (self.dest / "ontology-agent").write_bytes(b"different")
            with self.assertRaisesRegex(ValueError, "differs"):
                agent.install(self.dest)
            fetch.assert_called_once()

    def test_failed_download_preserves_destination(self):
        def interrupted(directory):
            (directory / "ontology-agent").write_bytes(b"partial")
            raise OSError("interrupted")

        with patch.object(agent, "download", side_effect=interrupted):
            with self.assertRaisesRegex(OSError, "interrupted"):
                agent.install(self.dest)
        self.assertEqual(list(self.base.iterdir()), [])

    def test_publish_does_not_replace_empty_or_changed_directories(self):
        staged = self.base / "new"
        staged.mkdir(mode=0o700)
        self.write_release(staged)
        self.dest.mkdir(mode=0o700)
        with self.assertRaisesRegex(ValueError, "Unexpected or missing"):
            agent.publish(staged, self.dest)
        self.assertEqual(list(self.dest.iterdir()), [])
        self.write_release(self.dest)
        original = self.dest.stat().st_ino
        agent.publish(staged, self.dest)
        self.assertEqual(self.dest.stat().st_ino, original)
        self.assertTrue(staged.is_dir())

    def test_symlinks_and_shared_writable_parents_rejected_pre_network(self):
        self.dest.symlink_to(self.base, target_is_directory=True)
        with patch.object(agent, "download") as fetch:
            for path in (self.dest, self.dest / "release"):
                with self.assertRaisesRegex(ValueError, "trusted directory"):
                    agent.install(path)
            shared = self.base / "shared"
            shared.mkdir()
            shared.chmod(0o777)
            with self.assertRaisesRegex(ValueError, "can write"):
                agent.install(shared / "release")
            fetch.assert_not_called()

    def test_extract_checks_digest_and_file_type(self):
        member_name = agent.FILES["ontology-agent"][0]
        for content, symlink in ((b"fixture", True), (b"forged!", False)):
            archive = io.BytesIO()
            with tarfile.open(fileobj=archive, mode="w:gz") as files:
                member = tarfile.TarInfo(member_name)
                if symlink:
                    member.type = tarfile.SYMTYPE
                    member.linkname = "/bin/sh"
                else:
                    member.size = len(content)
                files.addfile(member, io.BytesIO(content))
            with self.assertRaises(ValueError):
                agent.unpack_layer(archive, ("ontology-agent",), self.base)
            self.assertFalse((self.base / "ontology-agent").is_symlink())

    def test_default_data_path(self):
        with patch.dict(os.environ, {"XDG_DATA_HOME": str(self.base)}):
            self.assertEqual(agent.default_directory(), self.base / "strandcase/agents/ontology-agent/0.1.5-linux-amd64")
        with patch.dict(os.environ, {"XDG_DATA_HOME": "relative", "HOME": str(self.base)}):
            self.assertTrue(agent.default_directory().is_relative_to(self.base / ".local/share"))


if __name__ == "__main__":
    unittest.main()
