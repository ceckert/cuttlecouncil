"""Routing still respects quota when two eligible providers differ in speed."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s


class Latency(unittest.TestCase):
    def test_comparable_recent_calls_break_a_tie_without_overriding_a_hold(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            s.routing, "snapshot", return_value=dict(weight=1)
        ) as quota, patch.object(s.r, "invoke", return_value=[]), patch.object(
            s.routing.time,
            "monotonic",
            side_effect=[
                0,
                90,
                100,
                190,
                200,
                290,
                300,
                325,
                400,
                425,
                500,
                525,
                600,
                625,
                700,
                790,
            ],
        ):
            root = Path(directory)
            config = dict(providers=["codex", "claude:opus"], reserve=0.03)

            def dispatch(i, excluded=()):
                return s.routing.dispatch(
                    config, root, f"patch {i}", directory, s.save, excluded=excluded
                )["provider"]

            for i in range(3):
                dispatch(i, {"claude"})
                dispatch(i + 3, {"codex"})
            self.assertEqual(dispatch(6), "claude:opus")
            quota.side_effect = lambda key, *args: dict(weight=int(key == "codex"))
            self.assertEqual(dispatch(7), "codex")

    def test_only_the_exact_receipt_is_excluded_from_build_evidence(self):
        head = "a" * 40
        gate = dict(
            name="CuttleCouncil receipt",
            app={"id": 15368},
            external_id=f"cuttlecouncil:v1:{head}",
            conclusion=None,
        )
        pages = [
            dict(check_runs=[gate, dict(name="unit", conclusion="success")]),
            dict(
                check_runs=[
                    dict(gate, external_id="unrelated"),
                    dict(gate, app={"id": 99}, conclusion="failure"),
                    dict(gate, name="build"),
                    dict(name="unit", conclusion="failure"),
                ]
            ),
        ]
        with patch.object(s.publish, "api", return_value=pages):
            self.assertEqual(
                s.planner.ci("org/app", head),
                dict(checks=5, pending=2, failed=2, patch_percent=None),
            )
