import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest


class QueueCliTest(unittest.TestCase):
    def test_queue_sorts_green_small_before_large_and_failing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            data = root / ".local/share/pr-supervisor"
            jobs = data / "jobs"
            jobs.mkdir(parents=True)
            (data / "settings.json").write_text(
                json.dumps(
                    {
                        "repos": {"demo": str(root / "demo")},
                        "slugs": {"demo": "example/demo"},
                        "providers": ["codex"],
                        "reserve": 0.03,
                    }
                )
            )
            items = [
                (
                    "demo-10-aaaaaaaa.json",
                    {
                        "repo": "demo",
                        "number": 10,
                        "head": "a" * 40,
                        "status": "queued",
                        "plan": {
                            "depth": "high",
                            "files": 12,
                            "changed_lines": 500,
                            "ci": {"checks": 5, "failed": 0, "pending": 0},
                        },
                    },
                ),
                (
                    "demo-11-bbbbbbbb.json",
                    {
                        "repo": "demo",
                        "number": 11,
                        "head": "b" * 40,
                        "status": "queued",
                        "plan": {
                            "depth": "low",
                            "files": 1,
                            "changed_lines": 4,
                            "ci": {"checks": 5, "failed": 0, "pending": 0},
                        },
                    },
                ),
                (
                    "demo-12-cccccccc.json",
                    {
                        "repo": "demo",
                        "number": 12,
                        "head": "c" * 40,
                        "status": "queued",
                        "plan": {
                            "depth": "low",
                            "files": 1,
                            "changed_lines": 2,
                            "ci": {"checks": 5, "failed": 1, "pending": 0},
                        },
                    },
                ),
                (
                    "demo-13-dddddddd.json",
                    {
                        "repo": "demo",
                        "number": 13,
                        "head": "d" * 40,
                        "status": "queued",
                    },
                ),
                (
                    "demo-14-eeeeeeee.json",
                    {
                        "repo": "demo",
                        "number": 14,
                        "head": "e" * 40,
                        "status": "posted",
                    },
                ),
            ]
            for name, payload in items:
                (jobs / name).write_text(json.dumps(payload))

            env = {**os.environ, "HOME": tmp}
            sup = pathlib.Path(__file__).resolve().parent / "supervisor.py"
            res = subprocess.run(
                [sys.executable, "-IB", str(sup), "queue"],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            lines = res.stdout.strip().splitlines()
            self.assertEqual(
                lines,
                [
                    "4 queued",
                    "demo #11 (bbbbbbbb) low 1f/4L ci=5/fail=0/pend=0",
                    "demo #10 (aaaaaaaa) high 12f/500L ci=5/fail=0/pend=0",
                    "demo #13 (dddddddd) unplanned unplanned ci=unknown",
                    "demo #12 (cccccccc) low 1f/2L ci=5/fail=1/pend=0",
                ],
            )


if __name__ == "__main__":
    unittest.main()
