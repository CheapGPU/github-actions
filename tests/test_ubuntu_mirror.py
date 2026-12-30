"""Keep the runner's archive trust and third-party repositories during mirror selection."""

import runpy
import tempfile
import unittest
from pathlib import Path

mirror = runpy.run_path(str(Path(__file__).parents[1] / "actions/setup-ubuntu-mirror/configure.py"))


class UbuntuMirrorTests(unittest.TestCase):
    def test_repeated_selection_preserves_non_archive_uris_and_options(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            parts = root / "sources.list.d"
            parts.mkdir()
            classic = root / "sources.list"
            classic.write_text(
                "deb [arch=amd64] http://security.ubuntu.com/ubuntu suite-security main\n"
            )
            ubuntu = parts / "ubuntu.sources"
            fields = "\nSuites: resolute resolute-updates\nSigned-By: /ubuntu-keyring\n"
            third_party = "https://example.org/pool/http://archive.ubuntu.com/ubuntu"
            ubuntu.write_text(
                "Types: deb\nURIs: http://us.archive.ubuntu.com/ubuntu/\n " + third_party + fields
            )
            hosted = parts / "runner.list"
            hosted.write_text("deb mirror+file:/etc/apt/apt-mirrors.txt resolute main\n")
            for _ in range(2):
                mirror["configure"](root)
                azure = mirror["AZURE"]
                self.assertEqual(
                    classic.read_text(), f"deb [arch=amd64] {azure} suite-security main\n"
                )
                self.assertEqual(
                    ubuntu.read_text(), f"Types: deb\nURIs: {azure}\n {third_party}" + fields
                )
                self.assertEqual(hosted.read_text(), f"deb {azure} resolute main\n")
