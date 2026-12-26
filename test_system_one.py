import io
import json
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import system_one as s1


class _FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _atomic_response(
    *,
    blast=1.6,
    domain=1.3,
    test_gap=0.88,
    conc=0.42,
    trivial=0.05,
    model="jev-1.14.0",
):
    return {
        "model": model,
        "answers": {
            "blast_radius": {"score": blast},
            "domain_risk": {"score": domain},
            "test_gap_risk": {"noul": test_gap},
            "concurrency_failure_risk": {"noul": conc},
            "is_trivial_change": {"noul": trivial},
        },
    }


class SystemOneTest(unittest.TestCase):
    def test_build_state_strips_disallowed_fields(self):
        raw = {
            "files": 12,
            "changed_lines": 340,
            "touches_auth_or_crypto": True,
            "repo": "private/repo",
            "paths": ["secret.go"],
            "patch": "+SECRET=123",
            "risks": ["access control"],
        }
        state = s1.build_state(raw)
        self.assertEqual(
            state,
            {
                "files": 12,
                "changed_lines": 340,
                "touches_auth_or_crypto": True,
                "risks": ["access control"],
            },
        )

    def test_classify_round_trip_and_composite_gate(self):
        captured = {}

        def fake_open(req, timeout=10):
            captured["url"] = req.full_url
            captured["auth"] = req.get_header("Authorization")
            captured["body"] = json.loads(req.data.decode("utf-8"))
            captured["timeout"] = timeout
            return _FakeResponse(json.dumps(_atomic_response()).encode("utf-8"))

        calls = {"jev": 0}
        out = s1.classify(
            {"files": 8, "repo": "should-be-stripped"},
            api_key="test-key",
            opener=fake_open,
            calls=calls,
        )
        self.assertEqual(calls["jev"], 1)
        with self.assertRaises(TimeoutError):
            s1.classify({}, api_key="test-key", opener=Mock(side_effect=TimeoutError), calls=calls)
        self.assertEqual(calls["jev"], 2)
        self.assertEqual(captured["url"], s1.ENDPOINT)
        self.assertEqual(captured["auth"], "Bearer test-key")
        self.assertEqual(captured["body"]["model"], "jev-latest")
        self.assertEqual(captured["body"]["state"], {"files": 8})
        self.assertEqual(out["depth"], "high")
        self.assertEqual(out["roles"], ["correctness", "regression"])
        self.assertAlmostEqual(out["concurrency_failure_risk"], 0.42)
        self.assertAlmostEqual(out["risk_score"], 1.45)

    def test_companion_noul_low_vs_uncertain_medium(self):
        low = s1.parse_response(
            _atomic_response(blast=0.1, domain=0.0, test_gap=0.1, conc=0.05, trivial=0.92)
        )
        self.assertEqual(low["depth"], "low")
        self.assertEqual(low["roles"], ["correctness"])

        # Uncertain mid-band must never silently downgrade to low.
        uncertain = s1.parse_response(
            _atomic_response(blast=0.4, domain=0.2, test_gap=0.3, conc=0.2, trivial=0.55)
        )
        self.assertEqual(uncertain["depth"], "medium")

    def test_requires_api_key_and_rejects_malformed_response(self):
        with self.assertRaises(ValueError):
            s1.classify({"files": 1}, api_key="")
        with self.assertRaises(ValueError):
            s1.parse_response({"answers": {"blast_radius": {"score": 5}}})
        with self.assertRaises(ValueError):
            s1.parse_response(_atomic_response(test_gap=1.5))

    def test_custom_thresholds_and_calibration_report(self):
        raw = _atomic_response(blast=0.9, domain=0.8, test_gap=0.65, conc=0.45, trivial=0.1)
        strict = s1.parse_response(
            raw, regression_threshold=0.7, resilience_threshold=0.4
        )
        self.assertEqual(strict["roles"], ["correctness", "resilience"])
        self.assertEqual(strict["depth"], "medium")

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            jobs = root / "jobs"
            jobs.mkdir()
            (jobs / "1.json").write_text(
                json.dumps(
                    {
                        "review_result": "findings",
                        "plan": {
                            "depth": "high",
                            "classifier": {
                                "backend": "jev",
                                "risk_score": 1.6,
                                "needs_regression": 0.8,
                                "needs_resilience": 0.3,
                            },
                        },
                    }
                )
            )
            (jobs / "2.json").write_text(
                json.dumps(
                    {
                        "review_result": "clear",
                        "plan": {
                            "depth": "low",
                            "classifier": {
                                "backend": "jev",
                                "risk_score": 0.2,
                                "needs_regression": 0.1,
                                "needs_resilience": 0.1,
                            },
                        },
                    }
                )
            )
            (jobs / "3.json").write_text(
                json.dumps(
                    {
                        "review_result": "clear",
                        "plan": {
                            "depth": "medium",
                            "classifier": {
                                "backend": "heuristic",
                                "fallback": "jev_error",
                            },
                        },
                    }
                )
            )
            rep = s1.calibration_report(root)
            self.assertEqual(rep["decisions"], 2)
            self.assertEqual(rep["fallbacks"], {"jev_error": 1})
            self.assertAlmostEqual(rep["avg_risk_score"], 0.9)
            self.assertEqual(rep["by_depth"]["high"], {"total": 1, "findings": 1, "clear": 0})
            self.assertEqual(rep["by_depth"]["low"], {"total": 1, "findings": 0, "clear": 1})
            self.assertEqual(rep["needs_regression_gte_threshold"], {"total": 1, "findings": 1})
            self.assertEqual(rep["needs_resilience_gte_threshold"], {"total": 0, "findings": 0})


if __name__ == "__main__":
    unittest.main()
