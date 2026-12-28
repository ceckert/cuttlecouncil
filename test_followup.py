"""Refuse to narrow the patch on ambiguous history or changing triage."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import followup
import planner


class Scope(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "jobs").mkdir()
        self.prior = self.root / "jobs/reef-1-old.json"
        self.plan = planner.assess(
            "1\t0\ta.py\0" + "1\t0\tb.py",
            "",
            dict(checks=1, pending=0, failed=0, patch_percent=95),
        )
        self.job = dict(
            repo="reef",
            kind="review",
            number=1,
            base="a" * 40,
            head="b" * 40,
            plan=self.plan,
            merge_base="a" * 40,
            policy="v1",
        )
        self.old = self.job | dict(
            head="c" * 40,
            scope=dict(mode="full"),
            reviewers=["codex"],
            chunks=1,
            complete=True,
            findings=[],
            skipped=[],
            status="clear",
            updated=10,
        )
        self.config = dict(repos={"reef": "."}, incremental=True)
        self.paths = ["a.py", "b.py"]
        self.diff = b"".join(
            f"diff --git a/{p} b/{p}\n--- a/{p}\n+++ b/{p}\n@@ -1 +1 @@\n-old\n+new\n".encode()
            for p in self.paths
        )

    def select(self, *, history=None, current=None, names=b"a.py\0"):
        self.prior.write_text(json.dumps(self.old | (history or {})))
        with patch.object(followup.r, "git", side_effect=[b"", names]):
            return followup.select(
                self.root,
                self.config,
                self.job | (current or {}),
                self.paths,
                self.diff,
            )

    def test_stale_baselines(self):
        self.assertEqual(self.select()[0]["mode"], "incremental")
        for change in (
            dict(policy="old"),
            dict(base="f" * 40),
            dict(merge_base="e" * 40),
            dict(status="waiting"),
            dict(scope=dict(mode="incremental")),
            dict(complete=False),
            dict(reviewers=[]),
            dict(findings=[dict(path="a.py", severity="P1")]),
        ):
            with self.subTest(change=change):
                self.assertEqual(self.select(history=change)[1], self.diff)

    def test_current_risk_and_ci_take_precedence(self):
        for change in (
            dict(depth="high"),
            dict(assertions_removed=1),
            *(
                dict(ci=self.plan["ci"] | values)
                for values in (dict(checks=0), dict(pending=1), dict(failed=1))
            ),
        ):
            with self.subTest(change=change):
                self.assertEqual(
                    self.select(current=dict(plan=self.plan | change))[1], self.diff
                )

    def test_reverted_and_ambiguous_paths(self):
        for names in (b"", b"gone.py\0", b"a.py\0b.py\0"):
            self.assertEqual(self.select(names=names)[1], self.diff)
        self.diff = self.diff.replace(b"+++ b/b.py", b"+++ b/a.py")
        self.assertEqual(self.select()[1], self.diff)

    def test_quiet_additions_keep_production_and_nearby_tests(self):
        plan = self.plan | dict(depth="high", reasons=["broad change"])
        job = self.job | dict(plan=plan, focus=[])
        old = self.old | dict(
            plan=plan,
            focus=[],
            review_result="clear",
            passes=[
                dict(
                    id="f" * 64,
                    chunk=1,
                    role="correctness",
                    provider="codex",
                    verified=True,
                    cached=False,
                    observations=[],
                )
            ],
        )
        changed = {"unit/test_demo.py"}
        paths = changed | {
            "demo.py",
            "unit/test_neighbor.py",
            "other/test_other.py",
            "README.md",
        }

        def choose(stats="1\t0\tunit/test_demo.py", body="+assert ok"):
            with patch.object(
                planner,
                "read_patch",
                return_value=(
                    stats,
                    "--- a/unit/test_demo.py\n+++ b/unit/test_demo.py\n@@ -1 +1 @@\n"
                    + body,
                ),
            ):
                return followup.quiet_subset(
                    dict(providers=["codex"]), job, old, ".", paths, changed, {}
                )

        self.assertEqual(choose(), changed | {"demo.py", "unit/test_neighbor.py"})
        self.assertIsNone(choose(body="+assert retry()"))
        self.assertIsNone(choose(body="+pass"))
        self.assertIsNone(choose("80\t0\tunit/test_demo.py"))
        self.assertIsNone(choose("1\t1\tunit/test_demo.py"))
        old["passes"][0]["cached"] = True
        self.assertIsNone(choose())
