"""Exercise the public first-run commands in an empty, isolated home."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class OfflineDemo(unittest.TestCase):
    def run_demo(self, *args):
        script = Path(__file__).resolve().with_name("demo.py")
        with tempfile.TemporaryDirectory() as home:
            result = subprocess.run(
                [sys.executable, "-IB", str(script), *args],
                env={"HOME": home, "PATH": ""},
                cwd=home,
                text=True,
                capture_output=True,
                timeout=15,
            )
            self.assertEqual(list(Path(home).iterdir()), [])
            return result

    def test_default_tour(self):
        result = self.run_demo()
        self.assertEqual(result.returncode, 0, result.stderr)
        for label in ("1 role", "2 roles", "3 roles", "Partial review · 2/3"):
            self.assertIn(label, result.stdout)

    def test_coverage_threshold(self):
        low = self.run_demo("--coverage", "79")
        high = self.run_demo("--coverage", "80")
        self.assertIn("3 roles", low.stdout)
        self.assertIn("2 roles", high.stdout)
        self.assertNotIn("3 roles", high.stdout)
        self.assertEqual(self.run_demo("--coverage", "101").returncode, 2)
