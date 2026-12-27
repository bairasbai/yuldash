from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from tools import contrast


class ToolFailureTests(unittest.TestCase):
    def test_contrast_fails_when_a_required_pair_is_missing(self):
        with (
            patch.object(contrast, "parse", return_value={}),
            redirect_stderr(StringIO()) as errors,
            redirect_stdout(StringIO()) as output,
        ):
            self.assertEqual(contrast.main(), 1)
        self.assertIn("CanonTaxiText", errors.getvalue())
        self.assertNotIn("все проверенные пары проходят", output.getvalue())

    def test_contrast_fails_cleanly_when_only_a_button_token_is_missing(self):
        pair_tokens = {
            name: (0xFF000000, 0xFFFFFFFF)
            for fg, bg, _, _ in contrast.PAIRS + contrast.INK
            for name in (fg, bg)
        }
        with (
            patch.object(contrast, "parse", return_value=pair_tokens),
            patch.object(contrast, "BUTTONS", [("CanonFixture", 3.0, "кнопка")]),
            redirect_stderr(StringIO()) as errors,
        ):
            self.assertEqual(contrast.main(), 1)
        self.assertIn("CanonFixture", errors.getvalue())

    def test_kotlin_check_requires_an_input_file(self):
        script = Path(__file__).resolve().parents[1] / "ktcheck.py"
        result = subprocess.run(
            [sys.executable, "-B", str(script)],
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertNotIn(b"OK", result.stdout)
