"""Check structured evidence without a live subscription or network."""

import contextlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s


class Evidence(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(s, "ROOT", self.root))
        stack.enter_context(
            patch.object(
                s.routing, "snapshot", return_value=dict(weight=1, reason="ready")
            )
        )
        self.invoke = stack.enter_context(patch.object(s.r, "invoke"))
        self.config = dict(
            providers=s.DEFAULTS,
            reserve=0.03,
            repos={"toy": "."},
            slugs={"toy": "org/toy"},
            post_findings=True,
            receipts=True,
        )
        self.quote = "raise ValueError(value)"
        self.finding = dict(
            path="a.py",
            line=1,
            severity="P2",
            detail="The empty case triggers an exception.",
            evidence=self.quote,
        )
        self.lines = {("a.py", 1): "    " + self.quote, ("b.py", 1): "return 0"}

    def dispatch(self):
        return s.routing.dispatch(
            self.config, self.root, "prompt", self.root, s.save, anchors=self.lines
        )

    def test_evidence_removed_from_cache_response_and_logs(self):
        self.invoke.return_value = [self.finding]
        first = self.dispatch()
        self.assertTrue(first["evidence_checked"])
        self.assertNotIn("evidence", first["findings"][0])
        self.assertEqual(first, self.dispatch())
        self.invoke.assert_called_once()
        for path in self.root.iterdir():
            self.assertNotIn(self.quote, path.read_text())

    def test_missing_cache_proof_forces_validation(self):
        self.invoke.return_value = []
        self.dispatch()
        cache = next(self.root.glob("*.review.json"))
        data = s.load(cache)
        data.pop("evidence_checked")
        s.save(cache, data)
        self.dispatch()
        self.assertEqual(self.invoke.call_count, 2)

    def test_bad_quote_cannot_become_clean_via_fallback(self):
        self.invoke.side_effect = [
            [self.finding | dict(evidence="made-up evidence")],
            [],
        ]
        path = self.root / "job.json"
        s.record(path, dict(repo="toy", number=1, base="b", head="a"), "queued")
        plan = dict(ci={}, depth="low", seats=[dict(preferred=None)])
        with patch.object(s, "inspect_pr", return_value=("base", plan)), patch.object(
            s.r, "plan", return_value=[]
        ), patch.object(
            s.r, "prepare", return_value=[("patch", self.lines)]
        ), patch.object(
            s.planner, "instruction", return_value=""
        ), patch.object(
            s.publish, "post"
        ) as post:
            s.execute(path, self.config)
        self.assertEqual(s.load(path)["status"], "incomplete")
        self.invoke.assert_called_once()
        post.assert_not_called()
        self.assertFalse(s.routing._running)
        self.assertFalse(list(self.root.glob("*.review.json")))
        for file in self.root.iterdir():
            self.assertNotIn("made-up evidence", file.read_text())

    def test_exact_line_even_for_duplicate_claims(self):
        for changes in (
            dict(path="b.py"),
            dict(line=True),
            dict(evidence=None),
            dict(evidence="raise"),
            dict(evidence="raise  ValueError(value)"),
            dict(evidence=" "),
        ):
            with self.subTest(changes=changes), self.assertRaises(
                s.publish.UnverifiedEvidence
            ):
                s.publish.verify_evidence(
                    [self.finding, self.finding | changes], self.lines
                )
        s.publish.verify_evidence(
            [self.finding | dict(evidence="x")], {("a.py", 1): "  x "}
        )

    def test_only_visible_slice_is_evidence(self):
        patch = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@ Partial line\n-old\n+1:another_value()\n"
        lines = s.r.evidence_lines(patch, {("a.py", 1)})
        with self.assertRaises(s.publish.UnverifiedEvidence):
            s.publish.verify_evidence([self.finding], lines)
        s.publish.verify_evidence(
            [self.finding | dict(evidence="another_value()")], lines
        )
        with self.assertRaises(s.r.Failure):
            s.r.evidence_lines(patch, set())

    def test_prepare_indexes_each_file_and_schema_requires_quote(self):
        raw = b"diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -0,0 +1 @@\n+    raise ValueError(value)\n"
        raw += raw.replace(b"a.py", b"b.py").replace(
            b"    raise ValueError(value)", b"return 0"
        )
        with patch.object(s.r, "git", side_effect=[b"a.py\0b.py\0", raw]), patch.object(
            s.r, "scan"
        ):
            [(prompt, lines)] = s.r.prepare("base", "head", ".")
        self.assertEqual(lines, self.lines)
        self.assertIn("evidence", prompt)
        schema = json.loads(s.r.REVIEW_SCHEMA)
        self.assertIn("evidence", schema["properties"]["findings"]["items"]["required"])
