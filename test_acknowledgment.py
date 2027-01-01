"""Synthetic GitHub writer opinions and local inbox actions."""

import contextlib
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s


class Acknowledgment(unittest.TestCase):
    def setUp(self):
        ctx = contextlib.ExitStack()
        self.addCleanup(ctx.close)
        ctx.enter_context(patch.object(s.publish, "_graphql", side_effect=s.r.Failure("offline")))
        self.root = Path(ctx.enter_context(tempfile.TemporaryDirectory()))
        (self.root / "jobs").mkdir()
        ctx.enter_context(patch.object(s, "ROOT", self.root))
        ctx.enter_context(patch.object(s, "CONFIG", self.root / "settings.json"))
        self.cfg = dict(repos={"reef": "/demo"}, slugs={"reef": "demo/reef"},
                        providers=["codex"])
        s.save(s.CONFIG, self.cfg)
        self.head = "a" * 40
        self.pr = dict(number=7, headRefOid=self.head, baseRefOid="b" * 40)
        self.path = s.jobfile("reef", self.pr)
        self.job = dict(repo="reef", number=7, head=self.head, kind="review",
                        status="incomplete", updated=100, complete=False,
                        error="retry did not confirm all cited lines")
        s.save(self.path, self.job)
        self.list_prs = ctx.enter_context(patch.object(s, "prs", return_value=[self.pr]))
        self.review = dict(state="APPROVED", author=dict(login="reviewer", __typename="User"),
                           commit=dict(oid=self.head))
        self.panel = dict(state="OPEN", isDraft=False, headRefOid=self.head,
                          author=dict(login="owner"), latestOpinionatedReviews=dict(
                              pageInfo=dict(hasNextPage=False), nodes=[self.review]))
        self.live = dict(state="open", number=7, draft=False, user=dict(login="owner"),
                         head=dict(repo=dict(full_name="demo/reef"), sha=self.head),
                         base=dict(repo=dict(full_name="demo/reef"), sha="b" * 40))
        self.api = ctx.enter_context(patch.object(s.publish, "api", side_effect=self.fake))
        for obj, name in [(s.publish, "post"), (s.routing, "dispatch")]:
            ctx.enter_context(patch.object(obj, name, side_effect=AssertionError(name)))

    def fake(self, endpoint, body=None, **kwargs):
        if endpoint == "user":
            return dict(login="owner")
        if endpoint == "graphql":
            self.assertIn("writersOnly:true", body["query"])
            self.assertIn("latestOpinionatedReviews", body["query"])
            self.assertTrue(body["query"].startswith("query("))
            self.assertNotIn("body", body["query"])
            self.assertEqual(body["variables"], dict(owner="demo", name="reef"))
            return dict(data=dict(repository=dict(p7=self.panel)))
        self.assertEqual(endpoint, "repos/demo/reef/pulls/7")
        return self.live

    def snapshot(self):
        return s.dashboard.snapshot(self.root, self.cfg)

    def poll(self):
        valid, health = s.discover(self.cfg)
        self.assertEqual(health, {"reef": 1})
        self.assertFalse(s.ready((valid, health), set()))
        return self.snapshot()

    def local(self, **kwargs):
        return s.acknowledge(self.cfg, self.path.stem, "100", **kwargs)

    def test_writer_approval_changes_only_the_inbox_and_is_rechecked(self):
        data = self.poll()
        self.assertFalse(data["blocked"])
        row = data["history"][0]
        self.assertEqual(row["acknowledgment"], "github")
        self.assertFalse(data["overrides"])
        self.assertEqual(row["status"], "incomplete")
        self.assertIn("Unconfirmed citations", row["detail"])
        self.assertTrue(row["action"]["retry"])
        self.assertIn("Human approved", s.dashboard.render(data))
        self.assertNotIn("reviewer", json.dumps(data))
        self.assertEqual(s.load(self.path), self.job)
        result = s.result(self.cfg, "reef", 7)
        self.assertEqual(result["status"], "incomplete")
        self.assertFalse(result["complete"])
        self.assertIsNone(result["url"])
        self.review["state"] = "DISMISSED"
        self.assertEqual(len(self.poll()["blocked"]), 1)

    def test_only_a_current_independent_human_opinion_counts(self):
        for change in (
            dict(state="COMMENTED"), dict(state="CHANGES_REQUESTED"),
            dict(state="DISMISSED"), dict(author=None),
            dict(author=dict(login="owner", __typename="User")),
            dict(author=dict(login="Helper", __typename="Bot")),
            dict(author=dict(login="app[bot]", __typename="User")),
            dict(commit=None), dict(commit=dict(oid=self.head[:8] + "c" * 32)),
        ):
            with self.subTest(change=change):
                self.panel["latestOpinionatedReviews"]["nodes"] = [self.review | change]
                self.assertEqual(len(self.poll()["blocked"]), 1)
        self.panel["latestOpinionatedReviews"]["nodes"] = [
            self.review, dict(state="CHANGES_REQUESTED")
        ]
        self.assertEqual(len(self.poll()["blocked"]), 1)
        self.panel["latestOpinionatedReviews"]["nodes"] = [self.review]
        self.panel["headRefOid"] = "c" * 40
        self.assertEqual(len(self.poll()["blocked"]), 1)
        self.panel["headRefOid"] = self.head
        self.panel["latestOpinionatedReviews"]["pageInfo"]["hasNextPage"] = True
        self.assertEqual(len(self.poll()["blocked"]), 1)

    def test_offline_or_stale_approval_data_cannot_hide_an_alert(self):
        self.assertFalse(self.poll()["blocked"])
        with patch.object(s.dashboard.time, "time", return_value=time.time()+200):
            self.assertEqual(len(self.snapshot()["blocked"]), 1)
        self.api.side_effect = OSError("offline")
        self.assertEqual(len(self.poll()["blocked"]), 1)
        self.api.side_effect = self.fake
        self.assertFalse(self.poll()["blocked"])
        self.list_prs.side_effect = OSError("offline")
        s.discover(self.cfg)
        self.assertEqual(len(self.snapshot()["blocked"]), 1)

    def test_override_list_survives_history_limit_and_tracks_current_head(self):
        self.poll()
        self.local()
        for number in range(20, 36):
            path = s.jobfile("reef", dict(self.pr, number=number))
            s.save(path, dict(self.job, status="clear", number=number))
        data = self.snapshot()
        self.assertNotIn("reef #7", [j["label"] for j in data["history"]])
        self.assertEqual([j["label"] for j in data["overrides"]], ["reef #7"])
        self.assertEqual(data["overrides"][0]["acknowledgment"], "local")
        self.local(restore=True)
        self.assertFalse(self.snapshot()["overrides"])
        self.local()
        s.save(self.root / "health.json", dict(heads={"reef": {"7": "d" * 40}}))
        self.assertFalse(self.snapshot()["overrides"])

    def test_local_acknowledgment_and_undo_leave_job_unchanged(self):
        self.review["state"] = "COMMENTED"
        row = self.poll()["blocked"][0]
        self.assertTrue(row["action"]["acknowledge"])
        self.assertIn("Acknowledged locally", self.local())
        self.assertFalse(self.poll()["blocked"])
        row = self.snapshot()["history"][0]
        self.assertEqual(row["acknowledgment"], "local")
        self.assertIn("Acknowledged", s.dashboard.waybar(self.snapshot())["tooltip"])
        self.assertIn("removed", self.local(restore=True))
        self.assertEqual(len(self.snapshot()["blocked"]), 1)
        self.assertEqual(s.load(self.path), self.job)
        self.assertFalse((self.root / "retry-requests").exists())

    def test_new_revision_and_later_failure_do_not_inherit_local_ack(self):
        self.review["state"] = "COMMENTED"
        self.local()
        self.assertFalse(self.poll()["blocked"])
        s.save(self.path, dict(self.job, status="interrupted", updated=101))
        self.assertEqual(len(self.poll()["blocked"]), 1)
        self.assertNotIn("Acknowledged locally", self.local())
        self.pr["headRefOid"] = self.head[:8] + "b" * 32
        s.save(s.jobfile("reef", self.pr), dict(self.job, head=self.pr["headRefOid"]))
        self.assertEqual(len(self.poll()["blocked"]), 1)

    def test_stale_menu_and_queued_retry_are_rejected(self):
        for change in (dict(draft=True), dict(state="closed"),
                       dict(user=dict(login="other")), dict(head=dict(
                           repo=dict(full_name="demo/reef"), sha="c"*40))):
            self.api.side_effect = [dict(login="owner"), self.live | change]
            self.assertNotIn("Acknowledged locally", self.local())
        self.api.side_effect = self.fake
        s.save_retry(self.cfg, self.path.stem, "100")
        self.assertNotIn("Acknowledged locally", self.local())
        self.assertFalse((self.root / "acknowledgments").exists())

    def test_inconsistent_record_with_a_posted_url_is_not_dismissed(self):
        s.save(self.path, dict(self.job, url="https://example.test/review"))
        self.assertFalse(self.poll()["blocked"][0]["action"]["acknowledge"])
        self.assertNotIn("Acknowledged locally", self.local())
        self.api.assert_not_called()

    def test_holds_never_offer_acknowledgment_or_trigger_a_query(self):
        for status in ("security_hold", "inspection_required"):
            s.save(self.path, dict(self.job, status=status, security=dict(paths=["PRIVATE"])))
            self.assertFalse(self.poll()["holds"][0]["action"]["acknowledge"])
            self.assertNotIn("Acknowledged locally", self.local())
        self.api.assert_not_called()

    def held(self):
        job = dict(self.job, status="security_hold", security=dict(rule="jwt", path="PRIVATE"),
                   calls=dict(reviewer=0), error="gitleaks detected sensitive content")
        s.save(self.path, job)
        return job

    def waive(self, **kw):
        return s.waive_hold(self.cfg, self.path.stem, "100", **kw)

    def test_waiver_only_changes_attention_for_exact_hold(self):
        job = self.held()
        self.assertTrue(self.poll()["holds"][0]["action"]["waive"])
        self.api.side_effect = [dict(login="owner"), self.live, [[]], self.live]
        self.assertIn("Waived locally", self.waive())
        self.api.side_effect = self.fake
        data = self.poll()
        self.assertFalse(data["holds"])
        row = data["history"][0]
        self.assertEqual(row["status"], "security_hold")
        self.assertEqual(row["acknowledgment"], "waived")
        self.assertEqual(data["overrides"], [row])
        self.assertIn("Waived", row["stage"])
        self.assertFalse(row["action"]["retry"])
        self.assertNotIn("PRIVATE", json.dumps(data))
        self.assertNotIn("PRIVATE", (self.root / "waivers" / self.path.name).read_text())
        result = s.result(self.cfg, "reef", 7)
        self.assertTrue(result["waived"])
        self.assertFalse(result["complete"])
        self.assertIsNone(result["url"])
        self.assertEqual(s.load(self.path), job)
        s.save(self.path, dict(job, updated=101))
        self.assertEqual(len(self.poll()["holds"]), 1)
        s.save(self.path, job)
        self.assertIn("restored", self.waive(restore=True))
        self.assertEqual(len(self.poll()["holds"]), 1)

    def test_pre_review_detection_without_line_metadata_can_be_waived(self):
        job = self.held() | dict(security={}, passes=[], calls=dict(reviewer=0, jev=1))
        s.save(self.path, job)
        row = self.poll()["holds"][0]
        self.assertTrue(row["action"]["waive"])
        self.assertFalse(row["action"]["retry"])
        self.api.side_effect = [dict(login="owner"), self.live, [[]], self.live]
        self.assertIn("Waived locally", self.waive())
        self.api.side_effect = self.fake
        data = self.poll()
        self.assertEqual(data["overrides"][0]["acknowledgment"], "waived")
        self.assertFalse(data["holds"])
        self.assertEqual(s.load(self.path), job)
        self.assertIn("restored", self.waive(restore=True))
        self.assertTrue(self.poll()["holds"])
        s.save(self.path, job | dict(passes=[{"cached": True}]))
        self.assertFalse(self.poll()["holds"][0]["action"]["waive"])

    def test_cannot_waive_wrong_head_receipt_or_later_attempt(self):
        job = self.held()
        receipt = dict(commit_id=self.head, user=dict(login="owner"), state="COMMENTED",
                       body=f"<!-- pr-supervisor:v1:{self.head} -->")
        for pages, final in [
            ([[], [receipt]], self.live),
            ([[]], self.live | dict(draft=True)),
            ([[]], self.live | dict(head=dict(repo=self.live["head"]["repo"], sha="c"*40))),
        ]:
            self.api.side_effect = [dict(login="owner"), self.live, pages, final]
            self.assertNotIn("Waived locally", self.waive())
        self.api.reset_mock()
        for change in [dict(status="inspection_required"), dict(updated=101),
                       dict(complete=True), dict(security=None), dict(url="posted"),
                       dict(error="gitleaks scan failed", security={}),
                       dict(error="gitleaks unavailable", security={}),
                       dict(security={"rule": ""}),
                       dict(review_result="clear"), dict(calls=dict(reviewer=1))]:
            s.save(self.path, job | change)
            self.assertNotIn("Waived locally", self.waive())
        self.api.assert_not_called()
        self.assertFalse((self.root / "waivers").exists())
