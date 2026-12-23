import json
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import comparison as policy


def pairs(count=60):
    return [
        dict(
            role="correctness",
            family=str(n),
            severity="P1",
            truth=t,
            baseline=t,
            candidate=t,
            candidate_model="fast",
            baseline_model="default",
            baseline_seconds=40,
            candidate_seconds=32,
        )
        for n in range(count)
        for t in (True, False)
    ]


class Policy(unittest.TestCase):
    def test_no_speed_trade_for_losses(self):
        self.assertFalse(policy.screen([])["eligible"])
        self.assertFalse(policy.screen(pairs(59) * 40)["eligible"])
        group = pairs()
        self.assertTrue(policy.screen(group)["eligible"])
        group[0]["candidate"] = False
        self.assertIn(
            "correctness introduces a serious miss", policy.screen(group)["reasons"]
        )
        group[0]["candidate"] = True
        group[1]["candidate"] = True
        self.assertFalse(policy.screen(group)["eligible"])
        for item in group:
            item.update(candidate=item["truth"], candidate_seconds=50)
        self.assertFalse(policy.screen(group)["eligible"])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "settings.json").write_text('{"classifier":"shadow"}')

    def candidate(self, rows, now=1):
        case = dict(time=now, role="correctness", baseline_model="default")
        path = self.root / "cases.json"
        path.write_text(json.dumps([case]))
        with patch.dict(sys.modules, evaluation=unittest.mock.Mock()), patch.object(
            policy.time, "time", return_value=now
        ):
            sys.modules["evaluation"].split.return_value = ([], [case])
            sys.modules["evaluation"].pairs.return_value = rows
            return policy.command(self.root, ["evaluate", str(path), "1"])["id"]

    def test_stale_and_blocked(self):
        for key in (
            self.candidate(pairs()),
            self.candidate([], int(policy.time.time())),
        ):
            with self.assertRaises(ValueError):
                policy.command(self.root, ["promote", key, "0", "confirm"])
        self.assertEqual(policy.command(self.root, [])["active"], "rules")

    def test_compare_only_and_rollback(self):
        key = self.candidate(pairs(), int(policy.time.time()))
        for args in [
            ["promote", key, "0"],
            ["promote", key, "3", "confirm"],
            ["activate", key, "0", "confirm"],
        ]:
            with self.assertRaises(ValueError):
                policy.command(self.root, args)
        result = policy.command(self.root, ["promote", key, "0", "confirm"])
        self.assertEqual(result["active"], key)
        case = dict(role="correctness", baseline_model="default")
        self.assertEqual(
            policy.apply_baseline(policy.load(self.root), [case])[0]["baseline_model"],
            "fast",
        )
        self.assertEqual(case["baseline_model"], "default")
        with self.assertRaises(ValueError):
            policy.command(self.root, ["rollback", "0", "confirm"])
        self.assertEqual(
            policy.command(self.root, ["rollback", "1", "confirm"])["active"], "rules"
        )
        self.assertEqual(len(policy.command(self.root, ["history"])["events"]), 2)
        self.assertEqual(
            (self.root / "settings.json").read_text(), '{"classifier":"shadow"}'
        )
        with self.assertRaises(ValueError):
            policy.command(self.root, ["promote", key, "2", "confirm"])

    def test_grade_links_only_to_matching_prediction(self):
        job = dict(
            status="posted",
            head="a",
            base="b",
            repo="reef",
            number=1,
            updated=4,
            passes=[dict(id="p1", role="regression", observations=[dict(id="obs")])],
        )
        shadow = dict(
            status="predicted",
            head="a",
            base="b",
            time=5,
            prediction=dict(groups=[dict(roles=["correctness"])]),
        )
        for folder, obj in (("shadow", shadow), ("jobs", job)):
            (self.root / folder).mkdir()
            (self.root / folder / "job.json").write_text(json.dumps(obj))

        def check():
            return policy.evidence(self.root, {"obs": "confirmed", "p1": "missed"})

        row = check()["roles"]["regression"]
        self.assertEqual(row["omitted_confirmed"], 1)
        self.assertEqual(row["audited_misses"], 1)
        self.assertEqual(
            policy.evidence(self.root, {})["roles"]["regression"]["graded"], 0
        )
        job["updated"] = 6
        (self.root / "jobs" / "job.json").write_text(json.dumps(job))
        self.assertEqual(check()["revisions"], 0)

    def test_real_paired_replay_into_comparison_only(self):
        now = int(policy.time.time())
        cutoff = now - 100
        cases = []
        for index in range(65):
            for truth in (True, False):
                cases.append(
                    dict(
                        id=f"case-{index}-{truth}",
                        family=f"stack-{index}",
                        time=cutoff - 1 if index < 5 else cutoff + 1,
                        role="correctness",
                        baseline_model="base",
                        truth=truth,
                        severity="P1",
                        results=[
                            dict(model="base", alert=truth, seconds=40),
                            dict(model="fast", alert=truth, seconds=30),
                        ],
                    )
                )
        path = self.root / "benchmark.json"
        path.write_text(json.dumps(cases))

        def run():
            return policy.command(self.root, ["evaluate", str(path), str(cutoff)])

        record = run()
        self.assertTrue(record["result"]["eligible"])
        self.assertEqual(record["preferences"]["correctness"]["model"], "fast")
        cases[-2]["results"][1]["alert"] = False
        path.write_text(json.dumps(cases))
        self.assertFalse(run()["result"]["eligible"])
        cases[-2]["results"][1]["alert"] = None
        path.write_text(json.dumps(cases))
        self.assertFalse(run()["result"]["eligible"])
        self.assertEqual(policy.command(self.root, [])["active"], "rules")

    def test_real_observation_and_owner_feedback(self):
        import supervisor as s
        import judgments

        claim = dict(path="reef.go", line=2, detail="Private example", severity="P2")
        response = dict(
            provider="codex",
            attempt_id="a" * 64,
            metadata=dict(model="codex-example"),
            findings=[claim],
        )
        digest = "b" * 64
        run = s.pass_record(
            response,
            dict(cached=False, digest=digest),
            1,
            "correctness",
            "high",
            "private",
        )
        key = run["observations"][0]["id"]
        job = dict(
            status="posted",
            repo="reef",
            number=7,
            head="1" * 40,
            base="2" * 40,
            passes=[run],
            updated=1,
            plan=dict(reasons=["concurrency"]),
            context=dict(groups=[dict(language="go")]),
        )
        (self.root / "jobs").mkdir()
        s.save(self.root / "jobs" / "one.json", job)
        s.save(self.root / (digest + ".review.json"), response)
        self.assertEqual(judgments.inspect(self.root, key), claim)
        judgments.command(self.root, ["suggest", key, "incorrect"])
        self.assertIsNone(policy.cohorts(self.root)[0]["scores"][0]["precision"])
        judgments.command(self.root, ["grade", key, "confirmed", "0", "confirm"])
        groups = policy.command(self.root, ["cohorts"])
        self.assertEqual(
            (groups[0]["language"], groups[0]["risk"]), ("go", "concurrency")
        )
        self.assertEqual(groups[0]["scores"][0]["precision"], 1)
        self.assertNotIn("Private example", json.dumps(groups))
