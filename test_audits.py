"""Private random audits with synthetic jobs and no model calls."""

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dashboard
import evaluation
import judgments
import updates


class Audits(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "jobs").mkdir()
        self.claim = dict(path="private.go", line=3, severity="P1", detail="secret")
        self.a, self.b = "a" * 64, "b" * 64
        self.key = hashlib.sha256(
            json.dumps([self.a, 0, self.claim], sort_keys=True).encode()
        ).hexdigest()
        run = dict(
            id=self.a,
            digest="d" * 64,
            provider="codex",
            model="example",
            chunk=1,
            role="correctness",
            seconds=5,
            observations=[dict(id=self.key, index=0, severity="P1")],
        )
        self.job = dict(
            status="posted",
            repo="private",
            number=3,
            head="e" * 40,
            merge_base="c" * 40,
            chunks=1,
            scope=dict(mode="full"),
            passes=[
                run,
                dict(run, id=self.b, observations=[], digest="f" * 64),
                dict(run, id="c" * 64, cached=True),
            ],
        )
        self.write("one", self.job)
        self.write(
            "two", dict(self.job, status="incomplete", passes=[dict(run, id="5" * 64)])
        )
        self.write("copy", self.job)
        self.cache = self.root / ("d" * 64 + ".review.json")
        self.cache.write_text(
            json.dumps(dict(attempt_id=self.a, findings=[self.claim]))
        )

    def write(self, name, job):
        (self.root / "jobs" / (name + ".json")).write_text(json.dumps(job))

    def sample(self, *args):
        return evaluation.command(self.root, ["sample", *args])

    def test_freeze_without_replacement_and_no_implicit_negatives(self):
        judgments.save(self.root, self.key, "incorrect")
        d = self.sample("start", "12")
        self.assertEqual(d["population"], dict(finding=1, audit=2))
        self.assertEqual(d["overall"]["silent"], 1)
        self.assertIsNone(d["overall"]["precision"])
        self.assertIsNone(d["overall"]["recall"])
        self.assertNotIn("private", json.dumps(d))
        self.assertNotIn(self.key, json.dumps(d))
        self.assertIn("audits.py", updates.RUNTIME)
        self.assertEqual(
            (self.root / "audit-sample.json").stat().st_mode & 0o777, 0o600
        )
        queue = self.sample("queue")
        self.assertEqual({r["id"] for r in queue}, {self.a, self.b, self.key})
        self.assertFalse(any("suggestion" in r or "model" in r for r in queue))
        self.write(
            "later", dict(self.job, passes=[dict(self.job["passes"][0], id="9" * 64)])
        )
        self.assertEqual(queue, self.sample("queue"))
        with self.assertRaises(ValueError):
            self.sample("start", "1")
        with self.assertRaises(ValueError):
            self.sample("close", "0" * 32)
        self.sample("close", d["batch"])
        self.assertEqual(len(self.sample("start", "1")["rows"]), 1)
        self.assertEqual(len(self.sample("queue")), 2)

    def test_only_selected_decisions_and_complete_denominators(self):
        self.sample("start", "12")
        judgments.save(self.root, self.a, "false-alert", revision="0")
        self.assertIsNone(self.sample()["overall"]["false_alert_rate"])
        judgments.save(self.root, self.b, "missed", revision="0")
        judgments.save(self.root, self.key, "incorrect", revision="0")
        result = self.sample()["overall"]
        self.assertEqual(
            (result["precision"], result["recall"], result["false_alert_rate"]),
            (0, 0, 1),
        )
        self.assertEqual(result["missed"], 1)
        self.assertIsNone(result["caught_per_usd"])
        judgments.save(self.root, self.b, "clean", revision="2")
        judgments.save(self.root, self.a, "caught", revision="1")
        judgments.save(self.root, self.key, "confirmed", revision="3")
        prices = self.root / "audit-costs.json"
        prices.write_text(json.dumps({self.a: 0.25}))
        self.assertIsNone(self.sample()["overall"]["caught_per_usd"])
        prices.write_text(json.dumps({self.a: 0.25, self.b: 0.25}))
        result = self.sample()["rows"][0]
        self.assertEqual(
            (result["precision"], result["recall"], result["false_alert_rate"]),
            (1, 1, 0),
        )
        self.assertEqual(result["caught_per_usd"], 2)
        self.assertEqual(result["seconds"], 10)
        self.assertEqual(self.sample("queue"), [])
        self.assertEqual(len(self.sample("members")), 3)

    def test_redacted_menu_and_missing_records_never_replace_selected_items(self):
        self.sample("start", "12")
        config = dict(providers=[], slugs={"private": "demo/app"})
        for i in range(101):
            self.write(str(i), dict(self.job, passes=[], number=i + 5, updated=i))
        data = dashboard.snapshot(self.root, config)["learning"]["sample"]
        self.assertEqual(len(data["items"]), 3)
        self.assertNotIn("private", json.dumps(data))
        self.assertNotIn("example", json.dumps(data))
        for name in ("one", "copy"):
            self.write(name, dict(self.job, head="0" * 40))
        self.assertEqual(self.sample()["missing"], 3)
        self.assertEqual(self.sample("queue"), [])
        (self.root / "audit-sample.json").write_text("invalid")
        self.assertIn("performance", dashboard.snapshot(self.root, config))
        with self.assertRaises(ValueError):
            self.sample("start", "3")

    def test_blind_context_then_reveal_checks_lineage(self):
        scope = judgments.command(self.root, ["context", self.a])
        self.assertNotIn("observations", scope)
        self.assertNotIn("model", scope)
        self.assertEqual(scope["merge_base"], "c" * 40)
        self.assertEqual(judgments.command(self.root, ["reveal", self.a]), [self.claim])
        silent = self.root / ("f" * 64 + ".review.json")
        silent.write_text(json.dumps(dict(attempt_id=self.b, findings=[])))
        self.assertEqual(judgments.command(self.root, ["reveal", self.b]), [])
        silent.write_text(json.dumps(dict(attempt_id=self.a, findings=[])))
        self.cache.write_text(json.dumps(dict(attempt_id=self.a, findings=[])))
        for key in [self.a, self.b]:
            with self.assertRaises(ValueError):
                judgments.command(self.root, ["reveal", key])

    def test_sample_includes_existing_grades_and_ignores_unsampled_outcomes(self):
        judgments.save(self.root, self.key, "confirmed", revision="0")
        for size in ("0", "101", "-1"):
            with self.assertRaises(ValueError):
                self.sample("start", size)
        result = self.sample("start", "1")
        self.assertEqual(result["overall"]["precision"], 1)
        (selected,) = self.sample("queue")
        other = self.a if selected["id"] == self.b else self.b
        judgments.save(self.root, other, "caught", revision="0")
        self.assertEqual(self.sample()["overall"]["audited"], 0)
        judgments.save(self.root, selected["id"], "unknown", revision="0")
        self.assertEqual(self.sample()["pending"], 1)
        self.assertEqual(self.sample("queue")[0]["revision"], 3)

    def test_racing_start_and_unknown_repositories(self):
        from concurrent.futures import ThreadPoolExecutor

        settings = self.root / "settings.json"
        settings.write_text(json.dumps(dict(slugs={})))
        with self.assertRaises(ValueError):
            self.sample("start", "1")
        settings.write_text(json.dumps(dict(slugs={"private": "demo/app"})))

        def start(_):
            try:
                return self.sample("start", "1")["batch"]
            except ValueError:
                return None

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(start, range(2)))
        self.assertCountEqual(results, [None, self.sample()["batch"]])

    def final_setup(self):
        for name in ["one", "copy"]:
            self.write(name, dict(self.job, findings=[self.claim]))
        self.sample("start", "12")
        judgments.save(self.root, self.a, "caught", revision="0")
        judgments.save(self.root, self.b, "missed", revision="0")

    def match(self, key, target, result):
        final = self.sample("final", key)
        return self.sample(
            "match",
            key,
            str(final["revision"]),
            final["report"],
            target,
            result,
            "confirm",
        )

    def test_council_requires_exact_decision_and_groups_same_target(self):
        self.final_setup()
        self.assertIsNone(self.sample()["council"]["coverage"])
        with self.assertRaises(ValueError):
            self.match(self.a, "one", "2")
        self.assertEqual(
            sum(r.get("needs_match", False) for r in self.sample("members")), 2
        )
        self.match(self.a, "one", "1")
        self.assertEqual(
            sum(r.get("needs_match", False) for r in self.sample("members")), 1
        )
        with self.assertRaises(ValueError):
            self.match(self.b, "two", "1")
        self.match(self.b, "one", "1")
        score = self.sample()["council"]
        self.assertEqual(
            (score["caught"], score["rescued_passes"], score["coverage"]), (1, 1, 1)
        )
        self.assertNotIn("secret", json.dumps(self.sample()))
        self.assertNotIn("secret", (self.root / "audit-sample.json").read_text())
        config = dict(providers=[], slugs={"private": "demo/app"})
        self.assertEqual(
            dashboard.snapshot(self.root, config)["learning"]["sample"]["council"],
            score,
        )
        judgments.save(self.root, self.b, "clean", revision="2")
        self.assertEqual(self.sample()["council"]["rescued_passes"], 0)
        for name in ["one", "copy"]:
            self.write(
                name,
                dict(self.job, findings=[dict(self.claim, detail="different defect")]),
            )
        self.assertIsNone(self.sample()["council"]["coverage"])

    def test_unrelated_final_alert_is_not_a_catch(self):
        self.final_setup()
        final = self.sample("final", self.a)
        for rev, digest in [("0", final["report"]), ("1", "0" * 64)]:
            with self.assertRaises(ValueError):
                self.sample("match", self.a, rev, digest, "one", "absent", "confirm")
        self.match(self.a, "one", "absent")
        self.match(self.b, "two", "1")
        result = self.sample()["council"]
        self.assertEqual((result["coverage"], result["dropped_passes"]), (0.5, 1))
        self.match(self.b, "two", "unknown")
        self.assertIsNone(self.sample()["council"]["coverage"])

    def test_fresh_excludes_historical_families_and_cached_passes(self):
        import review

        with self.assertRaises(ValueError):
            self.sample("fresh", "10")
        new = dict(
            self.job,
            review_version=review.REVIEW_VERSION,
            head="5" * 40,
            passes=[dict(self.job["passes"][1], id="4" * 64)],
        )
        self.write("same", new)
        self.assertEqual(self.sample("available")["families"], 0)
        self.write(
            "new", dict(new, number=8, passes=[dict(new["passes"][0], id="7" * 64)])
        )
        self.assertEqual(self.sample("available")["families"], 1)
        self.assertEqual(
            self.sample("fresh", "10")["population"], dict(audit=1, finding=0)
        )
        self.assertEqual(self.sample("queue")[0]["number"], 8)

    def exposed(self):
        import review

        context = "7" * 64
        alert, silent, replay = self.job["passes"]
        shared = dict(context=context, cached=False, verified=True)
        job = dict(
            self.job,
            chunks=2,
            review_version=review.REVIEW_VERSION,
            hint_contexts={"1": context},
            scope=dict(mode="incremental"),
            passes=[
                dict(alert, **shared),
                dict(silent, **shared),
                dict(replay, context=context, verified=True),
                dict(silent, **shared, id="1" * 64, chunk=2),
                dict(
                    silent, id="2" * 64, context="3" * 64, verified=True, cached=False
                ),
                dict(
                    silent, id="3" * 64, context=context, verified=False, cached=False
                ),
            ],
        )
        for name in ("one", "copy"):
            self.write(name, job)
        return job

    def test_cross_chunk_only_proven_original_passes_and_their_findings(self):
        self.assertEqual(self.sample("available", "cross-chunk")["families"], 0)
        job = self.exposed()
        self.assertEqual(
            self.sample("available", "cross-chunk"),
            dict(families=1, population=dict(audit=2, finding=1)),
        )
        judgments.save(self.root, self.a, "clean", revision="0")
        result = self.sample("cross-chunk", "12")
        self.assertTrue(result["cross_chunk"])
        self.assertFalse(result["waiting"])
        self.assertEqual(result["overall"]["silent"], 1)
        members = self.sample("members")
        self.assertEqual({row["id"] for row in members}, {self.a, self.b, self.key})
        self.assertTrue(all(row["followup"] for row in members))
        self.assertNotIn("context", json.dumps(members))
        for name in ("one", "copy"):
            self.write(name, dict(job, hint_contexts={}))
        self.assertEqual(self.sample()["missing"], 3)
        self.assertIsNone(self.sample()["overall"]["recall"])

    def test_cross_chunk_waits_then_freezes_once_and_preserves_other_samples(self):
        import audits

        old = self.sample("start", "1")
        with self.assertRaises(ValueError):
            self.sample("cross-chunk", "12")
        self.sample("close", old["batch"])
        waiting = self.sample("cross-chunk", "1")
        self.assertTrue(waiting["waiting"])
        self.assertFalse(self.sample("queue"))
        audits.collect(self.root)
        self.assertEqual(waiting, self.sample())
        config = dict(providers=[], slugs={"private": "demo/app"})
        self.assertTrue(
            dashboard.snapshot(self.root, config)["learning"]["sample"]["waiting"]
        )
        job = self.exposed()
        audits.collect(self.root)
        frozen = self.sample()
        self.assertFalse(frozen["waiting"])
        self.assertNotEqual(frozen["batch"], waiting["batch"])
        self.assertEqual(len(self.sample("members")), 2)
        with self.assertRaises(ValueError):
            self.sample("close", waiting["batch"])
        self.write(
            "later", dict(job, number=5, passes=[dict(job["passes"][1], id="9" * 64)])
        )
        audits.collect(self.root)
        self.assertEqual(frozen, self.sample())
        self.sample("close", frozen["batch"])
        audits.collect(self.root)
        self.assertIsNone(audits.load(self.root))
