"""Synthetic, automatically measured held families."""
import json
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audits
import autogrades
import families
import judgments
import test_autogrades


class Controls(unittest.TestCase):
    setUp = test_autogrades.Automatic.setUp
    run_for = test_autogrades.Automatic.run_for
    report = test_autogrades.Automatic.report
    refresh = test_autogrades.Automatic.refresh

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.org",
             "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
            cwd=self.repo, text=True,
        ).strip()

    def commit(self, value):
        (self.repo / "package.json").write_text(value)
        self.git("add", "package.json")
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def draw(self, payload="{}", claims=()):
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.settings["repos"]["demo"] = str(self.repo)
        audits.store(self.root, self.settings, "settings.json")
        self.job.update(
            merge_base=self.commit('{"version":"1"}'),
            head=self.commit(payload),
            status="posted" if claims else "clear",
            passes=[self.run_for("c", "correctness", list(claims))],
        )
        self.report()
        audits.store(self.root / "jobs", self.job, "job.json")
        with patch.object(families, "lane", return_value="holdout"):
            families.collect(self.root)
        self.events = []

    def results(self):
        self.assertFalse(self.refresh())
        result = families.command(self.root, [])["holdout"]
        self.assertEqual(result["matched"], 0)
        self.assertIsNone(result["recall"])
        counts = autogrades.summary(self.root)["holdout"]
        self.assertEqual(counts, result["automatic"])
        self.assertNotIn(self.job["head"], json.dumps(counts))
        self.assertNotIn("package.json", json.dumps(counts))
        return counts

    def test_proves_scoped_clean_and_invalidates_missing_answer(self):
        self.draw()
        self.assertEqual(self.results()["clean"], 1)
        (self.root / ("c" * 64 + ".review.json")).unlink()
        self.assertEqual(self.results()["unscored"], 1)
        self.assertFalse(judgments.history(self.root))

    def test_silent_invalid_manifest_is_a_miss(self):
        self.draw('{"bad":}')
        self.assertEqual(self.results()["missed"], 1)
        self.job["scope"]["mode"] = "incremental"
        self.assertEqual(self.results()["unscored"], 1)

    def test_exact_claim(self):
        self.draw("{", [dict(self.claim, path="package.json", detail="Invalid JSON.")])
        self.assertEqual(self.results()["caught"], 1)

    def test_ambiguity(self):
        self.draw("{}", [dict(self.claim, path="package.json")])
        self.assertEqual(self.results()["unscored"], 1)

    def test_false_alert_and_manual_lock(self):
        self.draw("{}", [dict(self.claim, path="package.json", detail="Invalid JSON.")])
        self.assertEqual(self.results()["false_alerts"], 1)
        families.command(self.root, ["lock", "c"*64, "clean", "f"*64, "confirm"])
        self.assertEqual(self.results()["unscored"], 1)

    def test_bad_baseline_and_duplicate_fields_are_unknown(self):
        self.draw('{"a":2,"a":3}')
        self.assertEqual(self.results()["unscored"], 1)
        after = self.commit('{"a":3}')
        with self.assertRaises(ValueError):
            families.contract(self.repo, self.job["head"], after, 1)

    def test_gitlink_mismatch_and_structured_mechanism(self):
        self.draw()
        def commit(a, b):
            self.git("update-index", "--add", "--cacheinfo", "160000," + a*40 + ",engine")
            (self.repo / "pin.json").write_text(json.dumps(dict(engineSha=b*40)))
            self.git("add", "pin.json")
            self.git("commit", "-qm", "link")
            return self.git("rev-parse", "HEAD")

        before, after = commit("a", "a"), commit("b", "c")
        broken, phrases = families.contract(self.repo, before, after, 2)
        self.assertTrue(broken)
        self.assertIsNone(autogrades.pin_contract(self.repo, before, after))
        claim = dict(self.claim, path="pin.json", detail=(
            "When checking the pin. Expected matching revisions. Instead "
            "engineSha differs from the engine gitlink. Impact stale pin. Fix sync both."
        ))
        self.assertTrue(families.contract_vote(phrases, [claim]))
        self.assertIsNone(families.contract_vote(phrases, [dict(claim, path="other")]))
        self.assertIsNone(families.contract_vote(phrases, [claim, claim]))

    def test_repair_is_never_independent_truth(self):
        self.draw("{}", [self.claim])
        self.events = [dict(self.event, id=self.job["passes"][0]["observations"][0]["id"],
                            proof=dict(self.proof, before_sha=self.job["head"]))]
        counts = self.results()
        self.assertEqual(counts["repair_catches"], 1)
        self.assertEqual(counts["caught"], 0)
        self.assertEqual(counts["unscored"], 1)

    def test_reuse_contract_and_respect_retry_budget(self):
        self.draw()
        with patch.object(families, "contract", side_effect=OSError) as check:
            for _ in range(2):
                self.assertEqual(self.results()["unscored"], 1)
            check.assert_called_once()
        with patch.object(families.time, "time", return_value=time.time()+7200):
            self.assertEqual(self.results()["clean"], 1)
        with patch.object(families, "contract", side_effect=AssertionError):
            self.assertEqual(self.results()["clean"], 1)
