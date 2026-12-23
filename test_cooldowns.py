"""Failure reasons must be useful without persisting CLI output."""

import inspect
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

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
            (s.r.InvalidReview(private), "malformed review response", 120),
            (
                json.JSONDecodeError(private, private, 0),
                "malformed review response",
                1800,
            ),
            (KeyError(private), "malformed review response", 1800),
            (FileNotFoundError(private), "CLI I/O error", 1800),
            (s.r.Failure(private), "CLI rejected or failed the review", 1800),
            (
                [dict(path="widget", line=1, severity="P2", detail=private)],
                "finding failed validation",
                120,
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
                        config, Path(d), "patch", d, s.save, anchors={("widget", 1)}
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
                self.assertEqual(state["failures"], 1)
                self.assertEqual(state["last_duration"], 14)
                self.assertEqual(state["last_failure"], reason)
                other = s.load(Path(d) / "routing.json")["claude:opus"]
                self.assertEqual(other["last_duration"], 25)
                self.assertEqual(other["failures"], 0)
                self.assertIn("last_success", other)
                self.assertEqual(
                    s.routing.snapshot("codex", state, 0.1, d)["weight"], 0
                )
                dashboard = s.dashboard.render(s.dashboard.snapshot(Path(d), config))
                self.assertIn(reason, dashboard)
                for file in Path(d).iterdir():
                    self.assertNotIn(private, file.read_text())

    def test_backoff_persists_caps_and_resets_only_on_live_success(self):
        with tempfile.TemporaryDirectory() as d, patch.object(
            s.r, "auth", return_value=True
        ), patch.object(s.r, "invoke") as invoke, patch.object(
            s.time, "time", return_value=1000
        ) as now:
            root = Path(d)

            def dispatch(prompt):
                return s.routing.dispatch(
                    dict(providers=["claude:opus"], reserve=0.1),
                    root,
                    prompt,
                    d,
                    s.save,
                )

            def state():
                return s.load(root / "routing.json")["claude:opus"]

            invoke.return_value = []
            dispatch("cached")
            invoke.side_effect = s.r.InvalidReview()
            for index, delay in enumerate([120, 240, 480, 960, 1800, 1800], 1):
                with self.assertRaises(s.routing.Deferred):
                    dispatch("new")
                self.assertEqual(state()["until"], now.return_value + delay)
                now.return_value += delay - 1
                with self.assertRaises(s.routing.Deferred):
                    dispatch("new")
                dispatch("cached")
                self.assertEqual(state()["failures"], index)
                self.assertEqual(state()["last_success"], 1000)
                self.assertEqual(invoke.call_count, index + 1)
                now.return_value += 1
            invoke.side_effect = None
            dispatch("new")
            self.assertEqual(state()["failures"], 0)
            self.assertEqual(state()["last_success"], now.return_value)
            invoke.side_effect = s.r.InvalidReview()
            with self.assertRaises(s.routing.Deferred):
                dispatch("next")
            self.assertEqual(state()["until"], now.return_value + 120)

    def test_bad_location_only_blocks_that_review(self):
        with tempfile.TemporaryDirectory() as d, patch.object(
            s.r, "auth", return_value=True
        ), patch.object(
            s.r,
            "invoke",
            side_effect=[
                [dict(path="other", line=2, severity="P1", detail="private")],
                [],
                [],
            ],
        ) as invoke, patch.object(
            s.time, "time", return_value=1000
        ) as now:

            def review(prompt):
                return s.routing.dispatch(
                    dict(providers=["claude"], reserve=0.1),
                    Path(d),
                    prompt,
                    d,
                    s.save,
                    anchors=set(),
                )

            for _ in range(2):
                with self.assertRaises(s.routing.Deferred):
                    review("first")
            self.assertEqual(invoke.call_count, 1)
            self.assertEqual(review("second")["findings"], [])
            now.return_value += 1800
            self.assertEqual(review("first")["findings"], [])
            entry = s.load(Path(d) / "routing.json")["claude"]
            self.assertFalse(entry["blocked_reviews"])
            self.assertNotIn("private", json.dumps(entry))

    def test_login_notification_once_and_recovery(self):
        with tempfile.TemporaryDirectory() as d, patch.object(
            s.r, "auth", side_effect=[False, False, True, False]
        ), patch.object(s.r, "invoke", return_value=[]) as invoke:
            notify = Mock()
            for i in range(4):
                try:
                    s.routing.dispatch(
                        dict(providers=["claude"], reserve=0.1),
                        Path(d),
                        str(i),
                        d,
                        s.save,
                        notify=notify,
                    )
                except s.routing.Deferred:
                    self.assertNotEqual(i, 2)
            self.assertEqual(invoke.call_count, 1)
            self.assertEqual(notify.call_count, 2)
            self.assertIn("doctor", notify.call_args.args[0])

    def test_timeout_keeps_partial_usage_warning(self):
        def timeout(args, on_line, **kwargs):
            on_line(
                b'{"type":"rate_limit_event","rate_limit_info":{"status":"allowed_warning","resetsAt":3000000000}}'
            )
            raise s.r.CommandTimeout()

        with tempfile.TemporaryDirectory() as d, patch.object(
            s.r, "auth", return_value=True
        ), patch.object(s.r, "stream", side_effect=timeout):
            with self.assertRaises(s.routing.Deferred):
                s.routing.dispatch(
                    dict(providers=["claude"], reserve=0.1), Path(d), "patch", d, s.save
                )
            entry = s.load(Path(d) / "routing.json")["claude"]
            self.assertEqual(entry["until"], 3000000000)
            self.assertEqual(
                entry["last_failure"], "review timed out before a response"
            )
            self.assertEqual(
                entry["reason"], "Claude warning without confirmed safe quota"
            )

    def test_usage_and_probe_failure_are_distinct(self):
        with patch.object(s.r, "run", side_effect=s.r.CommandTimeout()):
            sig = s.routing.snapshot("claude", {}, 0.1, ".")
            self.assertEqual(sig, dict(weight=0, reason="status check timed out"))
        with patch.object(s.r, "auth", return_value=True), patch.object(
            s.routing,
            "agy_usage",
            return_value=[("week", 0, 3000000000), ("5h", 0, 2900000000)],
        ):
            key = "agy:gemini-test"
            signal = s.routing.snapshot(key, {}, 0.1, ".")
            state = {}
            s.routing.apply_signals(state, {key: signal}, "digest", None)
            self.assertEqual(state[key]["until"], 3000000000)
            self.assertEqual(s.routing.snapshot(key, state[key], 0.1, ".")["weight"], 0)

    def test_agy_rejects_unavailable_buckets_and_unrelated_reports(self):
        for name, disabled in [("usage", True), ("other", False)]:
            buckets = [
                dict(id=k, remaining_fraction=0.8, disabled=disabled)
                for k in ("gemini-5h", "gemini-weekly")
            ]
            payload = dict(
                status="SUCCESS",
                command=dict(name=name, data=dict(groups=[dict(buckets=buckets)])),
            )
            with patch.object(
                s.r, "run", return_value=(json.dumps(payload), b"")
            ), patch.object(s.r, "auth", return_value=True):
                self.assertEqual(
                    s.routing.snapshot("agy:gemini-test", {}, 0.1, ".")["weight"], 0
                )

    def test_invalid_final_json_uses_short_backoff(self):
        with patch.object(s.r, "run", return_value=(b"not-json", b"")):
            with self.assertRaises(s.r.InvalidReview):
                s.r.invoke("codex", "", "patch", ".", None)

    def test_service_backoff_survives_upgrade_and_is_independent_of_bad_anchors(self):
        entry = {"strikes": 1}
        with patch.object(s.time, "time", return_value=1000):
            s.routing.record_failure(
                entry, s.publish.InvalidLocation(), True, "first", 1
            )
            self.assertNotIn("until", entry)
            s.routing.record_failure(entry, s.r.Unavailable(), False, "second", 2)
            self.assertEqual(entry["until"], 1600)
            self.assertEqual(entry["failures"], 3)
            self.assertEqual(entry["last_failure"], "provider service error")
            self.assertEqual(entry["blocked_reviews"], {"first": 2800})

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
            self.assertEqual(state["reason"], "Claude rejection or overage")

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


class ClaudeWarnings(unittest.TestCase):
    def event(self, **changes):
        event = dict(
            status="allowed_warning",
            utilization=0.76,
            resetsAt=3000000000,
            isUsingOverage=False,
            overageEnabled=False,
            overageStatus="rejected",
            unifiedWindows=dict(
                seven_day=dict(
                    status="allowed_warning", utilization=0.76, resetsAt=3000000000
                ),
                five_hour=dict(status="allowed", utilization=0.9, resetsAt=2900000000),
            ),
        )
        return dict(event, **changes)

    def test_measured_warning_allows_a_second_review_using_tightest_window(self):
        def review(provider, model, prompt, cwd, on_event, metadata, effort):
            on_event(self.event())
            return []

        config = dict(providers=["claude:opus"], reserve=0.03)
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            s.r, "auth", return_value=True
        ), patch.object(s.r, "invoke", side_effect=review) as invoke:
            root = Path(tmp)
            for prompt in ("first", "second"):
                s.routing.dispatch(config, root, prompt, tmp, s.save)
            self.assertEqual(invoke.call_count, 2)
            state = s.load(root / "routing.json")["claude:opus"]
            self.assertNotIn("until", state)
            signal = s.routing.snapshot("claude:opus", state, 0.03, tmp)
            self.assertAlmostEqual(signal["weight"], 0.07)
            self.assertEqual(signal["windows"][0][2], 2900000000)

    def test_incomplete_or_conflicting_warnings_fail_closed(self):
        for change in [
            dict(status="rejected"),
            dict(errorCode="credits_required"),
            dict(isUsingOverage=True),
            dict(isUsingOverage=None),
            dict(overageEnabled=True),
            dict(overageEnabled=None),
            dict(errorCode="unknown"),
            dict(utilization=True),
            dict(utilization=float("nan")),
            dict(utilization=1.01),
            dict(unifiedWindows={"weekly": None}),
            dict(unifiedWindows={"session": dict(status="rejected", utilization=0.2)}),
            dict(unifiedWindows={"session": dict(status="allowed_warning")}),
            dict(unifiedWindows={"session": dict(isUsingOverage=True)}),
            dict(unifiedWindows={"session": dict(errorCode="credits_required")}),
            dict(unifiedWindows={"session": dict(utilization=0.97)}),
        ]:
            with self.subTest(change=change):
                state = {}
                s.routing.claude_event(state, self.event(**change), 0.03)
                self.assertEqual(state.get("until"), 3000000000)
        for bad in (None, 0, True, float("inf")):
            with self.subTest(reset=bad), patch.object(
                s.time, "time", return_value=1000
            ):
                state = {}
                s.routing.claude_event(
                    state, self.event(resetsAt=bad, unifiedWindows={}), 0.03
                )
                self.assertEqual(state.get("until"), 1000 + s.routing.DEFAULT_HOLD)

    def test_missing_warning_measurement_cannot_reuse_cached_quota(self):
        state = dict(limit=dict(remaining=0.6, reset=3000000000))
        event = self.event(unifiedWindows={})
        del event["utilization"]
        s.routing.claude_event(state, event, 0.03)
        self.assertEqual(state["until"], 3000000000)

    def test_reserve_boundary_and_latest_restricted_reset(self):
        for status in ("allowed", "allowed_warning"):
            state = {}
            s.routing.claude_event(
                state,
                self.event(status=status, utilization=0.97, unifiedWindows={}),
                0.03,
            )
            self.assertEqual(state.get("until"), 3000000000)
        state = {}
        windows = dict(
            first=dict(utilization=1.0, resetsAt=3000000000),
            second=dict(utilization=0.98, resetsAt=3100000000),
        )
        s.routing.claude_event(state, self.event(unifiedWindows=windows), 0.03)
        self.assertEqual(state["until"], 3100000000)

    def test_warning_never_lifts_a_prior_hold_or_suppresses_timeout_backoff(self):
        state = dict(until=3100000000, reason="hard hold")
        s.routing.claude_event(state, self.event(), 0.03)
        self.assertEqual((state["until"], state["reason"]), (3100000000, "hard hold"))
        state = {}
        with patch.object(s.time, "time", return_value=1000):
            s.routing.claude_event(state, self.event(), 0.03)
            s.routing.record_failure(state, s.r.CommandTimeout(), False, "first", 15)
            self.assertEqual(state["until"], 1300)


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
