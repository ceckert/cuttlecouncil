"""Operator actions use synthetic heads, a local queue and fake GitHub replies."""

import contextlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s


class Intervention(unittest.TestCase):
    def setUp(self):
        ctx = contextlib.ExitStack()
        self.addCleanup(ctx.close)
        self.root = Path(ctx.enter_context(tempfile.TemporaryDirectory()))
        (self.root / "jobs").mkdir()
        ctx.enter_context(patch.object(s, "ROOT", self.root))
        ctx.enter_context(patch.object(s, "CONFIG", self.root / "settings.json"))
        self.config = dict(repos={"reef": "/demo"}, slugs={"reef": "demo/reef"},
                           providers=["codex"])
        s.save(s.CONFIG, self.config)
        self.sha = "a" * 40
        self.path = s.jobfile("reef", dict(number=12, headRefOid=self.sha))
        self.job = dict(repo="reef", number=12, kind="review", head=self.sha,
                        updated=100, status="incomplete", evidence_retry="unconfirmed",
                        error="PRIVATE", findings=["PRIVATE"], base="c" * 40)
        s.save(self.path, self.job)
        self.pr = dict(state="open", draft=False, number=12, user=dict(login="owner"),
                       base=dict(repo=dict(full_name="demo/reef"), sha="b" * 40),
                       head=dict(repo=dict(full_name="demo/reef"), sha=self.sha))
        self.reviews = [[], []]
        self.api = ctx.enter_context(patch.object(s.publish, "api", side_effect=self.fake))

    def fake(self, endpoint, **kwargs):
        if endpoint == "user":
            return dict(login="owner")
        if endpoint.endswith("/reviews?per_page=100"):
            self.assertTrue(kwargs["paginate"])
            return self.reviews
        self.assertEqual(endpoint, "repos/demo/reef/pulls/12")
        return self.pr

    def retry(self):
        return s.retry_current(self.config, self.path.stem, "100")

    def test_handoff_does_not_copy_private_fields(self):
        s.save(self.root / "health.json", dict(heads={"reef": {"12": self.sha}}))
        for status in ("incomplete", "security_hold", "inspection_required"):
            job = dict(self.job, status=status)
            if status != "incomplete":
                job["security"] = dict(paths=["PRIVATE"])
            s.save(self.path, job)
            data = s.dashboard.snapshot(self.root, self.config)
            self.assertNotIn("PRIVATE", json.dumps(data))
            action = (data["blocked"] + data["holds"])[0]["action"]
            self.assertEqual(action["retry"], status == "incomplete")
            self.assertIn(self.sha, action["handoff"])
            self.assertNotIn("reef", action["handoff"])
        self.api.assert_not_called()

    def test_retry_preserves_budget_and_cannot_be_replayed(self):
        self.reviews[0].append(dict(user=dict(login="owner"), state="COMMENTED",
                                    commit_id="d" * 40, body="old head"))
        self.assertIn("Queued once", self.retry())
        job = s.load(self.path)
        self.assertEqual(job["status"], "queued")
        self.assertEqual(job["base"], "b" * 40)
        self.assertEqual(job["evidence_retry"], "unconfirmed")
        self.assertNotIn("error", job)
        self.assertTrue(job["operator_retry"])
        s.save(self.path, dict(job, status="incomplete", updated=100))
        self.assertNotIn("Queued once", self.retry())

    def test_no_retry_after_delivery_or_head_change(self):
        self.reviews[1].append(dict(user=dict(login="owner"), state="COMMENTED",
                                    commit_id=self.sha, body=f"<!-- pr-supervisor:v1:{self.sha} -->"))
        self.assertIn("already posted", self.retry())
        self.reviews.clear()
        original = self.pr
        for change in (dict(state="closed"), dict(draft=True), dict(number=13),
                       dict(user=dict(login="other")),
                       dict(head=dict(original["head"], sha="d" * 40)),
                       dict(head=dict(original["head"], repo=dict(full_name="fork/reef")))):
            self.pr = original | change
            self.assertIn("no longer eligible", self.retry())
        self.assertEqual(s.load(self.path), self.job)

    def test_no_actions_on_stale_cards_holds_busy_or_pause(self):
        for change in (dict(updated=99), dict(status="security_hold"),
                       dict(status="inspection_required"), dict(status="posted"),
                       dict(post_attempts=4), dict(source_approval=["a", "b"])):
            s.save(self.path, self.job | change)
            self.assertNotIn("Queued once", self.retry())
        s.save(self.path, self.job)
        with (self.root / "supervisor.lock").open("a") as lock:
            s.fcntl.flock(lock, s.fcntl.LOCK_EX)
            self.assertIn("Busy", self.retry())
        (self.root / "paused").touch()
        self.assertIn("paused", self.retry())
        self.api.assert_not_called()
        self.assertEqual(s.load(self.path), self.job)

    def test_api_failure_does_not_mutate_job(self):
        self.api.side_effect = s.r.Failure("offline")
        with self.assertRaises(s.r.Failure):
            self.retry()
        self.assertEqual(s.load(self.path), self.job)
