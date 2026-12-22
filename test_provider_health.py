"""Provider health is a read-only view of local routing records."""

from datetime import datetime
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dashboard


class ProviderHealth(unittest.TestCase):
    def setUp(self):
        self.now = 2_000_000_000
        self.entry = dict(
            last_success=self.now - 600,
            failures=2,
            last_failure="review timed out",
            last_duration=240,
            last_quota=dict(remaining=0.4, time=self.now - 180),
            blocked_reviews={"private-digest": self.now + 100},
            error="private-output",
        )

    def render(self, signal, stamp=None):
        with tempfile.TemporaryDirectory() as temp, patch.object(
            dashboard.time, "time", return_value=self.now
        ):
            root = Path(temp)
            (root / "routing.json").write_text(json.dumps({"codex": self.entry}))
            (root / "quota.json").write_text(
                json.dumps(
                    dict(time=stamp or self.now - 30, providers={"codex": signal})
                )
            )
            data = dashboard.snapshot(root, dict(providers=["codex"]))
            self.assertNotIn("private", json.dumps(data))
            self.assertEqual(dashboard.waybar(data)["tooltip"], dashboard.render(data))
            return data["rows"], dashboard.render(data)

    def test_active_hold_beats_cached_ready_then_expires(self):
        until = self.now + 120
        self.entry.update(until=until, reason="review timed out (240s)")
        ready = dict(reason="ready", weight=0.3, remaining=0.4)
        rows, text = self.render(ready)
        self.assertIn(
            datetime.fromtimestamp(until).astimezone().strftime("%a %H:%M:%S %Z"), text
        )
        self.assertIn("in 2m", text)
        self.assertIn("Last success 10m ago", text)
        self.assertEqual(text.count("240s"), 1)
        self.assertEqual(text.count("review timed out"), 1)
        self.assertIn("2 consecutive failures", text)
        self.assertIn("Stale quota · 40% left 3m ago", text)
        self.assertIsNone(rows[0]["remaining"])
        self.now = until + 1
        rows, text = self.render(ready, stamp=until - 1)
        self.assertIn("cooldown ended", text)
        self.assertNotIn("Eligible", text)
        self.assertTrue(rows[0]["health"]["blocked"])

    def test_recent_measurement_and_success_after_recovery(self):
        self.entry.update(
            until=self.now - 5,
            failures=0,
            checked_at=self.now - 1,
            last=dict(
                reason="ready",
                weight=0.3,
                remaining=0.4,
                windows=[["300", 0.4, None], ["10080", 0.6, None]],
            ),
        )
        rows, text = self.render(dict(reason="quota unavailable", weight=0))
        self.assertEqual(len(rows), 2)
        self.assertEqual(text.count("Last success"), 1)
        self.assertIn("Recovered", text)
        self.assertIn("Last call 240s", text)
        self.assertIn("Eligible at last check", text)
        self.assertNotIn("Stale", text)
        self.assertFalse(rows[-1]["health"]["blocked"])

    def test_manual_refresh_after_auth_failure_hides_old_balance(self):
        self.entry.update(
            checked_at=self.now - 60, last=dict(reason="ready", weight=0.3)
        )
        rows, text = self.render(dict(reason="login unavailable", weight=0))
        self.assertIn("doctor", text)
        self.assertNotIn("40%", text)
        self.assertTrue(rows[0]["health"]["blocked"])

    def test_expired_window_cannot_imply_current_availability(self):
        rows, text = self.render(
            dict(reason="ready", weight=0.3, windows=[["300", 0.4, self.now - 1]])
        )
        self.assertIn("Refresh needed", text)
        self.assertNotIn("Eligible", text)
        self.assertIsNone(rows[0]["remaining"])

    def test_legacy_state_and_missing_history(self):
        self.entry = dict(until=self.now + 30, reason="CLI failure")
        _, text = self.render({})
        self.assertIn("CLI failure", text)
        self.assertNotIn("Last success", text)
        self.entry = {}
        _, text = self.render({})
        self.assertIn("refresh quotas", text)
        self.assertNotIn("failure", text)


if __name__ == "__main__":
    unittest.main()
