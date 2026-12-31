"""Offline controls for the CI and coverage rollout."""

from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s
import context_index as ctx


class AdaptiveCI(unittest.TestCase):
    def test_checks_overlap_patch_and_preserve_risky_grace(self):
        config = dict(
            slugs={"toy": "org/toy"},
            repos={"toy": "."},
            planner="jev",
            ci_wait=True,
            coverage={
                "org/toy": dict(
                    suite="council-lines",
                    workflow=".github/workflows/council-coverage.yml",
                )
            },
        )
        for file, deferred in [
            ("README.md", False),
            ("tool.mjs", False),
            ("auth.go", True),
            ("deploy.sh", True),
            ("code.go", True),
        ]:
            job = dict(repo="toy", head="a" * 40, base="b" * 40, number=1)
            rendezvous = threading.Barrier(2, timeout=3)

            def ci(*args):
                rendezvous.wait()
                return dict(checks=2, pending=1, failed=0, patch_percent=None)

            def read(*args, **kwargs):
                rendezvous.wait()
                return "2\t0\t" + file + "\0", ""

            with (
                patch.object(s, "ensure_commits", return_value="base"),
                patch.object(s.planner, "ci", side_effect=ci),
                patch.object(s.planner, "read_patch", side_effect=read),
                patch.object(
                    s.planner, "apply_jev", side_effect=lambda plan, **kw: plan
                ) as jev,
            ):
                _, plan = s.inspect_pr("toy", job, config)
                self.assertEqual(bool(s.wait_for_ci(job, config, plan["ci"])), deferred)
                self.assertEqual(jev.call_count, int(not deferred))

    def test_test_edits_do_not_remove_grace_for_instrumentable_code(self):
        stats = "2\t0\tapp.go\x002\t0\tapp_test.go\0"
        plan = s.planner.assess(
            stats, "", dict(checks=1, pending=1, failed=0, patch_percent=None)
        )
        plan["assertions_added"] = 5
        self.assertFalse(s.short_grace({}, plan, stats, ""))

    def test_only_missing_verified_main_is_fetched(self):
        tip = "a" * 40
        with (
            patch.object(ctx, "git", side_effect=[s.r.Failure("missing"), b"commit\n"]),
            patch.object(s.r, "git", return_value=b"https://github.com/org/toy.git\n"),
            patch.object(s.r, "run") as fetch,
        ):
            ctx.ensure_tip(".", "org/toy", tip)
            args = fetch.call_args.args[0]
            self.assertIn("--no-write-fetch-head", args)
            self.assertEqual(args[-1], tip)
        with (
            patch.object(ctx, "git", side_effect=s.r.Failure("missing")),
            patch.object(
                s.r, "git", return_value=b"https://github.com/other/toy.git\n"
            ),
            patch.object(s.r, "run") as fetch,
            self.assertRaises(s.r.Failure),
        ):
            ctx.ensure_tip(".", "org/toy", tip)
        fetch.assert_not_called()
