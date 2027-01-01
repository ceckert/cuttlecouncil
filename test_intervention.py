"""Operator actions use synthetic heads, a local queue and fake GitHub replies."""

import contextlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s


class Intervention(unittest.TestCase):
    def setUp(self):
        ctx = contextlib.ExitStack()
        self.addCleanup(ctx.close)
        ctx.enter_context(patch.object(s.publish, "_graphql", side_effect=s.r.Failure("offline")))
        self.root = Path(ctx.enter_context(tempfile.TemporaryDirectory()))
        (self.root / "jobs").mkdir()
        ctx.enter_context(patch.object(s, "ROOT", self.root))
        ctx.enter_context(patch.object(s, "CONFIG", self.root / "settings.json"))
        self.config = dict(repos={"reef": "/demo"}, slugs={"reef": "demo/reef"},
                           providers=["codex"])
        s.save(s.CONFIG, self.config)
        self.sha = "a" * 40
        self.path = s.jobfile("reef", dict(number=12, headRefOid=self.sha))
        self.job = dict(repo="reef", number=12, kind="review", head=self.sha,
                        updated=100, status="incomplete", evidence_retry="unconfirmed",
                        error="PRIVATE", findings=["PRIVATE"], base="c" * 40)
        s.save(self.path, self.job)
        self.pr = dict(state="open", draft=False, number=12, user=dict(login="owner"),
                       base=dict(repo=dict(full_name="demo/reef"), sha="b" * 40),
                       head=dict(repo=dict(full_name="demo/reef"), sha=self.sha))
        self.reviews = [[], []]
        self.api = ctx.enter_context(patch.object(s.publish, "api", side_effect=self.fake))

    def fake(self, endpoint, **kwargs):
        if endpoint == "user":
            return dict(login="owner")
        if endpoint.endswith("/reviews?per_page=100"):
            self.assertTrue(kwargs["paginate"])
            return self.reviews
        self.assertEqual(endpoint, "repos/demo/reef/pulls/12")
        return self.pr

    def retry(self):
        return s.retry_current(self.config, self.path.stem, "100")

    def orphan(self, **changes):
        job = dict(self.job, status="running", live=dict(stage="Reviewing"),
                   calls=dict(reviewer=3, jev=1), validation_deferred=True)
        job.pop("findings")
        s.save(self.path, job | changes)
        return dict(number=12, headRefOid=self.sha, baseRefOid="b" * 40)

    def test_restart_recovers_once_without_spending_operator_retry(self):
        pr = self.orphan()
        with patch.object(s, "prs", return_value=[pr]), patch.object(
            s, "handle_pr", return_value="clear"
        ) as run:
            s.tick(self.config)
            run.assert_called_once()
            job = s.load(self.path)
            self.assertEqual(job["status"], "clear")
            self.assertEqual(job["base"], "b" * 40)
            self.assertTrue(job["restart_retry"])
            self.assertNotIn("operator_retry", job)
            self.assertNotIn("live", job)
            self.assertEqual(job["calls"], dict(reviewer=3, jev=1))
            self.assertTrue(job["validation_deferred"])
            self.assertEqual(job["evidence_retry"], "unconfirmed")
            s.tick(self.config)
            run.assert_called_once()

    def test_restart_during_recovery_stops_and_keeps_manual_option(self):
        pr = self.orphan()
        with patch.object(s, "prs", return_value=[pr]), patch.object(
            s, "handle_pr", side_effect=SystemExit
        ) as run:
            with self.assertRaises(SystemExit):
                s.tick(self.config)
            self.assertTrue(s.load(self.path)["restart_retry"])
            s.tick(self.config)
            run.assert_called_once()
        job = s.load(self.path)
        self.assertEqual(job["status"], "interrupted")
        self.assertTrue(s.dashboard.can_retry(job))

    def test_restart_waits_for_poll_and_receipts_and_respects_pause(self):
        pr = self.orphan(ci_deferred=True)
        pause = self.root / "paused"
        with patch.object(s, "prs", return_value=[pr]) as poll, patch.object(
            s, "handle_pr", return_value="clear"
        ) as run:
            poll.side_effect = OSError("offline")
            s.tick(self.config)
            self.api.assert_not_called()
            poll.side_effect = None
            self.api.side_effect = s.r.Failure("offline")
            s.tick(self.config)
            self.api.side_effect = self.fake
            result = s.result(self.config, "reef", 12)
            self.assertTrue(result["retry_pending"])
            self.assertFalse(result["waiting_for_ci"])
            self.assertNotIn("restart_retry", s.load(self.path))

            def pause_during_check(endpoint, **kwargs):
                pause.touch()
                return self.fake(endpoint, **kwargs)

            self.api.side_effect = pause_during_check
            s.tick(self.config)
            run.assert_not_called()
            pause.unlink()
            self.api.side_effect = self.fake
            s.tick(self.config)
            run.assert_called_once()

    def test_restart_declines_receipt_or_ineligible_pr_at_dispatch(self):
        original = self.pr
        for change in (dict(draft=True), dict(state="closed"), dict(user=dict(login="other")),
                       dict(head=dict(original["head"], sha="d" * 40)),
                       dict(head=dict(original["head"], repo=dict(full_name="fork/reef"))),
                       {}):
            self.pr = original | change
            if not change:
                self.reviews[1].append(dict(user=dict(login="owner"), state="COMMENTED",
                                            commit_id=self.sha,
                                            body=f"<!-- pr-supervisor:v1:{self.sha} -->"))
            pr = self.orphan()
            with patch.object(s, "prs", return_value=[pr]), patch.object(s, "handle_pr") as run:
                s.tick(self.config)
                run.assert_not_called()
            self.assertEqual(s.load(self.path)["status"], "interrupted")

    def test_restart_only_claims_abandoned_ordinary_reviews(self):
        snapshot = ({self.path}, {"reef": 1})
        self.orphan()
        self.assertFalse(s.ready(snapshot, set()))
        self.assertEqual(s.load(self.path)["status"], "running")
        for change in (dict(status="interrupted"), dict(status="incomplete"),
                       dict(status="security_hold"), dict(security={}), dict(source_approval=[]),
                       dict(one_time_inspection=True), dict(review_result="clear"),
                       dict(url="posted"), dict(post_attempts=1), dict(findings=[]),
                       dict(complete=True), dict(operator_retry=True), dict(number=13)):
            self.orphan(**change)
            self.assertFalse(s.ready(snapshot, set(), recover=True))
            self.assertNotIn("restart_pending", s.load(self.path))
        self.orphan()
        with patch.object(s, "prs", return_value=[]):
            s.tick(self.config)
        self.assertEqual(s.load(self.path)["status"], "superseded")
        self.api.assert_not_called()

    def test_handoff_does_not_copy_private_fields(self):
        s.save(self.root / "health.json", dict(heads={"reef": {"12": self.sha}}))
        for status in ("incomplete", "security_hold", "inspection_required"):
            job = dict(self.job, status=status)
            if status != "incomplete":
                job["security"] = dict(paths=["PRIVATE"])
            s.save(self.path, job)
            data = s.dashboard.snapshot(self.root, self.config)
            self.assertNotIn("PRIVATE", json.dumps(data))
            action = (data["blocked"] + data["holds"])[0]["action"]
            self.assertEqual(action["retry"], status == "incomplete")
            self.assertIn(self.sha, action["handoff"])
            self.assertNotIn("reef", action["handoff"])
        self.api.assert_not_called()

    def test_automatic_sizing_in_both_planners_and_review_without_retry(self):
        job = dict(self.job, status="running")
        self.assert_worker_budget(job)
        self.assertNotIn("operator_retry", job)

    def test_automatic_sizing_hard_limits_recommend_splitting_without_retry(self):
        for error in (s.r.WORKER_BYTE_ERROR, s.r.WORKER_FRAGMENT_ERROR):
            job = dict(self.job, error=error)
            s.save(self.path, job)
            action = s.dashboard.intervention(job)
            self.assertFalse(action["retry"])
            self.assertIn("Split", action["advice"])
            self.assertNotIn("Queued once", self.retry())
        self.api.assert_not_called()

    def test_legacy_size_retry_remains_revision_bound(self):
        self.assertNotIn("Queued once", s.retry_current(self.config, self.path.stem,
                                                        "100", large=True))
        self.api.assert_not_called()
        job = dict(self.job, error="oversized patch", calls=dict(reviewer=0))
        s.save(self.path, job)
        self.assertIn("Queued once", self.retry())
        self.assertNotIn("large_review", s.load(self.path))
        self.assertTrue(s.large_review(s.load(self.path)))
        s.save(self.path, job)
        self.assertIn("Queued once", s.retry_current(self.config, self.path.stem, "100",
                                                     large=True))
        queued = s.load(self.path)
        self.assertTrue(s.large_review(queued))
        for change in (dict(base="d" * 40), dict(head="d" * 40), dict(operator_retry=False)):
            self.assertFalse(s.large_review(queued | change))
        self.assertNotIn("Queued once", s.retry_current(self.config, self.path.stem,
                                                        "100", large=True))

    def test_size_retry_reaches_planning_and_preparation_but_not_preview(self):
        s.save(self.path, dict(self.job, error="oversized patch"))
        s.retry_current(self.config, self.path.stem, "100", large=True)
        self.assert_worker_budget(s.load(self.path))

    def assert_worker_budget(self, job):
        plan = dict(ci={})
        with (
            patch.object(s, "ensure_commits", return_value="f" * 40),
            patch.object(s, "wait_for_ci", return_value=False),
            patch.object(s.planner, "plan", return_value=plan) as heuristic,
            patch.object(s.planner, "ci", return_value={}),
            patch.object(s.planner, "read_patch", return_value=("", "")) as read,
            patch.object(s.planner, "assess", return_value=plan),
            patch.object(s.planner, "apply_jev", return_value=plan) as jev,
            patch.object(s.r, "plan", return_value=[]),
            patch.object(s.r, "prepare", side_effect=s.r.Failure("stop here")) as prepare,
        ):
            s.inspect_pr("reef", job, self.config)
            self.assertTrue(heuristic.call_args.kwargs["large"])
            config = dict(self.config, planner="jev")
            s.inspect_pr("reef", job, config, preview=True)
            self.assertFalse(read.call_args.kwargs["large"])
            jev.assert_not_called()
            with self.assertRaisesRegex(s.r.Failure, "stop here"):
                s.handle_pr("reef", job, config)
            self.assertTrue(read.call_args.kwargs["large"])
            jev.assert_called_once()
            self.assertTrue(prepare.call_args.kwargs["large"])

    def test_saved_large_request_needs_matching_mode_and_revision(self):
        s.save(self.path, dict(self.job, error="large patch exceeds fragment limit"))
        request = self.root / "retry-requests" / self.path.name
        for tamper in (True, False):
            s.save_retry(self.config, self.path.stem, "100", large=True)
            if tamper:
                s.save(request, dict(s.load(request), large=False))
            s.admit_retries(self.config, ({self.path}, {"reef": 1}))
            result = s.load(self.path)
            self.assertEqual("large_review" in result, not tamper)
            self.assertEqual(result["status"], "incomplete" if tamper else "queued")

    def test_rescan_only_filename_blocked_docs_without_review_or_receipt(self):
        held = dict(repo="reef", number=12, kind="review", head=self.sha,
                    updated=100, status="security_hold", calls=dict(reviewer=0),
                    error="sensitive filename, entire review withheld",
                    security=dict(path="docs/guide/secret-reference.md"))
        for change in (dict(security=dict(path="docs/secrets.json")),
                       dict(security=dict(path="docs/.env.secret.md")),
                       dict(security=dict(path="secrets.md")),
                       dict(security=dict(path="docs/secret.md",rule="test")),
                       dict(error="gitleaks detected sensitive content"),
                       dict(calls=dict(reviewer=1)), dict(operator_retry=True)):
            s.save(self.path, held | change)
            self.assertNotIn("Queued once", self.retry())
        self.api.assert_not_called()
        s.save(self.path, held)
        self.reviews[1].append(dict(user=dict(login="owner"), state="COMMENTED",
                                    commit_id=self.sha, body=f"<!-- pr-supervisor:v1:{self.sha} -->"))
        self.assertIn("already posted", self.retry())
        self.assertEqual(s.load(self.path), held)
        self.reviews.clear()
        self.assertIn("Queued once", self.retry())
        queued = s.load(self.path)
        self.assertNotIn("security", queued)
        self.assertNotIn("source_approval", queued)
        self.assertNotIn("large_review", queued)

    def test_retry_preserves_budget_and_cannot_be_replayed(self):
        self.reviews[0].append(dict(user=dict(login="owner"), state="COMMENTED",
                                    commit_id="d" * 40, body="old head"))
        self.assertIn("Queued once", self.retry())
        job = s.load(self.path)
        self.assertEqual(job["status"], "queued")
        self.assertEqual(job["base"], "b" * 40)
        self.assertEqual(job["evidence_retry"], "unconfirmed")
        self.assertNotIn("error", job)
        self.assertTrue(job["operator_retry"])
        s.save(self.path, dict(job, status="incomplete", updated=100))
        self.assertNotIn("Queued once", self.retry())

    def test_no_retry_after_delivery_or_head_change(self):
        self.reviews[1].append(dict(user=dict(login="owner"), state="COMMENTED",
                                    commit_id=self.sha, body=f"<!-- pr-supervisor:v1:{self.sha} -->"))
        self.assertIn("already posted", self.retry())
        self.reviews.clear()
        original = self.pr
        for change in (dict(state="closed"), dict(draft=True), dict(number=13),
                       dict(user=dict(login="other")),
                       dict(head=dict(original["head"], sha="d" * 40)),
                       dict(head=dict(original["head"], repo=dict(full_name="fork/reef")))):
            self.pr = original | change
            self.assertIn("no longer eligible", self.retry())
        self.assertEqual(s.load(self.path), self.job)

    def test_no_actions_on_stale_cards_holds_or_pause(self):
        for change in (dict(updated=99), dict(status="security_hold"),
                       dict(status="inspection_required"), dict(status="posted"),
                       dict(post_attempts=4), dict(source_approval=["a", "b"])):
            s.save(self.path, self.job | change)
            self.assertNotIn("Queued once", self.retry())
        s.save(self.path, self.job)
        (self.root / "paused").touch()
        self.assertIn("paused", self.retry())
        self.api.assert_not_called()
        self.assertEqual(s.load(self.path), self.job)

    def test_api_failure_does_not_mutate_job(self):
        self.api.side_effect = s.r.Failure("offline")
        with self.assertRaises(s.r.Failure):
            self.retry()
        self.assertEqual(s.load(self.path), self.job)

    def diagnose(self):
        return s.diagnose(self.config, "12", self.sha)

    def test_held_prompt_requests_actual_checks_without_disclosure(self):
        job = dict(
            self.job,
            status="inspection_required",
            security=dict(paths=["PRIVATESecrets.go"]),
            merge_base="b" * 40,
            base="b" * 40,
        )
        s.save(self.path, job)
        before = self.path.read_bytes()
        prompt = s.dashboard.handoff(job)
        self.assertIn(f"~/.local/bin/cuttlecouncil diagnose 12 {self.sha}", prompt)
        self.assertNotIn("PRIVATE", prompt)
        self.assertIn("your recommendation", prompt)
        self.assertNotIn("push normally", prompt)
        with patch.object(s, "origin", return_value="demo/reef"), patch.object(
            s.r, "git", return_value=b"b" * 40
        ), patch.object(
            s.r,
            "read_patch",
            return_value=(["PRIVATESecrets.go"], b"PRIVATE"),
        ) as check:
            report = self.diagnose()
            check.assert_called_once_with(job["merge_base"], self.sha, repo="/demo")
            self.assertEqual(report["action"], "automatic_rescan")
            self.assertEqual(report["flagged_paths"], 1)
            self.assertNotIn("PRIVATE", json.dumps(report))
            check.side_effect = s.r.SecurityHold("PRIVATE")
            self.assertEqual(self.diagnose()["action"], "stop")
        self.assertEqual(before, self.path.read_bytes())

    def test_hard_hold_and_incomplete_never_offer_repair(self):
        with patch.object(s.r, "read_patch") as read:
            for status in ("security_hold", "interrupted", "incomplete"):
                s.save(self.path, dict(self.job, status=status))
                report = self.diagnose()
                self.assertEqual(report["action"], "stop")
                self.assertNotIn("PRIVATE", json.dumps(report))
            read.assert_not_called()

    def test_only_current_receipted_findings_get_repair_prompt(self):
        url = "https://github.com/demo/reef/pull/12#pullrequestreview-44"
        receipt = dict(
            id=44,
            user=dict(login="owner"),
            html_url=url,
            state="COMMENTED",
            commit_id=self.sha,
            body=f"<!-- pr-supervisor:v1:{self.sha} -->",
        )
        s.save(self.path, dict(self.job, status="posted", url=url))
        self.assertEqual(self.diagnose()["action"], "stop")
        self.reviews[1].append(receipt)
        report = self.diagnose()
        self.assertEqual(report["action"], "repair")
        self.assertEqual(report["review_id"], 44)
        self.assertEqual(report["repository"], "demo/reef")
        self.assertNotIn("PRIVATE", json.dumps(report))
        s.save(self.root / "health.json", dict(heads={"reef": {"12": self.sha}}))
        snapshot = s.dashboard.snapshot(self.root, self.config)
        action = snapshot["history"][0]["action"]
        self.assertFalse(action["retry"])
        self.assertIn("feedback signal", action["handoff"])
        self.assertIn("feedback review ID BEFORE_SHA REASON", action["handoff"])
        self.assertIn("feedback repair ID", action["handoff"])
        self.assertIn("regression tests", action["handoff"])
        self.assertIn("push normally", action["handoff"])
        self.assertNotIn("PRIVATE", action["handoff"])
        self.assertNotIn("demo/reef", action["handoff"])
        receipt["user"]["login"] = "other"
        self.assertEqual(self.diagnose()["action"], "stop")
        s.save(self.root / "health.json", dict(heads={"reef": {"12": "c" * 40}}))
        self.assertNotIn(
            "action", s.dashboard.snapshot(self.root, self.config)["history"][0]
        )

    def test_recheck_fails_closed_on_changed_head(self):
        changed = dict(self.pr, head=dict(self.pr["head"], sha="e" * 40))
        self.api.side_effect = [dict(login="owner"), self.pr, [[]], changed]
        self.assertIn("changed", self.diagnose()["reason"])

    def test_missing_or_ambiguous_revision_is_not_guessed(self):
        self.assertEqual(s.diagnose(self.config, "12", self.sha[:8])["action"], "stop")
        self.config["repos"]["other"] = "/other"
        s.save(self.path.with_name("other-12-" + self.sha + ".json"), self.job)
        self.assertEqual(self.diagnose()["action"], "stop")
        self.api.assert_not_called()

    def busy_request(self):
        with (self.root / "supervisor.lock").open("a") as lock:
            s.fcntl.flock(lock, s.fcntl.LOCK_EX)
            self.assertIn("Retry saved", self.retry())
            self.assertIn("already requested", self.retry())
        self.api.assert_not_called()
        self.assertEqual(s.load(self.path), self.job)
        requests = list((self.root / "retry-requests").glob("*.json"))
        self.assertEqual(len(requests), 1)
        self.assertNotIn("PRIVATE", requests[0].read_text())
        return requests[0]

    def test_saved_request_survives_busy_batch_and_drains_once(self):
        request = self.busy_request()
        self.assertIn("already requested", self.retry())
        ui = s.dashboard.snapshot(self.root, self.config)
        self.assertEqual(ui["active"], 1)
        self.assertEqual(ui["jobs"][0]["stage"], "Retry queued for verification")
        self.assertFalse(ui["blocked"])
        result = s.result(self.config, "reef", 12)
        self.assertTrue(result["retry_pending"])
        self.assertEqual(result["status"], "queued")
        pr = dict(number=12, headRefOid=self.sha, baseRefOid="b" * 40)
        with patch.object(s, "prs", return_value=[pr]), patch.object(
            s, "handle_pr", return_value="clear"
        ) as run:
            s.tick(self.config)
            s.tick(self.config)
            run.assert_called_once()
        self.assertFalse(request.exists())
        job = s.load(self.path)
        self.assertTrue(job["operator_retry"])
        self.assertEqual(job["evidence_retry"], "unconfirmed")
        self.assertEqual(job["status"], "clear")

    def test_drain_checks_saved_retry_while_busy(self):
        (self.root / "drain").touch()
        self.config.update(reserve=0.03)
        s.save(s.CONFIG, self.config)
        other = self.path.with_name("other.json")
        s.record(other, dict(repo="reef", kind="review"), "queued")
        paths = {other, self.path}
        latest = s.LatestPoll((paths, {"reef": 2}))

        def execute(path, config, guard):
            if path == other:
                self.busy_request()
                latest.snapshot = (paths, {"reef": 2})
            return "clear"

        with patch.object(s, "execute", side_effect=execute) as calls:
            s.run_batch([other], self.config, latest)
        self.assertEqual([c.args[0] for c in calls.call_args_list], [other, self.path])
        self.assertTrue(s.load(self.path)["operator_retry"])
        self.assertEqual(s.load(self.path)["evidence_retry"], "unconfirmed")

    def test_pending_request_rechecks_receipts_and_survives_outage(self):
        request = self.busy_request()
        snapshot = ({self.path}, {"reef": 1})
        pause = self.root / "paused"
        pause.touch()
        s.admit_retries(self.config, snapshot)
        pause.unlink()
        s.admit_retries(self.config, (set(), {"reef": "offline"}))
        self.api.assert_not_called()
        self.api.side_effect = s.r.Failure("offline")
        s.admit_retries(self.config, snapshot)
        self.assertTrue(request.exists())
        self.api.side_effect = self.fake
        self.reviews[1].append(
            dict(
                state="COMMENTED",
                user=dict(login="owner"),
                commit_id=self.sha,
                body=f"<!-- pr-supervisor:v1:{self.sha} -->",
            )
        )
        s.admit_retries(self.config, snapshot)
        self.assertFalse(request.exists())
        self.assertEqual(s.load(self.path), self.job)

    def test_stale_requests_are_discarded_without_spending(self):
        for mode in ("settings", "hold", "superseded", "new job"):
            s.save(self.path, self.job)
            request = self.busy_request()
            config = self.config
            valid = {self.path}
            if mode == "settings":
                config = dict(config, post_findings=True)
            if mode == "hold":
                s.save(self.path, dict(self.job, status="security_hold"))
            if mode == "superseded":
                valid.clear()
            if mode == "new job":
                s.save(self.path, dict(self.job, error="other"))
            s.admit_retries(config, (valid, {"reef": len(valid)}))
            self.assertFalse(request.exists())
            self.assertNotEqual(s.load(self.path)["status"], "queued")
            self.api.assert_not_called()
