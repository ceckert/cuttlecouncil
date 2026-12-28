"""Exercise long jobs without a provider or a real timer wait."""

import contextlib
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s


class Discovery(unittest.TestCase):
    def setUp(self):
        ctx = contextlib.ExitStack()
        self.addCleanup(ctx.close)
        root = Path(ctx.enter_context(tempfile.TemporaryDirectory()))
        (root / "jobs").mkdir()
        ctx.enter_context(patch.object(s, "ROOT", root))
        self.config = dict(
            repos={"widget": str(root)}, slugs={"widget": "example/widget"}
        )
        self.first = dict(number=1, baseRefOid="b" * 40, headRefOid="a" * 40)
        self.new = self.first | dict(headRefOid="c" * 40)
        self.fetch = ctx.enter_context(
            patch.object(s, "prs", return_value=[self.first])
        )

    def test_idle_feedback_ignores_drain_capacity(self):
        self.fetch.return_value = []
        for drain in (False, True):
            if drain:
                (s.ROOT / "drain").touch()
            with self.subTest(drain=drain), patch("outcomes.collect") as collect, patch(
                "outcomes.refresh"
            ) as refresh:
                s.tick(self.config)
                collect.assert_called_once_with(s.ROOT, self.config)
                refresh.assert_called_once_with(s.ROOT, self.config)

    def test_feedback_stays_out_of_busy_seed_and_paused_ticks(self):
        (s.ROOT / "drain").touch()
        with patch("outcomes.collect") as collect, patch("outcomes.refresh") as refresh:
            with patch.object(s, "run_batch") as batch:
                s.tick(self.config)
                batch.assert_called_once()
            s.tick(self.config, seed=True)
            (s.ROOT / "paused").touch()
            s.tick(self.config)
            collect.assert_not_called()
            refresh.assert_not_called()

    def test_between_calls_recheck_if_background_poll_has_not_advanced(self):
        latest = s.LatestPoll(s.discover(self.config))
        path = s.jobfile("widget", self.first)
        guard = s.RevisionGuard(latest, path, self.config)
        guard.before_call()
        self.fetch.assert_called_once()
        latest.snapshot = s.discover(self.config)
        guard.before_call()
        self.assertEqual(self.fetch.call_count, 2)
        self.fetch.return_value = [self.new]
        with self.assertRaises(s.Superseded):
            guard.before_call()
        with self.assertRaises(s.Superseded):
            guard()
        self.assertEqual(self.fetch.call_count, 3)

    def test_between_calls_failed_probe_defers(self):
        latest = s.LatestPoll(s.discover(self.config))
        guard = s.RevisionGuard(latest, s.jobfile("widget", self.first), self.config)
        guard.before_call()
        self.fetch.side_effect = s.r.Failure("offline")
        with self.assertRaises(s.PollUnavailable):
            guard.before_call()

    def test_long_reviews_refresh_pending_ci_after_45_seconds(self):
        stop = threading.Event()
        with patch.object(s, "threading", wraps=threading) as threads, patch.object(
            stop, "wait", return_value=True
        ) as wait:
            threads.Event.return_value = stop
            with s.poll_while_busy(self.config, s.LatestPoll((set(), {}))):
                pass
        wait.assert_any_call(45)

    def test_during_review_new_head_is_queued_and_running_job_survives(self):
        first = s.jobfile("widget", self.first)
        new = s.jobfile("widget", self.new)
        queued = threading.Event()
        original_save = s.save

        def signal(path, data):
            original_save(path, data)
            if path == new:
                queued.set()

        observed = []

        def slow_review(repo, job, config, guard, report=None):
            if job["head"] == self.new["headRefOid"]:
                return "clear"
            self.fetch.return_value = [self.new]
            self.assertTrue(queued.wait(5))
            observed.append((s.load(first)["status"], s.load(new)["status"]))
            # Wait for discovery to finish publishing the complete snapshot.
            for _ in range(500):
                guard()
                threading.Event().wait(0.01)
            self.fail("stale revision never invalidated")

        with patch.object(s, "POLL_INTERVAL", 0.01), patch.object(
            s, "save", side_effect=signal
        ), patch.object(s, "handle_pr", side_effect=slow_review) as review:
            s.tick(self.config)
            self.assertEqual(review.call_count, 2)
        self.assertEqual(observed, [("running", "queued")])
        self.assertEqual(s.load(first)["status"], "superseded")
        self.assertEqual(s.load(new)["status"], "clear")
        self.assertFalse(any(t.name == "pr-discovery" for t in threading.enumerate()))

    def test_poll_error_holds_work_without_marking_stale(self):
        path = s.jobfile("widget", self.first)
        s.record(path, dict(kind="review", repo="widget"), "queued")
        latest = s.LatestPoll((set(), {"widget": "offline"}))
        with patch.object(s, "handle_pr") as review:
            s.execute(path, self.config, lambda: latest.check(path, "widget"))
            review.assert_not_called()
        job = s.load(path)
        self.assertEqual(job["status"], "queued")
        self.assertIn("GitHub poll", s.dashboard.progress(job, job["updated"]))

    def test_timing_separates_queue_grace_and_publication(self):
        path = s.jobfile("widget", self.first)
        job = {}
        with patch.object(s.time, "time", side_effect=[100, 220, 222, 280, 350, 370]):
            s.record(path, job, "queued")
            s.record(path, job, "running")
            job["ci_deferred"] = True
            s.record(path, job, "queued")
            s.record(path, job, "running")
            s.record(path, job, "pending-post")
            s.record(path, job, "posted")
        self.assertEqual(job["seconds"], dict(queue=120, review=72, ci=58, publish=20))
        self.assertIn("Queue 2m", s.dashboard.progress(job, 370))

    def test_failed_scan_leaves_running_job_intact(self):
        path = s.jobfile("widget", self.first)
        s.record(path, dict(kind="review", repo="widget"), "running")
        self.fetch.side_effect = s.r.Failure("offline")
        valid, health = s.discover(self.config)
        self.assertEqual(valid, set())
        self.assertEqual(health["widget"], "offline")
        self.assertEqual(s.load(path)["status"], "running")

    def test_seed_has_no_background_worker(self):
        with patch.object(s, "poll_while_busy") as poll:
            s.tick(self.config, seed=True)
        poll.assert_not_called()
        self.assertEqual(s.load(s.jobfile("widget", self.first))["status"], "baseline")

    def test_fetch_uses_the_existing_agent_only_for_verified_ssh_origins(self):
        for url, uses_agent in (
            ("git@github.com:example/widget.git", True),
            ("ssh://git@github.com/example/widget", True),
            ("https://github.com/example/widget.git", False),
        ):
            with (
                self.subTest(url=url),
                patch.dict(s.os.environ, {
                    "SSH_AUTH_SOCK": "/tmp/example-agent.sock",
                    "GIT_SSH_COMMAND": "unexpected",
                    "GIT_ASKPASS": "unexpected",
                    "GH_TOKEN": "unexpected",
                }),
                patch.object(s.r, "git", side_effect=[url.encode(), b"base\n"]),
                patch.object(s.r, "rev", side_effect=s.r.Failure("missing")),
                patch.object(s.r, "run") as fetch,
            ):
                self.assertEqual(
                    s.ensure_commits("example/widget", "a" * 40, "b" * 40, s.ROOT),
                    "base",
                )
                fetch.assert_called_once()
                args = fetch.call_args.args[0]
                self.assertEqual(args[:2], ["git", "fetch"])
                self.assertIn("--no-recurse-submodules", args)
                self.assertIn("--no-write-fetch-head", args)
                self.assertEqual(args[-3:], [url, "a" * 40, "b" * 40])
                env = fetch.call_args.kwargs["env"]
                self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
                self.assertNotIn("GIT_SSH_COMMAND", env)
                self.assertNotIn("GIT_ASKPASS", env)
                self.assertNotIn("GH_TOKEN", env)
                self.assertEqual(
                    env.get("SSH_AUTH_SOCK"),
                    "/tmp/example-agent.sock" if uses_agent else None,
                )
                self.assertNotIn("SSH_AUTH_SOCK", s.r.environment())

    def test_no_agent_preserves_noninteractive_fetch(self):
        with (
            patch.dict(s.os.environ, {}, clear=True),
            patch.object(s.r, "git", side_effect=[b"git@github.com:example/widget", b"base"]),
            patch.object(s.r, "rev", side_effect=s.r.Failure("missing")),
            patch.object(s.r, "run") as fetch,
        ):
            s.ensure_commits("example/widget", "a" * 40, "b" * 40, s.ROOT)
            self.assertEqual(fetch.call_args.kwargs["env"], {"GIT_TERMINAL_PROMPT": "0"})

    def test_reject_unexpected_remote_before_fetch(self):
        for url in (b"git@github.com:other/widget", b"ssh://git@example.com/example/widget"):
            with (
                self.subTest(url=url),
                patch.object(s.r, "git", return_value=url),
                patch.object(s.r, "run") as fetch,
                self.assertRaises(s.r.Failure),
            ):
                s.ensure_commits("example/widget", "a" * 40, "b" * 40, s.ROOT)
            fetch.assert_not_called()

    def test_fetch_retry_requires_a_new_successful_poll_and_is_bounded(self):
        path = s.jobfile("widget", self.first)
        with patch.object(
            s, "github_origin", return_value=("example/widget", "git@github.com:example/widget")
        ), patch.object(
            s.r, "rev", side_effect=s.r.Failure("missing")
        ), patch.object(
            s.r, "run", side_effect=s.r.Failure("git exited 128")
        ) as fetch, patch.object(s.planner, "plan") as plan, patch.object(
            s.publish, "api", return_value={"errors": [{"message": "offline"}]}
        ) as opinions:
            s.tick(self.config)
            job = s.load(path)
            self.assertEqual(job["status"], "queued")
            self.assertIn("Git fetch", s.dashboard.progress(job, job["updated"]))
            self.fetch.side_effect = OSError("offline")
            s.tick(self.config)
            self.assertEqual(fetch.call_count, 1)
            self.fetch.side_effect = None
            s.tick(self.config)
            s.tick(self.config)
            self.assertEqual(fetch.call_count, 2)
            opinions.assert_called_once()
            self.assertEqual(opinions.call_args.args, ("graphql",))
            self.assertEqual(s.load(path)["status"], "incomplete")
            self.assertEqual(s.load(path)["error"], "Git fetch failed")
            plan.assert_not_called()

    def test_fetch_retry_rechecks_head_and_preserves_ci_grace(self):
        path = s.jobfile("widget", self.first)
        with patch.object(s, "handle_pr", side_effect=[
            s.CommitFetchFailed(), "ci_deferred", "clear"
        ]) as handle:
            for expected in ("queued", "queued", "clear"):
                s.tick(self.config)
                self.assertEqual(s.load(path)["status"], expected)
            self.assertEqual(handle.call_count, 3)
            self.assertNotIn("fetch_pending", s.load(path))
            self.assertIn("fetch", s.load(path)["seconds"])

    def test_fetch_deferral_expires_with_head(self):
        with patch.object(s, "handle_pr", side_effect=s.CommitFetchFailed) as handle:
            s.tick(self.config)
            self.fetch.return_value = []
            s.tick(self.config)
            handle.assert_called_once()
            path = s.jobfile("widget", self.first)
            self.assertEqual(s.load(path)["status"], "superseded")

    def test_wrong_origin_never_retries(self):
        with patch.object(
            s, "github_origin", return_value=("other/widget", "git@github.com:other/widget")
        ), patch.object(
            s.r, "run"
        ) as fetch:
            s.tick(self.config)
            path = s.jobfile("widget", self.first)
            self.assertEqual(s.load(path)["status"], "incomplete")
            fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
