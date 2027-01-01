"""Offline evidence checks on synthetic fragments and committed siblings."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import context_index as ctx
import outcomes


class Checks(unittest.TestCase):
    def focus(self, lines, others=None):
        parts = [("", lines), ("", others or {})]
        matches = ctx.review_checks(".", "a" * 40, parts, ".")
        return ctx.check_prompt(lines, matches)

    def test_fixture_and_language_facts(self):
        text, tags = self.focus(
            {
                ("a_test.go", 2): "mock.ResourceVersion++",
                ("a_test.go", 4): "t.Cleanup(func() { time.Sleep(time.Second) })",
                ("a.spec.tsx", 9): "<Widget selected />",
            }
        )
        self.assertIn("precondition", text)
        self.assertIn("virtual", text)
        self.assertIn("boolean", text)
        self.assertNotIn("Widget", text)
        self.assertIn("fixture", tags)
        self.assertEqual(self.focus({("a.go", 2): "mock.ResourceVersion++"}), ("", []))

    def test_specific_checks_and_unrelated_controls(self):
        lines = {
            ("a.go", 2): "v, err := strconv.ParseFloat(s, 64)",
            ("a.ts", 4): "return res.json().catch(handle)",
            ("a.spec.ts", 8): "expect(received).toBe(received)",
        }
        _, tags = self.focus(lines)
        self.assertEqual(set(tags), {"self_check", "rounding", "abort"})
        self.assertEqual(
            self.focus(
                {
                    ("a.spec.ts", 10): "expect(received).toBe(expected)",
                    ("b.go", 8): "if err != nil {",
                }
            ),
            ("", []),
        )
        self.assertIn(
            "self_check", self.focus({("test_x.py", 3): "self.assertEqual(v, v)"})[1]
        )

    def test_exception_has_own_route_and_peer_gates(self):
        branch = {("pkg/a.go", 6): "case !errors.Is(err, io.ErrClosedPipe):"}
        text, tags = self.focus(branch)
        self.assertIn("exception", tags)
        self.assertIn("+6", text)
        self.assertNotIn("ErrClosedPipe", text)
        tests = {("pkg/b_test.go", 3): "require.ErrorIs(t, err, io.ErrClosedPipe)"}
        self.assertNotIn("exception", self.focus(branch, tests)[1])
        self.assertIn(
            "exception",
            self.focus(branch, {("other/b_test.go", 3): next(iter(tests.values()))})[1],
        )
        self.assertEqual(
            self.focus({("a.go", 3): "// case !errors.Is(err, io.EOF):"}), ("", [])
        )
        job = dict(
            status="clear",
            complete=True,
            scope=dict(mode="full"),
            head="x",
            plan=dict(code_files=1),
            review_checks=tags,
        )
        pr = dict(state="OPEN", headRefOid="x", isDraft=False)
        peer = dict(current=0, other=0, pending=False)
        self.assertEqual(outcomes.advice(job, pr, peer, "success"), "candidate")
        self.assertEqual(outcomes.advice(job, pr, peer, "pending"), "skip")
        self.assertEqual(
            outcomes.advice(job, pr, dict(peer, other=1), "success"), "prior_review"
        )
        self.assertEqual(
            outcomes.advice(job, pr, dict(peer, pending=True), "success"), "pending"
        )

    def test_committed_release_pair(self):
        with tempfile.TemporaryDirectory() as tmp:

            def git(*args):
                return subprocess.check_output(
                    [
                        "git",
                        "-c",
                        "commit.gpgsign=false",
                        "-c",
                        "user.name=fixture",
                        "-c",
                        "user.email=fixture@example.org",
                        *args,
                    ],
                    cwd=tmp,
                    text=True,
                ).strip()

            git("init", "-q")
            pin = Path(tmp, "current.json")
            pin.write_text(
                json.dumps(
                    dict(sourceSha="a" * 40, appObject="demo.tgz", appSha256="b" * 64),
                    indent=2,
                )
            )
            doc = Path(tmp, "README.md")
            doc.write_text(
                "intro\n" * 90000
                + "## Latest App refresh\n[The overlay](url)\nat `"
                + "c" * 40
                + "`\n| Object | Generation | SHA-256 |\n| --- | --- | --- |\n"
                + "| `demo.tgz` | `1` | `"
                + "d" * 64
                + "` |\n"
            )
            git("add", ".")
            git("commit", "-qm", "pair")
            head = git("rev-parse", "HEAD")
            lines = {
                ("current.json", n): line
                for n, line in enumerate(pin.read_text().splitlines(), 1)
            }
            parts = [("", lines)]
            doc.write_text("uncommitted")
            with patch.object(ctx.r, "scan") as scan:
                coverage = []
                matches = ctx.review_checks(tmp, head, parts, tmp, coverage=coverage)
                self.assertEqual(coverage, ["section"])
                self.assertNotIn("intro", scan.call_args.args[0])
                scan.assert_called()
                text, tags = ctx.check_prompt(lines, matches)
                self.assertEqual(set(tags), {"release_source", "release_asset"})
                self.assertNotIn("demo", text)
                self.assertNotIn("c" * 40, text)
                self.assertEqual(
                    ctx.check_prompt({("current.json", 1): "{"}, matches), ("", [])
                )
                scan.side_effect = ctx.r.SecurityHold("withheld")
                coverage = []
                self.assertFalse(
                    ctx.review_checks(tmp, head, parts, tmp, coverage=coverage)
                )
                self.assertEqual(coverage, ["unavailable"])

    def test_symlink_or_oversize_skips_optional_check(self):
        for mode, size in (("120000", 20), ("100644", 999999)):
            row = f"{mode} blob {'e'*40} {size}\tcurrent.json\0".encode()
            with patch.object(ctx, "git", return_value=row) as read:
                self.assertFalse(
                    self.focus({("current.json", 3): '"sourceSha": "value"'})[1]
                )
                read.assert_called_once()

    def test_release_agreement_and_ambiguity(self):
        doc = "## Latest App refresh\n[The overlay](url)\nat `" + "a" * 40 + "`\n"
        pin = json.dumps(dict(sourceSha="a" * 40))
        for text in (doc, doc + doc, "## History\n" + "c" * 40):
            self.assertFalse(ctx.release_checks(pin, text))
