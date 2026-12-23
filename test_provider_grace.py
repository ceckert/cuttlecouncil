"""Short cooldowns can expire while another role is being assigned."""

import contextlib
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s


class ProviderGrace(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.now = 1000
        self.config = dict(providers=s.DEFAULTS, reserve=0.03)
        self.path = self.root / "routing.json"
        s.save(self.path, {"codex": {"until": 1090}, s.DEFAULTS[2]: {"until": 1000.33}})
        stack.enter_context(patch.object(s.time, "time", side_effect=lambda: self.now))
        self.auth = stack.enter_context(patch.object(s.r, "auth", return_value=True))
        self.usage = stack.enter_context(
            patch.object(s.routing, "agy_usage", return_value=[("weekly", 0.1, 3000)])
        )
        self.invoke = stack.enter_context(patch.object(s.r, "invoke", return_value=[]))

    def dispatch(self, **options):
        return s.routing.dispatch(
            self.config, self.root, "patch", self.root, s.save, **options
        )

    def advance(self, predicate, timeout):
        self.assertFalse(predicate())
        self.now += timeout
        return False

    def test_second_role_rechecks_after_nearest_cooldown(self):
        with patch.object(
            s.routing._changed, "wait_for", side_effect=self.advance
        ) as wait:
            result = self.dispatch(claimed={"claude"})
        self.assertEqual(result["provider"], s.DEFAULTS[2])
        self.assertAlmostEqual(self.now, 1000.33)
        wait.assert_called_once()
        self.auth.assert_called_once()
        self.usage.assert_called_once()
        self.invoke.assert_called_once()

    def test_ready_wins_and_long_or_unknown_holds_do_not_wait(self):
        with patch.object(s.routing._changed, "wait_for") as wait:
            self.assertEqual(self.dispatch()["provider"], "claude:opus")
            with self.assertRaises(s.routing.Deferred):
                self.dispatch(claimed={"claude"}, excluded={"agy"})
            self.config["providers"] = ["codex"]
            s.save(self.path, {"codex": {"until": 1005.01}})
            with self.assertRaises(s.routing.Deferred):
                self.dispatch()
            self.auth.return_value = False
            s.save(self.path, {})
            with self.assertRaises(s.routing.Deferred):
                self.dispatch()
            wait.assert_not_called()
        self.invoke.assert_called_once()

    def test_one_wait_only_and_fresh_quota_can_still_refuse(self):
        for balance, reset in [(0.03, 3000), (0.0, 1001)]:
            with self.subTest(balance=balance):
                self.now = 1000
                s.save(self.path, {s.DEFAULTS[2]: {"until": 1000.33}})
                self.usage.return_value = [("weekly", balance, reset)]
                with patch.object(
                    s.routing._changed, "wait_for", side_effect=self.advance
                ) as wait:
                    with self.assertRaises(s.routing.Deferred):
                        self.dispatch(claimed={"codex", "claude"})
                    wait.assert_called_once()
        self.assertEqual(self.usage.call_count, 2)
        self.invoke.assert_not_called()

    def test_digest_exclusion_does_not_start_a_timer(self):
        def block(state, signals, digest, notify):
            state[s.DEFAULTS[2]]["blocked_reviews"] = {digest: 2000}

        with patch.object(s.routing, "apply_signals", side_effect=block), patch.object(
            s.routing._changed, "wait_for"
        ) as wait:
            with self.assertRaises(s.routing.Deferred):
                self.dispatch(claimed={"claude"})
            wait.assert_not_called()
        self.invoke.assert_not_called()

    def test_pause_or_superseded_head_prevents_call_after_wait(self):
        def pause(predicate, timeout):
            (self.root / "paused").touch()
            return True

        with patch.object(s.routing._changed, "wait_for", side_effect=pause):
            with self.assertRaises(s.routing.Deferred):
                self.dispatch(claimed={"claude"})
        self.auth.assert_not_called()
        (self.root / "paused").unlink()

        def check():
            raise s.Superseded

        with patch.object(s.routing._changed, "wait_for", side_effect=self.advance):
            with self.assertRaises(s.Superseded):
                self.dispatch(claimed={"claude"}, guard=check)
        self.assertFalse(s.routing._running)
        self.invoke.assert_not_called()

    def test_cooldown_elapsed_during_other_probe_rechecks_without_sleep(self):
        def probe(provider, *args, **kwargs):
            if provider == "claude":
                self.now = 1001
                return False
            return True

        # Use a deterministic order for the two probes.
        def measure(config, state, cwd):
            return {
                p: s.routing.snapshot(p, state.get(p, {}), 0.03, cwd)
                for p in reversed(config["providers"])
            }

        self.auth.side_effect = probe
        with patch.object(s.routing, "measure", side_effect=measure), patch.object(
            s.routing._changed, "wait_for"
        ) as wait:
            result = self.dispatch()
        wait.assert_not_called()
        self.assertEqual(result["provider"], s.DEFAULTS[2])

    def test_busy_provider_wakes_waiter_and_owns_slot_exclusively(self):
        busy = threading.Event()
        waiting = threading.Event()
        original = s.routing._changed.wait_for

        def review(provider, model, prompt, *args):
            if prompt == "first":
                busy.set()
                self.assertTrue(waiting.wait(5))
            return []

        def observe(predicate, timeout):
            waiting.set()
            return original(predicate, timeout=timeout)

        s.save(self.path, {s.DEFAULTS[2]: {"until": 1005}})
        self.invoke.side_effect = review
        with ThreadPoolExecutor(max_workers=2) as workers, patch.object(
            s.routing._changed, "wait_for", side_effect=observe
        ):
            first = workers.submit(
                s.routing.dispatch,
                self.config,
                self.root,
                "first",
                self.root,
                s.save,
                excluded={"agy", "codex"},
            )
            self.assertTrue(busy.wait(5))
            second = workers.submit(self.dispatch, excluded={"codex"})
            self.assertEqual(first.result(timeout=8)["provider"], "claude:opus")
            self.assertEqual(second.result(timeout=8)["provider"], "claude:opus")
        self.assertEqual(self.invoke.call_count, 2)
        self.usage.assert_not_called()
