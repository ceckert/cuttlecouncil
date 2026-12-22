"""CI grace period must neither block a worker nor resubmit a reviewed SHA."""

import contextlib
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s


def plan(pending=1, failed=0, pct=None):
    return s.planner.assess(
        "4\t1\tparse.py",
        "",
        dict(
            checks=pending + failed, pending=pending, failed=failed, patch_percent=pct
        ),
    )


class WaitForCI(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        (self.root / "jobs").mkdir()
        stack.enter_context(patch.object(s, "ROOT", self.root))
        self.config = dict(
            repos={"app": str(self.root)}, slugs={"app": "example/app"}, ci_wait=True
        )
        self.pr = dict(number=7, headRefOid="c" * 40, baseRefOid="a" * 40)
        self.path = s.jobfile("app", self.pr)
        self.fetch = stack.enter_context(patch.object(s, "prs", return_value=[self.pr]))
        self.inspect = stack.enter_context(
            patch.object(s, "inspect_pr", return_value=("base", plan()))
        )
        stack.enter_context(patch.object(s.r, "plan", return_value=[]))
        stack.enter_context(
            patch.object(s.r, "prepare", return_value=[("patch", set())])
        )
        self.dispatch = stack.enter_context(
            patch.object(
                s.routing, "dispatch", return_value=dict(provider="codex", findings=[])
            )
        )

    def test_replans_before_inference_and_only_once(self):
        self.inspect.side_effect = [("base", plan()), ("base", plan(failed=1))]
        s.tick(self.config)
        self.dispatch.assert_not_called()
        self.assertEqual(s.load(self.path)["status"], "queued")
        pr = dict(
            number=7,
            head=dict(sha=self.pr["headRefOid"]),
            base=dict(repo=dict(full_name="example/app")),
            state="open",
            draft=False,
        )
        with patch.object(s.publish, "api", return_value=pr):
            self.assertTrue(s.result(self.config, "app", 7)["waiting_for_ci"])
        s.tick(self.config)
        s.tick(self.config)
        self.assertEqual(self.inspect.call_count, 2)
        self.assertEqual(self.dispatch.call_args.kwargs["effort"], "high")
        self.assertEqual(self.dispatch.call_count, 2)
        self.assertEqual(s.load(self.path)["status"], "clear")

    def test_pending_cannot_starve_a_revision(self):
        for _ in range(3):
            s.tick(self.config)
        self.dispatch.assert_called_once()
        self.assertEqual(s.load(self.path)["status"], "clear")

    def test_closed_or_replaced_head_is_not_reviewed(self):
        s.tick(self.config)
        self.fetch.return_value = [self.pr | dict(headRefOid="b" * 40)]
        s.tick(self.config)
        self.dispatch.assert_not_called()
        self.assertEqual(s.load(self.path)["status"], "superseded")

    def test_no_wait_without_pending_checks_or_with_actionable_evidence(self):
        for i, evidence in enumerate(
            [plan(pending=0), plan(failed=1), plan(pct=0), plan()]
        ):
            self.config["ci_wait"] = i != 3
            self.inspect.return_value = ("base", evidence)
            pr = self.pr | dict(number=i + 1)
            self.fetch.return_value = [pr]
            s.tick(self.config)
            self.assertEqual(s.load(s.jobfile("app", pr))["status"], "clear")

    def test_grace_refills_while_a_review_runs_and_preserves_the_cap(self):
        # One long review, seven CI deferrals, then six ready reviews.
        self.config["providers"] = ["codex", "claude:opus"]
        self.fetch.return_value = [self.pr | dict(number=i) for i in range(10, 24)]
        paths = [s.jobfile("app", pr) for pr in self.fetch.return_value]
        refill = threading.Event()

        def inspect(repo, job, config):
            number = job["number"]
            if number == 10 and not refill.wait(5):
                raise TimeoutError("free worker did not refill")
            if number == 22:
                refill.set()
            return "base", plan(pending=int(11 <= number <= 17))

        self.inspect.side_effect = inspect
        s.tick(self.config)
        self.assertTrue(refill.is_set())
        self.assertEqual(self.inspect.call_count, 13)
        self.assertEqual(self.dispatch.call_count, 6)
        self.assertEqual(
            [s.load(path)["status"] for path in paths],
            ["clear"] + ["queued"] * 7 + ["clear"] * 5 + ["queued"],
        )
        self.assertTrue(all(s.load(p)["ci_deferred"] for p in paths[1:8]))
        # A previously deferred job doing actual work costs a slot as usual.
        s.tick(self.config)
        self.assertEqual(self.dispatch.call_count, 12)

    def test_new_poll_can_fill_returned_slot_without_retrying_deferred_heads(self):
        self.config["providers"] = ["codex", "claude:opus"]
        self.fetch.return_value = [self.pr | dict(number=i) for i in range(10, 16)]
        latest = s.LatestPoll(s.discover(self.config))
        arrived = threading.Event()
        wait = s.futures.wait

        def inspect(repo, job, config):
            if job["number"] == 10 and not arrived.wait(5):
                raise TimeoutError("new head did not start")
            if job["number"] == 16:
                arrived.set()
            return "base", plan(pending=int(10 < job["number"] < 16))

        def poll(active, timeout, return_when):
            # The worker is idle after the last of five deferrals.
            if len(active) == 1 and not arrived.is_set():
                self.assertIsNotNone(timeout)
                self.fetch.return_value.append(self.pr | dict(number=16))
                latest.snapshot = s.discover(self.config)
                return set(), active
            return wait(active, timeout, return_when)

        self.inspect.side_effect = inspect
        with patch.object(s.futures, "wait", side_effect=poll):
            s.run_batch(s.ready(latest.snapshot, set()), self.config, latest)
        self.assertTrue(arrived.is_set())
        self.assertEqual(self.inspect.call_count, 7)
        self.assertEqual(self.dispatch.call_count, 2)

    def test_subscription_hold_still_stops_refill_after_grace(self):
        self.fetch.return_value = [self.pr | dict(number=i) for i in (7, 8, 9)]
        self.inspect.side_effect = [("base", plan()), ("base", plan(pending=0))]
        self.dispatch.side_effect = s.routing.Deferred("cooldown")
        s.tick(self.config)
        self.assertEqual(self.inspect.call_count, 2)
        self.assertEqual(
            [s.load(s.jobfile("app", pr))["status"] for pr in self.fetch.return_value],
            ["queued", "waiting", "queued"],
        )

    def test_another_pr_can_run_in_same_tick(self):
        other = self.pr | dict(number=8)
        self.fetch.return_value = [self.pr, other]
        self.inspect.side_effect = lambda repo, job, cfg: (
            "base",
            plan(pending=int(job["number"] == 7)),
        )
        s.tick(self.config)
        self.assertEqual(s.load(self.path)["status"], "queued")
        self.assertEqual(s.load(s.jobfile("app", other))["status"], "clear")


if __name__ == "__main__":
    unittest.main()
