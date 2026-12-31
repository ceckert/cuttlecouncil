"""Synthetic backlog with no network, subscriptions or posting."""

import contextlib
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s


class Backlog(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        (self.root / "jobs").mkdir()
        stack.enter_context(patch.object(s, "ROOT", self.root))
        self.config = dict(
            repos={"toy": "."}, slugs={"toy": "org/toy"}, providers=["codex"]
        )
        self.list_prs = s.prs
        self.prs = stack.enter_context(patch.object(s, "prs"))
        self.prs.return_value = [
            dict(
                number=i,
                headRefOid=str(i) * 40,
                baseRefOid="a" * 40,
                mergeStateStatus=state,
                additions=size,
                deletions=1,
                changedFiles=1,
            )
            for i, (state, size) in enumerate(
                [("BLOCKED", 1), ("CLEAN", 500), ("CLEAN", 4), ("UNKNOWN", 2)], 1
            )
        ]

    def test_live_hints_then_age_and_delivery(self):
        snapshot = s.discover(self.config)
        paths = [s.jobfile("toy", p) for p in self.prs.return_value]

        def order():
            return [s.load(p)["number"] for p in s.ready(snapshot, set())]

        self.assertEqual(order(), [3, 2, 4, 1])
        self.prs.return_value[0]["mergeStateStatus"] = "CLEAN"
        snapshot = s.discover(self.config)
        self.assertEqual(order(), [1, 3, 2, 4])
        s.save(paths[3], dict(s.load(paths[3]), updated=1))
        self.assertEqual(order()[0], 4)
        s.record(paths[1], s.load(paths[1]), "pending-post")
        self.assertEqual(order()[0], 2)

    def test_reserve_a_large_job_even_across_poll_refills(self):
        small, big = self.prs.return_value[2], self.prs.return_value[1]
        self.prs.return_value = [dict(small, number=n) for n in range(5, 10)] + [big]
        snapshot = s.discover(self.config)
        paths = s.ready(snapshot, set())
        large = s.jobfile("toy", big)
        self.assertEqual(paths[2], large)
        self.assertEqual(s.ready(snapshot, set(paths[:2]))[0], large)
        self.assertEqual(len(set(paths)), 6)
        self.assertEqual(s.load(paths[0])["number"], 5)

    def test_busy_poll_retires_only_unowned_stale_jobs(self):
        latest = s.LatestPoll(s.discover(self.config))
        paths = s.ready(latest.snapshot, set())

        def execute(path, config, guard):
            if path == paths[0]:
                self.prs.return_value = []
                latest.snapshot = s.discover(self.config)
                s.record(path, s.load(path), "running")
            return "clear"

        with patch.object(s, "execute", side_effect=execute):
            s.run_batch(paths, self.config, latest)
        self.assertEqual(s.load(paths[0])["status"], "running")
        self.assertEqual([s.load(p)["status"] for p in paths[1:]], ["superseded"] * 3)

    def test_returning_head_revives_only_never_started_work(self):
        snapshot = s.discover(self.config)
        paths = s.ready(snapshot, set())
        s.record(paths[0], s.load(paths[0]), "running")
        s.reconcile_stale_jobs(set(), {"toy": 0})
        self.assertEqual(s.ready(snapshot, set()), paths[1:])
        self.assertEqual(s.load(paths[0])["status"], "superseded")

    def test_truncated_listing_cannot_retire_jobs(self):
        with patch.object(s.r, "run", return_value=(b"[" + b"{}," * 999 + b"{}]", b"")):
            with self.assertRaises(s.r.Failure):
                self.list_prs("org/toy")

    def test_failed_poll_does_not_retire_work(self):
        snapshot = s.discover(self.config)
        path = s.ready(snapshot, set())[0]
        s.reconcile_stale_jobs(set(), {"toy": "offline"}, unowned={path})
        self.assertEqual(s.load(path)["status"], "queued")

    def test_drain_still_ends_a_window_and_leaves_unstarted_jobs(self):
        (self.root / "drain").touch()
        first = self.prs.return_value[0]
        self.prs.return_value = [dict(first, number=n) for n in range(20)]
        latest = s.LatestPoll(s.discover(self.config))
        paths = s.ready(latest.snapshot, set())
        with patch.object(s, "execute", return_value="clear") as calls:
            s.run_batch(paths, self.config, latest)
        self.assertEqual(calls.call_count, 12)
        self.assertCountEqual([c.args[0] for c in calls.call_args_list], paths[:12])

    def test_drain_overlaps_preparation_but_preserves_provider_capacity(self):
        (self.root / "drain").touch()
        latest = s.LatestPoll(s.discover(self.config))
        paths = s.ready(latest.snapshot, set())
        together = threading.Barrier(2, timeout=2)

        def execute(path, config, guard):
            self.assertEqual(config["pass_capacity"](), 1)
            self.assertEqual(config["providers"], ["codex"])
            together.wait()
            return "clear"

        with patch.object(s, "execute", side_effect=execute) as calls:
            s.run_batch(paths, self.config, latest)
        self.assertEqual(calls.call_count, 4)
