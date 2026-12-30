"""Exercise menu projections without polling GitHub or a provider."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s


class Jobs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "jobs").mkdir()
        self.cfg = dict(providers=["codex"], slugs={"app": "demo/app"})

    def write(self, n, status, **kw):
        path = self.root / "jobs" / f"{n}.json"
        s.save(path, dict(repo="app", number=n, status=status, updated=100 + n, **kw))
        return path

    def test_failed_delivery_survives_merge_without_exposing_content_or_actions(self):
        path = self.write(1, "superseded", kind="review", head="a"*40,
                          post_attempts=2, review_result="findings", findings=["PRIVATE"],
                          error="PRIVATE", retry_after=9999)
        self.write(2, "superseded", kind="review", head="b"*40, review_result="findings")
        self.write(3, "posted", kind="review", head="c"*40, post_attempts=1, url="ok")
        self.write(4, "pending-post", head="d"*40, post_attempts=1)
        for n in range(5, 23):
            self.write(n, "clear")
        s.save(self.root / "health.json", dict(heads={"app": {}}))
        with patch.object(s.dashboard.time, "time", return_value=200):
            data = s.dashboard.snapshot(self.root, self.cfg)
        self.assertEqual(data["active"], 1)
        self.assertEqual(data["jobs"][0]["stage"], "Delivery failed · retry pending")
        self.assertFalse(data["blocked"])
        row, = data["deliveries"]
        self.assertEqual(row["head"], "aaaaaaaa")
        self.assertNotIn("action", row)
        self.assertIn("2 attempts", row["detail"])
        self.assertNotIn("PRIVATE", json.dumps(data))
        self.assertIn("Delivery unconfirmed", s.dashboard.render(data))
        older = s.dashboard.snapshot(self.root, self.cfg)
        self.assertFalse(older["deliveries"])
        self.assertEqual(older["past_deliveries"][0]["label"], "app #1")
        s.save(path, dict(s.load(path), url="ok"))
        self.assertFalse(s.dashboard.snapshot(self.root, self.cfg)["past_deliveries"])

    def test_publication_failure_leaving_current_heads_moves_to_history(self):
        self.write(1, "incomplete", kind="review", head="a"*40,
                   post_attempts=4, review_result="clear")
        health = self.root / "health.json"
        s.save(health, dict(heads={"app": {"1": "a"*40}}))
        current = s.dashboard.snapshot(self.root, self.cfg)
        self.assertEqual(len(current["blocked"]), 1)
        self.assertFalse(current["past_deliveries"])
        s.save(health, dict(heads={"app": {}}))
        merged = s.dashboard.snapshot(self.root, self.cfg)
        self.assertFalse(merged["blocked"])
        self.assertEqual(len(merged["past_deliveries"]), 1)

    def test_queue_is_not_truncated_or_hidden_by_history(self):
        for n in range(1, 12):
            self.write(n, "queued", ci_deferred=n == 2)
        self.write(12, "pending-post")
        self.write(13, "waiting", retry_after=350)
        self.write(
            14,
            "running",
            live=dict(
                stage="Reviewing",
                provider="claude:opus",
                chunk=2,
                step=4,
                total=6,
                role="regression",
            ),
            chunks=2,
        )
        self.write(15, "inspection_required", security=dict(paths=["PRIVATE"]))
        self.write(16, "security_hold", error="PRIVATE")
        for n in range(17, 35):
            self.write(n, "clear", findings=["PRIVATE"])
        with patch.object(s.dashboard.time, "time", return_value=200):
            data = s.dashboard.snapshot(self.root, self.cfg)
        self.assertEqual(data["active"], 14)
        self.assertEqual(len(data["jobs"]), 14)
        first = data["jobs"][0]
        self.assertEqual(first["age"], 86)
        self.assertIn("Pass 4/6", first["detail"])
        self.assertIn("Chunk 2/2", first["detail"])
        self.assertEqual(data["jobs"][2]["stage"], "CI grace")
        self.assertEqual(len(data["history"]), 12)
        self.assertEqual(len(data["holds"]), 2)
        self.assertNotIn("PRIVATE", json.dumps(data))

    def test_worker_preserves_phase_start_and_clears_live_state(self):
        path = self.write(1, "queued")

        def work(repo, job, config, guard, report):
            start = job["updated"]
            report(stage="Reviewing", provider="codex")
            view = s.load(path)
            self.assertEqual(view["updated"], start)
            self.assertEqual(view["live"]["provider"], "codex")
            return "clear"

        with patch.object(s, "handle_pr", side_effect=work):
            s.execute(path, self.cfg)
        self.assertEqual(s.load(path)["status"], "clear")
        self.assertNotIn("live", s.load(path))

    def test_attention_is_current_per_head_and_survives_history_limit(self):
        heads = {"1": "a" * 40, "2": "b" * 40, "3": "c" * 40}
        self.write(1, "incomplete", head=heads["1"], error="PRIVATE")
        self.write(2, "interrupted", head=heads["2"])
        self.write(3, "incomplete", head=heads["3"],
                   error="retry did not confirm all cited lines")
        self.write(4, "security_hold", head="d" * 40)
        self.write(5, "inspection_required", head="e" * 40)
        for n in range(6, 23):
            self.write(n, "clear")
        self.assertEqual(s.dashboard.snapshot(self.root, self.cfg)["blocked"], [])
        s.save(self.root / "health.json", dict(heads={"app": heads | {"4": "f" * 40}}))
        data = s.dashboard.snapshot(self.root, self.cfg)
        self.assertEqual(data["active"], 0)
        self.assertEqual(data["holds"], [])
        self.assertEqual(len(data["history"]), 12)
        self.assertEqual({row["stage"] for row in data["blocked"]},
                         {"Incomplete review", "Worker interrupted", "Unconfirmed citations"})
        self.assertIn("Needs attention · 3", s.dashboard.waybar(data)["tooltip"])
        self.assertNotIn("PRIVATE", json.dumps(data))

    def test_poll_outage_keeps_attention_until_next_success(self):
        self.cfg["repos"] = {"app": "demo"}
        pr = dict(number=1, headRefOid="a" * 40, baseRefOid="b" * 40)
        with patch.object(s, "ROOT", self.root), patch.object(
            s, "prs", side_effect=[[pr], OSError("offline"), []]
        ):
            s.discover(self.cfg)
            path = s.jobfile("app", pr)
            s.record(path, s.load(path), "incomplete")
            s.discover(self.cfg)
            data = s.dashboard.snapshot(self.root, self.cfg)
            self.assertEqual(data["status"], "poll error")
            self.assertEqual(len(data["blocked"]), 1)
            s.discover(self.cfg)
            self.assertFalse(s.dashboard.snapshot(self.root, self.cfg)["blocked"])
