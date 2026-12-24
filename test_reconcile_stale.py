import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import supervisor as s


class ReconcileStaleJobsTest(unittest.TestCase):
    def test_marks_orphans_only_for_healthy_repos(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            jobs = root / "jobs"
            jobs.mkdir()
            valid_job = jobs / "demo-1-aaa.json"
            stale_queued = jobs / "demo-2-bbb.json"
            stale_running = jobs / "demo-3-ccc.json"
            failed_repo_job = jobs / "flaky-4-ddd.json"
            posted_job = jobs / "demo-5-eee.json"
            for p, repo, num, status in (
                (valid_job, "demo", 1, "queued"),
                (stale_queued, "demo", 2, "queued"),
                (stale_running, "demo", 3, "running"),
                (failed_repo_job, "flaky", 4, "queued"),
                (posted_job, "demo", 5, "posted"),
            ):
                p.write_text(
                    json.dumps(
                        dict(kind="review", repo=repo, number=num, status=status)
                    )
                )
            old_root = s.ROOT
            s.ROOT = root
            try:
                marked = s.reconcile_stale_jobs(
                    {valid_job}, {"demo": 1, "flaky": "gh exited 1"}
                )
            finally:
                s.ROOT = old_root
            self.assertEqual(marked, 2)
            self.assertEqual(json.loads(valid_job.read_text())["status"], "queued")
            self.assertEqual(json.loads(stale_queued.read_text())["status"], "superseded")
            self.assertEqual(json.loads(stale_running.read_text())["status"], "superseded")
            self.assertEqual(json.loads(failed_repo_job.read_text())["status"], "queued")
            self.assertEqual(json.loads(posted_job.read_text())["status"], "posted")


if __name__ == "__main__":
    unittest.main()
