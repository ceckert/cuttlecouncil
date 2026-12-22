"""Failure reasons must be useful without persisting CLI output."""

import inspect
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s

s.inspect = inspect


class Diagnostics(unittest.TestCase):
    def test_safe_failure_reason_and_failover(self):
        private = "DO-NOT-LOG"
        stalled = s.r.CommandTimeout(private)
        stalled.stalled, stalled.responding = True, False
        slow = s.r.CommandTimeout(private)
        slow.responding = True
        for outcome, reason, pause in [
            (s.r.CommandTimeout(private), "review timed out", 300),
            (slow, "review timed out mid-response", 300),
            (stalled, "review stalled before a response", 300),
            (s.r.Unavailable(private), "provider service error", 300),
            (s.r.Limited(private), "usage limit reported", 1800),
            (s.r.InvalidReview(private), "malformed review response", 1800),
            (
                json.JSONDecodeError(private, private, 0),
                "malformed review response",
                1800,
            ),
            (KeyError(private), "malformed review response", 1800),
            (FileNotFoundError(private), "CLI I/O error", 1800),
            (s.r.Failure(private), "CLI rejected or failed the review", 1800),
            (
                [dict(path=private, line=1, severity="P2", detail=private)],
                "finding failed validation",
                1800,
            ),
        ]:
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as d:
                config = dict(providers=["codex", "claude:opus"], reserve=0.1)
                signals = {"codex": dict(weight=0.7), "claude:opus": dict(weight=0.4)}
                with patch.object(
                    s.routing, "measure", return_value=signals
                ), patch.object(
                    s.r, "invoke", side_effect=[outcome, []]
                ) as invoke, patch.object(
                    s.routing.time, "monotonic", side_effect=[0, 14, 15, 40]
                ):
                    review = s.routing.dispatch(
                        config, Path(d), "patch", d, s.save, anchors=set()
                    )
                self.assertEqual(review["provider"], "claude:opus")
                self.assertEqual(invoke.call_count, 2)
                state = s.load(Path(d) / "routing.json")["codex"]
                self.assertEqual(state["reason"], reason + " (14s)")
                self.assertGreater(state["until"], s.time.time() + pause - 50)
                self.assertLess(state["until"], s.time.time() + pause + 1)
                rows = [
                    json.loads(line)
                    for line in next(Path(d).glob("*.outcomes"))
                    .read_text()
                    .splitlines()
                ]
                self.assertEqual(
                    [(o["provider"], o["outcome"], o["seconds"]) for o in rows],
                    [("codex", reason, 14), ("claude:opus", "reviewed", 25)],
                )
                self.assertEqual(rows[0]["bytes"], 5)
                self.assertEqual(
                    s.routing.snapshot("codex", state, 0.1, d)["weight"], 0
                )
                dashboard = s.dashboard.render(s.dashboard.snapshot(Path(d), config))
                self.assertIn(reason, dashboard)
                for file in Path(d).iterdir():
                    self.assertNotIn(private, file.read_text())

    def test_warning_keeps_provider_reset_time(self):
        reset = 3000000000

        def reject(provider, model, prompt, cwd, on_event, metadata, effort):
            on_event(dict(status="rejected", resetsAt=reset))
            raise s.r.Failure("sensitive CLI error")

        with tempfile.TemporaryDirectory() as d, patch.object(
            s.routing, "measure", return_value={"claude:opus": dict(weight=0.35)}
        ), patch.object(s.r, "invoke", side_effect=reject):
            with self.assertRaises(s.routing.Deferred):
                s.routing.dispatch(
                    dict(providers=["claude:opus"], reserve=0.1),
                    Path(d),
                    "patch",
                    d,
                    s.save,
                )
            state = s.load(Path(d) / "routing.json")["claude:opus"]
            self.assertEqual(state["until"], reset)
            self.assertEqual(state["reason"], "Claude usage warning or limit")

    def test_real_process_timeout_is_distinct(self):
        with self.assertRaises(s.r.CommandTimeout):
            s.r.run(
                [sys.executable, "-I", "-c", "import time; time.sleep(5)"], timeout=0.05
            )

    def test_repeated_timeouts_back_off_until_a_success(self):
        config = dict(providers=["claude:opus"], reserve=0.1)
        with tempfile.TemporaryDirectory() as d, patch.object(
            s.routing,
            "measure",
            side_effect=lambda *a: {"claude:opus": dict(weight=0.35)},
        ):
            file = Path(d) / "routing.json"
            for n, pause in enumerate((300, 600, 1200, 1800, 1800)):
                with patch.object(
                    s.r, "invoke", side_effect=s.r.CommandTimeout("x")
                ), self.assertRaises(s.routing.Deferred):
                    s.routing.dispatch(config, Path(d), f"patch {n}", d, s.save)
                state = s.load(file)
                wait = state["claude:opus"]["until"] - s.time.time()
                self.assertTrue(pause - 50 < wait <= pause, (n, wait))
                state["claude:opus"]["until"] = 0
                s.save(file, state)
            with patch.object(s.r, "invoke", return_value=[]):
                s.routing.dispatch(config, Path(d), "patch ok", d, s.save)
            self.assertNotIn("strikes", s.load(file)["claude:opus"])

    def test_utilization_is_read_from_current_and_older_events(self):
        reset = 3000000000
        current = dict(
            status="allowed",
            resetsAt=reset,
            rateLimitType="seven_day",
            isUsingOverage=False,
            unifiedWindows=dict(
                five_hour=dict(utilization=0.2, resetsAt=reset - 5, status="allowed"),
                seven_day=dict(utilization=0.37, resetsAt=reset, status="allowed"),
            ),
        )
        for info, remaining, held in [
            (current, 0.63, False),
            (dict(status="allowed", resetsAt=reset, utilization=0.5), 0.5, False),
            (
                dict(
                    current,
                    unifiedWindows=dict(
                        five_hour=dict(utilization=0.1, resetsAt=reset - 5),
                        seven_day=dict(utilization=0.91, resetsAt=reset),
                    ),
                ),
                0.09,
                True,
            ),
            (dict(status="allowed", resetsAt=reset, utilization=True), None, False),
        ]:
            with self.subTest(remaining=remaining):
                entry = {}
                s.routing.claude_event(entry, info, 0.1)
                if remaining is None:
                    self.assertNotIn("limit", entry)
                    continue
                self.assertAlmostEqual(entry["limit"]["remaining"], remaining)
                self.assertEqual(entry["limit"]["reset"], reset)
                self.assertEqual(entry.get("until"), reset if held else None)
                with patch.object(s.r, "auth", return_value=True):
                    signal = s.routing.snapshot("claude:opus", entry, 0.1, ".")
                if held:
                    self.assertEqual(signal["weight"], 0)
                else:
                    self.assertAlmostEqual(signal["weight"], remaining - 0.1)


class ClaudeStream(unittest.TestCase):
    """A fake claude executable. Never calls a provider."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.events = []
        self.metadata = {}

    def invoke(self, body, prompt="patch", timeout=5, idle=5):
        fake = self.dir / "claude"
        fake.write_text("#!/bin/sh\n" + body + "\n")
        fake.chmod(0o700)
        env = dict(PATH=f"{self.dir}:/usr/bin:/bin")
        with patch.object(s.r, "environment", return_value=env), patch.dict(
            s.r.CLAUDE_TIMEOUT, high=timeout
        ), patch.object(s.r, "CLAUDE_IDLE", idle), patch.dict(
            "os.environ", PATH=env["PATH"]
        ):
            return s.r.invoke(
                "claude",
                "opus",
                prompt,
                str(self.dir),
                self.events.append,
                self.metadata,
                "high",
            )

    WARNING = (
        'echo \'{"type":"system","subtype":"init","model":"claude-test"}\'\n'
        'echo \'{"type":"rate_limit_event","rate_limit_info":'
        '{"status":"allowed_warning","resetsAt":3000000000}}\'\n'
    )
    STARTED = 'echo \'{"type":"stream_event","event":{"type":"message_start"}}\'\n'

    def test_events_before_a_timeout_are_kept(self):
        started = s.time.monotonic()
        with self.assertRaises(s.r.CommandTimeout) as caught:
            self.invoke(
                "cat >/dev/null\n" + self.WARNING + self.STARTED + "sleep 30",
                timeout=1,
            )
        self.assertLess(s.time.monotonic() - started, 10)
        self.assertEqual(self.events, [dict(status="allowed_warning", resetsAt=3e9)])
        self.assertEqual(self.metadata["model"], "claude-test")
        self.assertTrue(caught.exception.responding)
        self.assertFalse(caught.exception.stalled)
        self.assertEqual(
            s.routing.failure_reason(caught.exception, False),
            "review timed out mid-response",
        )

    def test_silence_is_a_stall_and_progress_is_not(self):
        with self.assertRaises(s.r.CommandTimeout) as caught:
            self.invoke("cat >/dev/null\n" + self.WARNING + "sleep 30", idle=0.5)
        self.assertTrue(caught.exception.stalled)
        self.assertFalse(caught.exception.responding)
        self.assertEqual(
            s.routing.failure_reason(caught.exception, False),
            "review stalled before a response",
        )
        # Longer than the idle limit in total, with regular progress lines.
        body = (
            "cat >/dev/null\nfor i in 1 2 3 4 5 6; do sleep 0.3\n"
            + self.STARTED
            + "done\n"
            'echo \'{"type":"result","subtype":"success","result":'
            '"{\\"findings\\":[]}"}\''
        )
        self.assertEqual(self.invoke(body, idle=1), [])

    def test_prompt_larger_than_a_pipe_buffer(self):
        body = (
            'test "$(wc -c)" -eq 300000 || exit 3\n'
            'echo \'{"type":"result","subtype":"success","result":'
            '"{\\"findings\\":[]}"}\''
        )
        self.assertEqual(self.invoke(body, prompt="x" * 300000), [])
        args = "--include-partial-messages"
        self.assertIn(args, s.inspect.getsource(s.r.invoke))

    def test_limit_and_service_errors_are_told_apart(self):
        def result(status):
            return (
                'echo \'{"type":"result","subtype":"success","is_error":true,'
                '"api_error_status":%s,"result":"private"}\'' % status
            )

        rejected = (
            'echo \'{"type":"rate_limit_event","rate_limit_info":'
            '{"status":"rejected","resetsAt":3000000000}}\'\n'
        )
        retry = (
            'echo \'{"type":"system","subtype":"api_retry","attempt":1,'
            '"error_status":%s,"error":"%s"}\'\n'
        )
        for body, kind in [
            (rejected + result("null"), s.r.Limited),
            (result(429), s.r.Limited),
            (result(529), s.r.Unavailable),
            (result(500), s.r.Unavailable),
            (result(401), s.r.Failure),
            (result("null"), s.r.Failure),
            ("exit 1", s.r.Failure),
            (retry % (529, "overloaded") + "sleep 30", s.r.Unavailable),
            (retry % ("null", "rate_limit") + "sleep 30", s.r.Limited),
            (rejected + "sleep 30", s.r.Limited),
        ]:
            with self.subTest(body=body), self.assertRaises(s.r.Failure) as caught:
                self.invoke("cat >/dev/null\n" + body, timeout=1)
            self.assertIs(type(caught.exception), kind)
            self.assertNotIn("private", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
