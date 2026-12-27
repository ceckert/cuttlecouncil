"""Isolated Git patch and Go module cache fixtures. No Go tool or network."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import review as r


class GoContext(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        home = patch.object(Path, "home", return_value=self.root)
        home.start()
        self.addCleanup(home.stop)
        self.cache = (
            self.root / "go/pkg/mod/cache/download/example.org/api/@v/v1.2.3.ziphash"
        )
        self.cache.parent.mkdir(parents=True)
        self.checksum = "h1:" + "a" * 43 + "="
        self.cache.write_text(self.checksum)
        self.text = (
            "diff --git a/lib/go.sum b/lib/go.sum\n"
            "index aaaaaaa..bbbbbbb 100644\n"
            "--- a/lib/go.sum\n+++ b/lib/go.sum\n@@ -1,2 +1,2 @@\n"
            " example.org/api v1.2.3 " + self.checksum + "\n-before\n+after\n"
        )
        self.hit = dict(RuleID="generic-api-key", StartLine=6, EndLine=6)
        self.report = (42, json.dumps([self.hit]).encode())

    def scan(self, text=None, reports=None):
        with patch.object(
            r, "run", side_effect=reports or [self.report, (0, b"")]
        ) as run:
            masked = r.scan_go_context(
                (text or self.text).encode(), ["lib/go.sum"], self.root
            )
        self.assertEqual(run.call_args.kwargs["data"], masked)
        return masked.decode()

    def test_only_checksum_replaced_and_all_anchors_preserved(self):
        masked = self.scan()
        self.assertEqual(
            masked, self.text.replace(self.checksum, "[verified Go checksum withheld]")
        )
        self.assertEqual(r.number_patch(masked)[0][1], r.number_patch(self.text)[0][1])

    def paired(self):
        other = "h1:" + "b" * 43 + "="
        self.cache.with_name("v1.2.4.ziphash").write_text(other)
        text = self.text.replace("+after", "+example.org/api v1.2.4 " + other)
        added = dict(self.hit, StartLine=8, EndLine=8)
        return text, other, added

    def test_verified_addition_and_context_scanned_before_followup(self):
        text, other, added = self.paired()
        report = (42, json.dumps([added, self.hit]).encode())
        extra = self.text.replace("lib/go.sum", "lib/a.txt").replace(self.checksum, "ok")
        with patch.object(r, "git", side_effect=[
            b"lib/go.sum\0lib/a.txt\0", (text + extra).encode()
        ]), patch.object(r, "run", side_effect=[report] + [(0, b"")] * 3) as scanner:
            parts = r.prepare("base", "head", self.root, select=lambda _, raw: raw[:-len(extra)])
        prompt, lines = parts[0]
        self.assertEqual(scanner.call_count, 4)
        for call in scanner.call_args_list[1:]:
            for value in (self.checksum, other):
                self.assertNotIn(value.encode(), call.kwargs["data"])
        self.assertIn("example.org/api v1.2.4", prompt)
        self.assertIn("Do not cite go.sum rows", prompt)
        self.assertNotIn(("lib/go.sum", 2), lines)
        self.assertNotIn("lib/a.txt", prompt)

    def test_unverified_checksum_blocks_before_subset_selection(self):
        text, other, added = self.paired()
        extra = self.text.replace("lib/go.sum", "lib/a.txt").replace(self.checksum, "ok")
        raw = (text.replace(other, other.replace("b", "x")) + extra).encode()
        report = (42, json.dumps([self.hit, added]).encode())
        with patch.object(r, "git", side_effect=[
            b"lib/go.sum\0lib/a.txt\0", raw
        ]), patch.object(r, "run", return_value=report):
            with self.assertRaises(r.SecurityHold):
                r.prepare("base", "head", self.root, select=lambda *_: self.fail("selected"))

    def test_multiple_hits_require_independent_proof(self):
        text, other, added = self.paired()
        for bad, hits in [
            (text.replace(other, other.replace("b", "x")), [self.hit, added]),
            (text, [self.hit, dict(added, RuleID="other")]),
            (text, [self.hit, dict(added, EndLine=9)]),
            (text, [self.hit, dict(added, StartLine=0, EndLine=0)]),
            (text, [self.hit, None]),
            (text, [self.hit, dict(added, EndLine=None)]),
            (text, [self.hit, dict(added, StartLine=True, EndLine=True)]),
            (text.replace("-before", "-" + other), [self.hit, added]),
        ]:
            with self.subTest(hits=hits), self.assertRaises(r.SecurityHold):
                self.scan(bad, [(42, json.dumps(hits).encode()), (0, b"")])

    def new_file(self):
        return (
            "diff --git a/lib/go.sum b/lib/go.sum\n"
            "new file mode 100644\nindex 0000000..bbbbbbb\n"
            "--- /dev/null\n+++ b/lib/go.sum\n@@ -0,0 +1,2 @@\n"
            "+example.org/api v1.2.3 " + self.checksum + "\n"
            "+example.org/API v1.2.3 " + self.checksum + "\n"
        )

    def test_new_file_requires_exact_escaped_cache_for_each_module(self):
        report = (42, json.dumps([
            dict(self.hit, StartLine=i, EndLine=i) for i in (7, 8)
        ]).encode())
        with self.assertRaises(r.SecurityHold):
            self.scan(self.new_file(), [report])
        mixed = self.cache.parents[2] / "!a!p!i/@v/v1.2.3.ziphash"
        mixed.parent.mkdir(parents=True)
        mixed.write_text(self.checksum)
        masked = self.scan(self.new_file(), [report, (0, b"")])
        self.assertNotIn(self.checksum, masked)
        self.assertIn("+example.org/API v1.2.3 ", masked)
        self.assertEqual(r.evidence_lines(*r.number_patch(masked)[0]), {})
        for before, after in [
            ("100644", "120000"),
            ("0000000", "aaa0000"),
            ("--- /dev/null", "--- a/lib/go.sum"),
            ("+++ b/lib/go.sum", "+++ b/other/go.sum"),
            ("-0,0", "-1,1"),
            ("+1,2", "+1,1"),
            ("+example.org/API", "-example.org/API"),
            ("+example.org/API", " example.org/API"),
            ("example.org/API", "example.org/!a!p!i"),
        ]:
            with self.subTest(after=after), self.assertRaises(r.SecurityHold):
                self.scan(self.new_file().replace(before, after), [report])

    def test_single_added_checksum_preserves_following_anchor(self):
        added = dict(self.hit, StartLine=8, EndLine=8)
        text = self.text.replace(" example.org/api v1.2.3 " + self.checksum, " before")
        text = text.replace("+1,2 @@", "+1,3 @@").replace(
            "+after", "+example.org/api v1.2.3 " + self.checksum + "\n+after"
        )
        masked = self.scan(text, [(42, json.dumps([added]).encode()), (0, b"")])
        self.assertNotIn(self.checksum, masked)
        self.assertEqual(
            r.evidence_lines(*r.number_patch(masked)[0]), {("lib/go.sum", 3): "after"}
        )

    def test_bounded_report_and_final_scan_fail_closed(self):
        hits = [dict(self.hit, StartLine=i, EndLine=i) for i in range(1, 34)]
        self.assertEqual(r.go_checksum_rows(hits, 33), set())
        self.assertEqual(r.go_checksum_rows(hits[:-1], 32), set(range(32)))
        text, _, added = self.paired()
        report = (42, json.dumps([self.hit, added]).encode())
        with patch.object(r, "git", side_effect=[
            b"lib/go.sum\0", text.encode()
        ]), patch.object(r, "run", side_effect=[report, (0, b""), self.report]):
            with self.assertRaises(r.SecurityHold):
                r.prepare("base", "head", self.root)

    def test_deleted_lines_noncanonical_versions_and_paths_remain_blocked(self):
        for text in [
            self.text.replace(" example.org", "-example.org"),
            self.text.replace("v1.2.3", "v1.2.3/go.mod"),
            self.text.replace("api", "../api"),
            self.text.replace("lib/go.sum", "other/go.sum"),
            self.text.replace("b/lib/go.sum", "b/tmp"),
            self.text.replace("100644", "120000"),
            self.text.replace("a=", "b="),
        ]:
            with self.subTest(text=text), self.assertRaises(r.SecurityHold):
                self.scan(text)

    def test_missing_or_linked_cache_fails_closed(self):
        target = self.cache.rename(self.root / "elsewhere")
        with self.assertRaises(r.SecurityHold):
            self.scan()
        self.cache.symlink_to(target)
        with self.assertRaises(r.SecurityHold):
            self.scan()

    def test_any_other_hit_or_rescan_failure_blocks(self):
        for reports in [
            [(42, json.dumps([self.hit] * 2).encode())],
            [(42, json.dumps([self.hit | dict(RuleID="other")]).encode())],
            [(42, json.dumps([self.hit | dict(EndLine=7)]).encode())],
            [self.report, self.report],
            [self.report, (1, b"")],
            [(42, b"invalid")],
        ]:
            with self.subTest(reports=reports), self.assertRaises(r.SecurityHold):
                self.scan(reports=reports)
