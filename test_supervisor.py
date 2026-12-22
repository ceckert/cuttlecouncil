"""Test PR policy and queue behavior with fake GitHub metadata and no network."""

import contextlib
from pathlib import Path
import tempfile
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s


class Supervisor(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "jobs").mkdir()
        ctx = contextlib.ExitStack()
        self.addCleanup(ctx.close)
        ctx.enter_context(patch.object(s, "ROOT", self.root))
        self.pr = dict(
            number=123,
            isDraft=False,
            isCrossRepository=False,
            headRefOid="a" * 40,
            baseRefOid="b" * 40,
            headRepository=dict(nameWithOwner="example/widget"),
        )
        self.config = dict(
            slugs={"widget": "example/widget"},
            repos={"widget": str(self.root)},
            providers=["codex"],
            reserve=0.10,
        )
        self.fetch = ctx.enter_context(patch.object(s, "prs", return_value=[self.pr]))
        self.handle = ctx.enter_context(
            patch.object(s, "handle_pr", return_value="clear")
        )
        self.path = s.jobfile("widget", self.pr)

    def test_result_requires_current_head(self):
        job = dict(repo="widget", number=123, head="a" * 40, results={"codex": "CLEAR"})
        s.record(self.path, job, "clear")
        pr = dict(
            number=123,
            head=dict(sha=job["head"]),
            base=dict(repo=dict(full_name="example/widget")),
            state="open",
            draft=False,
        )
        with patch.object(s.publish, "api", return_value=pr):
            data = s.result(self.config, "widget", 123)
            self.assertEqual(data["status"], "clear")
            self.assertEqual(data["reviewers"], ["codex"])
            pr["head"]["sha"] = "c" * 40
            self.assertEqual(s.result(self.config, "widget", 123)["status"], "unseen")

    def test_filter(self):
        self.assertTrue(s.eligible("example/widget", self.pr))
        for change in (
            dict(isDraft=True),
            dict(isCrossRepository=True),
            dict(headRepository=None),
            dict(headRefOid="--help"),
            dict(headRepository={"nameWithOwner": "evil/widget"}),
        ):
            self.assertFalse(s.eligible("example/widget", self.pr | change))

    def test_existing_new_and_dedup(self):
        s.tick(self.config, True)
        self.assertEqual(s.load(self.path)["status"], "baseline")
        self.fetch.return_value = [self.pr | dict(headRefOid="c" * 40)]
        s.tick(self.config)
        s.tick(self.config)
        self.handle.assert_called_once()

    def test_pause_and_closed(self):
        s.record(self.path, dict(kind="review", repo="widget"), "queued")
        (self.root / "paused").touch()
        s.tick(self.config)
        self.fetch.assert_not_called()
        (self.root / "paused").unlink()
        self.fetch.return_value = []
        s.tick(self.config)
        self.assertEqual(s.load(self.path)["status"], "superseded")
        self.handle.assert_not_called()

    def test_fail_closed_without_retry_storm(self):
        self.handle.side_effect = s.r.Failure("not authenticated")
        s.tick(self.config)
        s.tick(self.config)
        self.assertEqual(s.load(self.path)["status"], "incomplete")
        self.handle.assert_called_once()

    def test_post_recovery(self):
        self.config["post_findings"] = True
        self.handle.return_value = "findings"
        with patch.object(
            s.publish, "post", side_effect=[s.r.Failure("network"), "review-url"]
        ):
            s.tick(self.config)
            job = s.load(self.path)
            self.assertEqual(job["status"], "pending-post")
            job["retry_after"] = 0
            s.save(self.path, job)
            s.tick(self.config)
            self.assertEqual(s.load(self.path)["status"], "posted")
            self.handle.assert_called_once()

    def test_optional_clean_receipt(self):
        self.config.update(post_findings=True, receipts=True)
        with patch.object(s.publish, "post", return_value="url") as post:
            s.tick(self.config)
            s.tick(self.config)
            post.assert_called_once()
            self.assertEqual(s.load(self.path)["status"], "clear")
            self.assertEqual(s.load(self.path)["url"], "url")

    def test_no_post_when_clear(self):
        self.config["post_findings"] = True
        with patch.object(s.publish, "post") as post:
            s.tick(self.config)
            post.assert_not_called()


class Quotas(unittest.TestCase):
    def test_weights(self):
        state = {}
        signals = {p: {"weight": v} for p, v in zip(s.DEFAULTS, [0.6, 0.3, 0.1])}
        calls = [s.routing.choose(state, signals) for _ in range(100)]
        self.assertEqual([calls.count(p) for p in s.DEFAULTS], [60, 30, 10])

    def test_reserve_on_tightest_window(self):
        with patch.object(s.r, "auth", return_value=True), patch.object(
            s.routing,
            "codex_usage",
            return_value=[("weekly", 0.04, 0), ("5h", 0.88, 0)],
        ):
            self.assertEqual(s.routing.snapshot("codex", {}, 0.1, ".")["weight"], 0)

    def test_claude_warning(self):
        state = {}
        s.routing.claude_event(
            state, dict(status="allowed_warning", resetsAt=3000000000), 0.1
        )
        self.assertEqual(
            s.routing.snapshot("claude:opus", state, 0.10, ".")["weight"], 0
        )

    def test_failover(self):
        with tempfile.TemporaryDirectory() as d, patch.object(
            s.routing,
            "measure",
            return_value={"codex": {"weight": 0.9}, "claude": {"weight": 0.3}},
        ), patch.object(
            s.r, "invoke", side_effect=[s.r.Failure("unavailable"), []]
        ) as invoke:
            result = s.routing.dispatch(
                {"providers": ["codex", "claude"]}, Path(d), "patch", d, s.save
            )
            self.assertEqual(result["provider"], "claude")
            self.assertEqual(invoke.call_count, 2)


class Publish(unittest.TestCase):
    def setUp(self):
        self.sha = "b" * 40
        self.job = dict(
            repo="widget",
            number=7,
            head=self.sha,
            reviewers=["codex"],
            findings=[
                dict(
                    path="file",
                    line=3,
                    severity="P2",
                    detail="This fails when the list is empty.",
                )
            ],
        )
        self.user = {"login": "author"}
        repo = dict(full_name="example/widget")
        self.live = dict(
            number=7,
            state="open",
            draft=False,
            user=self.user,
            head=dict(sha=self.sha, repo=repo),
            base=dict(repo=repo),
        )
        self.response = dict(state="COMMENTED", commit_id=self.sha, html_url="url")
        ctx = contextlib.ExitStack()
        self.addCleanup(ctx.close)
        ctx.enter_context(patch.object(s.r, "scan"))
        self.api = ctx.enter_context(patch.object(s.publish, "api"))

    def test_receipt_pinned_without_approval(self):
        self.job.update(findings=[], review_result="clear")
        self.api.side_effect = [self.user, [[]], self.live, self.response]
        s.publish.post(self.job, "example/widget")
        _, body = self.api.call_args.args
        self.assertNotIn("comments", body)
        self.assertIn("No actionable findings", body["body"])
        self.assertEqual(body["event"], "COMMENT")
        self.assertEqual(body["commit_id"], self.sha)

    def test_scoped_receipt_does_not_claim_full_coverage(self):
        self.job.update(
            scope=dict(
                mode="incremental",
                baseline="a" * 40,
                selected_files=2,
                files=6,
                previous_finding_files=1,
            )
        )
        for clean in (True, False):
            self.api.side_effect = [self.user, [[]], self.live, self.response]
            job = (
                self.job | dict(findings=[], review_result="clear")
                if clean
                else self.job
            )
            s.publish.post(job, "example/widget")
            body = self.api.call_args.args[1]["body"]
            self.assertIn("Follow-up since", body)
            self.assertIn("2/6 files reviewed", body)
            self.assertIn(f"<!-- pr-supervisor:v1:{self.sha} -->", body)

    def test_partial_receipts_for_findings_and_clean_reviews(self):
        self.job.update(
            reviewers=["codex", "codex", "claude:opus"],
            skipped=[
                dict(chunk=1, role="regression", reason="private error"),
                dict(chunk=2, role="regression"),
                dict(chunk=2, role="resilience"),
            ],
        )
        for clean in (False, True):
            with self.subTest(clean=clean):
                self.api.side_effect = [self.user, [[]], self.live, self.response]
                job = (
                    self.job | dict(findings=[], review_result="clear")
                    if clean
                    else self.job
                )
                s.publish.post(job, "example/widget")
                _, body = self.api.call_args.args
                self.assertIn(
                    "Partial review · 3/6 passes completed · skipped regression, resilience",
                    body["body"],
                )
                self.assertNotIn("private error", body["body"])
                self.assertIn(f"<!-- pr-supervisor:v1:{self.sha} -->", body["body"])
                self.assertEqual("comments" in body, not clean)
                self.assertEqual("No actionable findings" in body["body"], clean)

    def test_partial_summary_keeps_local_data_private(self):
        self.assertEqual(s.publish.pass_summary(self.job), "")
        self.job.update(
            skipped=[dict(role="@untrusted", reason="private")],
            status="posted",
            repo="widget",
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "jobs").mkdir()
            s.save(root / "jobs" / "review.json", self.job)
            rendered = s.dashboard.render(
                s.dashboard.snapshot(
                    root, dict(slugs={"widget": "example/widget"}, providers=["codex"])
                )
            )
            self.assertIn("Partial review · 1/2 passes completed", rendered)
            self.assertNotIn("@untrusted", rendered)
            self.assertNotIn("private", rendered)

    def test_pinned_inline_comment(self):
        self.api.side_effect = [self.user, [[]], self.live, self.response]
        self.assertEqual(s.publish.post(self.job, "example/widget"), "url")
        path, body = self.api.call_args.args
        self.assertEqual(path, "repos/example/widget/pulls/7/reviews")
        self.assertEqual(body["event"], "COMMENT")
        self.assertEqual(body["commit_id"], self.sha)
        self.assertEqual(body["comments"][0]["line"], 3)
        self.assertEqual(body["comments"][0]["side"], "RIGHT")

    def test_stale_fork_draft_and_closed(self):
        for patchdata in (
            dict(state="closed"),
            dict(draft=True),
            dict(user=dict(login="other")),
            dict(head=dict(sha="c" * 40)),
            dict(head=dict(sha=self.sha, repo=None)),
        ):
            self.api.reset_mock()
            self.api.side_effect = [self.user, [[]], self.live | patchdata]
            self.assertIsNone(s.publish.post(self.job, "example/widget"))
            self.assertEqual(self.api.call_count, 3)

    def test_previously_posted(self):
        existing = self.response | dict(
            user=self.user, body=f"<!-- pr-supervisor:v1:{self.sha} -->"
        )
        self.api.side_effect = [self.user, [[], [existing]]]
        self.assertEqual(s.publish.post(self.job, "example/widget"), "url")
        self.assertEqual(self.api.call_count, 2)

    def test_bad_location_and_mentions(self):
        patchtext = "diff --git a/file b/file\n--- a/file\n+++ b/file\n@@ -2,2 +2,2 @@\n context\n-removed\n+added\n"
        text, anchors = s.r.number_patch(patchtext)[0]
        self.assertEqual(anchors, {("file", 3)})
        self.assertIn("+3:added", text)
        finding = self.job["findings"][0]
        self.assertEqual(s.publish.validate([finding], anchors), [finding])
        for change in (
            dict(path="other"),
            dict(line=2),
            dict(detail="@codex review again please"),
        ):
            with self.assertRaises(s.r.Failure):
                s.publish.validate([finding | change], anchors)


if __name__ == "__main__":
    unittest.main()
