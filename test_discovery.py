"""Exercise long jobs without a provider or a real two-minute wait."""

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

        def slow_review(repo, job, config):
            self.fetch.return_value = [self.new]
            if queued.wait(5):
                observed.append((s.load(first)["status"], s.load(new)["status"]))
            return "clear"

        with patch.object(s, "POLL_INTERVAL", 0.01), patch.object(
            s, "save", side_effect=signal
        ), patch.object(s, "handle_pr", side_effect=slow_review) as review:
            s.tick(self.config)
            review.assert_called_once()
        self.assertEqual(observed, [("running", "queued")])
        self.assertEqual(s.load(first)["status"], "clear")
        self.assertEqual(s.load(new)["status"], "queued")
        self.assertFalse(any(t.name == "pr-discovery" for t in threading.enumerate()))
        with patch.object(s, "handle_pr", return_value="clear") as later:
            s.tick(self.config)
            later.assert_called_once()
        self.assertEqual(s.load(new)["status"], "clear")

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
