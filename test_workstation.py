"""Offline fixtures for the shared queue and private performance report."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s


class Workstation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "jobs").mkdir()
        self.cfg = dict(providers=["codex"], slugs={"app": "demo/app"})

    def test_live_first_even_if_oldest(self):
        for n in range(1, 7):
            s.save(
                self.root / "jobs" / f"{n}.json",
                dict(
                    repo="app",
                    number=n,
                    status="running" if n == 1 else "queued",
                    updated=100 + n,
                    findings=["PRIVATE"],
                    head="a" * 40,
                ),
            )
        data = s.dashboard.snapshot(self.root, self.cfg)
        for text in (s.dashboard.render(data), s.dashboard.waybar(data)["tooltip"]):
            self.assertIn("1 running · 5 pending", text)
            self.assertLess(text.index("app #1"), text.index("app #2"))
            self.assertIn("+1 more", text)
            self.assertEqual(text.count("app #2"), 1)
            self.assertNotIn("PRIVATE", text)

    def test_projected_positions_use_scheduler_with_current_heads_only(self):
        heads = {}
        hints = {}
        for n in range(1, 5):
            name = f"{n}.json"
            s.save(
                self.root / "jobs" / name,
                dict(
                    repo="app",
                    kind="review",
                    number=n,
                    status="queued",
                    updated=100,
                    head="a" * 40,
                    retry_after=500 if n == 3 else 0,
                ),
            )
            heads[str(n)] = "b" * 40 if n == 4 else "a" * 40
            hints[name] = dict(lines=9 - n, files=1, state="CLEAN")
        s.save(
            self.root / "health.json",
            dict(heads={"app": heads}, priorities=hints, eligible={"app": 4}),
        )
        with patch.object(s.dashboard.time, "time", return_value=110):
            d = s.dashboard.snapshot(
                self.root, self.cfg, priority=s.queue_priority, scheduler=s.schedule
            )
        self.assertEqual([j.get("position") for j in d["jobs"]], [1, 2, None, None])
        self.assertEqual(d["jobs"][0]["label"], "app #2")
        self.assertIn("~1  app #2", s.dashboard.render(d))

    def test_forecast_requires_active_review_and_no_raw_records_exported(self):
        import workstation
        from types import SimpleNamespace

        stub = SimpleNamespace(
            report=lambda *a: {"repositories": []},
            estimate=lambda *a: dict(seconds=43, samples=9, mae=7.1),
        )
        with patch.dict(sys.modules, forecasts=stub):
            for n in (1, 2):
                s.save(
                    self.root / "jobs" / f"{n}.json",
                    dict(
                        repo="app",
                        number=n,
                        status="running",
                        updated=100,
                        findings=["PRIVATE"],
                        live=(
                            dict(
                                stage="<script>bad</script>",
                                total=1,
                                step=1,
                                role="correctness",
                            )
                            if n == 1
                            else {}
                        ),
                    ),
                )
            data = s.dashboard.snapshot(self.root, self.cfg)
            self.assertIn("43s", data["jobs"][0]["forecast"])
            self.assertNotIn("forecast", data["jobs"][1])
            html = workstation.html(data)
            self.assertNotIn("PRIVATE", html)
            self.assertNotIn("<script>", html)
            self.assertIn("&lt;script&gt;", html)
            self.assertIn("default-src 'none'", html)
            self.assertIn("mean error 7s", html)
            self.assertNotIn("github.com", html)
        with patch.dict(sys.modules, forecasts=None):
            self.assertIsNone(s.dashboard.snapshot(self.root, self.cfg)["forecasts"])

    def test_rollout_and_validation_are_separate(self):
        import workstation

        before = dict(
            timed=2,
            reviews=2,
            median=75,
            p90=93,
            ci_seconds=54,
            code=2,
            covered=0,
            partial=1,
            late_full=1,
            late_partial=0,
            calls=4,
            metered=2,
        )
        after = dict(
            before,
            timed=0,
            reviews=0,
            median=None,
            p90=None,
            ci_seconds=0,
            code=0,
            partial=0,
            late_full=0,
            calls=0,
            metered=0,
        )
        evidence = dict(
            ci_rollout=dict(
                start=100,
                through=500,
                repositories=[
                    dict(
                        repo="app",
                        previous=before,
                        current=after,
                        direction="collecting",
                    )
                ],
            )
        )
        data = s.dashboard.snapshot(self.root, self.cfg)
        data["performance"]["evidence"] = evidence
        data["forecasts"] = dict(
            repositories=[
                dict(
                    repo="app",
                    baseline=93,
                    mae=68,
                    status="promising",
                    reviews=120,
                    verified=0,
                    trials=0,
                )
            ]
        )
        self.assertIn("line data 1/2 (+1 late) → — (— late)", s.dashboard.render(data))
        html = workstation.html(data)
        self.assertIn("93s → candidate 68s", html)
        self.assertIn("collecting", html)
        self.assertNotIn("0/0", html)
        self.assertNotIn("0% coverage", html)

    def test_installed_upgrade(self):
        import updates as u

        with patch.object(
            u, "RUNTIME", tuple(x for x in u.RUNTIME if x != "workstation.py")
        ):
            self.assertIn("workstation.py", u.target_runtime(Path(u.__file__).parent))
