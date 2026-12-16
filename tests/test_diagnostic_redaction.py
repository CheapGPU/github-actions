import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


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
        self.assertEqual(json.loads(record), {
            "event": "CUDA_STARTED", "password": "[REDACTED]", "output": "value [REDACTED]",
        })

    def test_capture_reports_the_checkpoint_and_masks_the_guest_secret(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "inner.log"
            source.write_text("Linux boot checkpoint\nAuthorization: Bearer synthetic-guest-token\n")
            result = subprocess.run(
                ["node", REPORT],
                text=True,
                capture_output=True,
                check=True,
                env={**os.environ, "STATE_console_directory": directory, "INPUT_REDACTOR": str(REDACTOR)},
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
