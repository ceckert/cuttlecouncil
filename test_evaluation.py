"""Local outcomes and paired replay under synthetic workloads only."""

from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import evaluation as e


def fixture(i, truth, baseline, candidate, at=10):
    return dict(
        id=f"case-{i}",
        family=f"pr-{i}",
        time=at,
        role="correctness",
        severity="P1",
        truth=truth,
        baseline_model="original",
        results=[
            dict(model="original", alert=baseline, seconds=11),
            dict(model="alternative", alert=candidate, seconds=28),
        ],
    )


def examples():
    train = [fixture(i, True, i != 0, True) for i in range(5)]
    train += [fixture(i, False, False, False) for i in range(5, 10)]
    return train + [
        fixture(10, True, False, True, at=20),
        fixture(11, False, False, True, at=21),
    ]


class Evaluation(unittest.TestCase):
    def test_recent_report_separates_wait_wall_time_and_parallel_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "jobs").mkdir()
            for i, status in enumerate(("clear", "posted", "incomplete", "queued")):
                job = dict(status=status, repo="private", number=1, updated=i,
                           ci_deferred=True, plan=dict(ci=dict(failed=0, patch_percent=0 if i==1 else None)),
                           seconds=dict(queue=2, ci=45, review=30, model=50, publish=3),
                           reviewers=["codex", "claude"], skipped=[dict(role="resilience")])
                path = root / "jobs" / f"{i}.json"
                path.write_text(json.dumps(job))
                os.utime(path, (i, i))
            result = e.command(root, ["report", "2"])
            self.assertEqual(result["failures"], 1)
            self.assertEqual(result["delivered"], 1)
            self.assertEqual(result["partial"], 1)
            self.assertEqual(result["ci_grace"], dict(waited=2, failure_or_coverage=1))
            self.assertEqual(result["calls"]["jobs"], 0)
            self.assertIsNone(result["calls"]["reviewer"])
            self.assertEqual(result["timing"]["total"], dict(n=1, median=80, p90=80))
            self.assertEqual(result["timing"]["model"]["p90"], 50)
            self.assertEqual(result["timing"]["ci"]["median"], 45)
            self.assertEqual(result["skipped_by_role"], {"resilience": 1})
            self.assertNotIn("private", json.dumps(result))

    def test_grade_corrections_cache_and_missing_labels(self):
        claim = dict(id="a" * 64, severity="P2")
        entry = dict(
            id="b" * 64,
            provider="codex",
            model="reviewer",
            role="correctness",
            seconds=8,
            observations=[claim, dict(id="c" * 64, severity="P1")],
        )
        audit = dict(entry, id="d" * 64, observations=[], seconds=15)
        job = dict(
            repo="demo",
            number=1,
            updated=5,
            head="9" * 40,
            passes=[entry, audit],
            skipped=[{}],
            status="posted",
        )
        jobs = [job, dict(job, passes=[dict(entry, cached=True)], skipped=[])]

        def event(i, label, source="owner"):
            return dict(id=i * 64, label=label, source=source, time=9)

        events = [
            event("a", "incorrect"),
            event("a", "confirmed"),
            event("b", "caught"),
            event("c", "incorrect", "suggestion"),
            event("d", "missed"),
        ]
        report = e.report(None, jobs, events)
        self.assertEqual(
            (report["completed"], report["skipped"], report["cache_hits"]), (3, 1, 1)
        )
        (row,) = report["rows"]
        self.assertEqual(
            (row["passes"], row["graded"], row["precision"], row["recall"], row["p90"]),
            (2, 1, 1, 0.5, 15),
        )
        self.assertEqual(row["severity"]["P2"]["graded"], 1)
        self.assertLess(row["precision_interval"][0], 0.5)
        self.assertNotIn("demo", json.dumps(report))
        self.assertIsNone(e.report(None, jobs, [])["rows"][0]["recall"])
        self.assertEqual(len(e.seeds(jobs, events)), 2)
        self.assertIsNone(e.seeds(jobs, events)[0]["severity"])

    def test_accuracy_first_and_private_replay(self):
        cases = examples()
        pairs = e.pairs(cases, 20)
        self.assertEqual(len(pairs), 2)
        self.assertEqual(pairs[0]["candidate_model"], "alternative")
        self.assertEqual(pairs[0]["candidate_seconds"], 28)
        self.assertTrue(pairs[0]["candidate"])
        self.assertFalse(pairs[0]["baseline"])
        self.assertFalse(pairs[1]["truth"])
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "fixture.json"
            path.write_text(json.dumps(cases))
            result = e.command(Path(d), ["replay", str(path), "20"])
            self.assertEqual(result["paired"], 2)
            self.assertEqual(result["additional_catches"], 1)
            self.assertEqual(result["lost_catches"], 0)
            self.assertEqual(list(Path(d).iterdir()), [path])
            self.assertNotIn("case-10", json.dumps(result))
            self.assertNotIn("pr-10", json.dumps(result))

    def test_never_train_on_test_or_share_families_across_dates(self):
        cases = examples()
        self.assertFalse(e.pairs(cases[1:], 20))
        cases[0]["family"] = cases[-1]["family"]
        self.assertFalse(e.pairs(cases, 20))
        cases = examples()
        cases[0]["results"][0]["alert"] = True
        # A tie on training accuracy favors the faster incumbent, even
        # when the alternative detects an extra bug on the holdout.
        cases[-1]["results"][1]["alert"] = False
        self.assertFalse(e.pairs(cases, 20))

    def test_abstentions_and_missing_results_cannot_improve_replay(self):
        cases = examples()
        cases[-1]["results"][1]["alert"] = None
        self.assertFalse(e.pairs(cases, 20))
        self.assertEqual(e.replay(cases, 20)["abstentions"], 1)
        cases[-1]["results"].pop()
        self.assertFalse(e.pairs(cases, 20))

    def test_no_account_cli_and_safe_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "synthetic.json"
            path.write_text(json.dumps(examples()))
            output = subprocess.check_output(
                [
                    sys.executable,
                    "-IB",
                    str(Path(__file__).with_name("supervisor.py").resolve()),
                    "evaluate",
                    "replay",
                    str(path),
                    "20",
                ],
                cwd=tmp,
                env={"HOME": tmp},
                text=True,
            )
            result = json.loads(output)
            self.assertEqual(result["recommendations"], {"correctness": "alternative"})
            self.assertEqual(result["rows"][0]["severity"]["P1"], 1)
            self.assertEqual(result["rows"][1]["positive_families"], 1)
            self.assertTrue(result["comparison_only"])
            self.assertEqual(list(Path(tmp).iterdir()), [path])
            self.assertEqual(e.replay(examples(), 100)["paired"], 0)
            self.assertEqual(e.replay(examples(), 1)["fallback_roles"], ["correctness"])

    def test_speed_only_breaks_ties_after_severity_and_false_alarms(self):
        cases = examples()
        for case in cases:
            case["results"][1]["seconds"] = 1
        cases[1]["severity"] = "P0"
        cases[1]["results"][1]["alert"] = False
        self.assertFalse(e.pairs(cases, 20))
        cases[1]["results"][1]["alert"] = True
        cases[0]["results"][0]["alert"] = True
        cases[5]["results"][1]["alert"] = True
        self.assertFalse(e.pairs(cases, 20))
        cases[5]["results"][1]["alert"] = False
        self.assertEqual(len(e.pairs(cases, 20)), 2)

    def test_training_excludes_repeated_pushes_and_abstentions(self):
        cases = examples()
        cases[1]["family"] = cases[0]["family"]
        self.assertEqual(e.pairs(cases, 20), [])
        cases = examples()
        cases[1]["results"][1]["alert"] = None
        self.assertEqual(e.pairs(cases, 20), [])
        self.assertEqual(e.report(None, [], [])["rows"], [])

    def test_malformed_or_duplicated_fixtures_are_rejected(self):
        for change in (
            dict(time=0),
            dict(role="bad"),
            dict(truth=1),
            dict(severity="X"),
            dict(id="case-5"),
        ):
            cases = examples()
            cases[0].update(change)
            with self.assertRaises(ValueError):
                e.pairs(cases, 20)
        for invalid in (-1, float("nan"), True, "1"):
            cases = examples()
            cases[0]["results"][0]["seconds"] = invalid
            with self.assertRaises(ValueError):
                e.pairs(cases, 20)
