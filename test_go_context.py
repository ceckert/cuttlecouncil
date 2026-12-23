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

    def test_changed_lines_noncanonical_versions_and_paths_remain_blocked(self):
        for text in [
            self.text.replace(" example.org", sign + "example.org") for sign in "+-"
        ] + [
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
