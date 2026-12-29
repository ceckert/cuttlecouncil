"""Offline priority checks with invented observations and remedies."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import outcomes
import publish
import review


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def example():
    descriptions = [
        "When the deploy baseline probe fails before a local deployment. Expected rollback of owned revisions only. Instead history selects an earlier deployed revision. Impact an unrelated release can be rolled back. Fix skip rollback without verified revision ownership.",
        "When a deployment captures the baseline and a concurrent deploy advances the release. Expected rollback of owned revisions only. Instead the revision check selects the previous release. Impact a healthy release can be rolled back. Fix restrict rollback to revisions the deployment is verified to own.",
    ]
    claims, passes = [], []
    for i, detail in enumerate(descriptions):
        item = dict(
            path="release.py", line=20 + i * 2, severity=f"P{i+1}", detail=detail
        )
        obs = dict(
            id=digest(detail),
            evidence=digest(str(item["line"])),
            severity=item["severity"],
        )
        claims.append((item, obs, True))
        passes.append(
            dict(
                id=digest(str(i)),
                role=str(i),
                chunk=1,
                verified=True,
                context=digest("context"),
                cached=False,
                observations=[obs],
            )
        )
    findings, defects = publish.defect_report(claims, {})
    return dict(
        kind="review",
        status="posted",
        complete=True,
        updated=123,
        head="a" * 40,
        repo="toy",
        number=1,
        review_version="v3",
        passes=passes,
        findings=findings,
        defects=defects,
    )


class Priority(unittest.TestCase):
    def test_severity_contract(self):
        self.assertIn("demonstrated", review.PROMPT)
        self.assertIn("worst case", review.PROMPT)
        self.assertNotEqual(review.REVIEW_VERSION, "review-priority-v2")

    def test_distinct_paths_one_remedy(self):
        job = example()
        before = deepcopy(job)
        rows = job["findings"]
        for inline, summary in [([], rows), (rows, []), (rows[:1], rows[1:])]:
            a, b = publish.receipt_groups(job, inline, summary)
            self.assertEqual(len(a + b), 1)
            text = publish.digest_text(a + b)
            self.assertIn("2 findings in 1 group**", text)
            self.assertIn("Shared remedy", text)
            self.assertNotIn("Possible overlap", text)
            for row in rows:
                self.assertIn(row["severity"], text)
                self.assertIn("release.py:" + str(row["line"]), text)
            self.assertEqual(len(a), int(bool(inline)))
        self.assertEqual(before, job)
        self.assertEqual(len(job["defects"]), 2)

    def test_named_remedy_needs_shared_mechanism_and_consequence(self):
        job = example()
        a, b = job["findings"]
        fix = "Fix call saveOrder only after validation succeeds."
        a["detail"] = (
            "When a delivery expires. Expected a retry. Instead saveOrder drops the update. Impact pending shipment records disappear. "
            + fix
        )
        b["detail"] = (
            "When a worker exits. Expected a warning. Instead saveOrder aborts the write. Impact pending shipment records disappear. "
            + fix
        )
        self.assertTrue(publish.receipt_groups(job, [], [a, b])[1][0]["shared_remedy"])
        with patch.object(publish, "SUMMARY_BYTES", 220):
            text = publish.digest_text(publish.receipt_groups(job, [], [a, b])[1])
            self.assertIn("release.py:20", text)
            self.assertIn("release.py:22", text)
        b["detail"] = b["detail"].replace("saveOrder aborts", "saveBasket aborts")
        self.assertEqual(len(publish.receipt_groups(job, [], [a, b])[1]), 2)
        # Incompatible recommendations must stay separate even when the
        # triggers are near each other and the damage is the same.
        b["detail"] = (
            b["detail"]
            .replace("saveBasket", "saveOrder")
            .replace("only after", "before")
        )
        self.assertEqual(len(publish.receipt_groups(job, [], [a, b])[1]), 2)

    def test_incompatible_and_unverified_remedies(self):
        for change in [
            dict(verified=False),
            dict(chunk=2),
            dict(context=digest("different")),
            dict(role="0"),
            dict(id=digest("0")),
        ]:
            job = example()
            job["passes"][1].update(change)
            self.assertEqual(
                len(publish.receipt_groups(job, [], job["findings"])[1]), 2
            )
        for replace in [
            "skip validation.",
            "never verify revision ownership before rollback.",
        ]:
            job = example()
            second = job["findings"][1]
            second["detail"] = second["detail"].split("Fix ")[0] + "Fix " + replace
            self.assertEqual(
                len(publish.receipt_groups(job, [], job["findings"])[1]), 2
            )


class Stability(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "jobs").mkdir()
        self.cfg = dict(slugs={"toy": "org/toy"})
        self.job = example()
        self.a, self.b = self.job["passes"]
        self.b["observations"][0]["evidence"] = self.a["observations"][0]["evidence"]
        self.job["defects"][0]["observations"] += self.job["defects"][1]["observations"]
        self.job["defects"] = self.job["defects"][:1]
        self.job["defects"][0]["reason"] = "equivalent"
        self.job["findings"] = self.job["findings"][:1]

    def bench(self, *jobs, remember=False):
        return outcomes.severity_benchmark(self.root, self.cfg, jobs, remember=remember)

    def test_verified_only_no_duplicate_votes_or_grades(self):
        data = self.bench(self.job, self.job)
        self.assertEqual(data["reviewer"], dict(compared=1, disagreed=1))
        self.assertEqual(data["repeat"]["compared"], 0)
        self.assertEqual(data["cases"][0]["match"], "equivalent")
        self.assertFalse((self.root / "judgments.json").exists())
        for change in (
            dict(cached=True),
            dict(verified=False),
            dict(id=self.a["id"]),
            dict(context=digest("other")),
        ):
            job = deepcopy(self.job)
            job["passes"][1].update(change)
            self.assertEqual(self.bench(job)["cases"], [])

    def test_repeat_replay_and_holdout(self):
        self.job["passes"] = [self.a]
        self.bench(self.job, remember=True)
        second = deepcopy(self.job)
        run = second["passes"][0]
        run["id"] = digest("new")
        obs = run["observations"][0]
        obs.update(id=digest("new finding"), severity="P3")
        second["defects"][0]["observations"] = [obs["id"]]
        self.assertEqual(self.bench(second)["repeat"], dict(compared=1, disagreed=1))
        for change in [
            dict(head="b" * 40),
            dict(number=2),
            dict(review_version="v4"),
            dict(complete=False),
        ]:
            self.assertFalse(self.bench(dict(second, **change))["cases"])
        with patch.object(
            outcomes.families, "held", return_value={outcomes.families.family(self.job)}
        ):
            self.assertFalse(self.bench(second)["cases"])

    def test_same_role_swaps_and_missing_votes(self):
        second = deepcopy(self.job)
        for i, run in enumerate(second["passes"]):
            run["id"] = digest(f"second-{i}")
            run["observations"][0].update(id=digest(f"new-{i}"), severity=f"P{2-i}")
        self.assertEqual(
            self.bench(self.job, second)["repeat"], dict(compared=1, disagreed=1)
        )
        second["passes"] = second["passes"][1:]
        self.job["passes"] = self.job["passes"][:1]
        self.assertFalse(self.bench(self.job, second)["cases"])
        self.a["observations"].append(
            dict(self.a["observations"][0], id=digest("ambiguous"))
        )
        self.assertFalse(self.bench(self.job, second)["repeat"]["compared"])

    def test_paraphrase_has_separate_match_tier(self):
        job = example()
        a, b = job["findings"]
        b["line"] = a["line"]
        b["detail"] = a["detail"].replace("an earlier deployed", "a previous deployed")
        job["passes"][1]["observations"][0]["evidence"] = job["passes"][0][
            "observations"
        ][0]["evidence"]
        self.assertEqual(self.bench(job)["cases"][0]["match"], "possible_overlap")

    def test_anchor_uncertainty_and_hourly_privacy(self):
        self.job["defects"] = []
        (self.root / "jobs/one.json").write_text(json.dumps(self.job))
        self.assertEqual(self.bench(self.job)["cases"][0]["match"], "anchor_only")
        outcomes.refresh(self.root, self.cfg)
        report = (self.root / "feedback-trends.json").read_text()
        self.assertEqual(json.loads(report)["severity"]["reviewer"]["disagreed"], 1)
        self.assertNotIn(self.a["id"], report)
        for path in self.root.glob("*.json"):
            raw = path.read_text()
            for private in ("release.py", "baseline probe", self.job["head"]):
                self.assertNotIn(private, raw)
