import json
from pathlib import Path
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, str(Path(__file__).resolve().parent))
import judgments as j


class Judgments(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "jobs").mkdir()
        self.obs = "1" * 64
        self.audit = "2" * 64
        self.job = dict(
            status="posted",
            repo="reef",
            number=1,
            head="a" * 40,
            updated=1,
            passes=[
                dict(
                    id=self.audit,
                    role="correctness",
                    chunk=1,
                    observations=[dict(id=self.obs, severity="P1", detail="PRIVATE")],
                )
            ],
        )
        (self.root / "jobs" / "one.json").write_text(json.dumps(self.job))

    def call(self, *args):
        return j.command(self.root, list(args))

    def test_hints_are_not_grades(self):
        self.call("suggest", self.obs, "confirmed")
        self.call("suggest", self.obs, "confirmed")
        row = self.call()[0]
        self.assertEqual(row["suggestion"], "confirmed")
        self.assertEqual(row["label"], "unknown")
        self.assertFalse(j.latest(j.history(self.root)))
        self.assertEqual(len(self.call("history", self.obs)), 1)
        self.assertNotIn("PRIVATE", json.dumps(self.call()))
        for args in [
            ("grade", self.obs, "confirmed", "0"),
            ("grade", self.obs, "clean", "0", "confirm"),
            ("grade", self.obs, "P1", "0", "confirm"),
            ("grade", "b" * 64, "confirmed", "0", "confirm"),
            ("grade", self.audit, "confirmed", "0", "confirm"),
        ]:
            with self.assertRaises(ValueError):
                self.call(*args)

    def test_racing_grade_and_supersession(self):
        def save(label):
            try:
                return self.call("grade", self.obs, label, "0", "confirm")
            except ValueError:
                return None

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(
                sum(map(bool, pool.map(save, ["confirmed", "incorrect"]))), 1
            )
        self.call("suggest", self.obs, "duplicate")
        self.call("grade", self.obs, "unknown", "1", "confirm")
        grades = j.latest(j.history(self.root))
        self.assertEqual(grades[self.obs]["supersedes"], 1)
        self.assertEqual(grades[self.obs]["label"], "unknown")
        self.assertEqual((self.root / "judgments.json").stat().st_mode & 0o077, 0)

    def test_clean_audit_and_older_records(self):
        job = json.loads(json.dumps(self.job))
        job.update(head="b" * 40, updated=5, status="clear")
        job["passes"][0].update(id="c" * 64, observations=[])
        (self.root / "jobs" / "two.json").write_text(json.dumps(job))
        self.call("grade", "c" * 64, "missed", "0", "confirm")
        self.assertTrue(self.call()[0]["followup"])
        self.assertEqual(self.call()[-1]["label"], "missed")
        job["passes"][0]["cached"] = True
        self.assertFalse(j.inbox([job, dict(status="posted")], []))

    def test_private_inspection_requires_matching_cache(self):
        claim = dict(path="test.go", line=1, severity="P1", detail="PRIVATE")
        key = j.hashlib.sha256(
            json.dumps([self.audit, 0, claim], sort_keys=True).encode()
        ).hexdigest()
        attempt = self.job["passes"][0]
        attempt["digest"] = "a" * 64
        attempt["observations"][0].update(id=key, index=0)
        (self.root / "jobs" / "one.json").write_text(json.dumps(self.job))
        cache = self.root / (attempt["digest"] + ".review.json")
        answer = dict(attempt_id=self.audit, findings=[claim])
        cache.write_text(json.dumps(answer))
        self.assertEqual(self.call("inspect", key), claim)
        claim["line"] = 2
        cache.write_text(json.dumps(answer))
        with self.assertRaises(ValueError):
            self.call("inspect", key)
