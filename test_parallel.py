"""Offline checks for concurrent review admission and independent queues."""

import contextlib
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s


class Parallel(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        (self.root / "jobs").mkdir()
        stack.enter_context(patch.object(s, "ROOT", self.root))
        self.config = dict(
            providers=s.DEFAULTS,
            reserve=0.03,
            repos={},
            slugs={},
            receipts=True,
            post_findings=True,
        )
        self.snapshot = stack.enter_context(
            patch.object(
                s.routing, "snapshot", return_value=dict(weight=0.5, reason="ready")
            )
        )
        self.invoke = stack.enter_context(patch.object(s.r, "invoke", return_value=[]))
        self.workers = stack.enter_context(ThreadPoolExecutor(max_workers=4))

    def dispatch(self, prompt, **kwargs):
        return s.routing.dispatch(
            self.config, self.root, prompt, self.root, s.save, **kwargs
        )

    def test_three_real_clones_one_worker_each_one_receipt_per_head(self):
        origin = Path.cwd()
        prs = {}
        for i, name in enumerate(("kelp", "reef", "shoal"), 1):
            directory = self.root / name
            directory.mkdir()

            def git(*args):
                return subprocess.check_output(
                    [
                        "git",
                        "-c",
                        "user.name=test",
                        "-c",
                        "user.email=test@example.org",
                        "-c",
                        "commit.gpgsign=false",
                        *args,
                    ],
                    cwd=directory,
                    text=True,
                ).strip()

            slug = "example/" + name
            self.config["repos"][name] = str(directory)
            self.config["slugs"][name] = slug
            git("init", "-q")
            git("remote", "add", "origin", "https://github.com/" + slug + ".git")
            git("commit", "--allow-empty", "-qm", "base")
            base = git("rev-parse", "HEAD")
            (directory / "note.md").write_text(name + "\n")
            git("add", "note.md")
            git("commit", "-qm", "note")
            prs[slug] = [
                dict(number=i, baseRefOid=base, headRefOid=git("rev-parse", "HEAD"))
            ]
        rendezvous = threading.Barrier(3, timeout=10)

        def review(provider, model, prompt, cwd, on_event, metadata, effort):
            rendezvous.wait()
            if provider == "claude":
                on_event(dict(status="allowed_warning", resetsAt=3000000000))
            return []

        self.invoke.side_effect = review
        with patch.object(s, "prs", side_effect=prs.__getitem__), patch.object(
            s.planner, "ci", return_value=s.planner.summarize_checks([])
        ), patch.object(s.r, "scan"), patch.object(
            s.publish, "post", return_value="receipt"
        ) as post:
            s.tick(self.config)
            s.tick(self.config)
        self.assertEqual(Path.cwd(), origin)
        self.assertEqual(post.call_count, 3)
        self.assertEqual({args.args[1] for args in post.call_args_list}, set(prs))
        self.assertEqual(self.invoke.call_count, 3)
        import evaluation

        self.assertEqual(
            evaluation.report(self.root)["calls"],
            dict(jobs=3, reviewer=3, jev=0),
        )
        calls = [c.args for c in self.invoke.call_args_list]
        self.assertEqual({c[0] for c in calls}, set(s.r.PROVIDERS))
        self.assertEqual(len({c[3] for c in calls}), 3)
        self.assertEqual(
            {c[2].split("+1:")[-1].strip() for c in calls}, set(self.config["repos"])
        )
        state = s.load(self.root / "routing.json")
        self.assertTrue(all(state[key]["last_success"] for key in s.DEFAULTS))
        self.assertEqual(state["claude:opus"]["until"], 3000000000)
        rows = [
            json.loads(line)
            for log in self.root.glob("*.outcomes")
            for line in log.read_text().splitlines()
        ]
        self.assertCountEqual([row["provider"] for row in rows], s.DEFAULTS)

    def race(self, second, action, **kwargs):
        # Make the first call hold its slot until the second actually waits.
        entered = threading.Event()
        waiting = threading.Event()

        def first(*args):
            entered.set()
            self.assertTrue(waiting.wait(5))
            return action()

        original = s.routing._changed.wait

        def wait():
            waiting.set()
            return original(timeout=5)

        self.invoke.side_effect = first
        with patch.object(s.routing._changed, "wait", side_effect=wait):
            one = self.workers.submit(self.dispatch, "one", preferred="codex")
            self.assertTrue(entered.wait(5))
            two = self.workers.submit(self.dispatch, second, **kwargs)
            one.result(timeout=10)
            return two

    def test_identical_digest_shares_cache_while_another_provider_is_free(self):
        two = self.race("one", lambda: [])
        self.assertEqual(two.result(timeout=10)["provider"], "codex")
        self.assertEqual(self.invoke.call_count, 1)

    def test_busy_role_waits_and_checks_again(self):
        two = self.race("two", lambda: [], excluded={"agy", "claude"})
        self.assertEqual(two.result(timeout=10)["provider"], "codex")
        self.assertEqual(self.invoke.call_count, 2)
        self.assertEqual(
            sum(c.args[0] == "codex" for c in self.snapshot.call_args_list), 2
        )

    def test_waiting_review_respects_pause(self):
        def pause():
            (self.root / "paused").touch()
            return []

        two = self.race("two", pause, excluded={"agy", "claude"})
        with self.assertRaises(s.routing.Deferred):
            two.result(timeout=10)
        self.assertEqual(self.invoke.call_count, 1)

    def test_waiter_rechecks_provider_hold(self):
        self.config["providers"] = ["claude:opus"]
        self.snapshot.side_effect = lambda key, entry, *args: dict(
            weight=0 if entry.get("until") else 0.5, reason="probe"
        )
        entered = threading.Event()
        release = threading.Event()

        def warn(provider, model, prompt, cwd, on_event, metadata, effort):
            entered.set()
            self.assertTrue(release.wait(5))
            on_event(dict(status="rejected", resetsAt=3000000000))
            raise s.r.Limited()

        self.invoke.side_effect = warn
        one = self.workers.submit(self.dispatch, "one")
        self.assertTrue(entered.wait(5))
        two = self.workers.submit(self.dispatch, "two")
        release.set()
        for future in (one, two):
            with self.assertRaises(s.routing.Deferred):
                future.result(timeout=10)
        self.assertEqual(self.invoke.call_count, 1)
        self.assertEqual(
            s.load(self.root / "routing.json")["claude:opus"]["until"], 3000000000
        )

    def test_failure_releases_provider_even_on_unexpected_exception(self):
        self.invoke.side_effect = [RuntimeError("synthetic"), []]
        with self.assertRaises(RuntimeError):
            self.dispatch("one", preferred="codex")
        self.assertFalse(s.routing._running)
        self.assertEqual(
            self.dispatch("one", excluded={"claude", "agy"})["provider"], "codex"
        )

    def test_late_refill_is_bounded_and_oldest_first(self):
        self.config["providers"] = ["codex"]
        paths = [self.root / f"job{i}" for i in range(8)]
        for path in paths:
            s.save(path, dict(repo="app", status="queued"))
        calls = []
        clock = [0]

        def execute(path, config, guard):
            guard()
            clock[0] += 180
            calls.append(path)
            s.save(path, dict(status="clear"))

        with patch.object(s, "execute", side_effect=execute), patch.object(
            s.time, "monotonic", side_effect=lambda: clock[0]
        ):
            s.run_batch(paths, self.config, s.LatestPoll((set(paths), {"app": 8})))
        self.assertEqual(calls, paths[:6])

    def test_busy_worker_cannot_strand_the_next_poll_after_six_starts(self):
        self.config["providers"] = ["codex", "claude:opus"]
        paths = [self.root / f"job{i}" for i in range(13)]
        for i, path in enumerate(paths):
            s.save(path, dict(repo="app", kind="review", status="queued", updated=i))
        latest = s.LatestPoll((set(paths), {"app": len(paths)}))
        started = []
        release = threading.Event()

        def execute(path, config, guard):
            guard()
            started.append(path)
            if path == paths[0]:
                if not release.wait(4):
                    raise TimeoutError("active worker stranded queued reviews")
            elif path == paths[10]:
                release.set()
            s.save(path, dict(status="clear", kind="review", repo="app"))
            return "clear"

        wait = s.futures.wait

        def poll(active, timeout, return_when):
            if len(active) == 1 and len(started) == 6:
                self.assertIsNotNone(timeout)
                latest.snapshot = (set(paths), {"app": len(paths)})
                return set(), active
            return wait(active, timeout, return_when)

        with patch.object(s, "execute", side_effect=execute), patch.object(
            s.futures, "wait", side_effect=poll
        ):
            s.run_batch(paths, self.config, latest)
        self.assertCountEqual(started, paths[:11])

    def test_changed_head_during_failover_releases_slot(self):
        path = self.root / "old"
        latest = s.LatestPoll(({path}, {"app": 1}))

        def fail(*args):
            latest.snapshot = (set(), {"app": 0})
            raise s.r.Failure("bad response")

        self.invoke.side_effect = fail
        with self.assertRaises(s.Superseded):
            self.dispatch("patch", guard=lambda: latest.check(path, "app"))
        self.invoke.assert_called_once()
        self.assertFalse(s.routing._running)

    def test_timing_excludes_cache_hits(self):
        seconds = {}
        self.dispatch("same", timing=seconds)
        self.assertIn("model", seconds)
        self.assertEqual(seconds["calls"], 1)
        cached = {}
        self.dispatch("same", timing=cached)
        self.assertEqual(cached, {})
        self.invoke.assert_called_once()

    def test_batch_stops_admission_on_pause_and_drains_workers(self):
        self.config["providers"] = ["codex", "claude:opus"]
        paths = [self.root / f"job{i}" for i in range(6)]
        together = threading.Barrier(2, timeout=5)

        def execute(path, config, guard):
            together.wait()
            (self.root / "paused").touch()
            s.save(path, dict(status="clear"))

        with patch.object(s, "execute", side_effect=execute) as calls:
            for path in paths:
                s.save(path, dict(repo="app", status="queued"))
            s.run_batch(paths, self.config, s.LatestPoll((set(paths), {"app": 6})))
        self.assertEqual(calls.call_count, 2)
        self.assertEqual(
            [p for p in paths if s.load(p)["status"] == "clear"], paths[:2]
        )

    def test_wait_for_busy_fallback_without_retrying_failed_provider(self):
        self.config["providers"] = ["codex", "claude:opus"]
        held = threading.Event()
        waiting = threading.Event()
        original = s.routing._changed.wait

        def wait():
            waiting.set()
            return original(timeout=5)

        def invoke(provider, model, prompt, *args):
            if prompt == "first":
                held.set()
                self.assertTrue(waiting.wait(5))
                return []
            if provider == "claude":
                raise s.r.Unavailable("synthetic")
            return []

        self.invoke.side_effect = invoke
        with patch.object(s.routing._changed, "wait", side_effect=wait):
            first = self.workers.submit(self.dispatch, "first", preferred="codex")
            self.assertTrue(held.wait(5))
            timing = {}
            second = self.workers.submit(self.dispatch, "second", timing=timing)
            self.assertEqual(first.result(timeout=10)["provider"], "codex")
            self.assertEqual(second.result(timeout=10)["provider"], "codex")
            self.assertEqual(timing["calls"], 2)
        self.assertEqual(
            [c.args[0] for c in self.invoke.call_args_list],
            ["codex", "claude", "codex"],
        )
        state = s.load(self.root / "routing.json")
        self.assertEqual(state["claude:opus"]["failures"], 1)
        self.assertEqual(state["codex"]["failures"], 0)

    def test_dashboard_reserve_matches_routing(self):
        self.assertEqual(s.dashboard.snapshot(self.root, self.config)["reserve"], 0.03)


if __name__ == "__main__":
    unittest.main()
