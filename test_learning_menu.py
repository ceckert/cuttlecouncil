"""Offline projections for shared screens and owner-only feedback."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dashboard as d


class LearningMenu(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "jobs").mkdir()
        self.config = dict(
            providers=[], slugs={"reef": "demo/reef"}, planner="jev"
        )
        self.key = "e" * 64
        self.attempt = dict(
            id="b" * 64,
            provider="codex",
            model="gpt-test",
            role="correctness",
            seconds=32,
            chunk=1,
            source="PRIVATE",
            observations=[
                dict(id=self.key, severity="P1", evidence="PRIVATE", detail="PRIVATE")
            ],
        )
        self.job = dict(
            repo="reef",
            number=1,
            updated=50,
            head="c" * 40,
            status="posted",
            plan=dict(
                depth="high",
                reasons=["concurrency", "PRIVATE"],
                seats=[dict(role="correctness"), dict(role="regression")],
            ),
            reviewers=["codex"],
            passes=[self.attempt],
            findings=[dict(detail="PRIVATE")],
            skipped=[dict(role="regression", reason="PRIVATE")],
            chunks=1,
        )

    def write(self, n=1, **kw):
        path = self.root / "jobs" / f"{n}.json"
        path.write_text(json.dumps(self.job | dict(number=n) | kw))

    def test_optional_or_unreadable_history_preserves_job_and_role_gaps(self):
        self.write()
        for modules in (dict(judgments=None), {}):
            (self.root / "judgments.json").write_text("invalid")
            with patch.dict(sys.modules, modules):
                data = d.snapshot(self.root, self.config)
            self.assertNotIn("learning", data)
            self.assertIn("concurrency", data["history"][0]["decision"])
            self.assertIn("coverage unknown", data["history"][0]["decision"])
            self.assertIn("skipped regression", d.render(data))
            self.assertNotIn("PRIVATE", json.dumps(data))

    def test_grade_projection_redacts_claims_and_preserves_unknowns(self):
        import judgments

        self.write(context=dict(coverage=dict(percent=0)))
        judgments.command(self.root, ["suggest", self.key, "confirmed"])
        data = d.snapshot(self.root, self.config)
        self.assertEqual(data["performance"]["scores"][0]["precision"], "—")
        self.assertEqual(data["learning"]["planner"], "jev")
        self.assertIn("jev", data["learning"])
        self.assertEqual(data["learning"]["totals"], dict(finding=1, audit=1, graded=0))
        self.assertIn("coverage 0%", data["history"][0]["decision"])
        (item,) = data["learning"]["finding"]
        self.assertNotIn("model", item)
        self.assertEqual(item["suggestion"], "confirmed")
        self.assertEqual(item["revision"], 0)
        self.assertNotIn("PRIVATE", json.dumps(data))
        self.assertNotIn(self.key, d.waybar(data)["tooltip"])
        args = ["grade", item["id"], "incorrect", str(item["revision"]), "confirm"]
        judgments.command(self.root, args)
        with self.assertRaises(ValueError):
            judgments.command(self.root, args)
        data = d.snapshot(self.root, self.config)
        self.assertEqual(data["learning"]["graded"][0]["label"], "incorrect")
        self.assertEqual(data["learning"]["totals"], dict(finding=0, audit=1, graded=1))
        (score,) = data["performance"]["scores"]
        self.assertTrue(score["precision"].startswith("0% ("))
        self.assertEqual(score["graded"], 1)
        self.assertEqual(score["latency"], "32s")
        self.assertEqual(score["recall"], "—")
        self.assertIn("Routing · Jev", d.waybar(data)["tooltip"])
        self.assertIn("Grades ·", d.waybar(data)["tooltip"])
        self.assertIn("1/2 passes", d.render(data))

    def test_bounded_samples_keep_audits_and_filter_unregistered_repos(self):
        for n in range(1, 112):
            self.write(
                n,
                passes=[
                    self.attempt
                    | dict(
                        id=f"{n:064x}",
                        observations=[dict(id=f"{n+1000:064x}", severity="P1")],
                    )
                ],
            )
        self.write(123, repo="removed")
        self.write(124, status="running")
        data = d.snapshot(self.root, self.config)
        self.assertEqual(data["performance"]["jobs"], 100)
        self.assertEqual(data["performance"]["completed"], 100)
        self.assertEqual(data["active"], 1)
        self.assertEqual(
            data["learning"]["totals"], dict(finding=100, audit=100, graded=0)
        )
        self.assertEqual(len(data["learning"]["finding"]), 12)
        self.assertEqual(len(data["learning"]["audit"]), 12)
