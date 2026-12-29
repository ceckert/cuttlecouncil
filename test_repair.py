"""Exercise the complete repair handoff on a disposable synthetic repository."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import judgments


class Repair(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / ".local/share/pr-supervisor"
        (self.root / "jobs").mkdir(parents=True)
        self.repo = self.home / "reef"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "tester@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        self.git("commit", "--allow-empty", "-qm", "base")
        base = self.git("rev-parse", "HEAD")
        fixture = self.repo / "value.txt"
        fixture.write_text("wrong")
        self.git("add", "value.txt")
        self.git("commit", "-qm", "review")
        before = self.git("rev-parse", "HEAD")
        command = [
            sys.executable, "-IB", "-c",
            "from pathlib import Path; raise SystemExit(int(Path('value.txt').read_text() != 'right'))",
        ]
        command_sha = hashlib.sha256(json.dumps(command).encode()).hexdigest()
        before_exit = subprocess.run(command, cwd=self.repo).returncode
        self.git("commit", "--allow-empty", "-qm", "empty")
        self.empty = self.git("rev-parse", "HEAD")
        fixture.write_text("right")
        self.git("commit", "-qam", "fix")
        after = self.git("rev-parse", "HEAD")
        after_exit = subprocess.run(command, cwd=self.repo).returncode
        self.assertEqual((before_exit, after_exit), (1, 0))
        self.git("checkout", "-q", "--detach", base)
        self.git("commit", "--allow-empty", "-qm", "unrelated")
        self.unrelated = self.git("rev-parse", "HEAD")
        config = dict(repos=dict(reef=str(self.repo)), slugs=dict(reef="example/reef"),
                      providers=["codex"], reserve=0.10)
        (self.root / "settings.json").write_text(json.dumps(config))
        claim = dict(path="value.txt", line=1, severity="P1", detail="PRIVATE")
        attempt = "a" * 64
        self.key = hashlib.sha256(json.dumps([attempt, 0, claim], sort_keys=True).encode()).hexdigest()
        digest = "e" * 64
        self.cache = self.root / (digest + ".review.json")
        self.cache.write_text(json.dumps(dict(attempt_id=attempt, findings=[claim])))
        run = dict(id=attempt, model="gpt-test", provider="codex", role="correctness",
                   digest=digest, chunk=1, observations=[dict(id=self.key, index=0)])
        job = dict(status="posted", repo="reef", number=7, head=before, passes=[run])
        (self.root / "jobs" / "one.json").write_text(json.dumps(job))
        self.proof = [dict(sha=before, exit=before_exit, command_sha256=command_sha),
                      dict(sha=after, exit=after_exit, command_sha256=command_sha)]

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True).strip()

    def submit(self, proof, key=None, codes=()):
        return subprocess.run(
            [sys.executable, "-IB", str(Path(__file__).with_name("supervisor.py")),
             "feedback", "repair", key or self.key, *codes],
            env=dict(HOME=str(self.home), PATH=os.environ["PATH"]),
            input=json.dumps(proof), text=True, capture_output=True, timeout=15,
        )

    def test_reviewer_feedback_is_private_exact_and_advisory(self):
        import outcomes

        path = self.root / "jobs" / "one.json"
        job = dict(json.loads(path.read_text()), kind="review", updated=1)
        job["passes"][0].update(verified=True, cached=False)
        path.write_text(json.dumps(job))

        def advise(head, reason):
            return subprocess.run(
                [
                    sys.executable,
                    "-IB",
                    str(Path(__file__).with_name("supervisor.py")),
                    "feedback",
                    "review",
                    self.key,
                    head,
                    reason,
                ],
                env=dict(HOME=str(self.home), PATH=os.environ["PATH"]),
                text=True,
                capture_output=True,
                timeout=15,
            )

        for changed in [dict(verified=False), dict(cached=True)]:
            modified = dict(job, passes=[dict(job["passes"][0], **changed)])
            path.write_text(json.dumps(modified))
            self.assertNotEqual(advise(job["head"], "existing_guard").returncode, 0)
        path.write_text(json.dumps(job))
        for head, reason in [("b" * 40, "existing_guard"), (job["head"], "free text")]:
            self.assertNotEqual(advise(head, reason).returncode, 0)
        self.assertEqual(judgments.history(self.root), [])
        for _ in range(2):
            run = advise(job["head"], "existing_guard")
            self.assertEqual(run.returncode, 0, run.stderr)
            data = json.loads(run.stdout)
            self.assertEqual(data["recorded"], "existing_guard")
            self.assertFalse(data["grade"])
        hist = judgments.history(self.root)
        self.assertFalse(judgments.latest(hist))
        listed = judgments.command(self.root, ["list", "reef", "7", job["head"]])
        finding = next(r for r in listed if r["id"] == self.key)
        self.assertEqual(finding["review_reason"], "existing_guard")
        self.assertEqual(finding["label"], "unknown")
        self.assertEqual(len(hist), 1)
        self.assertNotIn("PRIVATE", json.dumps(hist))
        cfg = dict(slugs={"reef": "example/reef"})
        total = outcomes.report(self.root, cfg)["total"]
        self.assertEqual(total["reviewer_existing_guard"], 1)
        self.assertEqual(total["reviewer_feedback"], 1)
        self.assertEqual(total["finding_unknown"], 1)
        self.assertNotIn("verified_fixes", total)
        self.assertEqual(total["reviewer_eligible"], 1)
        self.assertNotEqual(advise(job["head"], "same_cause").returncode, 0)
        judgments.save(self.root, self.key, "confirmed", revision="0")
        self.assertNotEqual(advise(job["head"], "existing_guard").returncode, 0)
        self.assertEqual(
            judgments.latest(judgments.history(self.root))[self.key]["label"],
            "confirmed",
        )

        self.assertEqual(
            outcomes.report(self.root, cfg)["total"]["reviewer_later_graded"], 1
        )

    def test_reason_codes_are_in_skill(self):
        skill = (Path(__file__).parent / "skills/cuttlecouncil/SKILL.md").read_text()
        for reason in judgments.REVIEW_REASONS:
            self.assertIn(f"`{reason}`", skill)
        self.assertIn("feedback review ID BEFORE_SHA REASON", skill)

    def test_agent_signals_follow_verified_repair_once(self):
        import outcomes

        path = self.root / "jobs" / "one.json"
        job = dict(json.loads(path.read_text()), kind="review", updated=1)
        path.write_text(json.dumps(job))
        for codes in (["FREE TEXT"], ["feature", "tests"], ["repaired"]):
            self.assertNotEqual(self.submit(self.proof, codes=codes).returncode, 0)
        self.assertEqual(judgments.history(self.root), [])
        for _ in range(2):
            result = self.submit(self.proof, codes=["tests", "redirected"])
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                json.loads(result.stdout)["signals"], ["redirected", "tests"]
            )
        cfg = dict(slugs={"reef": "example/reef"})
        total = outcomes.report(self.root, cfg)["total"]
        self.assertEqual(len(judgments.history(self.root)), 1)
        for key in (
            "agent_repaired",
            "agent_redirected",
            "agent_tests",
            "verified_fixes",
        ):
            self.assertEqual(total[key], 1)
        self.assertNotIn("agent_accepted", total)
        judgments.save(self.root, self.key, "incorrect", revision="1")
        self.assertNotIn("agent_repaired", outcomes.report(self.root, cfg)["total"])
        self.assertNotIn("PRIVATE", (self.root / "judgments.json").read_text())

    def test_replay_race_and_owner_correction(self):
        import evaluation

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(self.submit, [self.proof] * 2))
        for result in results:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), dict(label="confirmed", revision=1))
        self.assertEqual(len(judgments.history(self.root)), 1)
        changed = [row | dict(command_sha256="d" * 64) for row in self.proof]
        self.assertNotEqual(self.submit(changed).returncode, 0)
        self.assertEqual(len(judgments.history(self.root)), 1)
        self.assertNotIn("PRIVATE", (self.root / "judgments.json").read_text())
        report = evaluation.report(self.root)
        self.assertEqual(report["verified_fixes"], 1)
        self.assertEqual(report["rows"][0]["precision"], 1)
        self.assertIsNone(report["rows"][0]["recall"])
        judgments.save(self.root, self.key, "incorrect", revision="1")
        self.assertNotEqual(self.submit(self.proof).returncode, 0)
        self.assertEqual(evaluation.report(self.root)["verified_fixes"], 0)

    def test_reject_wrong_revision_command_outcome_or_cache(self):
        before, after = self.proof
        for proof in (
            [before | dict(sha="a" * 40), after],
            [before, after | dict(sha="0" * 40)],
            [before, after | dict(sha=self.unrelated)],
            [before, after | dict(sha=self.empty)],
            [before, after | dict(command_sha256="c" * 64)],
            [before | dict(exit=False), after],
            [before | dict(exit=0), after],
            [before | dict(exit=127), after],
            [before, after | dict(exit=1)],
            [before, after | dict(stdout="PRIVATE")],
        ):
            self.assertNotEqual(self.submit(proof).returncode, 0)
        self.assertNotEqual(self.submit(self.proof, "a" * 64).returncode, 0)
        self.cache.write_text("{}")
        self.assertNotEqual(self.submit(self.proof).returncode, 0)
        self.assertEqual(judgments.history(self.root), [])
