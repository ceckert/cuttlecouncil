import io
import json
import pathlib
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import supervisor as s


class QuietLogsTest(unittest.TestCase):
    def test_logs_only_on_change_with_utc_iso_timestamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            config = dict(
                repos={"demo": str(root / "demo")},
                slugs={"demo": "example/demo"},
                providers=["codex"],
                reserve=0.03,
            )
            with patch.object(s, "ROOT", root), patch.object(
                s, "prs", return_value=[]
            ):
                buf1 = io.StringIO()
                with redirect_stdout(buf1):
                    s.discover(config, seed=True)
                out1 = buf1.getvalue().strip()
                self.assertRegex(out1, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z ")
                self.assertIn("demo", out1)

                # Identical poll should emit no heartbeat line.
                buf2 = io.StringIO()
                with redirect_stdout(buf2):
                    s.discover(config, seed=True)
                self.assertEqual(buf2.getvalue(), "")

                # Changed poll count should log again with a timestamp.
                pr = dict(number=1, headRefOid="a" * 40, baseRefOid="b" * 40)
                with patch.object(s, "prs", return_value=[pr]):
                    buf3 = io.StringIO()
                    with redirect_stdout(buf3):
                        s.discover(config, seed=True)
                out3 = buf3.getvalue().strip()
                self.assertRegex(out3, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z ")
                self.assertIn("1", out3)


if __name__ == "__main__":
    unittest.main()
