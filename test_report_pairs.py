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

    def test_listing_failure_during_real_execution(self):
        left = dict(
            self.first,
            detail=(
                "When listing CronJobs fails during parking. Expected an error. Instead the script discards the error and assumes an empty result. Impact parking continues without suspending scheduled tasks and wake leaves jobs suspended. Fix propagate errors."
            ),
        )
        right = dict(
            self.other,
            detail=(
                "When running without dry-run and listing CronJobs fails during parking. Expected the lookup to abort. Instead the exit status is discarded and the list appears empty. Impact wake leaves jobs suspended and parking continues without suspending scheduled tasks. Fix check errors."
            ),
        )
        for a, b in ((left, right), (right, left)):
            job = self.make(a, b)
            self.assertEqual(
                len(publish.receipt_groups(job, [], job["findings"])[1]), 1
            )
        for old, new in [
            ("dry-run", "confirmation"),
            ("dry-run", "dry-run or in dry-run"),
            ("dry-run", "dry-run and without logging"),
            ("fails", "succeeds"),
            ("is discarded", "is never discarded"),
            ("CronJobs", "Deployments"),
            ("without suspending scheduled", "after suspending scheduled"),
        ]:
            job = self.make(left, dict(right, detail=right["detail"].replace(old, new)))
            self.assertEqual(
                len(publish.receipt_groups(job, [], job["findings"])[1]), 2
            )

        for a, b in [
            (left, dict(right, line=right["line"] + 1)),
            (
                dict(
                    left, detail=left["detail"].replace("during parking", "in dry-run")
                ),
                right,
            ),
            (
                dict(left, detail=left["detail"].replace("error and", "error 403 and")),
                dict(
                    right,
                    detail=right["detail"].replace("exit status", "exit status 503"),
                ),
            ),
        ]:
            job = self.make(a, b)
            self.assertEqual(
                len(publish.receipt_groups(job, [], job["findings"])[1]), 2
            )

    def test_plan_halt_and_disable_direction(self):
        a = dict(
            self.first,
            path="env/qa/main.tfvars",
            line=5,
            detail=(
                "When a previously enabled configuration includes a parcel bucket. Expected a safe upgrade. Instead disabling the default schedules destruction that Terraform rejects due to prevent_destroy. Impact the QA plan cannot proceed. Fix preserve the resource."
            ),
        )
        b = dict(
            self.other,
            path="module/main.tf",
            line=75,
            detail=(
                "When the setting goes from true to false in env/qa/main.tfvars and QA has a parcel bucket. Expected a safe upgrade. Instead the lifecycle schedules destruction despite prevent_destroy. Impact the Terraform plan halts in QA because changing an alias does not help. Fix keep storage."
            ),
        )

        def count(a, b):
            job = self.make(a, b)
            return len(publish.receipt_groups(job, [], job["findings"])[1])

        self.assertEqual(count(a, b), 1)
        self.assertEqual(count(b, a), 1)
        self.assertEqual(
            count(a, dict(b, detail=b["detail"].replace("halts", "remains blocked"))),
            1,
        )
        for old, new in [
            ("from true to false", "from false to true"),
            ("from true to false", "from true to false and back to true"),
            ("halts in QA because", "halts in PROD because QA"),
            ("halts", "never halts"),
            ("halts", "does not halt"),
            ("QA", "TEST"),
            ("parcel bucket", "credit account"),
        ]:
            self.assertEqual(count(a, dict(b, detail=b["detail"].replace(old, new))), 2)
        self.assertEqual(
            count(
                dict(a, detail=a["detail"].replace("cannot proceed", "can proceed")), b
            ),
            2,
        )

    def test_dependent_priority(self):
        self.assertIn("deployment inventory", review.PROMPT)
        self.assertIn("supported prior state", review.PROMPT)
        self.assertIn("concrete prerequisite", review.PROMPT)

    def test_adjacent_audit_write(self):
        first = dict(
            self.first,
            detail=(
                "When a shipment audit write fails after SaveShipment and orderRef.Update succeed at the warehouse. Expected a recoverable shipment. "
                "Instead the handler returns HTTP 500 with the shipment already committed. Impact a retry records a failed shipment audit with identical values. Fix record the intent."
            ),
        )
        second = dict(
            first,
            line=13,
            detail=(
                "When SaveShipment and orderRef.Update at line 91 succeed at the warehouse and writeAudit fails. Expected a recoverable shipment. "
                "Instead the handler commits the shipment and returns 500. Impact a failed shipment retry records an audit where before equals after. Fix use a transaction."
            ),
        )
        job = self.make(second, first)
        self.assertEqual(len(publish.receipt_groups(job, [], job["findings"])[1]), 1)
        for word, change in [
            ("line 91", "quantity 91"),
            ("line 91", "line 91 after 3 failures"),
            ("500", "409"),
            ("commits", "never commits"),
            ("equals", "differs from"),
            ("orderRef", "basketRef"),
            ("writeAudit", "readInvoice"),
            ("SaveShipment", "CancelShipment"),
        ]:
            with self.subTest(change=change):
                job = self.make(
                    first, dict(second, detail=second["detail"].replace(word, change))
                )
                self.assertEqual(
                    len(publish.receipt_groups(job, [], job["findings"])[1]), 2
                )

    def test_verified_cross_file_lifecycle_paths(self):
        a = dict(
            self.first,
            path="env/qa/release.tfvars",
            line=2,
            detail=(
                "When QA has the previous enabled configuration and its protected shipping bucket remains in state. Expected a safe upgrade. "
                "Instead disabling storage requests destruction that Terraform rejects because of prevent_destroy. Impact the QA plan is blocked. Fix keep the default."
            ),
        )
        b = dict(
            self.other,
            path="modules/storage/main.tf",
            line=187,
            detail=(
                "When storage_enabled is set to false in env/qa/release.tfvars against QA state with a shipping bucket. Expected a safe upgrade. "
                "Instead Terraform schedules destruction despite prevent_destroy. Impact the QA plan is blocked. Fix retain the bucket."
            ),
        )
        for rows in [(a, b), (b, a)]:
            job = self.make(*rows)
            inline, summary = publish.receipt_groups(job, [], job["findings"])
            self.assertEqual(len(summary), 1)
            self.assertIn("Linked findings", publish.digest_text(summary))
            self.assertIn("modules/storage/main.tf:187", publish.digest_text(summary))
            self.assertEqual(len(job["defects"]), 2)
            self.assertEqual(
                len(publish.receipt_groups(job, job["findings"], [])[0]), 1
            )
        job = self.make(
            dict(a, detail=a["detail"].replace("shipping bucket", "storage key")),
            dict(b, detail=b["detail"].replace("shipping bucket", "storage KMS key")),
        )
        self.assertEqual(len(publish.receipt_groups(job, [], job["findings"])[1]), 1)
        for word, change in [
            ("env/qa/", "tmp/env/qa/"),
            ("release.tfvars", "release.tfvars.old"),
            ("shipping bucket", "queue topic"),
            ("false", "true"),
            ("QA plan", "PROD plan"),
            ("is blocked", "is not blocked"),
            ("prevent_destroy", "create_before_destroy"),
        ]:
            with self.subTest(change=change):
                job = self.make(a, dict(b, detail=b["detail"].replace(word, change)))
                self.assertEqual(
                    len(publish.receipt_groups(job, [], job["findings"])[1]), 2
                )
        for change in [
            dict(role="0"),
            dict(verified=False),
            dict(context="another"),
            dict(chunk=3),
        ]:
            job = self.make(a, b)
            job["passes"][1].update(change)
            self.assertEqual(
                len(publish.receipt_groups(job, [], job["findings"])[1]), 2
            )
        job = self.make(a, b, dict(b, line=199))
        self.assertEqual(len(publish.receipt_groups(job, [], job["findings"])[1]), 3)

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
        ) as api, patch.object(review, "scan") as scan, patch.object(
            publish, "github_anchors", return_value={(f["path"], f["line"]) for f in job["findings"]}
        ):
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
        ), patch.object(publish, "github_anchors", return_value=set()):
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

    def adjacent_claims(self):
        a = dict(
            self.first,
            line=27,
            detail=(
                "When a courier accepts a parcel and label printing fails after ReserveSlot succeeds. "
                "Expected booking and dispatch to commit together or restore the previous manifest. "
                "Instead the handler returns 503 label_queue_failed with a permanent reservation and a pending pickup. "
                "Impact the courier receives a failed request but the parcel still occupies a reserved slot. Fix retry."
            ),
        )
        b = dict(
            self.other,
            line=28,
            detail=(
                "When ReserveSlot succeeds and printing a shipping label fails. "
                "Expected atomic checkout or automatic recovery of the lost delivery window. "
                "Instead the handler reports HTTP 503 label_queue_failed although the booking was saved. "
                "Impact a failed parcel request leaves the courier with an orphan shipment, exhausting warehouse capacity. Fix reconcile."
            ),
        )
        return a, b

    def test_adjacent_reports_preserve_both_ratings_lines_and_details(self):
        high, low = self.adjacent_claims()
        for x, y in ((low, high), (high, low), (dict(high, severity="P2"), low)):
            job = self.make(x, y)
            before = deepcopy(job)
            for size in (0, 1, 2):
                ordered = sorted(job["findings"], key=lambda a: a["severity"])
                threads, rows = publish.receipt_groups(
                    job, ordered[:size], ordered[size:]
                )
                self.assertEqual(len(threads), int(size > 0))
                (group,) = threads + rows
                self.assertEqual(group["severity"], ordered[0]["severity"])
                self.assertEqual(group["line"], ordered[0]["line"])
                self.assertEqual(group["overlap"], ordered[1])
                self.assertEqual(ordered[0]["detail"], group["detail"])
                self.assertEqual(job, before)

    def test_adjacent_exception_requires_matched_cause_and_impact(self):
        high, low = self.adjacent_claims()
        for change in [
            dict(line=29),
            dict(path="carrier.py"),
            dict(detail=low["detail"].replace("ReserveSlot", "ReleaseSlot")),
            dict(
                detail=low["detail"].replace("label_queue_failed", "label_queue_full")
            ),
            dict(detail=low["detail"].replace("503", "409")),
            dict(
                detail=low["detail"].replace(
                    "ReserveSlot succeeds", "ReserveSlot never succeeds"
                )
            ),
            dict(
                detail=low["detail"].split(". Impact")[0]
                + ". Impact operator dashboard goes blank. Fix retry."
            ),
        ]:
            with self.subTest(change=change):
                job = self.make(high, dict(low, **change))
                self.assertEqual(
                    len(publish.receipt_groups(job, [], job["findings"])[1]), 2
                )

    def test_adjacent_match_rejects_ambiguity_and_unverified_roles(self):
        high, low = self.adjacent_claims()
        for field, value in [
            ("verified", False),
            ("role", "0"),
            ("chunk", 2),
            ("context", "other"),
        ]:
            job = self.make(high, low)
            job["passes"][1][field] = value
            self.assertEqual(
                len(publish.receipt_groups(job, [], job["findings"])[1]), 2
            )
        job = self.make(high, low, dict(low, line=26))
        self.assertEqual(len(publish.receipt_groups(job, [], job["findings"])[1]), 3)

    def test_adjacent_conflicts_override_similar_prose(self):
        first, _ = self.adjacent_claims()
        for term, replacement in [
            ("ReserveSlot", "ReleaseSlot"),
            ("label_queue_failed", "label_queue_full"),
            ("503", "409"),
        ]:
            second = dict(
                first, line=28, detail=first["detail"].replace(term, replacement)
            )
            job = self.make(first, second)
            self.assertEqual(
                len(publish.receipt_groups(job, [], job["findings"])[1]), 2
            )

    def test_adjacent_inline_pair_keeps_citations_and_thread_limit(self):
        high, low = self.adjacent_claims()
        third = dict(self.other, path="hub.py")
        fourth = dict(self.other, path="zones.py")
        job = self.make(high, low, third, fourth)
        inline, digest = publish.split_findings(job, [], None)
        self.assertEqual(len(inline), 3)
        threads, rows = publish.receipt_groups(job, inline, digest)
        self.assertEqual([t["path"] for t in threads], ["cart.py", "hub.py"])
        self.assertEqual(rows, [fourth])
        self.assertEqual(threads[0]["line"], high["line"])
        self.assertIn("cart.py:28", publish.review_detail(threads[0]))
        self.assertIn("label", publish.review_detail(threads[0]))

    def cache_reports(self):
        a = dict(
            self.first,
            line=17,
            severity="P3",
            detail=(
                "When a request has fetched a price from FetchQuote but not yet cached it, and InvalidatePrice runs in between. "
                "Expected price invalidation to force a new lookup. "
                "Instead the request unconditionally stores the earlier price after invalidation. "
                "Impact shoppers receive stale prices until the cache expires. Fix check the generation."
            ),
        )
        b = dict(
            self.other,
            line=17,
            detail=(
                "When a request misses the price cache and calls FetchQuote concurrently with InvalidatePrice. "
                "Expected the next request to refresh the price. "
                "Instead the resumed lookup unconditionally writes a stale price after invalidation. "
                "Impact stale prices reach shoppers until cache expiry. Fix prevent stale writes."
            ),
        )
        return a, b

    def coverage_reports(self):
        a = dict(
            self.first,
            path="exports_test.go",
            line=61,
            severity="P3",
            detail=(
                "When a regression test inspects invoice exports with obsolete currency columns in the archive. "
                "Expected the test to check every invoice export. "
                "Instead the exemption skips both file types in every folder. "
                "Impact regressions leaving obsolete currency columns are silently ignored. Fix tighten the exemption."
            ),
        )
        b = dict(
            self.other,
            path=a["path"],
            line=61,
            detail=(
                "When an invoice export includes a currency field from the old format. "
                "Expected the regression test to reject that archive. "
                "Instead the exemption skips both entries in every environment. "
                "Impact the test can pass while an invoice still uses an invalid layout. Fix check all exports."
            ),
        )
        return a, b

    def test_same_line_paraphrases_preserve_priority_and_observations(self):
        for pair in (self.cache_reports(), self.coverage_reports()):
            for order in (pair, pair[::-1]):
                with self.subTest(path=pair[0]["path"], first=order[0]["severity"]):
                    job = self.make(*order)
                    before = deepcopy(job)
                    _, rows = publish.receipt_groups(job, [], job["findings"])
                    self.assertEqual(rows, [dict(pair[1], overlap=pair[0])])
                    self.assertEqual(job, before)

    def test_cache_timing_keeps_negation_contradictions_and_other_operations(self):
        a, b = self.cache_reports()
        for left, right in [
            (a["detail"].replace("not yet cached", "never cached"), b["detail"]),
            (
                a["detail"].replace(
                    "not yet cached", "not yet cached or not persisted"
                ),
                b["detail"],
            ),
            (a["detail"], b["detail"].replace("InvalidatePrice", "InvalidateStock")),
            (a["detail"], b["detail"].replace("FetchQuote", "FetchStock")),
            (a["detail"], b["detail"].replace("misses", "hits")),
            (
                a["detail"].replace("FetchQuote", "EvictQuote"),
                b["detail"].replace("FetchQuote", "EvictQuote"),
            ),
            (
                a["detail"].replace(
                    "from FetchQuote but not yet cached it, and InvalidatePrice",
                    "from InvalidatePrice but not yet cached it, and FetchQuote",
                ),
                b["detail"],
            ),
            (
                a["detail"],
                b["detail"].replace("unconditionally writes", "never writes"),
            ),
            (a["detail"], b["detail"].replace("after invalidation", "after refresh")),
            (a["detail"], b["detail"].replace("concurrently with", "long after")),
            (
                a["detail"],
                b["detail"].replace("after invalidation", "before invalidation"),
            ),
            (
                a["detail"],
                b["detail"].replace(
                    "stale prices reach shoppers until cache expiry",
                    "fresh prices appear immediately",
                ),
            ),
        ]:
            with self.subTest(left=left, right=right):
                job = self.make(dict(a, detail=left), dict(b, detail=right))
                self.assertEqual(
                    len(publish.receipt_groups(job, [], job["findings"])[1]), 2
                )

    def test_test_gap_requires_both_omission_and_same_subject(self):
        a, b = self.coverage_reports()
        for term, other in [
            ("the test can pass while", "the test cannot pass while"),
            ("the test can pass while", "the test fails when"),
            (
                "the test can pass while an invoice",
                "the test can pass while a statement",
            ),
            ("skips", "includes"),
            ("skips", "never skips"),
            ("skips", "does not skip"),
            ("Expected the regression test", "Expected the exporter"),
        ]:
            with self.subTest(other=other):
                job = self.make(a, dict(b, detail=b["detail"].replace(term, other)))
                self.assertEqual(
                    len(publish.receipt_groups(job, [], job["findings"])[1]), 2
                )

    def test_same_line_paraphrases_need_unambiguous_verified_evidence(self):
        for a, b in (self.cache_reports(), self.coverage_reports()):
            for change in (dict(line=b["line"] + 1), dict(path="another.go")):
                job = self.make(a, dict(b, **change))
                self.assertEqual(
                    len(publish.receipt_groups(job, [], job["findings"])[1]), 2
                )
            job = self.make(a, b)
            job["passes"][1]["verified"] = False
            self.assertEqual(
                len(publish.receipt_groups(job, [], job["findings"])[1]), 2
            )
            job = self.make(
                a,
                b,
                dict(
                    b,
                    detail=b["detail"].replace("Expected the", "Expected usually the"),
                ),
            )
            self.assertEqual(
                len(publish.receipt_groups(job, [], job["findings"])[1]), 3
            )

    def test_same_line_missing_condition_and_partial_test_paraphrases(self):
        missing = (
            "When a room without a booking calendar reaches the reservation limit. "
            "Expected no further reservation date. Instead the early return preserves the booking time. "
            "Impact guests see an impossible future reservation. Fix clear the reservation date at the limit.",
            "When a room has no booking calendar and reaches its reservation limit. "
            "Expected a nil reservation date. Instead the early return forwards the room time unchanged. "
            "Impact a stale reservation is displayed. Fix clear the reservation date once at the limit.",
        )
        gap = (
            "When a renewal remains below the ceiling after a partial increase. "
            "Expected the next credit step. Instead the renewal test exercises only the full ceiling. "
            "Impact regressions in partial renewal can pass. Fix add an intermediate renewal test for the next credit step.",
            "When testing renewal with scheduled credits. "
            "Expected a case below the ceiling. Instead the renewal test only covers the full ceiling and leaves the partial step untested. "
            "Impact partial renewal regressions escape. Fix add a test for intermediate renewal with the next credit step.",
        )
        for pair, bad in (
            (
                missing,
                (
                    ("no booking calendar", "no booking request"),
                    ("no booking", "a booking"),
                ),
            ),
            (
                gap,
                (
                    ("partial renewal regressions", "unrelated failures"),
                    ("only covers", "never covers"),
                ),
            ),
        ):
            a, b = dict(self.first, detail=pair[0]), dict(self.other, detail=pair[1])
            for order in ((a, b), (b, a)):
                job = self.make(*order)
                _, rows = publish.receipt_groups(job, [], job["findings"])
                self.assertEqual(rows, [dict(a, overlap=b)])
            for source, edit in bad:
                with self.subTest(edit=edit):
                    job = self.make(
                        a, dict(b, detail=b["detail"].replace(source, edit))
                    )
                    self.assertEqual(
                        len(publish.receipt_groups(job, [], job["findings"])[1]), 2
                    )

    def test_distant_insert_and_cleanup_need_explicit_cross_reference(self):
        a = dict(
            self.first,
            detail=(
                "When a temporary clone insert request hits a network timeout after allocation succeeds. "
                "Expected deferred cleanup to delete each newly created clone using its label. "
                "Instead tracking begins only after the insert call returns without error as on line 31. "
                "Impact unused copies remain billable until manually removed. Fix record clone name before issuing the insert."
            ),
        )
        b = dict(
            self.other,
            line=31,
            detail=(
                "When storage accepts a temporary clone insert but loses the response through a dropped connection. "
                "Expected deferred cleanup to inspect every requested clone before returning. "
                "Instead the name is kept only after the insert call returns without error. "
                "Impact billable copies remain and accumulate on retries. Fix record the clone name before requesting insert."
            ),
        )
        for order in ((a, b), (b, a)):
            job = self.make(*order)
            rows, _ = publish.receipt_groups(job, job["findings"], [])
            self.assertEqual(rows, [dict(a, overlap=b, linked=True)])
            text = publish.review_detail(rows[0])
            self.assertIn("cart.py:31", text)
            self.assertIn("P2", text)
        for source, edit in (
            ("line 31", "line 32"),
            ("only after", "before"),
            ("billable", "free"),
        ):
            with self.subTest(edit=edit):
                job = self.make(dict(a, detail=a["detail"].replace(source, edit)), b)
                self.assertEqual(
                    len(publish.receipt_groups(job, [], job["findings"])[1]), 2
                )

    def test_adjacent_lost_reset_on_retry(self):
        left = dict(
            self.first,
            detail=(
                "When one tenant completes a profile update and a later import fails while opening an invalid index. "
                "Expected the first tenant cache reset to survive a retry. "
                "Instead the reset is recorded only in memory. An early exit skips cleanup and existing file change flags are false on retry. "
                "Impact shoppers keep stale cache fields such as product price and selection in saved baskets. "
                "Fix save the reset before the update."
            ),
        )
        right = dict(
            self.other, line=13,
            detail=(
                "When a tenant profile update fails after customer settings have been saved to permanent storage. "
                "Expected retry to finish the tenant cache reset. "
                "Instead no durable marker is recorded before committing changes. The file reset flag is false on retry. "
                "Impact clients keep stale cache fields including the product selection until the next delivery. "
                "Fix persist pending work."
            ),
        )

        def grouped(a, b):
            job = self.make(a, b)
            original = deepcopy(job)
            _, summary = publish.receipt_groups(job, [], job["findings"])
            self.assertEqual(job, original)
            return len(summary) == 1

        self.assertTrue(grouped(left, right))
        self.assertTrue(grouped(right, left))
        for old, new in (
            ("tenant profile update fails", "tenant profile update succeeds"),
            ("no durable marker", "a durable marker"),
            ("false on retry", "true on retry"),
            ("keep stale", "never keep stale"),
            ("tenant cache reset", "tenant billing reset"),
            ("tenant profile update fails", "disabled tenant profile update fails"),
        ):
            with self.subTest(new=new):
                self.assertFalse(grouped(left, dict(right, detail=right["detail"].replace(old, new))))
        negated = left["detail"].replace("only in memory", "not only in memory")
        self.assertFalse(grouped(dict(left, detail=negated), right))
        self.assertFalse(grouped(left, dict(right, line=14)))
        self.assertFalse(grouped(left, dict(right, path="other.py")))

    def test_migration_and_writer_evidence_contract(self):
        text = " ".join(review.PROMPT.split())
        for required in (
            "pre-existing", "retired", "outside the hunk", "defaults",
            "overlapping writers", "concurrency contract", "earlier return",
        ):
            self.assertIn(required, text)
        self.assertNotEqual(review.REVIEW_VERSION, "review-priority-v4")
        self.assertLessEqual(len(review.PROMPT.encode()), 2590)

    def test_priority_rubric(self):
        self.assertIn("P1", review.PROMPT)
        self.assertIn("reachable", review.PROMPT)
        self.assertIn("pre-existing", review.PROMPT)
        self.assertNotIn('"severity":"P1"', review.PROMPT)
