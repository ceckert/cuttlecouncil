"""Failure reasons must be useful without persisting CLI output."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s


class Diagnostics(unittest.TestCase):
    def test_safe_failure_reason_and_failover(self):
        private = "DO-NOT-LOG"
        for outcome, reason in [
            (s.r.CommandTimeout(private), "review timed out"),
            (s.r.InvalidReview(private), "malformed review response"),
            (json.JSONDecodeError(private, private, 0), "malformed review response"),
            (KeyError(private), "malformed review response"),
            (FileNotFoundError(private), "CLI I/O error"),
            (s.r.Failure(private), "CLI rejected or failed the review"),
            (
                [dict(path="widget", line=1, severity="P2", detail=private)],
                "finding failed validation",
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
                    s.routing.time, "monotonic", side_effect=[0, 14, 15, 18]
                ):
                    review = s.routing.dispatch(
                        config, Path(d), "patch", d, s.save, anchors={("widget", 1)}
                    )
                self.assertEqual(review["provider"], "claude:opus")
                self.assertEqual(invoke.call_count, 2)
                state = s.load(Path(d) / "routing.json")["codex"]
                self.assertEqual(state["reason"], reason + " (14s)")
                transient = isinstance(
                    outcome, (s.r.CommandTimeout, s.r.InvalidReview, list)
                )
                self.assertAlmostEqual(
                    state["until"] - s.time.time(), 120 if transient else 1800, delta=2
                )
                self.assertEqual(state["failures"], 1)
                self.assertEqual(state["last_duration"], 14)
                self.assertEqual(state["last_failure"], reason)
                other = s.load(Path(d) / "routing.json")["claude:opus"]
                self.assertEqual(other["last_duration"], 3)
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
            invoke.side_effect = s.r.CommandTimeout()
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
        def timeout(*args, **kwargs):
            kwargs["on_timeout"](
                b'bad\n{"type":"rate_limit_event","rate_limit_info":{"status":"allowed_warning","resetsAt":3000000000}}\n{"type":'
            )
            raise s.r.CommandTimeout()

        with tempfile.TemporaryDirectory() as d, patch.object(
            s.r, "auth", return_value=True
        ), patch.object(s.r, "run", side_effect=timeout):
            with self.assertRaises(s.routing.Deferred):
                s.routing.dispatch(
                    dict(providers=["claude"], reserve=0.1), Path(d), "patch", d, s.save
                )
            entry = s.load(Path(d) / "routing.json")["claude"]
            self.assertEqual(entry["until"], 3000000000)
            self.assertEqual(entry["last_failure"], "review timed out")
            self.assertEqual(entry["reason"], "Claude usage warning or limit")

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


if __name__ == "__main__":
    unittest.main()
