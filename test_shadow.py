"""An isolated classifier fixture. No checkout, subscription or GitHub calls."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s
import shadow


class Shadow(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        (self.root / "jobs").mkdir()
        stack.enter_context(patch.object(s, "ROOT", self.root))
        stack.enter_context(patch.object(s, "CONFIG", self.root / "settings.json"))
        self.config = dict(
            repos={"reef": "PRIVATE"},
            slugs={"reef": "PRIVATE/reef"},
            providers=["agy:gemini-helium-medium"],
            reserve=0.03,
            classifier="shadow",
            classifier_since=time.time() - 50,
        )
        s.save(s.CONFIG, self.config)
        self.pr = dict(number=8, baseRefOid="b" * 40, headRefOid="a" * 40)
        self.prs = stack.enter_context(patch.object(s, "prs", return_value=[self.pr]))
        self.job = dict(
            kind="review",
            repo="reef",
            number=8,
            head=self.pr["headRefOid"],
            base=self.pr["baseRefOid"],
            status="posted",
            review_result="findings",
            updated=int(time.time()),
            findings=["PRIVATE"],
            url="PRIVATE",
            plan=dict(
                depth="high",
                reasons=["access control", "PRIVATE"],
                seats=[dict(role="correctness", preferred="PRIVATE")],
                ci=dict(checks=7, failed=0, pending=0, raw="PRIVATE"),
            ),
            context=dict(
                version=1,
                status="indexed",
                fingerprint="PRIVATE",
                groups=[
                    dict(
                        id="g1",
                        language="go",
                        files=2,
                        changed_lines=24,
                        callers=1,
                        tests=0,
                        hunks=1,
                        branches=1,
                        assertions=0,
                        path="PRIVATE",
                        coverage={"percent": None},
                    )
                ],
            ),
        )
        self.path = s.jobfile("reef", self.pr)
        self.output = self.root / "shadow" / self.path.name
        s.save(self.path, self.job)
        self.answer = dict(
            group="g1",
            roles=["correctness", "regression"],
            depth="high",
            risks=["access_control"],
            test_evidence="unknown",
            uncovered_behaviors=["boundary"],
            evidence=["tests"],
            abstain=False,
        )
        self.scan = stack.enter_context(patch.object(s.r, "scan"))
        self.auth = stack.enter_context(patch.object(s.r, "auth", return_value=True))
        self.windows = [
            (k, 0.45, time.time() + 1000) for k in ("gemini-5h", "gemini-weekly")
        ]
        self.usage = stack.enter_context(
            patch.object(s.routing, "agy_usage", return_value=self.windows)
        )
        self.run = stack.enter_context(patch.object(s.r, "run", side_effect=self.fake))
        self.post = stack.enter_context(patch.object(s.publish, "post"))

    def fake(self, args, *, cwd, env, data, timeout):
        self.assertNotEqual(Path(cwd), self.root)
        self.assertEqual(args[-2:], ["--model", "gemini-helium-low"])
        self.assertTrue(0 < timeout <= 45)
        self.assertIn("--sandbox", args)
        self.assertIn("--no-server", args)
        self.assertFalse(json.loads(args[args.index("--settings") + 1])["useG1Credits"])
        self.assertNotIn("GEMINI_API_KEY", env)
        self.assertNotIn(b"PRIVATE", data)
        self.assertNotIn(b"reef", data)
        self.assertNotIn(self.job["head"].encode(), data)
        self.assertEqual(
            json.loads(data)["message"]["content"], self.scan.call_args.args[0]
        )
        self.assertIn("agy", s.routing._running)
        out = [
            dict(event="init", init=dict(model=shadow.MODEL)),
            dict(
                event="result",
                result=dict(
                    status="SUCCESS", structured_output=dict(groups=[self.answer])
                ),
            ),
        ]
        return "\n".join(map(json.dumps, out)).encode(), b""

    def test_approved_cli_once_no_mutation_cache_or_repost(self):
        self.assertIn("shadow.py", s.updates.RUNTIME)
        with patch.dict(s.os.environ, {"GEMINI_API_KEY": "PRIVATE"}):
            s.tick(self.config)
        result = s.load(self.output)
        self.assertEqual(result["status"], "predicted")
        self.assertEqual(result["prediction"]["groups"], [self.answer])
        self.assertEqual(result["baseline"], dict(roles=["correctness"], depth="high"))
        self.assertEqual(shadow.report(self.root)["different"], 1)
        self.assertEqual(s.load(self.path), self.job)
        self.assertFalse((self.root / "routing.json").exists())
        self.assertNotIn("PRIVATE", self.output.read_text())
        self.assertNotIn("agy", s.routing._running)
        s.os.utime(self.output, (0, 0))
        s.tick(self.config)
        self.run.assert_called_once()
        self.post.assert_not_called()
        self.assertEqual(
            len(next(self.root.glob("*.attempts")).read_text().splitlines()), 1
        )

    def test_unsafe_metadata_holds_backlog_and_ineligible_jobs(self):
        for change in (
            dict(context=None),
            dict(context={"status": "unknown"}),
            dict(security={}),
            dict(one_time_inspection=True),
            dict(source_approval=[]),
            dict(updated=0),
            dict(status="waiting", retry_after=time.time() + 1000),
            dict(status="inspection_required"),
            dict(status="security_hold"),
            dict(status="incomplete"),
            dict(review_result="incomplete"),
        ):
            with self.subTest(change=change):
                s.save(self.path, self.job | change)
                s.tick(self.config)
                self.run.assert_not_called()
        s.save(self.path, self.job)
        for change in (
            dict(classifier="off"),
            dict(classifier="live"),
            dict(providers=["codex"]),
        ):
            s.tick(self.config | change)
        with patch.dict(s.routing._running, {"agy": "review"}):
            s.tick(self.config)
        s.save(
            self.root / "routing.json",
            {"agy:gemini-helium-medium": {"until": time.time() + 500}},
        )
        s.tick(self.config)
        self.scan.assert_not_called()
        self.run.assert_not_called()

    def test_fresh_windows_both_required_with_reserve_and_margin(self):
        for windows in (
            [],
            self.windows[:1],
            [self.windows[0], ("gemini-weekly", 0.05, time.time() + 500)],
            [self.windows[0], ("gemini-weekly", 0.9, time.time() - 1)],
        ):
            self.usage.return_value = windows
            s.tick(self.config)
        self.usage.return_value = self.windows
        self.auth.return_value = False
        s.tick(self.config)
        self.auth.return_value = True
        self.scan.side_effect = s.r.SecurityHold("PRIVATE")
        s.tick(self.config)
        self.run.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_stale_before_and_after(self):
        self.prs.side_effect = [[self.pr], [dict(self.pr, baseRefOid="c" * 40)]]
        s.tick(self.config)
        self.run.assert_not_called()
        self.prs.side_effect = [[self.pr], [self.pr], []]
        s.tick(self.config)
        self.run.assert_called_once()
        self.assertEqual(s.load(self.output)["status"], "stale")
        self.assertNotIn("prediction", s.load(self.output))

    def test_validation_and_abstention(self):
        for key, value in (
            ("roles", ["resilience"]),
            ("evidence", ["PRIVATE"]),
            ("depth", "live"),
            ("group", "g2"),
            ("abstain", 1),
            ("explanation", "PRIVATE"),
            ("test_evidence", "weak"),
            ("risks", ["unknown", "concurrency"]),
        ):
            with self.subTest(key=key):
                original = self.answer
                self.answer = original | {key: value}
                s.tick(self.config)
                self.assertEqual(s.load(self.output)["status"], "rejected")
                self.assertNotIn("PRIVATE", self.output.read_text())
                self.output.unlink()
                self.answer = original
        self.answer["abstain"] = True
        s.tick(self.config)
        self.assertEqual(s.load(self.output)["status"], "abstain")
        self.assertEqual(shadow.report(self.root)["compared"], 0)

    def test_budget_is_global_and_only_one_candidate_per_idle_tick(self):
        self.prs.return_value.append(dict(self.pr, number=9))
        other = s.jobfile("reef", self.prs.return_value[-1])
        s.save(other, self.job | dict(number=9, updated=self.job["updated"] - 1))
        s.tick(self.config)
        self.assertTrue(self.output.exists())
        s.tick(self.config)
        self.run.assert_called_once()
        self.assertFalse((self.root / "shadow" / other.name).exists())

    def test_new_work_and_retry_queue_take_priority(self):
        self.prs.return_value.append(dict(self.pr, number=10))
        with patch.object(s, "run_batch") as run_batch:
            s.tick(self.config)
            run_batch.assert_called_once()
        self.prs.return_value.pop()
        (self.root / "retry-requests").mkdir()
        (self.root / "retry-requests" / "unknown.json").write_text("{}")
        s.tick(self.config)
        self.scan.assert_not_called()

    def test_cli_error_and_alternate_model_never_stored(self):
        events = [
            dict(event="init", init=dict(model="PRIVATE")),
            dict(
                event="result",
                result=dict(
                    status="SUCCESS", structured_output=dict(groups=[self.answer])
                ),
            ),
        ]
        self.run.side_effect = None
        for packets in [events, [events[1]], [events[1]] * 2]:
            self.run.return_value = ("\n".join(map(json.dumps, packets)).encode(), b"")
            s.tick(self.config)
            self.assertEqual(s.load(self.output)["status"], "rejected")
            self.assertNotIn("PRIVATE", self.output.read_text())
            self.output.unlink()

    def test_late_valid_response_discarded(self):
        clock = [500]

        def late(*a, **kw):
            answer = self.fake(*a, **kw)
            clock[0] += shadow.BUDGET + 1
            return answer

        self.run.side_effect = late
        with patch.object(shadow.time, "monotonic", side_effect=lambda: clock[0]):
            s.tick(self.config)
        self.assertEqual(s.load(self.output)["status"], "timeout")
        self.assertNotIn("prediction", s.load(self.output))
        self.assertNotIn("agy", s.routing._running)
        s.tick(self.config)
        self.run.assert_called_once()

    def test_only_off_or_shadow(self):
        for mode in ("off", "live", "shadow"):
            with (
                patch.object(sys, "argv", ["supervisor.py", "classifier", mode]),
                redirect_stderr(io.StringIO()),
                redirect_stdout(io.StringIO()),
            ):
                if mode == "live":
                    with self.assertRaises(SystemExit):
                        s.main()
                    self.assertEqual(s.load(s.CONFIG)["classifier"], "off")
                else:
                    s.main()
                    self.assertEqual(s.load(s.CONFIG)["classifier"], mode)
        self.run.assert_not_called()

    def test_jev_shadow_opt_in_and_isolated_from_gemini(self):
        fake_pred = dict(
            model="jev-1.14.0",
            depth="high",
            depth_confidence=0.92,
            needs_regression=0.71,
            needs_resilience=0.45,
            risk_score=1.4,
            roles=["correctness", "regression"],
        )
        with (
            patch.object(shadow.system_one, "read_api_key", return_value="KEY"),
            patch.object(
                shadow.system_one, "classify", return_value=fake_pred
            ) as mock_jev,
        ):
            s.tick(self.config)
            mock_jev.assert_not_called()
            self.assertFalse((self.root / "shadow" / ("jev-" + self.path.name)).exists())

            self.output.unlink()
            cfg = self.config | dict(shadow_jev=True)
            s.save(s.CONFIG, cfg)
            s.tick(cfg)
            mock_jev.assert_called_once()
            sent = mock_jev.call_args.args[0]
            self.assertEqual(sent["files"], 2)
            self.assertEqual(sent["languages"], ["go"])
            self.assertEqual(sent["risks"], ["access_control"])
            self.assertNotIn("PRIVATE", json.dumps(sent))
            jev_path = self.root / "shadow" / ("jev-" + self.path.name)
            self.assertTrue(jev_path.exists())
            rep = shadow.report(self.root)
            self.assertEqual(rep["compared"], 1)
            self.assertEqual(rep["jev"]["compared"], 1)
            self.assertEqual(rep["jev"]["different"], 1)
            self.assertEqual(rep["jev"]["outcomes"]["predicted"], 1)

        # Recent jev-*.json must not block Gemini's INTERVAL check for another PR.
        self.output.unlink()
        self.assertIsNotNone(
            shadow.choose(self.root, self.config, ([self.path], {"reef": 0}))
        )

    def test_jev_only_backend_skips_gemini_and_agy_gates(self):
        fake_pred = dict(
            model="jev-1.14.0",
            depth="high",
            depth_confidence=0.95,
            needs_regression=0.82,
            needs_resilience=0.71,
            risk_score=1.6,
            roles=["correctness", "regression", "resilience"],
        )
        cfg = self.config | dict(
            providers=["codex"],
            shadow_backend="jev",
        )
        s.save(s.CONFIG, cfg)
        s.save(
            self.root / "routing.json",
            {"agy:gemini-helium-medium": {"until": time.time() + 500}},
        )
        with (
            patch.object(shadow.system_one, "read_api_key", return_value="KEY"),
            patch.object(
                shadow.system_one, "classify", return_value=fake_pred
            ) as mock_jev,
        ):
            s.tick(cfg)
            mock_jev.assert_called_once()
            self.run.assert_not_called()
            self.auth.assert_not_called()
            self.usage.assert_not_called()
            self.assertFalse(self.output.exists())
            jev_path = self.root / "shadow" / ("jev-" + self.path.name)
            self.assertTrue(jev_path.exists())
            # One prediction per PR revision.
            s.tick(cfg)
            mock_jev.assert_called_once()
            rep = shadow.report(self.root)
            self.assertEqual(rep["compared"], 0)
            self.assertEqual(rep["jev"]["compared"], 1)
            self.assertEqual(rep["jev"]["different"], 1)


if __name__ == "__main__":
    unittest.main()
