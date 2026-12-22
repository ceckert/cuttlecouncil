"""Failure reasons must be useful without persisting CLI output."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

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
                [dict(path=private, line=1, severity="P2", detail=private)],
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
                    s.routing.time, "monotonic", side_effect=[0, 14, 15]
                ):
                    review = s.routing.dispatch(
                        config, Path(d), "patch", d, s.save, anchors=set()
                    )
                self.assertEqual(review["provider"], "claude:opus")
                self.assertEqual(invoke.call_count, 2)
                state = s.load(Path(d) / "routing.json")["codex"]
                self.assertEqual(state["reason"], reason + " (14s)")
                self.assertGreater(state["until"], s.time.time() + 1750)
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


if __name__ == "__main__":
    unittest.main()
