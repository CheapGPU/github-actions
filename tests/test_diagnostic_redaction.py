import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REDACTOR = ROOT / "actions/setup-diagnostic-redaction/diagnostic_redaction.py"
REPORT = ROOT / "actions/capture-vm-console/report.js"


class DiagnosticRedactionTests(unittest.TestCase):
    def test_mixed_text_and_json_preserve_checkpoints_after_redaction(self):
        result = subprocess.run(
            [REDACTOR, "--text", "-"],
            input=(
                "LINUX_BOOTED authorization: Bearer synthetic-auth\n"
                '{"event":"CUDA_STARTED","password":"synthetic-password",'
                '"output":"value synthetic-token"}\n'
            ),
            text=True,
            capture_output=True,
            check=True,
            env={**os.environ, "EXAMPLE_TOKEN": "synthetic-token"},
        )
        line, record = result.stdout.splitlines()
        self.assertEqual(line, "LINUX_BOOTED authorization: Bearer [REDACTED]")
        self.assertEqual(
            json.loads(record),
            {
                "event": "CUDA_STARTED",
                "password": "[REDACTED]",
                "output": "value [REDACTED]",
            },
        )

    def test_qemu_secret_data_is_masked_in_ci_text_and_jsonl(self):
        inline = {
            "qom-type": "secret",
            "id": "disk-key",
            "format": "base64",
            "data": "c3ludGhldGljLWtleQ==",
            "keyid": "master",
            "iv": "c3ludGhldGljLWl2",
        }
        escaped = {"data": 'synthetic-{inline}"\\key', "id": "other-key", "qom-type": "secret"}
        file_ref = {"qom-type": "secret", "id": "master", "file": "/tmp/synthetic-key-file"}
        ordinary = {"qom-type": "other", "data": "ordinary-diagnostic-data"}
        error = "Guest agent is not connected"
        stderr = "\n".join(
            [
                error,
                f"-object '{json.dumps(inline)}'",
                f"-object {json.dumps(escaped)}",
                f"-object '{json.dumps(file_ref)}'",
                f"-object '{json.dumps(ordinary)}'",
            ]
        )
        event = {
            "event": "qemu_launch_failure",
            "status": 1,
            "stderr": stderr,
            "objects": [inline, escaped, file_ref, ordinary],
        }
        for args in ([], ["--text", "-"]):
            with self.subTest(args=args):
                result = subprocess.run(
                    [REDACTOR, *args],
                    input=json.dumps(event) + "\n",
                    text=True,
                    capture_output=True,
                    check=True,
                )
                published = json.loads(result.stdout)
                masked = [
                    {**inline, "data": "[REDACTED]"},
                    {**escaped, "data": "[REDACTED]"},
                    file_ref,
                    ordinary,
                ]
                self.assertEqual(published["event"], event["event"])
                self.assertEqual(published["status"], 1)
                self.assertEqual(published["objects"], masked)
                first, *arguments = published["stderr"].splitlines()
                self.assertEqual(first, error)
                self.assertEqual(
                    [json.loads(arg.removeprefix("-object ").strip("'")) for arg in arguments],
                    masked,
                )

    def test_capture_reports_the_checkpoint_and_masks_the_guest_secret(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "inner.log"
            source.write_text(
                "Linux boot checkpoint\nAuthorization: Bearer synthetic-guest-token\n"
            )
            result = subprocess.run(
                ["node", REPORT],
                text=True,
                capture_output=True,
                check=True,
                env={
                    **os.environ,
                    "STATE_console_directory": directory,
                    "INPUT_REDACTOR": str(REDACTOR),
                },
            )

        self.assertIn("Linux boot checkpoint", result.stdout)
        self.assertIn("Authorization: Bearer [REDACTED]", result.stdout)
        self.assertNotIn("synthetic-guest-token", result.stdout)

    def test_missing_vector_does_not_publish_the_original_text(self):
        result = subprocess.run(
            [REDACTOR, "--text", "-"],
            input="diagnostic with synthetic-secret\n",
            text=True,
            capture_output=True,
            env={**os.environ, "CHEAPGPU_DIAGNOSTIC_VECTOR": ""},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("synthetic-secret", result.stderr)
