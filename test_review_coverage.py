"""Invented predicates and audit reports. No provider or network."""

from itertools import product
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


class ScopedChecks(unittest.TestCase):
    def prompts(self, *sources):
        parts = [fragment(f"code{i}.go", src) for i, src in enumerate(sources)]
        hinted = set()
        with patch.object(
            review, "read_patch", return_value=([], b"patch")
        ), patch.object(review, "number_patch", return_value=parts), patch.object(
            review, "scan"
        ) as scan:
            result = review.prepare("a", "b", ".", hinted=hinted)
        self.assertEqual(hinted, set())
        self.assertEqual(
            [c.args[0] for c in scan.call_args_list],
            [*(["patch"] if len(parts) > 1 else []), *[p for p, _ in result]],
        )
        checks = []
        for (prompt, lines), (patch_text, anchors) in zip(result, parts, strict=True):
            self.assertEqual(set(lines), anchors)
            self.assertTrue(prompt.startswith(review.PROMPT))
            self.assertTrue(prompt.endswith("\n" + patch_text))
            checks.append(prompt[len(review.PROMPT) : -len(patch_text) - 1])
        return checks

    def test_scoped_to_affected_fragments(self):
        state, text, order, plain = self.prompts(
            "restoreLegacySnapshot(old)\nretrySave()",
            r'blocks := strings.Split(body, "\n\n")',
            "// Test concurrent requests with two workers",
            "return subtotal + tax",
        )
        self.assertIn("older", state)
        self.assertIn("retry", state)
        self.assertIn("CRLF", text)
        self.assertIn("overlap", order)
        self.assertNotIn("CRLF", state + order)
        self.assertNotIn("older", text + order)
        self.assertEqual(plain, "")

    def test_fixed_prose_and_size_even_with_many_triggers(self):
        source = "decode(s)\nretry_job()\nreadSnapshot()\n// concurrent tests"
        short, long = self.prompts(source, (source + "\n// injected_phrase\n") * 100)
        self.assertEqual(short, long)
        self.assertNotIn("injected_phrase", long)
        self.assertLessEqual(len(long.encode()), 512)
        self.assertIn("reachable", long)
        self.assertIn("coverage", long)

    def test_weak_signals_require_corroboration(self):
        self.assertEqual(
            self.prompts("fixture", "assert", "split(name, '.')"), [""] * 3
        )
        setup, lines = self.prompts("fixture()\nassert done", r'split("\n")')
        self.assertIn("assertion", setup)
        self.assertIn("CRLF", lines)

    def test_input_contract_and_validation_duty(self):
        for contract in (
            "// Each line contains a nonempty code. LF and CRLF are valid.",
            "// Reject empty codes with a validation error.",
            "// An empty line represents a default code.",
        ):
            with self.subTest(contract=contract):
                [check] = self.prompts(
                    contract + "\n" + r'codes := strings.Split(raw, "\n")'
                )
                self.assertIn("valid inputs", check)
                self.assertIn("normalization", check)
                self.assertIn("unless validation is required", check)
                self.assertNotIn("parallel execution", check)

    def test_match_the_required_phase_of_overlap(self):
        for steps in (
            "a := start()\nb := start()\na.wait()\nb.wait()",
            "a := start()\na.wait()\nb := start()\nb.wait()",
        ):
            for goal in (
                "concurrent pending tasks",
                "parallel execution",
                "pending tasks to overlap",
            ):
                with self.subTest(steps=steps, goal=goal):
                    [check] = self.prompts("// Require " + goal + "\n" + steps)
                    self.assertIn("Pending work can overlap", check)
                    self.assertIn("serial completion", check)
                    self.assertIn("parallel execution only if specified", check)
                    self.assertNotIn("normalization", check)

    def test_mixed_checks_keep_both_contracts_within_budget(self):
        [check] = self.prompts("retry()\nlegacy()\nparse(s)\n// concurrent actions")
        self.assertIn("validation is required", check)
        self.assertIn("serial completion", check)
        self.assertIn("retry", check)
        self.assertIn("older", check)
        self.assertLessEqual(len(check.encode()), 512)

    def test_cleanup_claim_needs_evidence_even_in_an_ordering_test(self):
        for contract in (
            "// Open two leases concurrently.",
            "// Open two leases concurrently. The second acquire may throw Busy.",
            "// Open two leases concurrently. Both operations always succeed.",
        ):
            with self.subTest(contract=contract):
                [check] = self.prompts(
                    contract
                    + "\na := pool.acquire()\nb := pool.acquire()\na.release()\nb.release()"
                )
                self.assertIn("Pending work can overlap", check)
                self.assertIn("Never assume", check)
                self.assertIn("reachable", check)
                self.assertIn("API", check)
                self.assertNotIn("Busy", check)

    def test_acquisition_claims_need_independent_evidence_in_both_prompt_forms(self):
        body = "\na := pool.acquire()\nb := pool.acquire()\na.release()\nb.release()"
        contracts = (
            "// Hold both leases concurrently.",
            "// A single slot pool blocks on the second acquire.",
            "// Acquisition may throw Busy.",
            "// The pool is unbounded and both operations always succeed.",
        )
        for prefix in (
            "",
            "// Concurrent workers retry a legacy snapshot.\n",
            "// Concurrent workers parse rows.\n",
        ):
            with self.subTest(prefix=prefix):
                checks = self.prompts(*(prefix + c + body for c in contracts))
                for check in checks:
                    self.assertIn("block or fail", check)
                    self.assertIn("pool limits", check)
                    self.assertIn("reachable exceptions", check)
                    self.assertIn("code, contract or known API", check)
                    self.assertNotIn("Busy", check)
                    if prefix:
                        self.assertIn("no-throw guarantees", check)
                        self.assertIn("serial completion", check)

    def test_exception_check_is_local_and_not_a_global_filter(self):
        for source in (
            "handle.close()",
            "acquireSlot()",
            "raise Busy()",
            "throw err",
            "finally: cleanup()",
        ):
            with self.subTest(source=source):
                check, nearby, plain = self.prompts(
                    source, "parse(row)", "disclosed = repurchased"
                )
                self.assertIn("exception", check)
                self.assertNotIn("exception", nearby)
                self.assertEqual(plain, "")

    def test_ambiguous_resource_words_alone_do_not_trigger_guidance(self):
        [check] = self.prompts("// Close the release notes after the lease ends.")
        self.assertEqual(check, "")

    def test_exception_check_preserves_all_topics_at_capacity(self):
        [check] = self.prompts(
            "legacy()\nretry()\nparse(payload)\n// concurrent\nres.release()"
        )
        for word in (
            "older",
            "retry",
            "normalization",
            "serial completion",
            "reachable",
            "exception",
            "coverage",
        ):
            self.assertIn(word, check)
        self.assertLessEqual(len(check.encode()), 512)

    def test_exception_rule_survives_every_topic_combination(self):
        topics = ("legacy", "retry", "parse", "concurrent")
        markers = ("older", "retry", "normalization", "serial completion")
        for enabled in product((False, True), repeat=len(topics)):
            with self.subTest(enabled=enabled):
                signals = [word for word, on in zip(topics, enabled) if on]
                [check] = self.prompts(" ".join(signals) + "\nlease.release()")
                for marker, on in zip(markers, enabled):
                    self.assertEqual(marker in check, on)
                for word in (
                    "Never assume",
                    "reachable",
                    "exception",
                    "API",
                    "coverage",
                ):
                    self.assertIn(word, check)
                self.assertLessEqual(len(check.encode()), 512)

    def test_combined_checks_respect_nonthrowing_contracts(self):
        [dense, simple] = self.prompts(
            "// Legacy snapshot retry for concurrent workers.\n"
            "// Drain never throws.\ndrain()\nhandle.close()",
            "handle.close()",
        )
        self.assertIn("no-throw guarantees unless code contradicts", dense)
        self.assertIn("opaque calls such as acquire or release", simple)

    def test_only_added_text_controls_selection(self):
        self.assertEqual(review.scoped_checks({("retry_test.go", 4): "return 3"}), "")
        self.assertEqual(review.scoped_checks({}), "")
        self.assertEqual(self.prompts("let unsplit = savings + contest"), [""])


class ReviewCoverage(unittest.TestCase):
    def prepare(self, caller=CALLER, method=METHOD, *, definition=False, reverse=False):
        parts = [
            fragment("client/run.go", caller),
            fragment("internal/items/item.go", method),
        ]
        if reverse:
            parts.reverse()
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
            return result[int(definition != reverse)]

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

    def test_contract_reaches_definition_without_adding_anchors(self):
        caller = CALLER.replace(
            "func cancel()",
            "// Ready items include valid items even when the count is zero.\nfunc cancel()",
        )
        for definition in [METHOD, METHOD.replace("x.Valid || ", "")]:
            for order in (False, True):
                prompt, anchors = self.prepare(
                    caller, definition, definition=True, reverse=order
                )
                self.assertIn("valid items even when the count is zero", prompt)
                self.assertIn("item.Ready()", prompt)
                self.assertEqual(
                    set(anchors),
                    {("internal/items/item.go", 1), ("internal/items/item.go", 2)},
                )
                self.assertEqual(
                    anchors["internal/items/item.go", 2], definition.splitlines()[1]
                )
                self.assertEqual(prompt.count("diff --git "), 1)
        before = self.prepare(caller, definition=True)[0]
        after = self.prepare(caller.replace("zero", "negative"), definition=True)[0]
        self.assertNotEqual(before, after)

    def test_contract_requires_complete_unambiguous_matching_caller(self):
        caller = CALLER.replace("func cancel()", "// Caller promise\nfunc cancel()")
        for src, definition in [
            (caller.replace("internal", "other"), METHOD),
            (caller.replace("items.Item", "items.Other"), METHOD),
            (caller.replace("if item", "item := other\n    if item"), METHOD),
            (caller.replace("if item", "// if item"), METHOD),
            (caller.replace("promise", "promise\n"), METHOD),
            (caller[:-1], METHOD),
            (caller.replace("promise", "promise" + "界" * 300), METHOD),
            (caller, METHOD + "\n" + METHOD.splitlines()[1]),
        ]:
            with self.subTest(src=src[:100]):
                self.assertNotIn(
                    "Caller promise", self.prepare(src, definition, definition=True)[0]
                )

    def test_contract_does_not_escape_its_fragment(self):
        caller = CALLER.replace("func cancel()", "// Caller promise\nfunc cancel()")

        def parts(source):
            text, anchors = fragment("client/run.go", source)
            return text, review.evidence_lines(text, anchors)

        code, locations = fragment("internal/items/item.go", METHOD)
        methods = (code, review.evidence_lines(code, locations))
        p = parts(caller)
        del p[1]["client/run.go", 6]
        self.assertEqual(review.predicate_context([p, methods])[1], "")
        self.assertEqual(review.predicate_context([methods]), [""])
        many = [parts(caller.replace("cancel", f"caller{i}")) for i in range(8)]
        hint = review.predicate_context([*many, methods])[-1]
        self.assertIn("caller0", hint)
        self.assertLessEqual(len(hint.encode()), 512)
        self.assertNotIn("caller7", hint)

    def test_guard_only_changes_definition_input_for_documented_call(self):
        def context(path, source):
            text, anchors = fragment(path, source)
            return (text, review.evidence_lines(text, anchors))

        promise = "// An item with a count is ready.\n// A valid item with no count is also ready."
        source = CALLER.replace("func cancel()", promise + "\nfunc cancel()")
        # The middle fragment gets both a helper and a caller. Never truncate
        # a caller or push the total over the budget to fit a second direction.
        middle = context(
            "internal/items/item.go",
            METHOD.replace(
                "package items",
                'package items\nimport "example.org/demo/internal/bags"',
            )
            + "\nfunc store() {\n    var bag *bags.Bag\n    if bag.Full() { return }\n}",
        )
        third = context(
            "internal/bags/bag.go",
            "package bags\nfunc (b Bag) Full() bool { return b.Count > 9 }",
        )
        for extra in ["", "X" * 140]:
            first = context(
                "client/run.go", source.replace("An item", extra + "An item")
            )
            hints = review.predicate_context([first, middle, third])
            self.assertLessEqual(len(hints[1].encode()), 512)
            self.assertIn("b.Count", hints[1])
            self.assertEqual("no count" in hints[1], not extra)
            self.assertIn("x.Valid", hints[0])
            self.assertNotIn("item.Ready()", hints[2])

    def test_scanner_can_veto_context_before_dispatch(self):
        src = CALLER.replace("func cancel()", "// A special contract\nfunc cancel()")
        parts = [
            fragment("client/run.go", src),
            fragment("internal/items/item.go", METHOD),
        ]

        def scan(text, *args, **kwargs):
            if (
                "special contract" in text
                and "x.Valid" in text
                and "diff --git a/internal/items/" in text
            ):
                raise review.SecurityHold("blocked")

        with patch.object(
            review, "read_patch", return_value=([], b"patch")
        ), patch.object(review, "number_patch", return_value=parts), patch.object(
            review, "scan", side_effect=scan
        ), self.assertRaises(
            review.SecurityHold
        ):
            review.prepare("a", "b", ".")

    def test_added_assertions_reach_only_the_matching_function(self):
        src = """package inventory
func TestPolicy(t *testing.T) {
    if !InStock(item) {
        t.Fatalf("available item rejected %v", item)
    }
}"""
        fn = """func InStock(item Item) bool {
    return item.Count > 0
}"""

        def hints(source=src, definition=fn, location="shop/check.go"):
            parts = [
                fragment("shop/rules_test.go", source),
                fragment(location, definition),
            ]
            return review.predicate_context(
                [(p, review.evidence_lines(p, anchors)) for p, anchors in parts]
            )

        self.assertIn("available item rejected", hints()[1])
        self.assertNotIn("func TestPolicy", hints()[1])
        for parts in [
            hints(location="else/check.go"),
            hints(location="shop/check_test.go"),
            hints(source=src.replace("inventory", "inventory_test")),
            hints(source=src.replace("!InStock", "!pkg.InStock")),
            hints(source=src.replace("if !", "InStock := other\n    if !")),
            hints(source=src.replace("t.Fatalf", "t.Logf")),
            hints(source=src.replace("    }", "")),
            hints(definition=fn + "\n" + fn),
            hints(definition="package other\n" + fn),
        ]:
            self.assertEqual(parts, ["", ""])

    def test_only_delivered_hinted_fragments_reach_the_automatic_draw(self):
        import audits
        import supervisor as s
        import tempfile

        plan = dict(
            ci={}, depth="low", seats=[dict(preferred=None, role="correctness")]
        )
        config = dict(repos={"toy": "."}, slugs={"toy": "org/toy"}, providers=["codex"])
        job = dict(repo="toy", number=7, head="a" * 40, base="b" * 40)
        parts = [
            fragment("client/run.go", CALLER),
            fragment("internal/items/item.go", METHOD),
            fragment("other.go", "// " + review._CALLER_HEADER),
        ]

        def answer(*args, trace, **kwargs):
            trace.update(cached=False, digest="d" * 64)
            return dict(
                provider="codex",
                findings=[],
                evidence_checked=True,
                attempt_id=str(dispatch.call_count) * 64,
            )

        with tempfile.TemporaryDirectory() as tmp, patch.object(
            s, "ROOT", Path(tmp)
        ), patch.object(s, "inspect_pr", return_value=("base", plan)), patch.object(
            review, "plan", return_value=[]
        ), patch.object(
            review, "read_patch", return_value=([], b"patch")
        ), patch.object(
            review, "number_patch", return_value=parts
        ), patch.object(
            review, "scan"
        ), patch.object(
            s.planner, "instruction", return_value=""
        ), patch.object(
            s.routing, "dispatch", side_effect=answer
        ) as dispatch:
            (s.ROOT / "jobs").mkdir()
            audits.command(s.ROOT, ["cross-chunk", "12"])
            job["status"] = s.handle_pr("toy", job, config)
            self.assertEqual(dispatch.call_count, 3)
            self.assertEqual(job["hint_contexts"], {"1": job["passes"][0]["context"]})
            s.save(s.ROOT / "jobs" / "fixture.json", job)
            with patch.object(s, "discover", return_value=({}, {})), patch.object(
                s, "reconcile_stale_jobs"
            ), patch.object(s, "ready", return_value=[]):
                # Holdout families are intentionally unavailable to specialist draws.
                with patch("families.lane", return_value="discovery"):
                    s.tick(config)
            self.assertEqual(
                [row["chunk"] for row in audits.command(s.ROOT, ["queue"])], [1]
            )
