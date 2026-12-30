"""Synthetic GitHub diffs and review submissions. Never contact a live PR."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import publish as p
import review as r
from test_review_fallback import response, SHA, MARK, PATH


class Delivery(unittest.TestCase):
    def setUp(self):
        repo = dict(full_name="demo/reef")
        self.user = dict(login="owner")
        self.pr = dict(number=4, state="open", draft=False, user=self.user,
                       head=dict(sha=SHA, repo=repo), base=dict(repo=repo))
        self.job = dict(number=4, head=SHA, reviewers=["codex"],
                        findings=[dict(path="new.patch", line=11, severity="P1",
                                       detail="A verified failure.")])
        self.file = dict(filename="new.patch", previous_filename="old.patch",
                         status="renamed", patch="@@ -2,2 +10,2 @@\n context\n-old\n+new")
        self.receipt = dict(user=self.user, state="COMMENTED", commit_id=SHA,
                            html_url="review", body=MARK)
        self.reject = response(dict(message="Validation Failed",
            errors=["PullRequestReviewThread.line must be part of the diff"]), 422)
        self.writes = []
        self.reads = []
        self.files = [self.file]
        self.responses = [response(self.receipt)]
        self.already = False
        self.moved = False
        self.addCleanup(patch.stopall)
        patch.object(p, "_rest_reset", 0).start()
        self.scan = patch.object(r, "scan").start()
        patch.object(r, "run", side_effect=self.github).start()

    def github(self, args, **kw):
        path = args[4]
        if "--method" in args:
            self.assertEqual(path, PATH + "/reviews")
            self.writes.append(json.loads(kw["data"]))
            result = self.responses.pop(0)
            if isinstance(result, Exception):
                raise result
            return result
        self.reads.append(path)
        if path == "user":
            return response(self.user)
        if path == PATH:
            if self.moved and self.writes:
                self.pr["head"]["sha"] = "c" * 40
            return response(self.pr)
        if path == PATH + "/reviews?per_page=100":
            return response([self.receipt] if self.already and self.writes else [])
        if path == PATH + "/files?per_page=100":
            return response(self.files)
        self.fail(path)

    def post(self):
        return p.post(self.job, "demo/reef")

    def test_rename_missing_patch_keeps_finding_in_receipt(self):
        self.file.pop("patch")
        self.assertEqual(self.post(), "review")
        self.assertNotIn("comments", self.writes[0])
        self.assertIn("new.patch:11", self.writes[0]["body"])
        self.assertIn("new.patch", self.scan.call_args.args[0].splitlines())

    def test_invalid_inline_rechecks_and_posts_one_summary(self):
        self.responses.insert(0, self.reject)
        self.assertEqual(self.post(), "review")
        first, second = self.writes
        self.assertEqual(first["comments"][0]["line"], 11)
        self.assertNotIn("comments", second)
        self.assertIn("new.patch:11", second["body"])
        self.assertIn(MARK, second["body"])
        self.assertEqual(second["commit_id"], SHA)
        self.assertEqual(second["event"], "COMMENT")
        self.assertEqual(self.reads.count(PATH + "/reviews?per_page=100"), 2)
        self.assertEqual(self.reads.count(PATH), 2)
        self.assertIn("new.patch", self.scan.call_args.args[0].splitlines())

    def test_rejected_inline_existing_receipt_prevents_second_write(self):
        self.responses = [self.reject]
        self.already = True
        self.assertEqual(self.post(), "review")
        self.assertEqual(len(self.writes), 1)

    def test_other_write_errors_are_not_replayed(self):
        for err in (response({"message": "Validation Failed"}, 422),
                    response({"message": "spam"}, 422), response({}, 500),
                    response({}, 403), r.CommandTimeout("timeout")):
            self.writes.clear()
            self.responses = [err]
            with self.assertRaises(r.Failure):
                self.post()
            self.assertEqual(len(self.writes), 1)


    def test_partial_diff_preserves_valid_thread_and_moves_context_to_summary(self):
        self.job["findings"].append(dict(self.job["findings"][0], line=10))
        self.assertEqual(self.post(), "review")
        body, = self.writes
        self.assertEqual([item["line"] for item in body["comments"]], [11])
        self.assertIn("new.patch:10", body["body"])
        self.assertNotIn("new.patch:11", body["body"])

    def test_pagination_and_right_side_only(self):
        self.file["patch"] = (
            "@@ -1,2 +1 @@\n-old\n unchanged\n@@ -20 +11,2 @@ function\n"
            " context\n+++added\n\\ No newline at end of file"
        )
        self.assertEqual(p.added_lines(self.file["patch"]), {12})
        for invalid in (None, "", "broken", "@@ -0,0 +11,2 @@\n+truncated",
                        "@@ -1 +11 @@\n same\n+unexpected"):
            self.assertFalse(p.added_lines(invalid))
        self.job["findings"][0]["line"] = 12
        with patch.object(p, "_rest", side_effect=[([], True), (self.files, False)]) as rest:
            self.assertEqual(p.github_anchors(PATH, self.job["findings"]), {("new.patch", 12)})
            self.assertEqual(rest.call_args.args[0], PATH + "/files?per_page=100&page=2")

    def test_unavailable_diff_falls_back_before_any_write(self):
        with patch.object(p, "added_lines", side_effect=r.Failure("unavailable")):
            self.assertEqual(self.post(), "review")
        body, = self.writes
        self.assertNotIn("comments", body)
        self.assertIn("new.patch:11", body["body"])

    def test_changed_head_after_rejection_stops(self):
        self.responses = [self.reject]
        self.moved = True
        self.assertIsNone(self.post())
        self.assertEqual(len(self.writes), 1)

    def test_rejected_summary_stops_and_scan_is_repeated(self):
        self.responses = [self.reject, self.reject]
        with self.assertRaises(r.Failure):
            self.post()
        self.assertEqual(len(self.writes), 2)
        self.assertEqual(self.scan.call_count, 2)
        self.assertNotIn("comments", self.writes[-1])

    def test_fallback_scan_can_withhold_newly_rendered_paths(self):
        self.responses = [self.reject]
        self.scan.side_effect = [None, r.SecurityHold("blocked")]
        with self.assertRaises(r.SecurityHold):
            self.post()
        self.assertEqual(len(self.writes), 1)

    def test_unrelated_or_mixed_validation_errors_do_not_repeat(self):
        error = dict(resource="PullRequestReviewComment", field="line", code="invalid")
        self.assertTrue(p.inline_error(dict(errors=[error])))
        self.assertTrue(p.inline_error(dict(errors=["Diff hunk can't be blank", error])))
        self.assertFalse(p.inline_error(dict(errors=[error, "Body is invalid"])))
        self.assertFalse(p.inline_error(dict(errors=[dict(error, field="body")])))
        self.assertFalse(p.inline_error(dict(errors=["Validation Failed"])))
