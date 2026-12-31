"""Offline controls for delta planning and independent evidence recovery."""

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s
import replanning as shadow


class Shadow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        swap = patch.object(s, "ROOT", self.root)
        swap.start()
        self.addCleanup(swap.stop)
        self.config = dict(
            incremental=True,
            slugs={"toy": "org/toy"},
            providers=["codex"],
            repos={"toy": "."},
        )
        ci = dict(checks=1, failed=0, pending=0, patch_percent=None)
        plan = dict(
            depth="medium",
            seats=[dict(role="correctness")],
            files=2,
            changed_lines=98,
            test_files=0,
            assertions_removed=0,
            ci=ci,
            classifier=dict(
                backend="jev",
                model="jev",
                blast_radius=0.8,
                domain_risk=0.2,
                test_gap_risk=0.1,
                concurrency_failure_risk=0.1,
            ),
        )
        self.job = dict(
            kind="review",
            repo="toy",
            number=1,
            head="d" * 40,
            base="b" * 40,
            merge_base="c" * 40,
            policy="policy",
            focus=[],
            chunks=2,
            plan=plan,
            scope=dict(mode="full"),
            context=dict(version=1, status="indexed", coverage={}, groups=[]),
        )
        self.old = dict(
            self.job,
            head="a" * 40,
            complete=True,
            skipped=[],
            status="clear",
            review_result="clear",
            findings=[],
            reviewers=["codex"] * 2,
            passes=[],
            plan=dict(plan, changed_lines=97),
        )
        self.parts = []
        for i, path in enumerate(["x/edit.py", "y/stable.py"], 1):
            prompt = f"diff --git a/{path} b/{path}\n+1: return 42\n"
            self.parts.append((prompt, {(path, 1): "return 42"}))
            digest = s.routing.prompt_digest(
                s.chunk_scope("org/toy", self.old),
                "medium",
                s.planner.instruction(self.old["plan"], plan["seats"][0]) + prompt,
            )
            answer = dict(
                attempt_id=str(i) * 64,
                provider="codex",
                seconds=20,
                findings=[],
                evidence_checked=True,
                metadata={},
            )
            s.save(self.root / (digest + ".review.json"), answer)
            self.old["passes"].append(
                s.pass_record(
                    answer,
                    dict(digest=digest, cached=False),
                    i,
                    "correctness",
                    "medium",
                    hashlib.sha256(("org/toy\0" + prompt).encode()).hexdigest(),
                )
            )
        self.delta = (
            "1\t0\tx/edit.py\0",
            "diff --git a/x/edit.py b/x/edit.py\n"
            "--- a/x/edit.py\n+++ b/x/edit.py\n@@ -0,0 +1 @@\n+return 42\n",
        )

    def test_repeat_focus_marks_only_visible_edits_on_full_risky_patch(self):
        self.config["incremental"] = True
        self.job["chunks"] = 1
        self.job["plan"].update(depth="high", reasons=["concurrency"])
        lines = {
            ("first.py", 1): "keep",
            ("second.py", 11): "new",
            ("second.py", 12): "newer",
            ("second.py", 15): "last",
        }
        delta = set(list(lines)[1:]) | {("elsewhere", 42)}
        text = s.followup.repeat_focus(self.config, self.job, self.old, lines, delta)
        self.assertIn("#2 +11–12, #2 +15", text)
        self.assertNotIn("42", text)
        self.assertNotIn("second.py", text)
        self.assertEqual(self.job["scope"], dict(mode="full", repeat_ranges=2))
        for stale in (
            dict(policy="different"),
            dict(base="e" * 40),
            dict(complete=False),
            dict(scope=dict(mode="incremental")),
        ):
            self.assertEqual(
                s.followup.repeat_focus(self.config, self.job, self.old | stale, lines, delta),
                "",
            )
        self.assertEqual(s.followup.repeat_focus({}, self.job, self.old, lines, delta), "")

    def test_repeat_guide_reaches_both_reviewers_after_scanning_the_full_patch(self):
        self.job["plan"].update(
            depth="high",
            seats=[dict(role=r, preferred=None) for r in ("correctness", "resilience")],
        )
        self.config["providers"] = ["codex", "claude:opus"]
        self.config["pass_capacity"] = lambda: 1
        text = "added and unchanged sections"
        lines = {("x.py", 5): "return 3", ("x.py", 6): "return 4"}

        def observe(root, config, job, parts, prepared, verify, delta):
            delta.add(("x.py", 6))
            return dict(self.old, policy=job["policy"])

        def dispatch(config, root, prompt, private, save, **kwargs):
            return dict(provider="codex", findings=[], evidence_checked=True)

        with (
            patch.object(s, "inspect_pr", return_value=(self.job["merge_base"], self.job["plan"])),
            patch.object(s.r, "plan", return_value=[]),
            patch.object(s.r, "prepare", return_value=[(text, lines)]),
            patch.object(s.context_index, "build", return_value={}),
            patch.object(shadow, "observe", side_effect=observe),
            patch.object(s.r, "scan") as scan,
            patch.object(s.routing, "dispatch", side_effect=dispatch) as calls,
        ):
            s.handle_pr("toy", self.job, self.config)
        self.assertEqual(calls.call_count, 2)
        scanned = scan.call_args.args[0]
        self.assertIn("#1 +6", scanned)
        self.assertNotIn("#1 +5", scanned)
        self.assertTrue(scanned.endswith(text))
        for call in calls.call_args_list:
            self.assertTrue(call.args[2].endswith(scanned))
            self.assertEqual(call.kwargs["anchors"], lines)
        self.assertEqual(self.job["test_probes"], [])

    def test_broad_revisit_requires_all_original_locations_and_verified_claims(self):
        item = dict(path="test.py", line=7, severity="P2", detail="Stale example")
        related = dict(path="module.py", line=1, severity="P3", detail="Context")
        self.old["findings"] = [item | dict(related=related)]
        cache = self.root / (self.old["passes"][0]["digest"] + ".review.json")
        answer = s.load(cache)
        answer["findings"] = [item, related]
        s.save(cache, answer)
        self.old["passes"][0] = s.pass_record(
            answer, dict(digest=cache.name.split(".")[0], cached=False),
            1, "correctness", "medium", "a" * 64,
        )
        self.assertTrue(s.followup.minor_findings(self.root, self.old))
        self.old["findings"][0].pop("related")
        self.assertFalse(s.followup.minor_findings(self.root, self.old))
        self.old["findings"][0]["related"] = related | dict(severity="P1")
        self.assertFalse(s.followup.minor_findings(self.root, self.old))
        self.old["findings"][0]["related"] = related
        for change in (dict(evidence_checked=False), dict(provider="other")):
            s.save(cache, answer | change)
            with self.assertRaises(ValueError):
                s.followup.minor_findings(self.root, self.old)
        answer["findings"][0]["detail"] = "Changed after review"
        s.save(cache, answer)
        with self.assertRaises(ValueError):
            s.followup.minor_findings(self.root, self.old)

    def propose(self):
        with patch.object(shadow, "local_git", return_value=b""), patch.object(
            s.planner, "read_patch", return_value=self.delta
        ), patch.object(s.system_one, "classify", side_effect=AssertionError):
            return shadow.propose(
                self.config,
                self.job,
                self.old,
                self.parts,
                ["x/edit.py", "y/stable.py"],
                s.verified_panel,
            )

    def test_only_verified_unaffected_panel_and_no_external_call(self):
        decision = self.propose()
        self.assertEqual(decision["chunks"], [2])
        self.assertEqual(decision["delta_files"], 1)
        self.assertNotIn("stable.py", json.dumps(decision))
        self.old["passes"][1]["digest"] = "0" * 64
        self.assertFalse(self.propose()["chunks"])

    def test_shadow_uses_prior_evidence_and_preserves_risky_seats(self):
        import copy

        current = copy.deepcopy(self.job)
        old = copy.deepcopy(self.old)
        for item in (current, old):
            item["chunks"] = 1
            p = item["plan"]
            p.update(
                reasons=[], seats=[dict(role="correctness"), dict(role="regression")]
            )
            p["classifier"].update(test_gap_risk=0.57, needs_regression=0.57)
            item["context"]["coverage"] = dict(covered=3, total=3)
        old["passes"] = [
            dict(r, chunk=1, role=s["role"])
            for r, s in zip(old["passes"], old["plan"]["seats"])
        ]
        current["replan_shadow"] = dict(reason="jev_risk", delta_files=1, delta_lines=3)
        original = copy.deepcopy(current["plan"])
        shadow.freeze(current, old, [])
        self.assertEqual(current["specialist_trial"]["omit"], "regression")
        self.assertEqual(current["plan"], original)
        for obj, changes in (
            (old["passes"][1], dict(cached=True)),
            (current["plan"]["ci"], dict(pending=1)),
            (old["plan"], dict(depth="high")),
            (current["context"]["coverage"], dict(covered=2)),
            (current["replan_shadow"], dict(reason="delta_risk")),
            (old, dict(complete=False)),
        ):
            with patch.dict(obj, changes):
                shadow.freeze(current, old, [])
                self.assertIsNone(current["specialist_trial"]["omit"])
        shadow.freeze(current, old, [dict(chunk=1)])
        self.assertIsNone(current["specialist_trial"]["omit"])

    def test_repeat_focus_tracks_added_lines_not_whole_files(self):
        delta = set()
        with patch.object(shadow, "local_git", return_value=b""), patch.object(
            s.planner, "read_patch", return_value=self.delta
        ):
            shadow.propose(
                self.config,
                self.job,
                self.old,
                self.parts,
                ["x/edit.py", "y/stable.py"],
                s.verified_panel,
                delta,
            )
        self.assertEqual(delta, {("x/edit.py", 1)})

    def test_changed_context_and_prior_findings(self):
        self.old["findings"] = [dict(path="y/stable.py", severity="P2")]
        self.assertFalse(self.propose()["chunks"])
        self.old["findings"] = []
        prompt, lines = self.parts[1]
        self.parts[1] = ("new caller\n" + prompt, lines)
        self.assertFalse(self.propose()["chunks"])

    def test_risk_and_incomplete_history(self):
        for change in (
            dict(complete=False),
            dict(policy="different"),
            dict(base="e" * 40),
            dict(skipped=[1]),
        ):
            with patch.dict(self.old, change):
                self.assertFalse(self.propose()["chunks"])
        for change in (
            dict(assertions_removed=1),
            dict(depth="high"),
            dict(ci=dict(self.job["plan"]["ci"], pending=1)),
        ):
            with patch.dict(self.job["plan"], change):
                self.assertFalse(self.propose()["chunks"])
        with patch.dict(self.job["plan"]["classifier"], domain_risk=1.9):
            self.assertFalse(self.propose()["chunks"])
        self.delta = (self.delta[0], self.delta[1].replace("return 42", "lock()"))
        self.assertFalse(self.propose()["chunks"])

    def test_targeted_repair_requires_every_location_and_exact_quotes(self):
        lines = {
            ("a.py", 1): "return first",
            ("a.py", 2): "return second",
            ("b.py", 5): "raise ValueError",
            ("a.py", 99): "irrelevant",
        }
        dispute = s.publish.UnverifiedEvidence(
            "never copy this", [("a.py", 1), ("b.py", 5)]
        )
        prompt = shadow.repair_prompt(lines, dispute)
        self.assertNotIn("never copy", prompt)
        self.assertNotIn("irrelevant", prompt)
        self.assertIn("return second", prompt)
        findings = [
            dict(
                path=p,
                line=n,
                evidence=lines[p, n],
                severity="P2",
                detail="The empty case raises an exception.",
            )
            for p, n in sorted(dispute.locations)
        ]
        checked = shadow.check_repair(lines, dispute, findings)
        self.assertNotIn("evidence", checked[0])
        for invalid in (
            [],
            findings[:1],
            findings + [dict(findings[0], line=2)],
            [dict(findings[0], evidence="bad")] + findings[1:],
        ):
            with self.assertRaises(s.r.Failure):
                shadow.check_repair(lines, dispute, invalid)

    def test_missing_git_object_is_nonblocking_and_private(self):
        with patch.object(s.followup, "previous", return_value=self.old), patch.object(
            shadow, "local_git", side_effect=s.r.Failure("private details")
        ):
            shadow.observe(
                self.root,
                self.config,
                self.job,
                self.parts,
                ([], b""),
                s.verified_panel,
            )
        self.assertEqual(
            self.job.pop("replan_shadow"), dict(reason="unavailable", chunks=[])
        )
        self.assertNotIn("passes", self.job)

    def test_replay_counts_lost_finding_and_excludes_holdout_and_cache(self):
        old = dict(self.old, updated=1, calls=dict(reviewer=2))
        passes = [dict(run, id=str(i + 3) * 64) for i, run in enumerate(old["passes"])]
        passes[1]["observations"] = [dict(id="9" * 64)]
        passes[0]["cached"] = True
        job = dict(
            self.job,
            updated=2,
            status="posted",
            passes=passes,
            complete=True,
            calls=dict(reviewer=1),
            seconds=dict(review=20),
        )
        events = [
            dict(id="9" * 64, label="confirmed", source="owner"),
            dict(id=passes[1]["id"], label="caught", source="owner"),
        ]
        with patch.object(
            shadow.judgments, "records", return_value=[job, dict(job, number=9), old]
        ), patch.object(shadow.judgments, "history", return_value=events), patch.object(
            shadow.families,
            "held",
            return_value={shadow.families.family(dict(job, number=9))},
        ), patch.object(
            shadow,
            "reconstruct",
            return_value=(self.parts, ["x/edit.py", "y/stable.py"]),
        ), patch.object(
            shadow, "local_git", return_value=b""
        ), patch.object(
            s.planner, "read_patch", return_value=self.delta
        ):
            data = shadow.report(self.root, self.config, 1, s.verified_panel)
        self.assertEqual(data["repeats"], 1)
        self.assertEqual(
            data["would_skip"],
            dict(
                passes=1,
                model_seconds=20,
                observations=1,
                confirmed=1,
                pass_grades={"caught": 1},
            ),
        )
        self.assertEqual(data["same_fragment_and_role"], data["would_skip"])
        self.assertNotIn("org/toy", json.dumps(data))

    def test_capture_is_local_and_preserves_live_plan(self):
        before = json.dumps(self.job, sort_keys=True)
        with patch.object(s.followup, "previous", return_value=self.old), patch.object(
            shadow, "local_git", return_value=b""
        ), patch.object(s.planner, "read_patch", return_value=self.delta), patch.object(
            s.system_one, "classify"
        ) as classify:
            shadow.observe(
                self.root,
                self.config,
                self.job,
                self.parts,
                (["x/edit.py", "y/stable.py"], b"patch"),
                s.verified_panel,
            )
            classify.assert_not_called()
        proposal = self.job.pop("replan_shadow")
        self.assertEqual(proposal["chunks"], [2])
        self.assertEqual(proposal["baseline"], self.old["head"])
        self.assertEqual(json.dumps(self.job, sort_keys=True), before)

    def test_repair_abstention_and_bounded_window(self):
        dispute = s.publish.UnverifiedEvidence("private", [("x", 1)])
        lines = {("x", 1): "return first"}
        timing = {}
        with patch.object(s.r, "scan") as scan:
            prompt = shadow.prepare_repair(timing, "a" * 4000, lines, dispute, ".")
            scan.assert_called_once_with(prompt, ".")
            self.assertLess(timing["citation_repair"]["focused_bytes"], 4000)
            with self.assertRaises(s.publish.UnconfirmedCitation):
                shadow.check_repair(lines, dispute, [])
            fallback = shadow.prepare_repair(
                timing, "original", {("x", 1): "x" * 10000}, dispute, "."
            )
            self.assertEqual(fallback, "original")
            self.assertEqual(timing["citation_repair"], dict(unavailable=True))

    def test_report_separates_focused_attempts_from_legacy_simulations(self):
        first = dict(
            self.old,
            updated=1,
            calls=dict(reviewer=2),
            evidence_retry="verified",
            repair_shadow=dict(
                targets=1, original_bytes=6000, focused_bytes=2000, compatible=True
            ),
        )
        second = dict(
            first,
            number=2,
            evidence_retry="unconfirmed",
            complete=False,
            skipped=[dict(reason="unconfirmed citations")],
            status="posted",
            citation_repair=dict(
                targets=2, original_bytes=8000, focused_bytes=2500, attempted=True
            ),
        )
        with patch.object(shadow.judgments, "records", return_value=[first, second]):
            report = shadow.report(self.root, self.config, 2, s.verified_panel)
        stats = report["citation_repair"]
        self.assertEqual(stats["measured"], 2)
        self.assertEqual(stats["focused_attempts"], 1)
        self.assertEqual(stats["focused_verified"], 0)
        self.assertEqual(stats["partial_reports"], 1)
        self.assertEqual(stats["compatible_answers"], 1)
