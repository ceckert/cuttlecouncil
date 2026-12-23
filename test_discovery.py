"""Exercise long jobs without a provider or a real timer wait."""

import contextlib
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s


class Discovery(unittest.TestCase):
    def setUp(self):
        ctx = contextlib.ExitStack()
        self.addCleanup(ctx.close)
        root = Path(ctx.enter_context(tempfile.TemporaryDirectory()))
        (root / "jobs").mkdir()
        ctx.enter_context(patch.object(s, "ROOT", root))
        self.config = dict(
            repos={"widget": str(root)}, slugs={"widget": "example/widget"}
        )
        self.first = dict(number=1, baseRefOid="b" * 40, headRefOid="a" * 40)
        self.new = self.first | dict(headRefOid="c" * 40)
        self.fetch = ctx.enter_context(
            patch.object(s, "prs", return_value=[self.first])
        )

    def test_long_reviews_refresh_pending_ci_after_45_seconds(self):
        stop = threading.Event()
        with patch.object(s, "threading", wraps=threading) as threads, patch.object(
            stop, "wait", return_value=True
        ) as wait:
            threads.Event.return_value = stop
            with s.poll_while_busy(self.config, s.LatestPoll((set(), {}))):
                pass
        wait.assert_any_call(45)

    def test_during_review_new_head_is_queued_and_running_job_survives(self):
        first = s.jobfile("widget", self.first)
        new = s.jobfile("widget", self.new)
        queued = threading.Event()
        original_save = s.save

        def signal(path, data):
            original_save(path, data)
            if path == new:
                queued.set()

        observed = []

        def slow_review(repo, job, config, guard, report=None):
            if job["head"] == self.new["headRefOid"]:
                return "clear"
            self.fetch.return_value = [self.new]
            self.assertTrue(queued.wait(5))
            observed.append((s.load(first)["status"], s.load(new)["status"]))
            # Wait for discovery to finish publishing the complete snapshot.
            for _ in range(500):
                guard()
                threading.Event().wait(0.01)
            self.fail("stale revision never invalidated")

        with patch.object(s, "POLL_INTERVAL", 0.01), patch.object(
            s, "save", side_effect=signal
        ), patch.object(s, "handle_pr", side_effect=slow_review) as review:
            s.tick(self.config)
            self.assertEqual(review.call_count, 2)
        self.assertEqual(observed, [("running", "queued")])
        self.assertEqual(s.load(first)["status"], "superseded")
        self.assertEqual(s.load(new)["status"], "clear")
        self.assertFalse(any(t.name == "pr-discovery" for t in threading.enumerate()))

    def test_poll_error_holds_work_without_marking_stale(self):
        path = s.jobfile("widget", self.first)
        s.record(path, dict(kind="review", repo="widget"), "queued")
        latest = s.LatestPoll((set(), {"widget": "offline"}))
        with patch.object(s, "handle_pr") as review:
            s.execute(path, self.config, lambda: latest.check(path, "widget"))
            review.assert_not_called()
        job = s.load(path)
        self.assertEqual(job["status"], "queued")
        self.assertIn("GitHub poll", s.dashboard.progress(job, job["updated"]))

    def test_timing_separates_queue_grace_and_publication(self):
        path = s.jobfile("widget", self.first)
        job = {}
        with patch.object(s.time, "time", side_effect=[100, 220, 222, 280, 350, 370]):
            s.record(path, job, "queued")
            s.record(path, job, "running")
            job["ci_deferred"] = True
            s.record(path, job, "queued")
            s.record(path, job, "running")
            s.record(path, job, "pending-post")
            s.record(path, job, "posted")
        self.assertEqual(job["seconds"], dict(queue=120, review=72, ci=58, publish=20))
        self.assertIn("Queue 2m", s.dashboard.progress(job, 370))

    def test_failed_scan_leaves_running_job_intact(self):
        path = s.jobfile("widget", self.first)
        s.record(path, dict(kind="review", repo="widget"), "running")
        self.fetch.side_effect = s.r.Failure("offline")
        valid, health = s.discover(self.config)
        self.assertEqual(valid, set())
        self.assertEqual(health["widget"], "offline")
        self.assertEqual(s.load(path)["status"], "running")

    def test_seed_has_no_background_worker(self):
        with patch.object(s, "poll_while_busy") as poll:
            s.tick(self.config, seed=True)
        poll.assert_not_called()
        self.assertEqual(s.load(s.jobfile("widget", self.first))["status"], "baseline")


if __name__ == "__main__":
    unittest.main()
