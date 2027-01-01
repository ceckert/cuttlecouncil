"""Read-only second opinions on synthetic PRs."""

from pathlib import Path
import sys
import unittest
import tempfile

sys.path.insert(0, str(Path(__file__).parent))
import outcomes as o


class Peer(unittest.TestCase):
    def setUp(self):
        self.bot = {"__typename": "Bot", "login": "copilot-pull-request-reviewer"}
        self.job = dict(
            repo="example",
            number=7,
            head="a" * 40,
            complete=True,
            scope=dict(mode="full"),
            status="clear",
            findings=[],
            plan=dict(depth="high", changed_lines=80, code_files=2, test_files=1),
        )
        self.review = dict(
            author=self.bot,
            state="COMMENTED",
            commit=dict(oid="a" * 40),
            comments=dict(totalCount=2),
            body="untrusted",
        )
        self.pr = dict(
            state="OPEN",
            isDraft=False,
            number=7,
            headRefOid="a" * 40,
            reviewDecision=None,
            headRepository=dict(nameWithOwner="a/b"),
            reviews=self.page(),
            reviewRequests=self.page(),
        )

    def page(self, *rows):
        return dict(pageInfo=dict(hasNextPage=False), nodes=list(rows))

    def peer(self):
        return o.copilot(self.pr, self.job["head"])

    def advice(self):
        return o.advice(self.job, self.pr, self.peer(), "success")

    def test_match_only_bot_and_commit(self):
        self.pr["reviews"] = self.page(
            self.review,
            dict(self.review, commit=dict(oid="b" * 40)),
            dict(self.review, author={"__typename": "User", "login": "someone"}),
        )
        self.assertEqual(
            self.peer(),
            dict(current=1, other=1, comments=2, pending=False, test_comments=None),
        )
        self.assertEqual(self.advice(), "inspect_comments")
        self.assertNotIn("untrusted", str(self.peer()))
        self.pr["reviews"] = self.page(dict(self.review, commit=dict(oid="b" * 40)))
        self.assertEqual(self.peer()["comments"], 0)
        self.assertEqual(self.advice(), "prior_review")

    def test_no_repeat_or_uncertain_requests(self):
        self.pr["reviewRequests"] = self.page(dict(requestedReviewer=self.bot))
        self.assertEqual(self.advice(), "pending")
        self.pr["reviewRequests"] = self.page()
        for item in (
            dict(self.review, state="DISMISSED"),
            dict(self.review, state="PENDING"),
            dict(self.review, commit=None),
            dict(self.review, author=None),
            dict(self.review, comments=dict(totalCount=True)),
            dict(self.review, author=dict(self.bot, __typename="User")),
        ):
            self.pr["reviews"] = self.page(item)
            self.assertNotEqual(self.advice(), "candidate")
        for field in ("reviews", "reviewRequests"):
            self.pr[field] = self.page()
            self.pr[field]["pageInfo"]["hasNextPage"] = True
            self.assertIsNone(self.peer())
            self.pr[field] = self.page()

    def test_selectivity(self):
        self.assertEqual(self.advice(), "candidate")
        for attr in (
            dict(state="CLOSED"),
            dict(isDraft=True),
            dict(headRefOid="b" * 40),
            dict(reviewDecision="CHANGES_REQUESTED"),
        ):
            self.assertNotEqual(
                o.advice(self.job, self.pr | attr, self.peer(), "success"), "candidate"
            )
        for attr in (
            dict(status="security_hold"),
            dict(complete=False),
            dict(skipped=[1]),
            dict(scope=dict(mode="incremental")),
            dict(findings=[{}]),
            dict(status="posted"),
            dict(plan=dict(depth="high", changed_lines=2)),
        ):
            self.assertNotEqual(
                o.advice(self.job | attr, self.pr, self.peer(), "success"), "candidate"
            )
        self.assertNotEqual(
            o.advice(self.job, self.pr, self.peer(), "pending"), "candidate"
        )
        self.job["plan"].update(
            depth="medium", code_files=0, test_files=10, changed_lines=150
        )
        self.assertEqual(self.advice(), "candidate")
        self.job["plan"]["test_files"] = 1
        self.assertNotEqual(self.advice(), "candidate")

    def test_privacy_and_counts(self):
        self.pr["reviews"] = self.page(
            dict(
                self.review,
                comments=dict(
                    totalCount=2,
                    nodes=[dict(path="private_test.go"), dict(path="private.go")],
                ),
            )
        )
        peer = self.peer()
        self.assertNotIn("private", str(peer))
        self.assertEqual(peer["test_comments"], 1)
        metrics = o.metrics(self.job, dict(copilot=peer), {})
        self.assertEqual(metrics["copilot_comments_on_clear_heads"], 1)
        self.assertEqual(metrics["copilot_classified_comments"], 2)
        self.assertEqual(metrics["copilot_test_comments"], 1)
        self.assertNotIn(
            "copilot_matched_heads",
            o.metrics(self.job, dict(unavailable=True, copilot=peer), {}),
        )

    def test_live_advice_requires_current_author_and_complete_metadata(self):
        from unittest.mock import patch

        node = dict(
            nameWithOwner="a/b",
            pullRequest=self.pr,
            object=dict(
                oid=self.job["head"],
                statusCheckRollup=dict(
                    contexts=self.page(
                        {
                            "__typename": "CheckRun",
                            "name": "test",
                            "conclusion": "SUCCESS",
                        }
                    )
                ),
            ),
        )
        config = dict(slugs=dict(example="a/b"))
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            o.publish, "_graphql", return_value=dict(r0=node)
        ) as api:

            def ask():
                return o.peer_check(Path(tmp), config, self.job)

            self.assertEqual(ask()["advisory"], "skip")
            self.pr["viewerDidAuthor"] = True
            self.assertEqual(ask()["advisory"], "candidate")
            self.assertNotIn("body", api.call_args.args[0])
            self.assertNotIn("mutation", api.call_args.args[0])
            with patch.object(
                o.families, "held", return_value={o.families.family(self.job)}
            ):
                self.assertEqual(ask()["advisory"], "skip")
            self.pr["headRefOid"] = "b" * 40
            self.assertEqual(ask()["advisory"], "unknown")
            self.assertEqual(o.observe(node, "a/b", self.job)["pr"], "moved")
            api.side_effect = o.publish.r.Failure("offline")
            self.assertEqual(ask()["advisory"], "unknown")
            self.assertFalse(ask()["request_allowed"])
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_test_guidance_is_static_and_scoped(self):
        import planner

        plan = dict(self.job["plan"], files=3, ci=dict(patch_percent=None, failed=0))

        def text(role):
            return planner.instruction(plan, dict(role=role))

        self.assertIn("clock semantics", text("correctness"))
        self.assertNotIn("clock semantics", text("resilience"))
        plan["test_files"] = 0
        self.assertNotIn("clock semantics", text("correctness"))
