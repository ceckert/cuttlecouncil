"""Keep patch fragments bounded and comments tied to their original added line."""

from pathlib import Path
import json
import re
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import review as r
import publish
import planner
import context_index

HEADER = "diff --git a/file b/file\n--- a/file\n+++ b/file\n"


class Chunks(unittest.TestCase):
    def test_large_single_hunk_round_trip_and_anchor_isolation(self):
        rows = [f"+row {i} 🦑\u2028line\r\n" for i in range(11500)]
        diff = HEADER + f"@@ -0,0 +1,{len(rows)} @@\n" + "".join(rows)
        self.assertLess(len(diff.encode()), 4 * r.LIMIT)
        parts = r.number_patch(diff)
        self.assertGreater(len(parts), 2)
        recovered = []
        for text, anchors in parts:
            self.assertTrue(text.startswith(HEADER))
            self.assertLessEqual(len(text.encode()), r.LIMIT)
            start = len(recovered) + 1
            self.assertIn(f"@@ -0,0 +{start},{len(anchors)} @@", text)
            self.assertEqual(
                anchors, {("file", i) for i in range(start, start + len(anchors))}
            )
            for line in text.split("\n"):
                if re.match(r"^\+\d+:", line):
                    prefix, body = line.split(":", 1)
                    self.assertEqual(prefix, f"+{len(recovered)+1}")
                    recovered.append("+" + body + "\n")
        self.assertEqual(recovered, rows)
        finding = dict(
            path="file",
            line=1,
            severity="P2",
            detail="Synthetic finding for a different chunk.",
        )
        with self.assertRaises(publish.InvalidLocation):
            publish.validate([finding], parts[1][1])

    def test_complete_hunks_and_file_headers(self):
        hunk = "@@ -5 +5 @@ function\n-old\n+" + "a" * 48 + "\n"
        second = "@@ -70 +70 @@ other\n-old\n+" + "b" * 48 + "\n"
        with patch.object(r, "LIMIT", 160):
            parts = r.number_patch(
                HEADER + hunk + second + HEADER.replace("file", "other") + hunk
            )
        self.assertEqual(
            [a for _, a in parts], [{("file", 5)}, {("file", 70)}, {("other", 5)}]
        )
        self.assertIn("@@ -70 +70 @@ other", parts[1][0])
        self.assertEqual(
            r.number_patch(HEADER + hunk)[0][0],
            HEADER + hunk.replace("+aaa", "+5:aaa") + "\n",
        )

    def test_mixed_edits_and_missing_newline(self):
        diff = (
            HEADER
            + "@@ -20,4 +40,4 @@\n context\n-"
            + "x" * 45
            + "\n-"
            + "y" * 45
            + "\n+"
            + "z" * 45
            + "\n context\n+tail\n\\ No newline at end of file\n"
        )
        with patch.object(r, "LIMIT", 150):
            parts = r.number_patch(diff)
        old, new = 20, 40
        for text, anchors in parts:
            match = r.HUNK.match(text[len(HEADER) :])
            x, removed, y, added = map(int, match.groups())
            self.assertEqual((x, y), (old - (removed == 0), new - (added == 0)))
            old += removed
            new += added
        self.assertEqual((old, new), (24, 44))
        self.assertEqual(
            set.union(*(a for _, a in parts)), {("file", 41), ("file", 43)}
        )
        self.assertIn("+43:tail\n\\ No newline", parts[-1][0])

    def test_paired_large_array_lines_preserve_source_and_one_real_anchor(self):
        def catalog(n):
            data = [{"name": 'punctuation ], "🦑', "data": [i, 3]} for i in range(n)]
            return "const catalog = `" + json.dumps(data, ensure_ascii=False) + "`"

        before, after = catalog(70), catalog(67)
        diff = (
            HEADER
            + f"@@ -9,3 +11,3 @@\n context\n-{before}\n+{after}\n+tail\n-removed\n"
        )
        with patch.object(r, "LIMIT", 650):
            parts = r.number_patch(diff)
        seen_old, seen_new = [], []
        for text, anchors in parts:
            self.assertLessEqual(len(text.encode()), 650)
            for line in text.split("\n"):
                if line.startswith("-") and not line.startswith(("---", "-removed")):
                    seen_old.append(line[1:])
                if line.startswith("+12:"):
                    self.assertIn(("file", 12), anchors)
                    self.assertIn("Partial line", text)
                    seen_new.append(line[4:])
        self.assertGreater(len(seen_new), 1)
        self.assertEqual("".join(seen_old), before)
        self.assertEqual("".join(seen_new), after)
        self.assertEqual(
            set.union(*(a for _, a in parts)), {("file", 12), ("file", 13)}
        )

    def test_giant_or_malformed_item_never_splits_inside_string(self):
        for line in ['["' + ("a," * 250) + '"]', "[1, " + ("x" * 500)]:
            with patch.object(r, "LIMIT", 230), self.assertRaises(r.Failure):
                r.number_patch(HEADER + "@@ -0,0 +1 @@\n+" + line + "\n")

    def test_binary_marker_in_text_still_gets_scanned_and_numbered(self):
        diff = (
            HEADER + "@@ -1,2 +1,2 @@\n"
            " Binary files a/file and b/file differ\n"
            "-Binary files were skipped\n"
            '+raise Error("Binary files cannot be uploaded")\n'
        )
        with patch.object(r, "git", side_effect=[b"file", diff.encode()]), patch.object(
            r, "scan"
        ) as scan:
            [(prompt, lines)] = r.prepare("base", "head", ".")
        scan.assert_called_once()
        self.assertEqual(scan.call_args.args[0], prompt)
        self.assertEqual(
            lines[("file", 2)], 'raise Error("Binary files cannot be uploaded")'
        )

    def test_binary_marker_blocks_mixed_patch_before_review(self):
        diff = (
            HEADER + "@@ -1 +1 @@\n-old\n+new\n"
            "diff --git a/blob b/blob\n"
            "Binary files /dev/null and b/blob differ\n"
        )
        with patch.object(
            r, "git", side_effect=[b"file\0blob", diff.encode()]
        ), patch.object(r, "scan") as scan:
            with self.assertRaisesRegex(r.Failure, "binary patch"):
                r.prepare("base", "head", ".")
            scan.assert_not_called()

    def test_large_patch_full_scan_and_all_anchors(self):
        rows = [f"+row {i} " + "🦑" * 24 + "\n" for i in range(8000)]
        diff = HEADER + f"@@ -0,0 +1,{len(rows)} @@\n" + "".join(rows)
        raw = diff.encode()
        self.assertGreater(len(raw), 768_000)
        self.assertLess(len(raw), 1_000_000)
        with patch.object(r, "git", side_effect=[b"8000\t0\tfile\0", raw]):
            self.assertEqual(planner.read_patch("base", "head")[1], diff)
        with patch.object(r, "git", side_effect=[b"file\0", raw]), patch.object(
            r, "scan"
        ) as scan:
            parts = r.prepare("base", "head", ".")
        self.assertGreater(len(parts), 4)
        self.assertEqual(
            [call.args[0] for call in scan.call_args_list],
            [diff] + [prompt for prompt, _ in parts],
        )
        self.assertTrue(
            all(len(text.encode()) <= r.LIMIT for text, _ in r.number_patch(diff))
        )
        self.assertEqual(
            [
                (line, text)
                for _, lines in parts
                for (path, line), text in lines.items()
            ],
            [(i, row[1:-1]) for i, row in enumerate(rows, 1)],
        )
        self.assertEqual(
            len(context_index.changes(["file"], raw)["file"]["added"]), len(rows)
        )
        with patch.object(r, "git", side_effect=[b"file\0", raw]), patch.object(
            r, "scan", side_effect=[None] * len(parts) + [r.SecurityHold("blocked")]
        ):
            with self.assertRaises(r.SecurityHold):
                r.prepare("base", "head", ".")

    def test_large_patch_limit_counts_fragments_after_numbering(self):
        # Each file is just over half a fragment and cannot share with the next.
        files = [
            HEADER.replace("file", f"file{i}")
            + "@@ -0,0 +1 @@\n+"
            + "x" * 49_000
            + "\n"
            for i in range(13)
        ]
        for count in (12, 13):
            raw = "".join(files[:count]).encode()
            paths = b"\0".join(f"file{i}".encode() for i in range(count))
            with patch.object(r, "git", side_effect=[paths, raw]), patch.object(
                r, "scan"
            ):
                if count == 12:
                    self.assertEqual(len(r.prepare("base", "head", ".")), 12)
                else:
                    with self.assertRaisesRegex(r.Failure, "fragment limit"):
                        r.prepare("base", "head", ".")

    def test_large_retry_has_separate_shared_ceiling(self):
        for reader in (planner.read_patch, r.read_patch):
            with patch.object(r, "git", side_effect=[b"file", b"a" * 3_000_000]):
                self.assertEqual(len(reader("base", "head", large=True)[1]), 3_000_000)
            with patch.object(r, "git", side_effect=[b"file", b"a" * 3_000_001]):
                with self.assertRaisesRegex(r.Failure, "oversized patch"):
                    reader("base", "head", large=True)

    def test_large_retry_checks_every_fragment_before_returning(self):
        for count in (36, 37):
            files = [
                HEADER.replace("file", f"file{i}") + "@@ -0,0 +1 @@\n+" + "x" * 65_000 + "\n"
                for i in range(count)
            ]
            raw = "".join(files).encode()
            paths = b"\0".join(f"file{i}".encode() for i in range(count))
            with patch.object(r, "git", side_effect=[paths, raw]), patch.object(r, "scan") as scan:
                if count == 36:
                    parts = r.prepare("base", "head", ".", large=True)
                    self.assertEqual(len(parts), count)
                    self.assertEqual([c.args[0] for c in scan.call_args_list],
                                     [raw.decode()] + [prompt for prompt, _ in parts])
                    self.assertTrue(all(len(text.encode()) <= r.LIMIT
                                        for text, _ in r.number_patch(raw.decode())))
                else:
                    with self.assertRaisesRegex(r.Failure, "fragment limit"):
                        r.prepare("base", "head", ".", large=True)

    def test_raw_byte_boundary_shared_by_planner_and_review(self):
        for reader in (planner.read_patch, r.read_patch):
            with patch.object(r, "git", side_effect=[b"file", b"a" * 1_000_000]):
                self.assertEqual(len(reader("base", "head")[1]), 1_000_000)
            with patch.object(r, "git", side_effect=[b"file", b"a" * 1_000_001]):
                with self.assertRaisesRegex(r.Failure, "oversized patch"):
                    reader("base", "head")

    def test_rejects_oversized_line_and_total_diff(self):
        with self.assertRaisesRegex(r.Failure, "single diff line"):
            r.number_patch(HEADER + "@@ -1 +1 @@\n-old\n+" + "x" * r.LIMIT + "\n")
        with patch.object(
            r, "git", side_effect=[b"file", b"a" * (r.MAX_PATCH_BYTES + 1)]
        ), patch.object(r, "scan") as scan:
            with self.assertRaisesRegex(r.Failure, "oversized"):
                r.prepare("base", "head", ".")
            scan.assert_not_called()

    def test_scan_original_and_all_prompts_before_returning(self):
        diff = HEADER + "@@ -0,0 +1,4 @@\n" + ("+" + "x" * 45 + "\n") * 4
        with patch.object(r, "LIMIT", 180), patch.object(
            r, "git", side_effect=[b"file", diff.encode()]
        ), patch.object(
            r, "scan", side_effect=[None, None, r.Failure("blocked")]
        ) as scan:
            with self.assertRaisesRegex(r.Failure, "blocked"):
                r.prepare("base", "head", ".")
            self.assertEqual(scan.call_args_list[0].args[0], diff)
            self.assertIn("+1:", scan.call_args_list[1].args[0])
            self.assertIn("+3:", scan.call_args_list[2].args[0])


if __name__ == "__main__":
    unittest.main()
