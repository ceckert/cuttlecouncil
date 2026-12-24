import fcntl
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest


class NonBlockingApproveSourceTest(unittest.TestCase):
    def test_queues_when_locked_and_admits_exact_revision(self):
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
            head = "a" * 40
            merge_base = "b" * 40
            stem = f"demo-7-{head}"
            job_path = jobs / f"{stem}.json"
            job_path.write_text(
                json.dumps(
                    {
                        "repo": "demo",
                        "number": 7,
                        "head": head,
                        "merge_base": merge_base,
                        "status": "inspection_required",
                        "error": "source filename requires local inspection",
                        "security": {"paths": ["credentials.go"]},
                    }
                )
            )
            sup_path = pathlib.Path(__file__).resolve().parent / "supervisor.py"
            env = {**os.environ, "HOME": tmp}

            with (data / "supervisor.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                res = subprocess.run(
                    [sys.executable, "-IB", str(sup_path), "approve-source", stem],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=True,
                )
                self.assertIn("Approval saved", res.stdout)
                req_path = data / "approval-requests" / f"{stem}.json"
                self.assertTrue(req_path.is_file())

                dup = subprocess.run(
                    [sys.executable, "-IB", str(sup_path), "approve-source", stem],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=True,
                )
                self.assertIn("already requested", dup.stdout)

            # Import supervisor with isolated HOME and run admit_approvals.
            code = (
                "import supervisor; "
                "supervisor.admit_approvals()"
            )
            subprocess.run(
                [sys.executable, "-IB", "-c", f"import sys; sys.path.insert(0, {str(sup_path.parent)!r}); " + code],
                env=env,
                check=True,
            )
            updated = json.loads(job_path.read_text())
            self.assertEqual(updated["status"], "queued")
            self.assertEqual(updated["source_approval"], [merge_base, head])
            self.assertNotIn("error", updated)
            self.assertNotIn("security", updated)
            self.assertFalse(req_path.exists())

    def test_mismatched_revision_is_not_approved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            data = root / ".local/share/pr-supervisor"
            jobs = data / "jobs"
            reqs = data / "approval-requests"
            jobs.mkdir(parents=True)
            reqs.mkdir(parents=True)
            head = "c" * 40
            stem = f"demo-8-{head}"
            job_path = jobs / f"{stem}.json"
            job_path.write_text(
                json.dumps(
                    {
                        "repo": "demo",
                        "number": 8,
                        "head": head,
                        "merge_base": "d" * 40,
                        "status": "inspection_required",
                    }
                )
            )
            req_path = reqs / f"{stem}.json"
            req_path.write_text(
                json.dumps({"requested": 1, "merge_base": "e" * 40, "head": head})
            )
            sup_dir = str(pathlib.Path(__file__).resolve().parent)
            env = {**os.environ, "HOME": tmp}
            subprocess.run(
                [sys.executable, "-IB", "-c", f"import sys; sys.path.insert(0, {sup_dir!r}); import supervisor; supervisor.admit_approvals()"],
                env=env,
                check=True,
            )
            self.assertEqual(json.loads(job_path.read_text())["status"], "inspection_required")
            self.assertFalse(req_path.exists())


if __name__ == "__main__":
    unittest.main()
