"""End-to-end local family sampling, using synthetic jobs and cached answers."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audits
import evaluation
import judgments
import updates


class Families(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "jobs").mkdir()
        self.id = "a" * 64
        self.proof = "d" * 64
        self.claim = dict(path="toy", line=3, severity="P1", detail="Original claim")
        self.obs = audits.fingerprint([self.id, 0, self.claim])
        self.job = dict(
            repo="toy",
            number=1,
            head="a" * 40,
            updated=12,
            status="posted",
            findings=[self.claim],
            defects=[dict(observations=[self.obs])],
            passes=[
                dict(
                    id=self.id,
                    digest="b" * 64,
                    role="correctness",
                    provider="codex",
                    chunk=1,
                    model="toy",
                    seconds=2,
                    context="c" * 64,
                    verified=True,
                    cached=False,
                    observations=[dict(id=self.obs, index=0)],
                )
            ],
        )
        self.cache = self.root / ("b" * 64 + ".review.json")
        self.write()

    def write(self):
        (self.root / "jobs" / "one.json").write_text(json.dumps(self.job))
        self.cache.write_text(
            json.dumps(dict(attempt_id=self.id, findings=self.job["findings"]))
        )

    def call(self, *args):
        return evaluation.command(self.root, ["families", *args])

    def draw(self):
        import families

        with patch.object(families, "lane", return_value="holdout"):
            audits.collect(self.root)

    def test_freeze_and_blind_match(self):
        self.assertIn("families.py", updates.RUNTIME)
        import review

        self.job.update(
            chunks=2,
            hint_contexts={"1": "c" * 64},
            review_version=review.REVIEW_VERSION,
        )
        audits.command(self.root, ["cross-chunk", "2"])
        self.write()
        self.draw()
        self.assertTrue(audits.load(self.root)["cross_chunk"])
        self.assertFalse(audits.load(self.root)["items"])
        queue = self.call("queue")
        self.assertEqual(len(queue), 1)
        self.assertEqual(queue[0]["id"], self.id)
        for field in (
            "findings",
            "observations",
            "model",
            "status",
            "report",
            "label",
            "provider",
        ):
            self.assertNotIn(field, json.dumps(queue))
        with self.assertRaises(ValueError):
            self.call("reveal", self.id)
        self.call("lock", self.id, "positive", self.proof, "confirm")
        with self.assertRaises(ValueError):
            self.call("lock", self.id, "clean", self.proof, "confirm")
        answer = self.call("reveal", self.id)
        self.assertEqual(answer["report"], [self.claim])
        self.assertIsNone(self.call()["holdout"]["recall"])
        with self.assertRaises(ValueError):
            self.call("match", self.id, "2", "1", "confirm")
        self.call("match", self.id, "1", "1", "confirm")
        result = self.call()["holdout"]
        self.assertEqual(result["verified_per_100"], 100)
        self.assertEqual(result["recall"], 1)
        self.assertLess(result["recall_95"][0], 0.3)
        self.assertFalse(result["enough_evidence"])
        self.assertFalse(judgments.history(self.root))
        judgments.save(self.root, self.id, "caught")
        self.assertFalse(evaluation.command(self.root, ["seeds"]))
        self.assertFalse(audits.pools_for(self.root, False)[0]["audit"])
        self.cache.write_text("{}")
        self.assertEqual(self.call()["holdout"]["missing"], 1)
        self.assertIsNone(self.call()["holdout"]["verified_per_100"])

    def test_silence_repeat_push_and_missing(self):
        self.job.update(status="clear", findings=[], defects=[])
        self.job["passes"][0]["observations"] = []
        self.write()
        self.draw()
        self.draw()
        self.call("lock", self.id, "clean", self.proof, "confirm")
        self.call("match", self.id, "clean", "clean", "confirm")
        self.assertEqual(self.call()["holdout"]["false_alert_rate"], 0)
        self.job.update(head="f" * 40, updated=13)
        self.job["passes"][0]["id"] = "e" * 64
        self.write()
        self.draw()
        self.assertEqual(self.call()["holdout"]["families"], 1)
        self.assertEqual(self.call()["holdout"]["missing"], 1)
        self.assertIsNone(self.call()["holdout"]["false_alert_rate"])

    def test_original_verified_only(self):
        for field, value in (("cached", True), ("verified", False)):
            self.job["passes"][0][field] = value
            self.write()
            self.draw()
            self.assertFalse(self.call("queue"))
            self.job["passes"][0][field] = not value

    def test_later_fix_is_separate_from_blind_labels(self):
        judgments.record_repro(
            self.root, self.obs, "confirmed", "a" * 40, "b" * 40, 1, 0, self.proof
        )
        self.assertEqual(self.call("backtest")["represented"], 1)
        self.job["head"] = "e" * 40
        self.write()
        self.assertEqual(self.call("backtest")["verified"], 0)

    def test_legacy_collision_is_not_a_proven_miss(self):
        judgments.record_repro(
            self.root, self.obs, "confirmed", "a" * 40, "b" * 40, 1, 0, self.proof
        )
        del self.job["defects"]
        self.write()
        self.assertEqual(self.call("backtest")["represented"], 1)
        self.job["findings"] = [dict(self.claim, detail="Different")]
        (self.root / "jobs" / "one.json").write_text(json.dumps(self.job))
        result = self.call("backtest")
        self.assertEqual(result["legacy_collisions"], 1)
        self.assertEqual(result["unlinked"], 0)
        self.draw()
        self.job.update(defects=[], head="f" * 40)
        self.write()
        self.draw()
        self.assertFalse(self.call("queue"))

    def test_multi_target_no_double_credit_and_fixed_benchmark(self):
        self.draw()
        self.call("lock", self.id, "positive", self.proof + "," + "5" * 64, "confirm")
        with self.assertRaises(ValueError):
            self.call("match", self.id, "1,absent", "1,1", "confirm")
        self.call("match", self.id, "1,absent", "absent,1", "confirm")
        result = self.call("benchmark", "1")
        self.assertEqual(
            (result["dropped"], result["rescued"], result["recall"]), (1, 1, 0)
        )
        self.assertEqual(result["verified_per_100"], 100)
        self.job.update(number=3, head="f" * 40)
        self.job["passes"][0].update(id="f" * 64, digest="e" * 64)
        (self.root / "jobs" / "two.json").write_text(json.dumps(self.job))
        self.draw()
        self.assertEqual(result, self.call("benchmark", "1"))
        self.assertEqual(self.call()["holdout"]["families"], 2)
        self.assertIsNone(self.call()["holdout"]["verified_per_100"])

    def test_changed_report_cannot_be_matched(self):
        self.draw()
        self.call("lock", self.id, "clean", self.proof, "confirm")
        self.job["findings"] = []
        self.write()
        with self.assertRaises(ValueError):
            self.call("match", self.id, "false-alert", "clean", "confirm")
