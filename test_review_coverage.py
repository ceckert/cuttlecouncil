"""Invented predicates and audit reports. No provider or network."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import planner
import review

CALLER = """package client
import "example.org/demo/internal/items"
func cancel() {
    var item *items.Item
    for _, v := range values { use(v) }
    if item.Ready() { return }
}"""
METHOD = """package items
func (x Item) Ready() bool { return x.Valid || x.Count > 0 }"""


def fragment(path, src):
    rows = src.splitlines()
    return (
        f"diff --git a/{path} b/{path}\n+++ b/{path}\n"
        + "".join(f"+{i}:{line}\n" for i, line in enumerate(rows, 1)),
        {(path, i) for i in range(1, len(rows) + 1)},
    )


class ReviewCoverage(unittest.TestCase):
    def prepare(self, caller=CALLER, method=METHOD):
        parts = [
            fragment("client/run.go", caller),
            fragment("internal/items/item.go", method),
        ]
        with patch.object(
            review, "read_patch", return_value=([], b"patch")
        ), patch.object(review, "number_patch", return_value=parts), patch.object(
            review, "scan"
        ) as scan:
            result = review.prepare("a", "b", ".")
            self.assertEqual(
                [c.args[0] for c in scan.call_args_list],
                ["patch", *[p for p, a in result]],
            )
            return result[0]

    def test_visible_but_never_an_anchor(self):
        prompt, anchors = self.prepare()
        self.assertIn("x.Valid || x.Count", prompt)
        self.assertNotIn(("internal/items/item.go", 2), anchors)
        self.assertLessEqual(
            len(prompt.encode()) - len(self.prepare(method="")[0].encode()), 512
        )
        self.assertIn(
            "return x.Valid }",
            self.prepare(method=METHOD.replace(" || x.Count > 0", ""))[0],
        )

    def test_ambiguous_or_unrelated_definitions(self):
        for caller, method in [
            (CALLER.replace("items.Item", "items.Other"), METHOD),
            (CALLER.replace("internal", "vendor"), METHOD),
            (CALLER.replace("var item", "var other"), METHOD),
            (CALLER.replace("if item", "item := other\n    if item"), METHOD),
            (CALLER, METHOD + "\n" + METHOD.splitlines()[1]),
            (CALLER, METHOD.replace("package items", "package another")),
            (CALLER, METHOD.replace("x.Valid", "x.Valid /* unrelated */")),
        ]:
            with self.subTest(caller=caller, method=method):
                self.assertNotIn("x.Count", self.prepare(caller, method)[0])

    def test_multiple_definitions_are_bounded_and_omitted_files_stay_private(self):
        methods = ["Ready", "Open", "Started", "Done", "Valid"]
        body = CALLER.replace(
            "    if item.Ready() { return }",
            "\n".join(f"    if item.{name}() {{ return }}" for name in methods),
        )
        definitions = "package items\n" + "\n".join(
            METHOD.splitlines()[1].replace("Ready", name) for name in methods
        )
        prompt, _ = self.prepare(body, definitions)
        self.assertEqual(prompt.count("func (x Item)"), 3)
        long_methods = definitions.replace("x.Valid", "x." + "V" * 110)
        full, _ = self.prepare(body, long_methods)
        empty, _ = self.prepare(body, "")
        self.assertLessEqual(len(full.encode()) - len(empty.encode()), 512)
        self.assertLess(full.count("func (x Item)"), 3)
        selected = [fragment("client/run.go", body)]
        with patch.object(
            review, "read_patch", return_value=([], definitions.encode())
        ), patch.object(
            review, "number_patch", return_value=selected
        ) as number, patch.object(
            review, "scan"
        ):
            [(prompt, _)] = review.prepare(
                "a", "b", ".", select=lambda paths, raw: b"chosen"
            )
            number.assert_called_once_with("chosen")
            self.assertNotIn("x.Count", prompt)

    def test_role_checks(self):
        self.assertIn("simultaneous", planner.ROLES["correctness"])
        self.assertIn("stale", planner.ROLES["resilience"])
        self.assertIn("retry", planner.ROLES["regression"])
