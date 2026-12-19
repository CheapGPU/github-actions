import hashlib
import importlib.util
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location("install_coverage", Path(__file__).parents[1] /
                                              "actions/setup-rust-coverage/install.py")
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


class CoverageToolTests(unittest.TestCase):
    def test_archive_verification_precedes_extraction_and_ignores_other_members(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "tool.tar.gz"
            with tarfile.open(archive, "w:gz") as package:
                for name in ["cargo-llvm-cov", "../escape"]:
                    data = b"reviewed binary"
                    entry = tarfile.TarInfo(name)
                    entry.size = len(data)
                    package.addfile(entry, io.BytesIO(data))
            with self.assertRaisesRegex(ValueError, "checksum"):
                setup.unpack(archive, root / "bin")
            self.assertFalse((root / "bin").exists())
            with patch.object(setup, "SHA256", hashlib.sha256(archive.read_bytes()).hexdigest()):
                setup.unpack(archive, root / "bin")
                (root / "bin/cargo-llvm-cov").write_bytes(b"corrupted cached executable")
                setup.unpack(archive, root / "bin")
            self.assertEqual((root / "bin/cargo-llvm-cov").read_bytes(), b"reviewed binary")
            self.assertFalse((root.parent / "escape").exists())
