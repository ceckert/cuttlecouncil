"""Check structured evidence without a live subscription or network."""

import contextlib
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s


class Evidence(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(s, "ROOT", self.root))
        stack.enter_context(
            patch.object(
                s.routing, "snapshot", return_value=dict(weight=1, reason="ready")
            )
        )
        self.scan = stack.enter_context(patch.object(s.r, "scan"))
        self.invoke = stack.enter_context(patch.object(s.r, "invoke"))
        self.config = dict(
            providers=s.DEFAULTS,
            reserve=0.03,
            repos={"toy": "."},
            slugs={"toy": "org/toy"},
            post_findings=True,
            receipts=True,
        )
        self.quote = "raise ValueError(value)"
        self.finding = dict(
            path="a.py",
            line=1,
            severity="P2",
            detail="The empty case triggers an exception.",
            evidence=self.quote,
        )
        self.lines = {("a.py", 1): "    " + self.quote, ("b.py", 1): "return 0"}

    def dispatch(self):
        return s.routing.dispatch(
            self.config, self.root, "prompt", self.root, s.save, anchors=self.lines
        )

    def test_evidence_removed_from_cache_response_and_logs(self):
        self.invoke.return_value = [self.finding]
        first = self.dispatch()
        self.assertTrue(first["evidence_checked"])
        self.assertNotIn("evidence", first["findings"][0])
        self.assertEqual(first, self.dispatch())
        self.invoke.assert_called_once()
        for path in self.root.iterdir():
            self.assertNotIn(self.quote, path.read_text())

    def test_missing_cache_proof_forces_validation(self):
        self.invoke.return_value = []
        self.dispatch()
        cache = next(self.root.glob("*.review.json"))
        data = s.load(cache)
        data.pop("evidence_checked")
        s.save(cache, data)
        self.dispatch()
        self.assertEqual(self.invoke.call_count, 2)

    def run_review(
        self, replies, *, parts=1, guard=None, roles=("correctness",), resume=False,
        prefix="patch",
    ):
        self.invoke.side_effect = replies
        path = self.root / "job.json"
        if not resume:
            s.record(path, dict(repo="toy", number=1, base="b", head="a"), "queued")
        plan = dict(
            ci={},
            depth="low",
            seats=[dict(preferred=None, role=role) for role in roles],
        )
        with patch.object(s, "inspect_pr", return_value=("base", plan)), patch.object(
            s.r, "plan", return_value=[]
        ), patch.object(
            s.r,
            "prepare",
            return_value=[(f"{prefix} {i}", self.lines) for i in range(parts)],
        ), patch.object(
            s.planner, "instruction", side_effect=lambda plan, seat: seat["role"]
        ), patch.object(
            s.publish, "post"
        ) as post:
            post.return_value = "receipt"
            s.execute(path, self.config, guard)
        self.assertFalse(s.routing._running)
        return s.load(path), post

    def test_local_check_is_scanned_bound_to_the_cache_and_advisory(self):
        self.lines = {("a.spec.ts", 2): "expect(value).toBe(value)"}
        job, _ = self.run_review([[]])
        self.assertEqual(job["review_checks"], ["self_check"])
        prompt = self.invoke.call_args.args[2]
        self.assertIn("same identifier", prompt)
        self.assertTrue(any("same identifier" in c.args[0] for c in self.scan.call_args_list))
        self.assertEqual(job["passes"][0]["digest"],
                         s.routing.prompt_digest("org/toy", "low", prompt))
        self.assertEqual(job["findings"], [])
        self.assertEqual(self.invoke.call_count, 1)

    def test_test_probe_is_scanned_and_bound_to_the_cached_prompt(self):
        self.lines = {("a.py", 1): "retry()"}
        job, _ = self.run_review([[]])
        self.assertEqual(job["test_probes"][0]["scenarios"], ["retry"])
        prompt = self.invoke.call_args.args[2]
        self.assertIn("coverage unknown", prompt)
        self.assertTrue(
            any("Test probes" in call.args[0] for call in self.scan.call_args_list)
        )
        self.assertEqual(job["passes"][0]["digest"],
                         s.routing.prompt_digest("org/toy", "low", prompt))

    def test_independent_roles_overlap_and_post_once_in_plan_order(self):
        together = threading.Barrier(3, timeout=5)
        roles = ("correctness", "regression", "resilience")

        def answer(provider, model, prompt, cwd, *args):
            together.wait()
            return [self.finding] if "regression" in prompt else []

        job, post = self.run_review(answer, roles=roles)
        self.assertEqual(job["status"], "posted")
        self.assertEqual(len(set(job["reviewers"])), 3)
        self.assertEqual([m["role"] for m in job["models"]], list(roles))
        self.assertEqual(len({c.args[3] for c in self.invoke.call_args_list}), 3)
        self.assertEqual(len(job["findings"]), 1)
        post.assert_called_once()

    def test_correctness_reserves_the_only_ready_family_before_optional_roles(self):
        dispatch = s.routing.dispatch
        optional_entered = threading.Event()

        def lagging_worker(*args, **kwargs):
            if "correctness" in args[2]:
                # Reproduce a slow worker before it can even ask for admission.
                optional_entered.wait(0.2)
            else:
                optional_entered.set()
            return dispatch(*args, **kwargs)

        with patch.object(
            s.routing, "dispatch", side_effect=lagging_worker
        ), patch.object(
            s.routing,
            "snapshot",
            side_effect=lambda key, *args: dict(
                weight=0.1 if key == "claude:opus" else 0, reason="probe"
            ),
        ):
            job, post = self.run_review(
                [[]], roles=("correctness", "regression", "resilience")
            )
        self.assertEqual(job["status"], "clear")
        self.invoke.assert_called_once()
        self.assertIn("correctness", self.invoke.call_args.args[2])
        self.assertEqual(len(job["skipped"]), 2)
        post.assert_called_once()

    def test_failed_primary_admission_does_not_fund_optional_work(self):
        with patch.object(s.routing, "snapshot", return_value=dict(weight=0)):
            with patch.object(s.routing, "dispatch", wraps=s.routing.dispatch) as route:
                job, post = self.run_review([], roles=("correctness", "regression"))
        self.assertEqual(job["status"], "waiting")
        route.assert_called_once()
        self.invoke.assert_not_called()
        post.assert_not_called()

    def test_preserve_independent_claims_and_cache_lineage_before_merging(self):
        def respond(provider, model, prompt, cwd, event, metadata, effort):
            metadata["model"] = provider + "-resolved"
            if "regression" in prompt:
                return [self.finding | dict(severity="P1")]
            return [
                self.finding,
                self.finding
                | dict(detail="Another distinct failure at the same anchor."),
            ]

        roles = ("correctness", "regression")
        job, post = self.run_review(respond, roles=roles)
        a, b = job["passes"]
        self.assertEqual([a["role"], b["role"]], list(roles))
        self.assertEqual(a["context"], b["context"])
        self.assertNotEqual(a["digest"], b["digest"])
        outcomes = [
            json.loads(row)
            for path in self.root.glob("*.outcomes")
            for row in path.read_text().splitlines()
        ]
        self.assertCountEqual([a["id"], b["id"]], [o["attempt_id"] for o in outcomes])
        for entry in (a, b):
            self.assertEqual(
                entry["model"], entry["provider"].split(":")[0] + "-resolved"
            )
            self.assertEqual(entry["chunk"], 1)
            self.assertFalse(entry["cached"])
        claims = a["observations"] + b["observations"]
        self.assertEqual(len({item["id"] for item in claims}), 3)
        self.assertEqual(len({item["evidence"] for item in claims}), 1)
        self.assertEqual([x["severity"] for x in claims], ["P2", "P2", "P1"])
        self.assertNotIn(self.quote, json.dumps(claims))
        self.assertNotIn(self.finding["detail"], json.dumps(claims))
        self.assertEqual(len(job["findings"]), 2)
        self.assertEqual(job["findings"][0]["severity"], "P1")
        first, second = job["defects"]
        self.assertNotEqual(first["id"], second["id"])
        self.assertCountEqual(first["observations"], [claims[i]["id"] for i in (0, 2)])
        self.assertEqual(second["observations"], [claims[1]["id"]])
        inline, digest = s.publish.split_findings(job, [], self.root)
        self.assertEqual([inline, digest], [[job["findings"][0]], [job["findings"][1]]])
        post.assert_called_once()
        replay, _ = self.run_review(respond, roles=roles)
        self.assertEqual(self.invoke.call_count, 2)
        self.assertEqual(replay["passes"], [dict(x, cached=True) for x in (a, b)])
        self.assertEqual(replay["defects"], job["defects"])

    def test_cache_without_origin_does_not_manufacture_new_trials(self):
        self.run_review([[self.finding]])
        path = next(self.root.glob("*.review.json"))
        old = s.load(path)
        old.pop("attempt_id")
        old.pop("seconds")
        s.save(path, old)
        first, _ = self.run_review([])
        second, _ = self.run_review([])
        self.invoke.assert_called_once()
        entry = first["passes"][0]
        self.assertTrue(entry["cached"])
        self.assertIsNone(entry["seconds"])
        self.assertEqual(entry, second["passes"][0])

    def test_clean_and_failed_calls_are_not_conflated(self):
        job, _ = self.run_review([self.bad_quote(), [self.finding]])
        self.assertEqual(len(job["passes"]), 1)
        self.assertEqual(job["passes"][0]["provider"], job["reviewers"][0])
        self.assertEqual(len(job["passes"][0]["observations"]), 1)
        for cache in self.root.glob("*.review.json"):
            cache.unlink()
        clean, _ = self.run_review([[]])
        self.assertNotEqual(clean["passes"][0]["id"], job["passes"][0]["id"])
        self.assertEqual(clean["passes"][0]["observations"], [])

    def full_panel(self, replacement):
        together = threading.Barrier(3, timeout=5)
        roles = ("correctness", "regression", "resilience")
        calls = []
        active = set()
        lock = threading.Lock()

        def answer(provider, model, prompt, cwd, *args):
            with lock:
                self.assertNotIn(provider, active)
                active.add(provider)
                calls.append((provider, prompt))
                first_wave = len(calls) <= 3
            try:
                if not first_wave:
                    return replacement
                together.wait()
                return self.bad_quote() if "correctness" in prompt else []
            finally:
                with lock:
                    active.remove(provider)

        job, post = self.run_review(answer, roles=roles)
        self.assertEqual(len(calls), 4)
        self.assertEqual(len({c[0] for c in calls[:3]}), 3)
        first = next(c for c in calls[:3] if "correctness" in c[1])
        self.assertNotEqual(first[0], calls[-1][0])
        self.assertNotEqual(first[1], calls[-1][1])
        self.assertIn(self.quote, calls[-1][1])
        return job, post

    def test_full_panel_can_independently_recover_a_citation(self):
        job, post = self.full_panel([self.finding])
        self.assertEqual(job["status"], "posted")
        self.assertEqual(job["evidence_retry"], "verified")
        self.assertEqual(len(job["reviewers"]), 3)
        self.assertEqual(len(set(job["reviewers"])), 2)
        self.assertEqual(len(job["findings"]), 1)
        self.assertTrue(job["complete"])
        post.assert_called_once()

    def test_full_panel_cannot_recover_with_a_clean_answer(self):
        job, post = self.full_panel([])
        self.assertEqual(job["status"], "incomplete")
        self.assertEqual(job["evidence_retry"], "unconfirmed")
        post.assert_not_called()

    def test_simultaneous_bad_evidence_stays_incomplete(self):
        together = threading.Barrier(2, timeout=5)

        def answer(*args):
            if self.invoke.call_count <= 2:
                together.wait()
            return self.bad_quote()

        job, post = self.run_review(answer, roles=("correctness", "regression"))
        self.assertEqual(job["status"], "incomplete")
        self.assertLessEqual(self.invoke.call_count, 3)
        self.assertEqual(job.get("evidence_retry"), "unconfirmed")
        post.assert_not_called()

    def bad_quote(self):
        return [self.finding | dict(evidence="made-up evidence")]

    def test_one_independent_retry_with_verified_evidence(self):
        job, post = self.run_review([self.bad_quote(), [self.finding]])
        first, second = [call.args for call in self.invoke.call_args_list]
        self.assertNotEqual(first[0], second[0])
        self.assertNotEqual(first[2], second[2])
        self.assertIn(self.quote, second[2])
        self.assertNotIn("return 0", second[2])
        self.assertNotIn("made-up evidence", second[2])
        self.scan.assert_called_once()
        self.assertEqual(self.scan.call_args.args[0], second[2])
        self.assertFalse(list(self.root.glob("*.review.json")))
        self.assertEqual(job["citation_repair"]["targets"], 1)
        self.assertTrue(job["citation_repair"]["attempted"])
        self.assertEqual(job["citation_repair"]["original_bytes"], len(first[2].encode()))
        self.assertEqual(job["status"], "posted")
        self.assertEqual(job["evidence_retry"], "verified")
        self.assertEqual(job["reviewers"][0].split(":")[0], second[0])
        self.assertEqual(len(job["findings"]), 1)
        post.assert_called_once()
        for file in self.root.iterdir():
            self.assertNotIn(self.quote, file.read_text())
            self.assertNotIn("made-up evidence", file.read_text())

    def test_held_alternate_can_use_free_sibling_for_validation(self):
        self.config["pass_capacity"] = lambda: 1
        with patch.object(
            s.routing,
            "snapshot",
            side_effect=lambda key, *args: dict(
                weight=0 if key.startswith("agy") else 1, reason="probe"
            ),
        ):
            job, post = self.run_review(
                [[], self.bad_quote(), [self.finding]],
                roles=("correctness", "regression"),
            )
        self.assertEqual(job["status"], "posted")
        self.assertEqual(job["evidence_retry"], "verified")
        self.assertEqual(len(set(job["reviewers"])), 1)
        self.assertEqual(self.invoke.call_count, 3)
        post.assert_called_once()

    def test_malformed_mandatory_output_defers_once_without_posting(self):
        self.config["providers"] = ["codex"]
        job, post = self.run_review([s.r.InvalidReview("malformed")])
        self.assertEqual(job["status"], "queued")
        self.assertTrue(job["validation_deferred"])
        self.assertGreater(job["retry_after"], s.time.time())
        self.assertNotIn("evidence_retry", job)
        post.assert_not_called()

    def test_malformed_recovery_requires_new_poll_and_successful_validation(self):
        self.config["providers"] = ["codex"]
        (self.root / "jobs").mkdir()
        pr = dict(number=1, baseRefOid="a" * 40, headRefOid="b" * 40)
        path = s.jobfile("toy", pr)
        plan = dict(
            ci={}, depth="low", seats=[dict(role="correctness", preferred=None)]
        )
        self.invoke.side_effect = [s.r.InvalidReview("bad"), [self.finding]]
        with patch.object(s, "prs", return_value=[pr]), patch.object(
            s, "inspect_pr", return_value=("base", plan)
        ), patch.object(s.r, "plan", return_value=[]), patch.object(
            s.r, "prepare", return_value=[("patch", self.lines)]
        ), patch.object(
            s.planner, "instruction", return_value="review"
        ), patch.object(
            s.publish, "post", return_value="receipt"
        ) as post:
            s.tick(self.config)
            s.tick(self.config)
            self.invoke.assert_called_once()
            post.assert_not_called()
            with patch.object(
                s.time, "time", return_value=s.load(path)["retry_after"] + 1
            ):
                s.tick(self.config)
            self.assertEqual(s.load(path)["status"], "posted")
            self.assertEqual(self.invoke.call_count, 2)
            post.assert_called_once()

    def test_scan_failure_prevents_focused_dispatch(self):
        self.scan.side_effect = s.r.SecurityHold("unavailable")
        job, post = self.run_review([self.bad_quote(), [self.finding]])
        self.assertEqual(job["status"], "security_hold")
        self.invoke.assert_called_once()
        post.assert_not_called()

    def test_partial_keeps_verified_claim_and_reviews_remaining_chunks(self):
        self.config["pass_capacity"] = lambda: 1
        job, post = self.run_review(
            [[self.finding], self.bad_quote(), [], [], []],
            roles=("correctness", "regression"), parts=2,
        )
        self.assertEqual(self.invoke.call_count, 5)
        self.assertEqual(job["status"], "posted")
        self.assertFalse(job["complete"])
        self.assertEqual(job["evidence_retry"], "unconfirmed")
        self.assertEqual(len(job["passes"]), 3)
        self.assertEqual(len(job["findings"]), 1)
        self.assertEqual(job["skipped"][0]["chunk"], 1)
        self.assertIn("unconfirmed", s.publish.pass_summary(job))
        self.assertIn("3/4", s.publish.pass_summary(job))
        self.assertNotIn("made-up evidence", json.dumps(job))
        post.assert_called_once()

    def test_unconfirmed_primary_needs_verified_sibling_and_partial_label(self):
        self.config["pass_capacity"] = lambda: 1
        job, post = self.run_review(
            [self.bad_quote(), [], [self.finding]], roles=("correctness", "resilience")
        )
        self.assertFalse(job["complete"])
        self.assertEqual(job["status"], "posted")
        self.assertEqual(len(job["findings"]), 1)
        self.assertEqual(job["passes"][0]["role"], "resilience")
        self.assertIn("incomplete correctness", s.publish.pass_summary(job))
        post.assert_called_once()

    def test_recovery_rejects_extra_claim_even_with_all_required_lines(self):
        other = self.finding | dict(path="b.py", evidence="return 0")
        job, post = self.run_review([self.bad_quote(), [self.finding, other]])
        self.assertEqual(job["status"], "incomplete")
        self.assertFalse(list(self.root.glob("*.review.json")))
        post.assert_not_called()

    def test_no_verified_coverage_for_one_chunk_keeps_findings_local(self):
        job, post = self.run_review([[self.finding], self.bad_quote(), []], parts=2)
        self.assertEqual(job["status"], "incomplete")
        self.assertEqual(len(job["findings"]), 1)
        self.assertFalse(job["complete"])
        post.assert_not_called()

    def test_unconfirmed_sibling_replacement_still_blocks_publication(self):
        self.config["pass_capacity"] = lambda: 1
        with patch.object(
            s.routing,
            "snapshot",
            side_effect=lambda key, *args: dict(
                weight=0 if key.startswith("agy") else 1, reason="probe"
            ),
        ):
            job, post = self.run_review(
                [[], self.bad_quote(), []], roles=("correctness", "regression")
            )
        self.assertEqual(job["status"], "incomplete")
        self.assertEqual(job["evidence_retry"], "unconfirmed")
        self.assertEqual(self.invoke.call_count, 3)
        post.assert_not_called()

    def test_bad_quote_cannot_become_clean_via_fallback(self):
        job, post = self.run_review([self.bad_quote(), []])
        self.assertEqual(job["status"], "incomplete")
        self.assertEqual(self.invoke.call_count, 2)
        post.assert_not_called()
        self.assertFalse(s.routing._running)
        self.assertFalse(list(self.root.glob("*.review.json")))
        for file in self.root.iterdir():
            self.assertNotIn("made-up evidence", file.read_text())

    def test_unrelated_finding_cannot_replace_unsupported_location(self):
        other = self.finding | dict(path="b.py", evidence="return 0")
        job, post = self.run_review([self.bad_quote(), [other]])
        self.assertEqual(job["status"], "incomplete")
        self.assertFalse(list(self.root.glob("*.review.json")))
        post.assert_not_called()

    def test_cannot_drop_a_second_claim_on_another_line(self):
        other = self.finding | dict(path="b.py", evidence="return 0")
        job, post = self.run_review([self.bad_quote() + [other], [self.finding]])
        self.assertEqual(job["status"], "incomplete")
        post.assert_not_called()

    def test_out_of_patch_claim_cannot_trigger_a_retry(self):
        job, post = self.run_review([[self.finding | dict(line=42)]])
        self.assertEqual(job["status"], "incomplete")
        self.invoke.assert_called_once()
        post.assert_not_called()

    def test_paused_before_recovery_fails_closed(self):
        def pause(*args):
            (self.root / "paused").touch()
            return self.bad_quote()

        job, post = self.run_review(pause)
        self.assertEqual(job["status"], "incomplete")
        self.invoke.assert_called_once()
        post.assert_not_called()

    def test_retry_failure_never_cascades_to_a_third_provider(self):
        job, post = self.run_review([self.bad_quote(), s.r.Unavailable(), []])
        self.assertEqual(job["status"], "incomplete")
        self.assertEqual(self.invoke.call_count, 2)
        post.assert_not_called()

    def test_later_optional_mismatches_withhold_whole_pass_and_finish(self):
        self.config["pass_capacity"] = lambda: 1
        roles = ("correctness", "regression", "resilience")
        # A primary abstention, then two more disputed optional passes.
        job, post = self.run_review(
            [self.bad_quote(), [], [self.finding], [],
             [], self.bad_quote() + [self.finding], [],
             [], [], self.bad_quote(), [], [], []],
            parts=4, roles=roles,
        )
        self.assertEqual(job["status"], "posted")
        self.assertFalse(job["complete"])
        self.assertEqual(job["calls"]["reviewer"], 13)
        self.assertEqual(len(job["passes"]), 9)
        self.assertEqual(len(job["findings"]), 1)
        self.assertEqual(len(job["evidence_failures"]), 3)
        self.assertEqual([(x["chunk"], x["role"]) for x in job["skipped"]],
                         [(1, "correctness"), (2, "regression"), (3, "resilience")])
        self.assertIn("9/12", s.publish.pass_summary(job))
        self.assertNotIn("made-up evidence", json.dumps(job))
        post.assert_called_once()

    def test_verified_retry_then_optional_mismatch_cannot_be_complete(self):
        self.config["pass_capacity"] = lambda: 1
        job, post = self.run_review(
            [self.bad_quote(), [self.finding], [], [], self.bad_quote()],
            parts=2, roles=("correctness", "regression"),
        )
        self.assertEqual(job["status"], "posted")
        self.assertFalse(job["complete"])
        self.assertEqual(self.invoke.call_count, 5)
        self.assertEqual(job["evidence_retry"], "verified")
        self.assertIn("unconfirmed citations", s.publish.pass_summary(job))
        post.assert_called_once()

    def test_later_quote_gap_cannot_clear_or_excuse_invalid_location(self):
        self.config["pass_capacity"] = lambda: 1
        roles = ("correctness", "regression")
        for i, replies in enumerate((
            [[], self.bad_quote(), [], [], self.bad_quote()],
            [[self.finding], self.bad_quote(), [], [], [self.finding | dict(line=77)]],
        )):
            with self.subTest(i=i):
                job, post = self.run_review(replies, parts=2, roles=roles, prefix=f"case{i}")
                self.assertEqual(job["status"], "incomplete")
                post.assert_not_called()

    def test_concurrent_optional_mismatches_need_verified_primary(self):
        roles = ("correctness", "regression", "resilience")
        barrier = threading.Barrier(3, timeout=5)

        def answer(provider, model, prompt, *args):
            if prompt.endswith("patch 0"):
                return self.bad_quote() if prompt.startswith("regression") else [self.finding]
            if prompt.endswith("patch 1"):
                barrier.wait()
                return [] if prompt.startswith("correctness") else self.bad_quote()
            return []

        job, post = self.run_review(answer, parts=2, roles=roles)
        self.assertEqual(job["status"], "posted")
        self.assertEqual(len(job["withheld_citations"]), 2)
        self.assertEqual(self.invoke.call_count, 7)
        self.assertEqual(len(job["passes"]), 3)
        self.assertFalse(job["complete"])
        post.assert_called_once()

    def test_later_mismatch_without_verified_correctness_stops(self):
        self.config["pass_capacity"] = lambda: 1
        original = s.pass_record

        def unverified(*args):
            run = original(*args)
            if run["chunk"] == 2 and run["role"] == "correctness":
                run["verified"] = False
            return run

        with patch.object(s, "pass_record", side_effect=unverified):
            job, post = self.run_review(
                [[self.finding], self.bad_quote(), [], [], [], self.bad_quote(), []],
                parts=2, roles=("correctness", "regression", "resilience"),
            )
        self.assertEqual(job["status"], "incomplete")
        self.assertEqual(len(job["findings"]), 1)
        post.assert_not_called()

    def test_later_withheld_pass_binds_on_resume(self):
        self.config["pass_capacity"] = lambda: 1
        roles = ("correctness", "regression")
        dispatch = s.routing.dispatch

        def delayed(config, root, prompt, *args, **kwargs):
            if prompt == "correctnesspatch 2":
                raise s.PollUnavailable
            return dispatch(config, root, prompt, *args, **kwargs)

        with patch.object(s.routing, "dispatch", side_effect=delayed):
            job, post = self.run_review(
                [[self.finding], self.bad_quote(), [], [], self.bad_quote()],
                parts=3, roles=roles,
            )
        post.assert_not_called()
        self.assertEqual(job["status"], "queued")
        self.assertEqual(self.invoke.call_count, 5)
        path = self.root / "job.json"
        changed = s.load(path)
        changed["withheld_citations"][0]["digest"] = "0" * 64
        s.save(path, changed)
        stale, post = self.run_review([], parts=3, roles=roles, resume=True)
        self.assertEqual(stale["status"], "incomplete")
        self.assertEqual(self.invoke.call_count, 5)
        post.assert_not_called()
        s.save(path, job)
        resumed, post = self.run_review([[], []], parts=3, roles=roles, resume=True)
        self.assertEqual(resumed["status"], "posted")
        self.assertEqual(self.invoke.call_count, 7)
        self.assertEqual(resumed["skipped"], job["skipped"])
        self.assertEqual(len(resumed["evidence_failures"]), 2)
        post.assert_called_once()

    def test_only_one_evidence_retry_across_chunks(self):
        job, post = self.run_review(
            [self.bad_quote(), [self.finding], self.bad_quote(), [self.finding]],
            parts=2,
        )
        self.assertEqual(job["status"], "incomplete")
        self.assertEqual(self.invoke.call_count, 3)
        post.assert_not_called()

    def test_no_alternate_provider_keeps_review_incomplete(self):
        self.config["providers"] = ["codex"]
        job, post = self.run_review([self.bad_quote()])
        self.assertEqual(job["status"], "incomplete")
        self.invoke.assert_called_once()
        post.assert_not_called()

    def delayed_after_abstention(self, delay, *, findings=True, primary=False):
        self.config["pass_capacity"] = lambda: 1
        dispatch = s.routing.dispatch

        def delayed(config, root, prompt, *args, **kwargs):
            if prompt == "correctnesspatch 1":
                raise delay
            return dispatch(config, root, prompt, *args, **kwargs)

        verified = [self.finding] if findings else []
        replies = [self.bad_quote(), [], verified] if primary else [verified, self.bad_quote(), []]
        with patch.object(s.routing, "dispatch", side_effect=delayed):
            job, post = self.run_review(
                replies, parts=2, roles=("correctness", "regression")
            )
        post.assert_not_called()
        self.assertEqual(job["evidence_retry"], "unconfirmed")
        self.assertEqual(self.invoke.call_count, 3)
        self.assertNotIn("made-up evidence", json.dumps(job))
        return job

    def test_later_provider_delay_resumes_partial_without_second_repair(self):
        waiting = self.delayed_after_abstention(s.routing.Deferred("busy"))
        self.assertEqual(waiting["status"], "waiting")
        job, post = self.run_review(
            [[], []], parts=2, roles=("correctness", "regression"), resume=True
        )
        self.assertEqual(job["status"], "posted")
        self.assertTrue(job["passes"][0]["cached"])
        self.assertEqual(self.invoke.call_count, 5)
        self.assertEqual(job["skipped"], waiting["skipped"])
        self.assertEqual(len(job["evidence_failures"]), 1)
        self.assertEqual(job["evidence_retry"], "unconfirmed")
        self.assertFalse(job["complete"])
        self.assertIn("unconfirmed citations", s.publish.pass_summary(job))
        post.assert_called_once()

    def test_abstention_survives_repeated_delays_and_parallel_resumption(self):
        waiting = self.delayed_after_abstention(s.routing.Deferred("busy"))
        self.config["pass_capacity"] = lambda: 2
        roles = ("correctness", "regression")

        def lost_poll():
            raise s.PollUnavailable

        job, post = self.run_review(
            [], parts=2, guard=lost_poll, roles=roles, resume=True
        )
        self.assertEqual(job["status"], "queued")
        self.assertEqual(job["citation_abstention"], waiting["citation_abstention"])
        post.assert_not_called()
        job, post = self.run_review([[], []], parts=2, roles=roles, resume=True)
        self.assertEqual(job["status"], "posted")
        self.assertEqual(job["skipped"], waiting["skipped"])
        self.assertEqual(self.invoke.call_count, 5)
        post.assert_called_once()

    def test_poll_after_primary_abstention_never_resumes_as_clean(self):
        job = self.delayed_after_abstention(s.PollUnavailable(), findings=False, primary=True)
        self.assertEqual(job["status"], "queued")
        job, post = self.run_review(
            [[], []], parts=2, roles=("correctness", "regression"), resume=True
        )
        self.assertEqual(job["status"], "incomplete")
        self.assertEqual(len(job["passes"]), 3)
        self.assertEqual(job["skipped"][0]["role"], "correctness")
        post.assert_not_called()

    def test_resumed_abstention_preserves_spent_budget_and_coverage_gate(self):
        self.delayed_after_abstention(s.PollUnavailable())
        job, post = self.run_review(
            [self.bad_quote(), [self.finding]], parts=2,
            roles=("correctness", "regression"), resume=True,
        )
        self.assertEqual(job["status"], "incomplete")
        self.assertEqual(self.invoke.call_count, 4)
        post.assert_not_called()

    def test_changed_revision_or_role_cannot_replay_abstention(self):
        job = self.delayed_after_abstention(s.PollUnavailable())
        for head, role, prefix in (
            ("new", "regression", "patch"),
            ("a", "resilience", "patch"),
            ("a", "regression", "changed"),
        ):
            s.save(self.root / "job.json", dict(job, head=head))
            stale, post = self.run_review(
                [[], [], [], []], parts=2, roles=("correctness", role), resume=True, prefix=prefix
            )
            self.assertEqual(stale["status"], "incomplete")
            self.assertEqual(self.invoke.call_count, 3)
            post.assert_not_called()

    def test_failed_poll_does_not_requeue_without_the_evidence_requirement(self):
        def guard():
            if self.invoke.called:
                raise s.PollUnavailable

        job, post = self.run_review([self.bad_quote(), []], guard=guard)
        self.assertEqual(job["status"], "incomplete")
        self.invoke.assert_called_once()
        post.assert_not_called()

    def test_recheck_head_before_retry(self):
        def guard():
            if self.invoke.called:
                raise s.Superseded

        job, post = self.run_review([self.bad_quote(), [self.finding]], guard=guard)
        self.assertEqual(job["status"], "superseded")
        self.invoke.assert_called_once()
        post.assert_not_called()

    def test_exact_line_even_for_duplicate_claims(self):
        for changes in (
            dict(path="b.py"),
            dict(line=True),
            dict(evidence=None),
            dict(evidence="raise"),
            dict(evidence="raise  ValueError(value)"),
            dict(evidence=" "),
        ):
            with self.subTest(changes=changes), self.assertRaises(
                s.publish.UnverifiedEvidence
            ):
                s.publish.verify_evidence(
                    [self.finding, self.finding | changes], self.lines
                )
        s.publish.verify_evidence(
            [self.finding | dict(evidence="x")], {("a.py", 1): "  x "}
        )

    def test_only_visible_slice_is_evidence(self):
        patch = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@ Partial line\n-old\n+1:another_value()\n"
        lines = s.r.evidence_lines(patch, {("a.py", 1)})
        with self.assertRaises(s.publish.UnverifiedEvidence):
            s.publish.verify_evidence([self.finding], lines)
        s.publish.verify_evidence(
            [self.finding | dict(evidence="another_value()")], lines
        )
        with self.assertRaises(s.r.Failure):
            s.r.evidence_lines(patch, set())

    def test_prepare_indexes_each_file_and_schema_requires_quote(self):
        raw = b"diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -0,0 +1 @@\n+    raise ValueError(value)\n"
        raw += raw.replace(b"a.py", b"b.py").replace(
            b"    raise ValueError(value)", b"return 0"
        )
        with patch.object(s.r, "git", side_effect=[b"a.py\0b.py\0", raw]), patch.object(
            s.r, "scan"
        ):
            [(prompt, lines)] = s.r.prepare("base", "head", ".")
        self.assertEqual(lines, self.lines)
        self.assertIn("evidence", prompt)
        schema = json.loads(s.r.REVIEW_SCHEMA)
        self.assertIn("evidence", schema["properties"]["findings"]["items"]["required"])
