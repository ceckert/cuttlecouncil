"""Test PR policy and queue behavior with fake GitHub metadata and no network."""

import contextlib
import io
import json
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
        self.handle_pr = s.handle_pr
        self.handle = ctx.enter_context(
            patch.object(s, "handle_pr", return_value="clear")
        )
        self.path = s.jobfile("widget", self.pr)

    def cli(self, *args):
        output = io.StringIO()
        with (
            patch.object(s, "CONFIG", self.root / "settings.json"),
            patch.object(s.os, "umask"),
            patch.object(sys, "argv", ["supervisor.py", *args]),
            contextlib.redirect_stdout(output),
        ):
            s.main()
        return output.getvalue().strip()

    def test_classifier_status_off_and_thresholds_follow_planner(self):
        path = self.root / "settings.json"
        s.save(path, self.config | dict(planner="jev", classifier="off"))
        self.assertEqual(self.cli("classifier"), "Classifier jev")
        report = json.loads(self.cli("classifier", "report"))
        self.assertEqual(report["mode"], "jev")
        self.assertEqual(report["jev_calibration"]["thresholds"]["regression"], 0.55)
        self.assertEqual(self.cli("classifier", "off"), "Classifier off")
        self.assertEqual(s.load(path)["planner"], "heuristic")
        self.assertEqual(s.load(path)["providers"], self.config["providers"])
        s.save(path, self.config | dict(classifier="shadow", jev_thresholds={"resilience": 0.7}))
        self.assertEqual(self.cli("classifier"), "Classifier off")
        report = json.loads(self.cli("classifier", "report"))
        self.assertEqual(report["jev_calibration"]["thresholds"]["resilience"], 0.7)

    def test_jev_only_for_ready_review_never_preview_or_ci_grace(self):
        config = self.config | dict(planner="jev", ci_wait=True)
        s.save(self.root / "settings.json", config)
        job = dict(repo="widget", head="a" * 40, base="b" * 40, number=123)
        checks = dict(checks=1, pending=1, failed=0, patch_percent=None)
        with (
            patch.object(s, "ensure_commits", return_value="base"),
            patch.object(s.planner, "read_patch", return_value=("2\t0\tx.py", "")),
            patch.object(s.planner, "ci", side_effect=[checks, checks | dict(pending=0), checks]),
            patch.object(s.planner, "apply_jev", side_effect=lambda plan, **kw: plan) as jev,
            patch.object(s.r, "read_patch", return_value=(["x.py"], b"patch")),
            patch.object(s.r, "number_patch", return_value=[]),
        ):
            self.assertEqual(self.handle_pr("widget", job, config), "ci_deferred")
            preview = json.loads(self.cli("plan", "widget", "123"))
            jev.assert_not_called()
            self.assertEqual(preview["classifier"]["backend"], "heuristic")
            s.inspect_pr("widget", job, config)
            jev.assert_called_once()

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
        ctx.enter_context(patch.object(s.publish, "github_anchors",
                                       return_value={("file", n) for n in range(1, 21)}))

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

    def test_first_review_inline_budget_and_priority(self):
        self.job["findings"] = [
            dict(
                self.job["findings"][0],
                severity=level,
                line=n,
                detail=f"Concrete failure scenario number {n}.",
            )
            for n, level in enumerate(["P2", "P3", "P1", "P0", "P2"], 1)
        ]
        self.api.side_effect = [self.user, [[]], self.live, self.response]
        s.publish.post(self.job, "example/widget")
        body = self.api.call_args.args[1]
        self.assertEqual([x["line"] for x in body["comments"]], [4, 3, 1])
        self.assertIn("file:2", body["body"])
        self.assertIn("file:5", body["body"])
        self.assertIn("<details><summary>P2/P3 findings (2)", body["body"])
        self.assertIn(f"<!-- pr-supervisor:v1:{self.sha} -->", body["body"])

    def previous(self):
        return dict(
            user=self.user,
            state="COMMENTED",
            commit_id="a" * 40,
            body="<!-- pr-supervisor:v1:" + "a" * 40 + " -->",
            html_url="earlier",
        )

    def test_follow_up_preserves_all_findings_and_limits_new_threads(self):
        prior = self.previous()
        first = self.job["findings"][0] | dict(severity="P1")
        old = dict(
            self.job,
            head=prior["commit_id"],
            status="posted",
            url="earlier",
            findings=[first],
        )
        self.job["findings"] = [
            first,
            dict(first, line=20),  # moved
            dict(first, line=4, severity="P2"),
            *[
                dict(first, line=n, detail=f"New failure scenario number {n}.")
                for n in range(5, 10)
            ],
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "jobs").mkdir()
            s.save(root / "jobs" / f"widget-7-{old['head']}.json", old)
            self.api.side_effect = [self.user, [[], [prior]], self.live, self.response]
            s.publish.post(self.job, "example/widget", root=root)
            body = self.api.call_args.args[1]
            self.assertEqual([x["line"] for x in body["comments"]], [5, 6, 7])
            for n in (3, 20, 4, 8, 9):
                self.assertIn(f"file:{n}\x60", body["body"])
            self.assertNotIn("No actionable", body["body"])
            self.job["findings"] = [dict(first, severity="P0")]
            self.api.side_effect = [self.user, [[prior]], self.live, self.response]
            s.publish.post(self.job, "example/widget", root=root)
            self.assertEqual(self.api.call_args.args[1]["comments"][0]["line"], 3)

    def test_missing_history_keeps_urgent_finding_in_receipt(self):
        self.job["findings"][0]["severity"] = "P1"
        self.job["skipped"] = [dict(role="regression")]
        self.api.side_effect = [
            self.user,
            [[self.previous()]],
            self.live,
            self.response,
        ]
        s.publish.post(self.job, "example/widget")
        body = self.api.call_args.args[1]
        self.assertNotIn("comments", body)
        self.assertIn("**P1**", body["body"])
        self.assertIn("file:3", body["body"])
        self.assertIn("Partial review", body["body"])
        self.assertIn(f"<!-- pr-supervisor:v1:{self.sha} -->", body["body"])
        self.assertNotIn("No actionable findings", body["body"])
        self.assertIn("file", s.r.scan.call_args.args[0].splitlines())

    def test_foreign_or_mismatched_marker_is_not_history(self):
        prior = self.previous()
        foreign = dict(prior, user={"login": "other"})
        wrong = dict(prior, commit_id="d" * 40)
        self.api.side_effect = [self.user, [[foreign, wrong]], self.live, self.response]
        s.publish.post(self.job, "example/widget")
        self.assertEqual(self.api.call_args.args[1]["comments"][0]["line"], 3)

    def test_digest_bounds_and_escapes_untrusted_content(self):
        items = [
            dict(
                path="@author/\x60\n<!--.py", line=i, severity="P2", detail="🔥" * 1400
            )
            for i in range(1, 76)
        ]
        text = s.publish.digest_text(items)
        self.assertLess(len(text.encode()), 60000)
        self.assertEqual(text.count("**P2**"), 75)
        self.assertIn("Shortened", text)
        self.assertNotIn("@author", text)
        self.assertNotIn("<!--", text)

    def test_digest_only_still_scanned_before_posting(self):
        self.api.side_effect = [self.user, [[self.previous()]]]
        s.r.scan.side_effect = s.r.SecurityHold("withheld")
        with self.assertRaises(s.r.SecurityHold):
            s.publish.post(self.job, "example/widget")
        self.assertEqual(self.api.call_count, 2)

    def test_verified_reuse_is_visible_on_partial_receipt(self):
        self.job.update(
            reuse=dict(baseline="a" * 40, chunks=[1], passes=2),
            chunks=2,
            skipped=[dict(role="regression")],
        )
        self.api.side_effect = [self.user, [[]], self.live, self.response]
        s.publish.post(self.job, "example/widget")
        body = self.api.call_args.args[1]["body"]
        self.assertIn("Reused 2 verified clean passes on 1/2 unchanged chunks", body)
        self.assertIn("Partial review", body)
        self.assertIn(f"<!-- pr-supervisor:v1:{self.sha} -->", body)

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
