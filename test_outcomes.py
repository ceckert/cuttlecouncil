"""Offline, revision-bound feedback. No external providers."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.resolve()))
import outcomes as o


class Feedback(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        (self.root / "jobs").mkdir()
        self.cfg = dict(post_findings=True, slugs={"widget": "example/widget"})
        self.head = "a" * 40
        self.job = dict(
            kind="review",
            repo="widget",
            number=1,
            head=self.head,
            updated=999,
            status="clear",
            complete=True,
            scope={"mode": "full"},
            calls={"reviewer": 2},
            plan=dict(code_files=1, changed_lines=17, ci=dict(pending=1)),
            passes=[dict(id="c" * 64, observations=[dict(id="d" * 64)])],
        )
        self.path = self.root / f"jobs/widget-1-{self.head}.json"
        self.path.write_text(json.dumps(self.job))
        self.data = dict(
            nameWithOwner="example/widget",
            pullRequest=dict(
                number=1,
                headRefOid=self.head,
                headRepository=dict(nameWithOwner="example/widget"),
                state="MERGED",
                reviewDecision="APPROVED",
            ),
            object=dict(
                oid=self.head,
                statusCheckRollup=dict(
                    contexts=dict(
                        pageInfo=dict(hasNextPage=False),
                        nodes=[
                            dict(
                                __typename="CheckRun", name="unit", conclusion="SUCCESS"
                            )
                        ],
                    )
                ),
            ),
        )
        self.api = patch.object(
            o.publish, "_graphql", return_value={"r0": self.data}
        ).start()
        self.addCleanup(patch.stopall)

    def collect(self):
        o.collect(self.root, self.cfg, now=1200)

    def report(self):
        return o.report(self.root, self.cfg)

    def test_final_and_weak_signals_are_not_grades(self):
        self.collect()
        self.collect()
        self.api.assert_called_once()
        for _ in range(2):
            o.signal(self.root, self.cfg, "widget", "1", self.head, "redirected")
        for head, code in [(self.head, "raw customer message"), ("e" * 40, "accepted")]:
            with self.assertRaises(ValueError):
                o.signal(self.root, self.cfg, "widget", "1", head, code)
        report = self.report()
        total = report["total"]
        for key in (
            "ci_success",
            "pr_merged",
            "decision_approved",
            "agent_redirected",
            "ci_pending_at_review",
            "finding_unknown",
        ):
            self.assertEqual(total[key], 1)
        self.assertNotIn(self.head, json.dumps(report))
        self.assertFalse((self.root / "judgments.json").exists())
        self.assertEqual(json.loads(self.path.read_text()), self.job)
        self.assertEqual((self.root / o.FILE).stat().st_mode & 0o777, 0o600)

    def test_moved_pr_no_decision_truncated_ci_unknown(self):
        self.data["pullRequest"]["headRefOid"] = "e" * 40
        self.data["object"]["statusCheckRollup"]["contexts"]["pageInfo"][
            "hasNextPage"
        ] = True
        self.collect()
        t = self.report()["total"]
        self.assertEqual(t["ci_unknown"], 1)
        self.assertEqual(t["pr_moved"], 1)
        self.assertNotIn("decision_approved", t)

    def test_failed_query_backoff_and_holdout(self):
        self.api.side_effect = o.publish.r.Failure("offline")
        self.collect()
        self.collect()
        self.api.assert_called_once()
        self.assertEqual(self.report()["total"]["ci_unknown"], 1)
        with patch.object(
            o.families, "held", return_value={o.families.family(self.job)}
        ):
            self.assertEqual(self.report()["total"], {})
            self.assertEqual(self.report()["protected"], 1)

    def test_no_credit_for_stale_proof_or_replay(self):
        event = dict(
            id="d" * 64,
            source="verified_repro",
            label="confirmed",
            proof=dict(
                before_sha=self.head,
                after_sha="e" * 40,
                command_sha256="f" * 64,
                before_exit=1,
                after_exit=0,
            ),
        )
        with patch.object(o.j, "history", return_value=[event]):
            self.assertEqual(self.report()["total"]["verified_fixes"], 1)
            event["proof"]["before_sha"] = "b" * 40
            self.assertNotIn("verified_fixes", self.report()["total"])
            self.job["passes"][0]["cached"] = True
            self.path.write_text(json.dumps(self.job))
            self.assertNotIn("finding_unknown", self.report()["total"])

    def test_receipt_alone_never_counts_as_success(self):
        connection = self.data["object"]["statusCheckRollup"]["contexts"]
        connection["nodes"] = [
            dict(
                __typename="CheckRun",
                name="CuttleCouncil receipt",
                conclusion="SUCCESS",
            )
        ]
        self.collect()
        self.assertEqual(self.report()["total"]["ci_unknown"], 1)

    def test_forecast_waits_for_maturity_and_excludes_same_family(self):
        rows = [(0, "widget", i, "first", i < 5) for i in range(21)]
        rows.extend(
            [(o.DAY - 1, "widget", 24, "first", 1), (o.DAY, "widget", 0, "first", 0)]
        )
        score = o.forecast(rows, 2 * o.DAY)["brier"]["overall"]
        self.assertEqual(score["samples"], 1)
        self.assertEqual(score["baseline"], round((5 / 22) ** 2, 6))
        self.assertEqual(score["adaptive"], round(((4 + 10 * 5 / 22) / 30) ** 2, 6))
        self.assertEqual(o.forecast(rows, o.DAY - 1)["estimates"], [])

    def test_one_family_cannot_dominate_or_erase_its_earlier_hits(self):
        rows = [
            (0, "x", 1, "first", 1),
            (1, "x", 1, "first", 0),
            (2, "x", 2, "first", 0),
        ]
        result = o.forecast(rows, 2 * o.DAY)["estimates"][0]
        self.assertEqual(result["families"], 2)
        self.assertEqual(result["repo_rate"], 0.375)

    def test_privacy_and_terminal_backoff(self):
        self.collect()
        o.refresh(self.root, self.cfg)
        raw = (self.root / "feedback-trends.json").read_text()
        self.assertNotIn(self.head, raw)
        self.assertEqual(json.loads(raw)["mode"], "shadow")
        o.collect(self.root, self.cfg, now=1800)
        self.api.assert_called_once()
        self.data["object"]["oid"] = "b" * 40
        o.collect(self.root, self.cfg, now=1200 + o.DAY)
        self.assertEqual(self.report()["total"]["lookup_unavailable"], 1)

    def test_disabled_and_batch_limit(self):
        o.collect(self.root, dict(self.cfg, post_findings=False), now=1200)
        self.api.assert_not_called()
        for n in range(2, 10):
            (self.root / f"jobs/widget-{n}-{self.head}.json").write_text(
                json.dumps(dict(self.job, number=n))
            )
        self.assertEqual(o.collect(self.root, self.cfg, now=1200), 6)
        query, variables, timeout = self.api.call_args.args
        self.assertEqual(timeout, 5)
        self.assertEqual(len(variables), 24)
        self.assertNotIn(self.head, query)
        self.assertEqual(o.collect(self.root, self.cfg, now=1300), 3)

    def test_failure_pending_and_only_skipped(self):
        nodes = self.data["object"]["statusCheckRollup"]["contexts"]["nodes"]
        for state, expected in [
            ("FAILURE", "failure"),
            (None, "pending"),
            ("SKIPPED", "unknown"),
        ]:
            nodes[0]["conclusion"] = state
            self.assertEqual(
                o.checks(self.data["object"]["statusCheckRollup"]), expected
            )
