"""Offline controls for automatic audits."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audits
import autogrades as auto
import dashboard
import evaluation
import families
import judgments
import publish
import supervisor


class Automatic(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "jobs").mkdir()
        self.settings = dict(slugs={"demo": "demo/app"}, repos={}, providers=[])
        audits.store(self.root, self.settings, "settings.json")
        self.claim = dict(
            path="file.go", line=3, severity="P1", detail="private detail"
        )
        self.first = self.run_for("a", "correctness", [self.claim])
        self.second = self.run_for("b", "resilience", [])
        self.job = dict(
            kind="review",
            status="posted",
            repo="demo",
            number=1,
            head="e" * 40,
            complete=True,
            chunks=1,
            updated=int(time.time()),
            scope=dict(mode="full", files=1),
            passes=[self.first, self.second],
        )
        self.report()
        self.proof = dict(
            before_sha=self.job["head"],
            after_sha="f" * 40,
            before_exit=1,
            after_exit=0,
            command_sha256="1" * 64,
        )
        self.event = dict(
            id=self.first["observations"][0]["id"],
            kind="finding",
            source="verified_repro",
            revision=1,
            label="confirmed",
            proof=self.proof,
        )
        self.events = [self.event]

    def run_for(self, char, role, claims):
        key = char * 64
        answer = dict(
            attempt_id=key, evidence_checked=True, provider="codex", findings=claims
        )
        audits.store(self.root, answer, key + ".review.json")
        return supervisor.pass_record(
            answer, dict(digest=key, cached=False), 1, role, "high", "0" * 64
        )

    def report(self):
        self.job["findings"], self.job["defects"] = publish.defect_report(
            [
                (claim, row, True)
                for run in self.job["passes"]
                for claim, row in zip(
                    judgments.original_answer(self.root, run), run["observations"]
                )
            ],
            {},
        )

    def refresh(self):
        audits.store(self.root / "jobs", self.job, "job.json")
        audits.store(self.root, dict(version=1, events=self.events), "judgments.json")
        auto.refresh(self.root, None)
        return auto.project(self.root, [self.job], self.events)

    def test_legacy_record_does_not_hide_other_pass_evidence(self):
        expected = self.refresh()
        legacy = dict(self.job, number=2)
        del legacy["passes"]
        self.assertTrue(expected)
        self.assertEqual(
            auto.project(self.root, [legacy, self.job], self.events), expected
        )

    def test_repository_comparison_shares_only_aggregate_evidence(self):
        now = int(time.time())
        self.job.update(
            updated=now - 2 * 86400,
            calls=dict(reviewer=2),
            seconds=dict(review=30, model=50, queue=5),
            plan=dict(depth="high", code_files=1),
            context=dict(coverage=dict(percent=0)),
        )
        self.event["time"] = self.job["updated"] + 300
        self.refresh()
        report = evaluation.command(self.root, ["evidence"])
        self.assertEqual(
            dashboard.insights(self.root, [self.job], self.settings)["performance"][
                "evidence"
            ],
            report,
        )
        self.assertNotIn("private detail", json.dumps(report))
        self.assertNotIn(self.job["head"], json.dumps(report))
        (row,) = report["repositories"]
        self.assertEqual(row["repo"], "demo")
        self.assertEqual(row["direction"], "insufficient")
        self.assertIsNone(row["previous"]["yield_rate"])
        self.assertEqual(row["current"]["repaired"], 1)
        self.assertEqual(row["current"]["median"], 35)
        self.assertEqual(row["current"]["queue_p90"], 5)
        self.assertEqual(row["current"]["review_p90"], 30)
        self.assertIsNone(row["current"]["ci_p90"])
        self.assertEqual(row["current"]["covered"], 1)
        self.assertEqual(row["current"]["calls"], 2)
        self.assertEqual(row["current"]["caught"], 1)
        self.assertEqual(row["current"]["missed"], 1)
        self.event["time"] = self.job["updated"] + 86400
        self.refresh()
        current = evaluation.command(self.root, ["evidence"])["repositories"][0][
            "current"
        ]
        self.assertEqual(current["repaired"], 0)
        self.assertEqual(current["yield_rate"], 0)

    def test_repeated_pr_counts_once_and_holdouts_stay_private(self):
        now = int(time.time())
        self.job.update(updated=now - 5 * 86400, calls=dict(reviewer=3))
        self.event["time"] = self.job["updated"] + 1
        later = dict(
            self.job,
            updated=now - 2 * 86400,
            head="7" * 40,
            passes=[dict(self.second, id="8" * 64)],
            calls=dict(reviewer=2),
        )
        audits.store(self.root / "jobs", later, "later.json")
        self.refresh()
        (row,) = evaluation.command(self.root, ["evidence"])["repositories"]
        self.assertEqual(row["previous"]["repaired"], 1)
        self.assertEqual(row["current"]["prs"], 0)
        self.assertEqual(row["current"]["repeat_calls"], 2)
        self.assertEqual(row["current"]["repeat_repairs"], 0)
        with patch.object(families, "held", return_value={families.family(self.job)}):
            self.refresh()
            (row,) = evaluation.command(self.root, ["evidence"])["repositories"]
            self.assertEqual(row["previous"]["reviews"] + row["current"]["reviews"], 0)

    def test_evidence_windows_and_direction_require_distinct_prs(self):
        now = int(time.time()) // 3600 * 3600
        trend = auto.Evidence(now)
        for i in range(40):
            age = 4 * 86400 if i < 20 else 7 * 86400
            job = dict(self.job, number=i, updated=now - age)
            decision = dict(self.event, time=job["updated"] + 20)
            trend.observe(
                job, job["passes"], {decision["id"]: decision} if i < 20 else {}
            )
        trend.observe(
            dict(self.job, number=41, updated=now - 86400), self.job["passes"], {}
        )
        state = dict(version=1, evidence=trend.snapshot())
        audits.store(self.root, state, auto.FILE)
        (row,) = evaluation.command(self.root, ["evidence"])["repositories"]
        self.assertEqual(row["direction"], "higher")
        self.assertEqual(row["current"]["reviews"], 20)
        self.assertEqual(row["previous"]["prs"], 20)
        self.assertGreater(
            row["current"]["interval"][0], row["previous"]["interval"][1]
        )
        state["evidence"]["repositories"]["demo"]["current"]["calls"] = "sensitive"
        audits.store(self.root, state, auto.FILE)
        self.assertIsNone(evaluation.command(self.root, ["evidence"]))

    def test_verified_silent_peer_and_exact_report_match(self):
        self.refresh()
        rows = self.refresh()
        self.assertEqual(
            [rows[r["id"]]["label"] for r in self.job["passes"]], ["caught", "missed"]
        )
        snap = dashboard.insights(self.root, [self.job], self.settings)
        self.assertEqual(snap["performance"]["audited"], 2)
        self.assertEqual(snap["learning"]["totals"]["graded"], 3)
        self.assertNotIn("private detail", json.dumps(snap))
        self.assertEqual(judgments.history(self.root), self.events)
        metrics = evaluation.command(self.root, ["automatic"])["current"]
        self.assertEqual(
            (metrics["caught"], metrics["missed"], metrics["retained"]), (1, 1, 1)
        )
        self.assertIsNone(metrics["false_alert_rate"])
        self.job["findings"][0]["detail"] = "different"
        self.assertFalse(auto.project(self.root, [self.job], self.events))
        self.assertFalse(self.refresh())

    def test_no_guessing_or_overriding(self):
        self.second["context"] = "9" * 64
        self.assertEqual(list(self.refresh()), [self.first["id"]])
        self.second["context"] = self.first["context"]
        self.job["passes"][1] = self.run_for("b", "resilience", [self.claim])
        self.assertEqual(list(self.refresh()), [self.first["id"]])
        self.events.append(
            dict(id=self.first["id"], source="owner", revision=2, label="unknown")
        )
        self.assertFalse(self.refresh())
        self.events.pop()
        self.proof["before_sha"] = "c" * 40
        self.assertFalse(self.refresh())
        self.proof["before_sha"] = self.job["head"]
        with patch.object(families, "held", return_value={families.family(self.job)}):
            self.assertFalse(self.refresh())
        self.job["complete"] = False
        self.assertFalse(self.refresh())
        self.job["complete"] = True
        self.first["cached"] = True
        self.assertFalse(self.refresh())
        self.first["cached"] = False
        (self.root / ("a" * 64 + ".review.json")).unlink()
        self.assertFalse(self.refresh())

    def test_reject_ambiguous_links_and_unverified_feedback(self):
        self.event["source"] = "suggestion"
        self.assertFalse(self.refresh())
        self.event["source"] = "verified_repro"
        self.job["defects"][0]["evidence"] = ["0" * 64]
        self.assertFalse(self.refresh())
        self.report()
        self.job["defects"] *= 2
        self.job["findings"] *= 2
        self.assertFalse(self.refresh())
        self.report()
        self.proof["before_exit"] = 127
        self.assertFalse(self.refresh())
        self.proof["before_exit"] = 1
        self.assertTrue(self.refresh())
        self.events.append(
            dict(id=self.event["id"], source="owner", revision=2, label="incorrect")
        )
        self.assertFalse(auto.project(self.root, [self.job], self.events))
        self.assertFalse(self.refresh())

    def test_multi_control_and_period_boundary(self):
        other = dict(self.claim, line=4)
        run = self.run_for("a", "correctness", [self.claim, other])
        self.job["passes"][0] = run
        self.job["updated"] -= 8 * 86400
        self.report()
        self.events.append(
            dict(self.event, id=run["observations"][1]["id"], revision=2)
        )
        self.refresh()
        trend = auto.summary(self.root)
        self.assertIsNone(trend["current"]["recall"])
        self.assertEqual(trend["previous"]["recall"], 0.5)
        self.assertEqual(trend["previous"]["retained"], 2)
        audits.change(self.root, "start", "12")
        council = audits.command(self.root, [])["council"]
        self.assertEqual((council["caught"], council["rescued_passes"]), (2, 1))
        self.job.update(status="clear", review_result="clear", findings=[], defects=[])
        self.refresh()
        council = audits.command(self.root, [])["council"]
        self.assertEqual((council["missed"], council["dropped_passes"]), (2, 1))

    def test_auto_draw_excludes_archived_exposures(self):
        import review

        self.job.update(
            chunks=2,
            hint_contexts={"1": self.first["context"]},
            review_version=review.REVIEW_VERSION,
        )
        self.refresh()
        with patch.object(families, "collect"):
            audits.collect(self.root)
            batch = audits.load(self.root)
            self.assertEqual(len(batch["items"]), 3)
            audits.collect(self.root)
            waiting = audits.load(self.root)
            self.assertFalse(waiting["items"])
            self.assertNotEqual(waiting["batch"], batch["batch"])
            audits.collect(self.root)
            self.assertEqual(waiting, audits.load(self.root))

    def test_rotation_and_expiration(self):
        self.refresh()
        with patch.object(families, "collect"):
            batch = audits.change(self.root, "start", "12")
            audits.collect(self.root)
            summary = auto.summary(self.root)["last"]
            self.assertEqual((summary["resolved"], summary["retained"]), (3, 1))
            self.assertNotEqual(batch["batch"], audits.load(self.root)["batch"])
            self.assertTrue(
                (self.root / f"audit-sample-{batch['batch']}.json").exists()
            )
            self.events.clear()
            self.refresh()
            audits.store(self.root, batch | dict(batch="5" * 32, started=1))
            audits.collect(self.root)
            self.assertEqual(auto.summary(self.root)["last"]["unresolved"], 3)
            self.assertFalse(judgments.history(self.root))

    def test_unknown_owner_and_missing_source_stay_unscored(self):
        self.refresh()
        self.events.append(
            dict(id=self.first["id"], source="owner", revision=2, label="unknown")
        )
        rows = self.refresh()
        self.assertNotIn(self.first["id"], rows)
        self.assertEqual(rows[self.second["id"]]["label"], "missed")
        self.job["passes"][1]["verified"] = False
        self.assertFalse(self.refresh())

    def test_held_repeat_measures_only_unique_losses_and_no_grades(self):
        self.first["role"], self.second["role"] = "resilience", "correctness"
        self.job.update(
            plan=dict(
                classifier=dict(backend="jev"),
                seats=[dict(role="correctness"), dict(role="resilience")],
            ),
            replan_shadow=dict(baseline="d" * 40),
            specialist_trial=dict(version=1, omit="resilience"),
            calls=dict(reviewer=4),
            seconds=dict(review=120),
            passes=[self.second, self.first],
        )
        with patch.object(families, "held", return_value={families.family(self.job)}):
            self.assertFalse(self.refresh())
            row = auto.evidence(self.root)["rollout"]["repositories"][0]
            self.assertEqual(row["current"]["reviews"], 0)
            t = row["trial"]
            self.assertEqual(
                (t["full"], t["proposed"], t["lost"], t["lost_verified"]), (2, 1, 1, 1)
            )
            measured = evaluation.command(self.root, ["forecasts"])["repositories"][0]
            self.assertEqual(measured["routing"], "regressed")
            self.assertEqual(measured["reviews"], 0)
            self.assertEqual(measured["costed"], 1)
            self.assertEqual(measured["per_100_calls"], 25)
            self.assertEqual(measured["per_minute"], 0.5)
            history = dict(self.job)
            history.pop("specialist_trial")
            pair = auto.benchmark(history, {self.event["id"]: self.event})
            self.assertEqual(pair["specialist_verified"], 1)
            self.assertEqual(pair["reviews"], 0)
            self.assertEqual(pair["costed_verified"], 1)
            history.pop("calls")
            self.assertEqual(auto.benchmark(history, {})["costed"], 0)
            for change in (
                dict(verified=False),
                dict(cached=True),
                dict(context="f" * 64),
            ):
                with patch.dict(self.first, change):
                    self.assertIsNone(auto.benchmark(self.job, {}))
            self.second = self.run_for("c", "correctness", [self.claim])
            self.job["passes"][0] = self.second
            self.report()
            self.refresh()
            t = auto.evidence(self.root)["rollout"]["repositories"][0]["trial"]
            self.assertEqual((t["groups"], t["lost"], t["verified"]), (1, 0, 1))
            self.assertNotIn("private detail", json.dumps(auto.evidence(self.root)))
        self.refresh()
        self.assertEqual(
            auto.evidence(self.root)["rollout"]["repositories"][0]["trial"]["full"], 0
        )

    def test_fixed_rollout_windows_and_delayed_rates(self):
        now = int(time.time())
        start = now - 100
        audits.store(self.root, start, auto.START)
        self.job.update(updated=start - 1)
        after = dict(
            self.job,
            number=2,
            updated=start,
            head="a" * 40,
            passes=[dict(self.second, id="c" * 64)],
            review_version="review-adaptive-v6",
            test_probes=[dict(measured=1, repeat=True)],
        )
        audits.store(self.root / "jobs", after, "after.json")
        self.refresh()
        row = auto.evidence(self.root)["rollout"]["repositories"][0]
        self.assertEqual(row["previous"]["reviews"], 1)
        self.assertEqual(row["current"]["zero_hit"], 1)
        self.assertEqual(row["current"]["refocused"], 1)
        self.assertIsNone(row["current"]["yield_rate"])
        self.assertEqual(row["direction"], "collecting")
        for age in (4, 24):
            with patch.object(time, "time", return_value=now + age * auto.DAY):
                self.refresh()
                row = auto.evidence(self.root)["rollout"]["repositories"][0]
                self.assertEqual(row["current"]["yield_rate"], 0)
                self.assertEqual(row["previous"]["reviews"], 1)

    def test_ci_windows_separate_late_lines_from_original_input(self):
        import late_coverage as late

        now = int(time.time())
        self.settings["coverage"] = {"demo/app": dict(suite="probe")}
        audits.store(self.root, self.settings, "settings.json")
        audits.store(self.root, now - 300, auto.START)
        audits.store(self.root, now - 100, auto.CI_START)
        self.job.update(
            updated=now - 150,
            base="1" * 40,
            merge_base="2" * 40,
            review_version="review-adaptive-v6",
            plan=dict(code_files=1),
            seconds=dict(ci=49, review=40),
            context=dict(
                fingerprint="a" * 64, coverage=dict(covered=1, total=4, percent=None)
            ),
        )
        after = dict(
            self.job,
            number=2,
            updated=now - 10,
            ci_policy=1,
            ci_fast=True,
            seconds=dict(review=35),
            head="3" * 40,
            passes=[dict(self.second, id="4" * 64)],
            context=dict(
                fingerprint="b" * 64, coverage=dict(covered=0, total=0, percent=None)
            ),
        )
        audits.store(self.root / "jobs", after, "after.json")
        audits.store(
            self.root,
            {
                late.key(after, self.settings): dict(
                    coverage=dict(covered=2, total=6, percent=33.33)
                )
            },
            late.FILE,
        )
        self.refresh()
        result = auto.evidence(self.root)
        self.assertEqual(result["rollout"]["start"], now - 300)
        self.assertEqual(result["rollout"]["repositories"][0]["current"]["reviews"], 2)
        row = result["ci_rollout"]["repositories"][0]
        a, b = row["previous"], row["current"]
        self.assertEqual((a["ci_seconds"], a["partial"], a["covered"]), (49, 1, 0))
        self.assertEqual((b["ci_fast"], b["ci_seconds"], b["covered"]), (1, 0, 0))
        self.assertEqual((b["late_full"], b["line_hits"], b["line_total"]), (1, 2, 6))
        self.assertNotIn(after["head"], json.dumps(result))
        self.assertNotIn("fingerprint", json.dumps(result))

    def test_pin_contract_is_independent_and_narrow(self):
        repo = self.root / "repo"
        repo.mkdir()

        def git(*args):
            return (
                subprocess.check_output(
                    [
                        "git",
                        "-c",
                        "user.name=Test",
                        "-c",
                        "user.email=test@example.org",
                        "-c",
                        "commit.gpgsign=false",
                        "-c",
                        "core.hooksPath=/dev/null",
                        *args,
                    ],
                    cwd=repo,
                )
                .decode()
                .strip()
            )

        git("init", "-q")

        def commit(link, pin, extra=1):
            (repo / "pin.json").write_text(
                json.dumps(dict(engineSha=pin * 40, other=extra))
            )
            git("add", "pin.json")
            git(
                "update-index",
                "--add",
                "--cacheinfo",
                "160000," + link * 40 + ",engine",
            )
            git("commit", "-qm", "pin")
            return git("rev-parse", "HEAD")

        self.settings["repos"]["demo"] = str(repo)
        audits.store(self.root, self.settings, "settings.json")
        self.events.clear()
        self.job.update(
            merge_base=commit("a", "a"),
            head=commit("b", "b"),
            scope=dict(mode="full", files=2),
            status="clear",
            passes=[self.second],
        )
        self.report()
        self.assertEqual(self.refresh()[self.second["id"]]["label"], "clean")
        self.job["head"] = commit("c", "b")
        self.assertFalse(self.refresh())
        self.job["head"] = commit("d", "d", 2)
        self.assertFalse(self.refresh())
        self.job["head"] = commit("e", "e")
        self.job["passes"] = [self.run_for("d", "correctness", [self.claim])]
        self.report()
        self.job["status"] = "posted"
        self.assertFalse(self.refresh())
        claim = dict(
            self.claim,
            path="pin.json",
            line=1,
            detail="engineSha does not match the engine gitlink.",
        )
        self.job["passes"] = [self.run_for("f", "correctness", [claim])]
        self.report()
        self.assertEqual(self.refresh()["f" * 64]["label"], "false-alert")
