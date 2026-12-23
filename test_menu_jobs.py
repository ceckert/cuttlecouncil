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
