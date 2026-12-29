"""Presentation-only overlap checks on invented reviews."""

from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import publish
import review


class ReportPairs(unittest.TestCase):
    def setUp(self):
        self.first = dict(
            path="cart.py",
            line=12,
            severity="P1",
            detail="When a delivery arrives during a cart update. Expected current quantities. "
            "Instead the stale snapshot replaces the cart. Impact pending quantities are lost. "
            "Fix retry the update.",
        )
        self.other = dict(
            self.first,
            severity="P2",
            detail="When a cart update overlaps a delivery. Expected updated quantities. "
            "Instead a stale snapshot replaces the latest cart. Impact pending quantities are lost on refresh. "
            "Fix check the *revision*.",
        )

    def make(self, *items):
        claims, passes = [], []
        for i, item in enumerate(items):
            obs = dict(id=str(i), evidence=str(item["line"]), severity=item["severity"])
            claims.append((item, obs, True))
            passes.append(
                dict(
                    id=str(i),
                    verified=True,
                    role=str(i),
                    context="patch",
                    chunk=1,
                    observations=[obs],
                )
            )
        findings, defects = publish.defect_report(claims, {})
        return dict(findings=findings, defects=defects, passes=passes)

    def test_one_visible_group_both_ratings_and_evidence(self):
        job = self.make(self.other, self.first)
        before = deepcopy(job)
        inline, digest = publish.receipt_groups(job, [], job["findings"])
        self.assertFalse(inline)
        self.assertEqual(len(digest), 1)
        text = publish.digest_text(digest)
        self.assertIn("P1", text)
        self.assertIn("P2", text)
        self.assertIn("Possible overlap", text)
        self.assertIn("retry the update", text)
        self.assertIn(r"check the \*revision\*", text)
        self.assertEqual(job, before)

    def test_unrelated_or_ambiguous_stay_independent(self):
        for second in [
            dict(self.other, path="basket.py"),
            dict(self.other, line=37),
            dict(self.other, detail="Legacy unstructured report."),
            dict(
                self.other,
                detail=self.other["detail"].replace("overlaps", "never overlaps"),
            ),
            dict(
                self.other,
                detail=self.other["detail"].replace("a delivery", "3 deliveries"),
            ),
            dict(
                self.other,
                detail=self.other["detail"].replace(
                    "pending quantities are lost on refresh", "the screen freezes"
                ),
            ),
        ]:
            with self.subTest(second=second):
                job = self.make(self.first, second)
                self.assertEqual(
                    publish.receipt_groups(job, [], job["findings"])[1], job["findings"]
                )
        job = self.make(self.first, self.other, dict(self.other, line=14))
        self.assertEqual(len(publish.receipt_groups(job, [], job["findings"])[1]), 3)

    def test_provenance_required(self):
        for change in [
            dict(verified=False),
            dict(role="0"),
            dict(context="other"),
            dict(chunk=2),
        ]:
            job = self.make(self.first, self.other)
            job["passes"][1].update(change)
            self.assertEqual(
                len(publish.receipt_groups(job, [], job["findings"])[1]), 2
            )
        for field in ("passes", "defects"):
            job = self.make(self.first, self.other)
            del job[field]
            self.assertEqual(
                len(publish.receipt_groups(job, [], job["findings"])[1]), 2
            )

    def test_adjacent_locations_and_budget(self):
        job = self.make(self.first, dict(self.other, line=18, severity="P1"))
        _, digest = publish.receipt_groups(job, [], job["findings"])
        self.assertEqual(len(digest), 1)
        text = publish.digest_text(digest)
        for loc in ("cart.py:12", "cart.py:18"):
            self.assertIn(loc, text)
        with patch.object(publish, "SUMMARY_BYTES", 250):
            text = publish.digest_text(digest)
            self.assertIn("Shortened", text)
            self.assertIn("cart.py:18", text)
            self.assertIn("cart.py:12", text)

    def test_inline_boundary(self):
        job = self.make(self.first, self.other)
        inline, digest = publish.receipt_groups(job, [self.first], [self.other])
        self.assertEqual(len(inline), 1)
        self.assertFalse(digest)
        self.assertIn("Possible overlap", publish.review_detail(inline[0]))
        job = self.make(self.first, dict(self.other, line=20))
        self.assertEqual(
            publish.receipt_groups(job, job["findings"], []), (job["findings"], [])
        )

    def test_post_scans_all_reports_and_keeps_both_ratings(self):
        job = self.make(self.first, self.other)
        job.update(repo="toy", number=1, head="a" * 40, reviewers=["mock"])
        account = dict(login="owner")
        repo = dict(full_name="owner/toy")
        pr = dict(
            number=1,
            user=account,
            state="open",
            draft=False,
            head=dict(sha=job["head"], repo=repo),
            base=dict(repo=repo),
        )
        receipt = dict(state="COMMENTED", commit_id=job["head"], html_url="posted")
        with patch.object(
            publish, "api", side_effect=[account, [[]], pr, receipt]
        ) as api, patch.object(review, "scan") as scan:
            self.assertEqual(publish.post(job, "owner/toy"), "posted")
            for row in job["findings"]:
                self.assertIn(row["detail"], scan.call_args.args[0])
            (comment,) = api.call_args.args[1]["comments"]
            self.assertIn("P1", comment["body"])
            self.assertIn("Possible overlap · P2", comment["body"])
            self.assertIn("check the", comment["body"])
        with patch.object(
            publish, "api", side_effect=[account, [[]]]
        ) as api, patch.object(
            review, "scan", side_effect=review.SecurityHold("blocked")
        ):
            with self.assertRaises(review.SecurityHold):
                publish.post(job, "owner/toy")
            self.assertEqual(api.call_count, 2)

    def test_similar_trigger_different_outcome_and_conflicting_inputs(self):
        for phrase, opposite in [
            ("enabled", "disabled"),
            ("true", "false"),
            ("200", "500"),
        ]:
            first = dict(
                self.first,
                detail=self.first["detail"].replace("a delivery", phrase + " delivery"),
            )
            other = dict(
                self.other,
                detail=self.other["detail"].replace(
                    "a delivery", opposite + " delivery"
                ),
            )
            job = self.make(first, other)
            self.assertEqual(
                len(publish.receipt_groups(job, [], job["findings"])[1]), 2
            )

    def test_one_report_spells_out_feature_context(self):
        second = dict(
            self.other,
            detail=self.other["detail"].replace(
                "a delivery", "a delivery with shipping enabled"
            ),
        )
        job = self.make(self.first, second)
        _, groups = publish.receipt_groups(job, [], job["findings"])
        self.assertEqual(len(groups), 1)
        self.assertIn("shipping enabled", publish.digest_text(groups))

    def test_inline_and_summary_share_a_pair_on_nearby_lines(self):
        other = dict(self.other, line=18)
        job = self.make(self.first, other)
        inline, digest = publish.receipt_groups(job, [self.first], [other])
        self.assertFalse(digest)
        self.assertEqual(inline[0]["line"], 12)
        self.assertIn("cart.py:18", publish.review_detail(inline[0]))
        self.assertIn("P2", publish.review_detail(inline[0]))
        # A higher priority report cannot disappear under a lower one.
        self.assertEqual(
            publish.receipt_groups(job, [other], [self.first]), ([other], [self.first])
        )

    def transition_pair(self, change, action, offset=0):
        first = dict(
            self.first,
            detail=self.first["detail"].replace(
                "a delivery arrives", "a delivery arrives and " + change
            ),
        )
        other = dict(
            self.other,
            line=self.first["line"] + offset,
            detail=self.other["detail"].replace(
                "a delivery", "a delivery and an operator " + action
            ),
        )
        return first, other

    def test_mixed_priority_transition_both_directions_and_orders(self):
        for change, action in [
            ("shipping_enabled transitions from true to false", "disables shipping"),
            ("shippingEnabled changes from false to true", "enables the shipping"),
            (
                "var.shipping_enabled transitions from true to false after settings switches express_mode_enabled to false",
                "disables the express shipping",
            ),
        ]:
            high, low = self.transition_pair(change, action)
            for items in ((low, high), (high, low)):
                with self.subTest(change=change, first=items[0]["severity"]):
                    job = self.make(*items)
                    original = deepcopy(job)
                    inline, digest = publish.receipt_groups(job, [], job["findings"])
                    self.assertEqual(digest, [dict(high, overlap=low)])
                    self.assertEqual(job, original)
                    self.assertFalse(inline)
                    inline, digest = publish.receipt_groups(job, [high], [low])
                    self.assertFalse(digest)
                    self.assertIn(
                        "Possible overlap · P2", publish.review_detail(inline[0])
                    )
            # Priority can also be higher on the prose version.
            a, b = dict(high, severity="P3"), dict(low, severity="P1")
            job = self.make(a, b)
            self.assertEqual(
                publish.receipt_groups(job, [], job["findings"])[1],
                [dict(b, overlap=a)],
            )

    def test_transition_does_not_erase_other_guards(self):
        change = "shipping_enabled transitions from true to false"
        for left, right, offset in [
            (change, "enables shipping", 0),
            (change, "disables billing", 0),
            (change, "disables express shipping", 0),
            (
                change + " after settings switches express_mode_enabled to true",
                "disables express shipping",
                0,
            ),
            (
                change + " after settings switches express_alerts_enabled to false",
                "disables express shipping",
                0,
            ),
            (
                change + " after settings switches express_mode_enabled to false",
                "disables shipping",
                0,
            ),
            (change, "disables shipping", 1),
            (change + " on day 3", "disables shipping on day 4", 0),
            (change + " when paid is true", "disables shipping", 0),
            (change + " while tracking is false", "disables shipping", 0),
            (change, "never disables shipping", 0),
            (change, "doesn't disable shipping", 0),
            (change, "disables shipping and enables handling", 0),
            (change, "shipping_enabled transitions from false to true", 0),
            ("disables shipping", "enables shipping", 0),
            (
                "shipping_disabled transitions from true to false",
                "disables shipping",
                0,
            ),
            ("shipping_enabled is false", "disables shipping", 0),
        ]:
            with self.subTest(left=left, right=right, offset=offset):
                job = self.make(*self.transition_pair(left, right, offset))
                self.assertEqual(
                    len(publish.receipt_groups(job, [], job["findings"])[1]), 2
                )

    def test_priority_rubric(self):
        self.assertIn("P1", review.PROMPT)
        self.assertIn("reachable", review.PROMPT)
        self.assertIn("pre-existing", review.PROMPT)
        self.assertNotIn('"severity":"P1"', review.PROMPT)
