import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import supervisor as s


class RecheckProviderQuotaTest(unittest.TestCase):
    def test_clears_matching_holds_and_preserves_history(self):
        state = {
            "claude:opus": {
                "until": 9999999999,
                "reason": "Claude reserve reached",
                "limit": {"remaining": 0.03, "reset": 9999999999},
                "last_quota": {"remaining": 0.04, "time": 1},
                "score": 1.2,
                "last_success": 123,
                "blocked_reviews": {"abc": 456},
            },
            "codex": {
                "until": 9999999999,
                "reason": "quota exhausted",
                "score": 0.5,
            },
        }
        cleared = s.clear_provider_holds(state, "claude")
        self.assertEqual(cleared, ["claude:opus"])
        claude = state["claude:opus"]
        for key in ("until", "reason", "limit", "last_quota"):
            self.assertNotIn(key, claude)
        self.assertEqual(claude["score"], 1.2)
        self.assertEqual(claude["last_success"], 123)
        self.assertEqual(claude["blocked_reviews"], {"abc": 456})
        # Untargeted provider stays untouched.
        self.assertIn("until", state["codex"])

        # target=None clears all remaining holds.
        self.assertEqual(s.clear_provider_holds(state), ["codex"])
        self.assertNotIn("until", state["codex"])


if __name__ == "__main__":
    unittest.main()
