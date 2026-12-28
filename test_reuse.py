"""Offline invalidation tests. No real repository, CLI or network access."""

from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s


class Reuse(unittest.TestCase):
    def setUp(self):
        self.config = dict(
            incremental=True, providers=["codex"], repos={"toy": "example"}
        )
        self.prior = dict(
            repo="toy",
            number=1,
            status="clear",
            review_result="clear",
            head="a" * 40,
            base="b" * 40,
            merge_base="c" * 40,
            plan=dict(
                changed_lines=350,
                ci=dict(checks=1, failed=0, pending=0),
                assertions_removed=0,
                depth="high",
                seats=[dict(role="correctness")],
            ),
            scope=dict(mode="full"),
            policy="same",
            chunks=2,
            focus=[],
            context=dict(version=1, status="indexed", coverage={}, groups=[]),
            complete=True,
            skipped=[],
            reviewers=["codex"] * 2,
            findings=[],
            passes=[
                dict(
                    id=str(i) * 64,
                    provider="codex",
                    verified=True,
                    chunk=i,
                    role="correctness",
                )
                for i in (1, 2)
            ],
        )
        self.current = deepcopy(self.prior)
        self.current["head"] = "d" * 40
        self.current["plan"]["changed_lines"] = 360

    def baseline(self, prior, current):
        with patch.object(s.followup, "previous", return_value=prior), patch.object(
            s.r, "git", side_effect=[b"", b"changed.py\0"]
        ):
            return s.followup.reusable_baseline(None, self.config, current)

    def test_rejects_incompatible_baseline(self):
        self.assertIsNotNone(self.baseline(self.prior, self.current))
        for changes in (
            dict(complete=False),
            dict(number=2),
            dict(repo="elsewhere"),
            dict(skipped=[{}]),
            dict(reuse={1: 2}),
            dict(evidence_retry="verified"),
            dict(operator_retry=True),
            dict(security={}),
            dict(source_approval=[]),
            dict(one_time_inspection=True),
            dict(status="incomplete"),
            dict(policy="new"),
            dict(focus=["new"]),
            dict(base="e" * 40),
            dict(merge_base="e" * 40),
            dict(scope=dict(mode="incremental")),
            dict(findings=[dict(severity="P1", path="x")]),
            dict(passes=[]),
            dict(
                passes=[
                    self.prior["passes"][0],
                    dict(self.prior["passes"][1], verified=False),
                ]
            ),
            dict(context=dict(self.prior["context"], coverage=dict(percent=0))),
        ):
            with self.subTest(changes=changes):
                self.assertIsNone(self.baseline(self.prior | changes, self.current))

    def test_refresh_only_for_eligible_pending_panel(self):
        self.current["plan"]["ci"]["pending"] = 1
        refresh = unittest.mock.Mock(return_value=False)
        with (
            patch.object(s.followup, "previous", return_value=self.prior),
            patch.object(s.r, "git", side_effect=[b"", b"changed.py\0"] * 2),
        ):

            def candidate():
                return s.followup.reusable_baseline(
                    None, self.config, self.current, refresh=refresh
                )

            self.assertIsNone(candidate())
            refresh.assert_called_once_with(self.prior)
            refresh.return_value = True
            self.assertIsNotNone(candidate())
            self.prior["skipped"] = ["unavailable"]
            self.assertIsNone(candidate())
            self.assertEqual(refresh.call_count, 2)

    def test_changed_plan_or_unhealthy_ci_forces_fresh_review(self):
        for field, value in (("checks", 0), ("failed", 1), ("pending", 1)):
            for target in ("old", "new"):
                old, new = deepcopy((self.prior, self.current))
                (old if target == "old" else new)["plan"]["ci"][field] = value
                self.assertIsNone(self.baseline(old, new))

    def test_allows_changed_chunk_count_and_matches_shifted_panel(self):
        shifted = deepcopy(self.current)
        shifted["chunks"] = 3
        base = self.baseline(self.prior, shifted)
        self.assertIsNotNone(base)
        panels = s.followup.unchanged_panels(
            base, 3, "diff --git a/kept.py b/kept.py\n+ok\n", {("kept.py", 1): "ok"}
        )
        self.assertEqual([p[0]["chunk"] for p in panels], [1, 2])
        self.assertEqual(
            s.followup.unchanged_panels(
                base,
                3,
                "diff --git a/changed.py b/changed.py\n+no\n",
                {("changed.py", 1): "no"},
            ),
            [],
        )
        for key, value in (
            ("depth", "medium"),
            ("changed_lines", 299),
            ("assertions_removed", 1),
        ):
            new = deepcopy(self.current)
            new["plan"][key] = value
            self.assertIsNone(self.baseline(self.prior, new))

    def test_non_linear_history_or_missing_objects_fail_closed(self):
        with patch.object(
            s.followup, "previous", return_value=self.prior
        ), patch.object(s.r, "git", side_effect=s.r.Failure("not an ancestor")):
            self.assertIsNone(
                s.followup.reusable_baseline(None, self.config, self.current)
            )

    def test_changed_or_previously_flagged_files_cannot_supply_fragments(self):
        self.prior["findings"] = [dict(path="flagged.py", severity="P2")]
        baseline = self.baseline(self.prior, self.current)
        for path in ("changed.py", "flagged.py", "other.py"):
            header = f"diff --git a/{path} b/{path}\n"
            anchors = {(path, 42): "unchanged"}
            panel = s.followup.unchanged_panel(baseline, 1, header, anchors)
            self.assertEqual(bool(panel), path == "other.py")
            self.assertIsNone(
                s.followup.unchanged_panel(baseline, 1, header * 2, anchors)
            )
            self.assertIsNone(s.followup.unchanged_panel(baseline, 1, header, {}))

    def test_missing_chunk_metadata_means_no_reuse(self):
        self.current.pop("chunks")
        self.assertIsNone(self.baseline(self.prior, self.current))

    def test_provider_or_user_opt_out(self):
        self.config["incremental"] = False
        self.assertIsNone(self.baseline(self.prior, self.current))
        self.config.update(incremental=True, providers=["agy:gemini-test"])
        self.assertIsNone(self.baseline(self.prior, self.current))

    def test_changed_coverage_or_neighborhood(self):
        for field, value in (
            ("groups", [{"coverage": {"percent": 0}}]),
            ("version", 2),
            ("status", "partial"),
        ):
            new = deepcopy(self.current)
            new["context"][field] = value
            self.assertIsNone(self.baseline(self.prior, new))
