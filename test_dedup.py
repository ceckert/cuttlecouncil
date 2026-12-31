"""Cross-fragment consolidation using invented Go code and offline reviewers."""

from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audits
import judgments
import supervisor as s
from test_review_coverage import fragment

CALLER = """package board
import "example.org/toy/internal/tasks"

// Show completed or handed off tasks.
func Show(list map[int]*tasks.Task) bool {
    var t *tasks.Task
    t = list[1]
    if t == nil {
        return false
    }
    return t.Done()
}"""

HELPER = """package tasks

type Task struct {
    Completed bool
    HandedOff bool
    Archived bool
}

func (t Task) Done() bool { return t.Completed }"""


class Consolidation(unittest.TestCase):
    def setUp(self):
        self.caller = dict(
            path="board/list.go",
            line=11,
            severity="P2",
            detail="Show should return true for handed off tasks. Instead it returns false if Completed is unset.",
        )
        self.helper = dict(
            path="internal/tasks/task.go",
            line=9,
            severity="P2",
            detail="Done ignores HandedOff and returns false even after the task has been handed off.",
        )

    def review(self, caller=CALLER, helper=HELPER, reverse=False, extra=None):
        parts = [
            fragment(self.caller["path"], caller),
            fragment(self.helper["path"], helper),
        ]
        claims = [self.caller, self.helper]
        if extra:
            parts.append(fragment(extra["path"], caller))
            claims.append(extra)
        if reverse:
            parts.reverse()
            claims.reverse()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "jobs").mkdir()
        plan = dict(
            ci={}, depth="medium", seats=[dict(preferred=None, role="correctness")]
        )
        config = dict(repos={"toy": "."}, slugs={"toy": "org/toy"}, providers=["codex"])
        job = dict(repo="toy", number=1, head="a" * 40, base="b" * 40)

        def answer(*args, trace, anchors, **kwargs):
            n = dispatch.call_count
            claim = claims[n - 1]
            self.assertIn((claim["path"], claim["line"]), anchors)
            trace.update(cached=False, digest=str(n) * 64)
            result = dict(
                provider="codex",
                findings=[claim],
                evidence_checked=True,
                attempt_id=str(n) * 64,
            )
            s.save(root / (trace["digest"] + ".review.json"), result)
            return result

        with patch.object(s, "ROOT", root), patch.object(
            s, "inspect_pr", return_value=("base", plan)
        ), patch.object(s.r, "plan", return_value=[]), patch.object(
            s.r, "read_patch", return_value=([], b"patch")
        ), patch.object(
            s.r, "number_patch", return_value=parts
        ), patch.object(
            s.r, "scan"
        ), patch.object(
            s.planner, "instruction", return_value=""
        ), patch.object(
            s.routing, "dispatch", side_effect=answer
        ) as dispatch:
            job["status"] = s.handle_pr("toy", job, config)
            self.assertEqual(len(parts), dispatch.call_count)
        s.save(root / "jobs" / "test.json", job)
        return root, job

    def test_structured_claims_preserve_preconditions_and_ignore_fix_wording(self):
        text = "When input is CRLF. Expected a single row. Instead splits twice. Impact lost row. Fix normalize."
        rows = [
            (dict(self.helper, detail=detail), dict(id=str(i), evidence="line"), True)
            for i, detail in enumerate(
                (text, text.replace("normalize", "trim"), text.replace("CRLF", "LF"))
            )
        ]
        report, defects = s.publish.defect_report(rows, {})
        self.assertEqual(len(report), 2)
        self.assertEqual(defects[0]["observations"], ["0", "1"])
        self.assertEqual(defects[0]["trigger"], "input is CRLF")
        self.assertEqual(defects[1]["consequence"], "lost row")
        self.assertNotEqual(defects[0]["id"], defects[1]["id"])

    def test_no_ambiguous_cross_chunk_suppression(self):
        anchor = (self.helper["path"], self.helper["line"])
        site = (self.caller["path"], self.caller["line"])
        rows = [
            (claim, dict(id=str(i), evidence="line"), True)
            for i, claim in enumerate(
                (
                    self.helper,
                    self.caller,
                    dict(self.helper, detail="Separate cancellation defect."),
                )
            )
        ]
        report, defects = s.publish.defect_report(
            rows, {site: (anchor, ["HandedOff"], "Task")}
        )
        self.assertEqual(len(report), 3)
        self.assertTrue(all(x["reason"] == "distinct" for x in defects))

    def test_one_report_both_original_observations(self):
        for reverse in (True, False):
            before = deepcopy([self.caller, self.helper])
            root, job = self.review(reverse=reverse)
            self.assertEqual(job["findings"], [dict(self.helper, related=self.caller)])
            self.assertEqual([self.caller, self.helper], before)
            report = audits.command(root, ["cross-chunk", "12"])
            self.assertEqual(report["population"], dict(finding=2, audit=2))
            keys = [p["observations"][0]["id"] for p in job["passes"]]
            self.assertCountEqual([judgments.inspect(root, k) for k in keys], before)
            self.assertCountEqual(job["defects"][0]["observations"], keys)
            self.assertEqual(len(job["defects"][0]["locations"]), 2)

    def test_caller_describes_the_effect_of_the_missing_flag(self):
        for text in (
            "A handed-off task is incorrectly left out of the work queue.",
            "The caller incorrectly skips handed-off tasks.",
            "This check mistakenly filters out the HandedOff task.",
            "HandedOff tasks are wrongly skipped.",
            "The handed_off task gets unexpectedly filtered out of the list.",
            "Handed-off tasks are mistakenly hidden from the board.",
            "A handed off task is erroneously excluded from the results.",
            "Handed-off tasks incorrectly disappear from the view.",
            "Handed-off tasks are incorrectly marked as ineligible.",
        ):
            with self.subTest(text=text):
                self.caller["detail"] = text
                self.assertEqual(
                    self.review(reverse=True)[1]["findings"],
                    [dict(self.helper, related=self.caller)],
                )

    def test_structured_omitted_input_with_no_explicit_return_value(self):
        self.caller.update(
            severity="P1",
            detail=(
                "When Show runs with completed set to false and handedOff set to true. "
                "Expected Show to return true. Instead Done only checks Completed and ignores t.HandedOff. "
                "Impact handed-off tasks are silently excluded from the list. Fix include HandedOff."
            ),
        )
        self.helper["detail"] = (
            "When a task has Completed false and HandedOff true. "
            "Expected Done to return true for delegated work. "
            "Instead it only evaluates Completed and ignores HandedOff. "
            "Impact handed-off tasks are omitted. Fix update the predicate."
        )
        for reverse in (False, True):
            job = self.review(reverse=reverse)[1]
            self.assertEqual(job["findings"], [dict(self.caller, related=self.helper)])
            self.assertEqual(len(job["defects"][0]["observations"]), 2)
        original = self.caller["detail"]
        for phrase, replacement in (
            ("handedOff set to true", "handedOff set to false"),
            ("handedOff set to true", "handedOff != true"),
            ("handedOff set to true", "notHandedOff set to true"),
            ("handedOff set to true", "handedOff set to true and Archived true"),
            ("completed set to false", "completed set to true"),
            ("completed set to false", "published set to false"),
            ("completed set to false", "notCompleted set to false"),
            ("return true", "return false"),
            ("return true", "never return true"),
            ("ignores t.HandedOff", "checks t.HandedOff"),
            ("ignores t.HandedOff", "never ignores t.HandedOff"),
            ("ignores t.HandedOff", "returns true and ignores t.HandedOff"),
            ("silently excluded", "not excluded"),
            ("excluded", "included"),
        ):
            with self.subTest(replacement=replacement):
                self.caller["detail"] = original.replace(phrase, replacement)
                self.assertEqual(len(self.review()[1]["findings"]), 2)

    def test_no_guess_from_ambiguous_effects(self):
        for text in (
            "A handed-off task is not incorrectly left out of the work queue.",
            "A handed-off task is correctly left out of the queue.",
            "A handed-off task should be excluded from the queue.",
            "A handed-off task might be incorrectly skipped.",
            "A handed-off task is incorrectly included in the queue.",
            "An archived task is incorrectly excluded from the queue.",
            "Handed-off notifications are wrongly skipped.",
            "A task without HandedOff is wrongly skipped.",
            "Handed-off tasks are wrongly skipped when Archived is true.",
            "Handed-off tasks are incorrectly hidden from the archived list.",
            "The caller wrongly skips a handed-off task only after retry.",
            "This call wrongly skips an archived task.",
            "Handed-off tasks are wrongly skipped. Done returns true.",
            "Handed-off tasks are wrongly skipped during export.",
            "Are handed-off tasks incorrectly skipped?",
            "!HandedOff tasks are wrongly skipped.",
            "Handed-off tasks are incorrectly excluded from the audit logs.",
        ):
            with self.subTest(text=text):
                self.caller["detail"] = text
                self.assertEqual(len(self.review()[1]["findings"]), 2)

    def test_omission_still_requires_a_false_result_on_the_helper(self):
        self.caller["detail"] = "A handed-off task is incorrectly omitted."
        for text in (
            "A handed-off task is incorrectly omitted.",
            "Done returns true for a handed-off task.",
            "Done returns false when the task is archived.",
            "Done should return false for HandedOff tasks.",
            "Done never yields false for HandedOff tasks.",
            "Done doesn't return false for HandedOff tasks.",
        ):
            with self.subTest(text=text):
                self.helper["detail"] = text
                self.assertEqual(len(self.review()[1]["findings"]), 2)

    def test_expected_result_after_contrast_is_not_an_actual_result(self):
        self.caller["detail"] = (
            "For handed-off tasks Done evaluates to false, so Show hides the task "
            "instead of returning true as documented."
        )
        self.assertEqual(
            self.review()[1]["findings"], [dict(self.helper, related=self.caller)]
        )
        for text in (
            "For handed-off tasks Done returns true instead of returning false.",
            "For handed-off tasks Done never returns false instead of returning true.",
            "For handed-off tasks Done returns false instead of returning true, but Show returns true.",
            "Show hides handed-off tasks instead of returning true.",
            "Show returns false for archived tasks instead of returning true.",
        ):
            with self.subTest(text=text):
                self.caller["detail"] = text
                self.assertEqual(len(self.review()[1]["findings"]), 2)

    def test_keep_more_severe_caller_and_both_locations(self):
        self.caller["severity"] = "P1"
        self.assertEqual(
            self.review()[1]["findings"], [dict(self.caller, related=self.helper)]
        )

    def test_distinct_and_conflicting_claims_stay_visible(self):
        for text in (
            "HandedOff is false but the helper incorrectly returns false for completed tasks.",
            "When HandedOff is not set the helper returns false for completed tasks.",
            "Show returns false for completed tasks without HandedOff.",
            "Archived tasks return false when completion has been delayed.",
            "HandedOff tasks return true when the contract requires false.",
            "Show panics before checking the HandedOff state when the map is missing.",
            "When Archived or HandedOff is set the predicate returns false.",
        ):
            with self.subTest(text=text):
                self.caller["detail"] = text
                self.assertEqual(len(self.review()[1]["findings"]), 2)

    def test_require_reciprocal_context_direct_call_and_unique_pair(self):
        for src in (
            CALLER.replace("return t.Done()", "return !t.Done()"),
            CALLER.replace("Show completed", "a" * 600),
            CALLER.replace("internal/tasks", "other/tasks"),
        ):
            self.assertEqual(len(self.review(caller=src)[1]["findings"]), 2)
        self.assertEqual(
            len(
                self.review(extra=dict(self.caller, path="other/list.go"))[1][
                    "findings"
                ]
            ),
            3,
        )
        self.caller["line"] = 9
        self.assertEqual(len(self.review()[1]["findings"]), 2)

    def test_field_must_be_absent_from_a_simple_predicate(self):
        for expression in (
            "t.Completed || t.HandedOff",
            "!t.Completed",
            "t.Archived && t.Completed",
        ):
            helper = HELPER.replace("return t.Completed", "return " + expression)
            self.assertEqual(len(self.review(helper=helper)[1]["findings"]), 2)
        helper = HELPER.replace(
            "return t.Completed", "return t.Completed || t.Archived"
        )
        self.assertEqual(len(self.review(helper=helper)[1]["findings"]), 1)

    def test_no_consolidation_without_two_verified_answers(self):
        a, b = ("a", 1), ("b", 2)
        claims = {a: self.caller, b: self.helper}
        for verified in ({a}, {b}, set()):
            self.assertEqual(
                s.publish.consolidate(
                    claims, {a: (b, {"HandedOff"}, "Task")}, verified
                ),
                list(claims.values()),
            )

    def test_related_location_survives_publication_and_follow_up(self):
        root, job = self.review()
        self.assertEqual(
            s.followup.finding_paths(job), {self.caller["path"], self.helper["path"]}
        )
        user = dict(login="author")
        repo = dict(full_name="org/toy")
        pr = dict(
            number=1,
            state="open",
            draft=False,
            user=user,
            head=dict(sha=job["head"], repo=repo),
            base=dict(repo=repo),
        )
        receipt = dict(commit_id=job["head"], state="COMMENTED", html_url="earlier")
        with patch.object(
            s.publish, "api", side_effect=[user, [[]], pr, receipt]
        ) as api, patch.object(s.r, "scan") as scan, patch.object(
            s.publish, "github_anchors", return_value={(self.helper["path"], self.helper["line"])}
        ):
            s.publish.post(job, "org/toy")
            (comment,) = api.call_args.args[1]["comments"]
            self.assertEqual(comment["path"], self.helper["path"])
            self.assertIn("board/list.go:11", comment["body"])
            self.assertNotIn(self.caller["detail"], comment["body"])
            for text in (
                self.caller["detail"],
                self.helper["detail"],
                self.caller["path"],
            ):
                self.assertIn(text, scan.call_args.args[0].splitlines())
        text = s.publish.digest_text(job["findings"])
        self.assertEqual(text.count("**P2**"), 1)
        self.assertIn("board/list.go:11", text)
        self.assertIn("internal/tasks/task.go:9", text)
        bad = dict(self.caller, path="@user/" + chr(96) + "\n<!--")
        self.assertNotIn("@user", s.publish.related_location(dict(related=bad)))
        self.assertNotIn("<!--", s.publish.related_location(dict(related=bad)))
        job["findings"][0]["severity"] = "P1"
        s.save(
            root / "jobs" / ("toy-1-" + job["head"] + ".json"),
            dict(job, status="posted", url="earlier"),
        )
        next_job = dict(job, head="c" * 40, findings=[dict(self.caller, severity="P1")])
        inline, digest = s.publish.split_findings(next_job, [receipt], root)
        self.assertEqual(inline, [])
        self.assertEqual(digest, next_job["findings"])
