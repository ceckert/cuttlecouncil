"""Synthetic chronological validation and dashboard privacy cases."""

import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audits
import autogrades
import evaluation
import forecasts as f


class Forecasts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = dict(slugs={"toy": "org/toy"})
        audits.store(self.root, self.config, "settings.json")
        self.now = int(time.time())
        self.study = f.Study(self.now)
        self.midnight = self.now // f.DAY * f.DAY
        self.serial = 0

    def add(self, day, chunks=1, seconds=None, **overrides):
        self.serial += 1
        k = self.serial
        runs = [
            dict(chunk=i + 1, role="correctness", verified=True, cached=False)
            for i in range(chunks)
        ]
        job = dict(
            repo="toy",
            number=k,
            status="clear",
            head=f"{k:040x}",
            scope={"mode": "full"},
            plan=dict(seats=[dict(role="correctness")]),
            updated=self.midnight + day * f.DAY + 3600,
            chunks=chunks,
            seconds=dict(review=seconds or 10 * chunks),
            passes=runs,
        )
        job.update(overrides)
        self.study.observe(job, runs)
        return job

    def train(self):
        for day in range(-4, 0):
            for _ in range(8):
                self.add(day)
            for _ in range(3):
                self.add(day, chunks=3)

    def row(self, trials=None):
        data = self.study.snapshot(self.config, trials or {}, set())
        audits.store(self.root, dict(version=1, forecasts=data), autogrades.FILE)
        return evaluation.command(self.root, ["forecasts"])["repositories"][0]

    def test_fallback_uses_same_panel_then_global_pool(self):
        pool = [f.Observation("toy", "", 0, 0, 1, 1, 10)] * 8
        pool += [f.Observation("other", "", 0, 0, 2, 2, 50)] * 8
        forecast = f.model(pool)
        self.assertEqual(forecast("toy", 1), (10, (8, 10)))
        self.assertEqual(forecast("toy", 2), (10, (8, 25)))
        self.assertEqual(forecast("unseen", 3), (30, (16, 17.5)))

    def test_p90_regression_blocks_better_mean(self):
        self.assertEqual(
            f.status(dict(reviews=30, folds=3, mae=2, baseline=3, p90=9, baseline_p90=8)),
            "regressed",
        )

    def test_no_same_day_or_future_training(self):
        for _ in range(10):
            self.add(-2, seconds=20)
        for _ in range(30):
            self.add(-1, seconds=90)
        row = self.row()
        self.assertEqual((row["reviews"], row["mae"]), (30, 70))
        self.assertEqual(row["status"], "insufficient")

    def test_estimate_uses_only_prior_complete_uncached_families(self):
        self.train()
        self.add(-1, number=1)
        self.add(-1, scope={"mode": "incremental"})
        self.add(-1, reuse={"hits": 1})
        self.add(-1, evidence_retry=True)
        self.add(-1, passes=[])
        row = self.row()
        self.assertEqual(row["reviews"], 33)
        self.assertEqual(row["status"], "promising")
        self.assertEqual(row["mae"], 0)
        self.assertGreater(row["baseline"], row["mae"])
        report = f.report(self.root, self.config)
        job = dict(
            repo="toy",
            status="running",
            chunks=3,
            scope=dict(mode="full"),
            plan=dict(seats=[{}]),
        )
        self.assertEqual(f.estimate(report, job)["seconds"], 30)
        for change in [
            dict(status="queued"),
            dict(chunks=0),
            dict(scope={}),
            dict(reuse=True),
        ]:
            self.assertIsNone(f.estimate(report, job | change))

    def test_regression_suppresses_estimate(self):
        for day in range(-4, 0):
            for _ in range(8):
                self.add(day, seconds=10)
            for _ in range(3):
                self.add(day, chunks=3, seconds=10)
        row = self.row()
        self.assertEqual(row["status"], "regressed")
        self.assertIsNone(
            f.estimate(
                f.report(self.root, self.config),
                dict(
                    repo="toy",
                    status="running",
                    chunks=1,
                    scope=dict(mode="full"),
                    plan=dict(seats=[{}]),
                ),
            )
        )

    def test_shared_head_and_other_revision_do_not_leak_into_training(self):
        self.train()
        self.study.exclude(dict(repo="toy", number=44, head=f"{43:040x}"))
        self.assertEqual(self.row()["reviews"], 31)

    def test_overflow_is_unavailable_instead_of_picking_favorites(self):
        with patch.object(f, "MAX_FAMILIES", 4):
            self.train()
            self.assertIsNone(self.study.snapshot(self.config, {}, set()))

    def test_expired_changed_or_malformed_state_is_unavailable(self):
        self.train()
        self.row()
        with patch.object(f.time, "time", return_value=self.now + 3601):
            self.assertIsNone(f.report(self.root))
        with patch.object(audits, "load", return_value={"items": [{"head": "a" * 40}]}):
            self.assertIsNone(f.report(self.root))
        state = autogrades.load(self.root)
        raw = state["forecasts"]["repositories"][0]
        raw.update(private="sensitive", status="sensitive")
        raw["panels"][0].update(prompt="sensitive")
        audits.store(self.root, state, autogrades.FILE)
        self.assertNotIn("sensitive", json.dumps(f.report(self.root)))
        raw["reviews"] = "sensitive"
        audits.store(self.root, state, autogrades.FILE)
        self.assertIsNone(f.report(self.root))

    def test_specialist_trial_cost_does_not_mix_in_historical_pairs(self):
        row = self.row(
            dict(
                toy=dict(
                    paired=51,
                    all_verified=10,
                    specialist_verified=3,
                    reviews=1,
                    full=2,
                    proposed=1,
                    verified=1,
                    lost=1,
                    lost_verified=1,
                )
            )
        )
        self.assertEqual((row["paired"], row["verified"]), (51, 10))
        self.assertEqual(
            (row["full"], row["proposed"], row["trial_verified"]), (2, 1, 1)
        )
        self.assertEqual(row["routing"], "regressed")

    def test_shared_refresh_excludes_held_and_sampled_heads(self):
        jobs = []
        for day in [-3, -2]:
            for _ in range(12):
                job = self.add(day)
                job.update(kind="review", complete=True, findings=[])
                job["passes"][0].update(
                    id=f'{job["number"]:064x}', provider="codex", observations=[]
                )
                jobs.append(job)
        held = {autogrades.families.family(jobs[-1])}
        with patch.object(audits, "records", return_value=iter(jobs)), patch.object(
            autogrades.families, "held", return_value=held
        ):
            autogrades.refresh(self.root, None)
        report = f.report(self.root)
        self.assertEqual(report["repositories"][0]["reviews"], 11)
        self.assertNotIn(jobs[-1]["head"], json.dumps(report))
        data = self.study.snapshot(self.config, {}, {jobs[-1]["head"]})
        self.assertEqual(data["repositories"][0]["reviews"], 11)
