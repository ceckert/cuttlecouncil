"""Offline GitHub REST and GraphQL responses."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import publish as p
import review as r

SHA = "a" * 40
PATH = "repos/demo/reef/pulls/4"
MARK = f"<!-- pr-supervisor:v1:{SHA} -->"


def response(data, code=200, extra=""):
    return (
        int(code >= 400),
        f"HTTP/2.0 {code} Status\r\n{extra}\r\n".encode() + json.dumps(data).encode(),
    )


def limit(**kwargs):
    return response(
        {"message": "API rate limit exceeded for user ID 123."},
        403,
        "X-Ratelimit-Remaining: 0\r\nX-Ratelimit-Resource: core\r\nX-Ratelimit-Reset: "
        + str(int(time.time()) + 300)
        + "\r\n"
        + kwargs.get("extra", ""),
    )


def graph(**data):
    return json.dumps({"data": dict(viewer={"login": "owner"}, **data)}).encode(), b""


def claim(sha=SHA):
    return dict(
        fullDatabaseId="123",
        state="COMMENTED",
        commit=dict(oid=sha),
        url="https://github.com/demo/reef/pull/4#pullrequestreview-123",
        author=dict(login="owner"),
        body=MARK,
    )


def pr(rows=(), cursor=None, **kw):
    data = dict(
        id="PR_node",
        number=4,
        state="OPEN",
        isDraft=False,
        headRefOid=SHA,
        baseRefOid="b" * 40,
        baseRepository=dict(nameWithOwner="demo/reef"),
        headRepository=dict(nameWithOwner="demo/reef"),
        author=dict(login="owner"),
        reviews=dict(
            nodes=list(rows), pageInfo=dict(hasNextPage=bool(cursor), endCursor=cursor)
        ),
    )
    data.update(kw)
    return graph(repository=dict(pullRequest=data))


class Fallback(unittest.TestCase):
    def setUp(self):
        self.job = dict(
            number=4,
            head=SHA,
            reviewers=["demo"],
            findings=[
                dict(
                    path="demo.py",
                    line=7,
                    detail="Missing item causes a failure.",
                    severity="P1",
                )
            ],
        )
        self.run_api = patch.object(r, "run").start()
        self.addCleanup(patch.stopall)
        patch.object(r, "scan").start()
        patch.object(p, "_rest_reset", 0, create=True).start()

    def test_explicit_primary_limit_only(self):
        for err in [
            limit(extra="Retry-After: 60\r\n"),
            response({"message": "forbidden"}, 403),
            response({}, 500),
            (1, b"partial"),
            r.CommandTimeout("timeout"),
        ]:
            with self.subTest(err=err):
                self.run_api.side_effect = [err]
                with self.assertRaises(r.Failure):
                    p.api("user")
        self.run_api.side_effect = [limit(), graph(), pr()]
        self.assertEqual(p.api("user")["login"], "owner")
        self.assertEqual(p.api(PATH)["head"]["sha"], SHA)
        self.assertIn("graphql", self.run_api.call_args.args[0])

    def test_receipt_on_later_page(self):
        self.run_api.side_effect = [limit(), graph(), pr(cursor="more"), pr([claim()])]
        self.assertEqual(p.post(self.job, "demo/reef"), claim()["url"])
        self.assertEqual(
            json.loads(self.run_api.call_args.kwargs["data"])["variables"]["cursor"],
            "more",
        )

    def test_write_rechecks_after_rate_rejection(self):
        self.run_api.side_effect = [
            limit(),
            pr(),
            graph(addPullRequestReview=dict(pullRequestReview=claim())),
        ]
        body = dict(
            event="COMMENT",
            commit_id=SHA,
            body=MARK,
            comments=[dict(path="a", line=2, side="RIGHT", body="text")],
        )
        result = p.api(PATH + "/reviews", body)
        data = json.loads(self.run_api.call_args.kwargs["data"])["variables"]["input"]
        self.assertEqual(
            data,
            dict(
                event="COMMENT",
                commitOID=SHA,
                body=MARK,
                threads=body["comments"],
                pullRequestId="PR_node",
            ),
        )
        self.assertEqual(result["commit_id"], SHA)

    def test_partial_or_looping_pages_never_post(self):
        for pages in [
            [(b'{"data":{},"errors":[{}]}', b"")],
            [pr(cursor="a"), pr(cursor="a")],
            [pr(reviews=None)],
        ]:
            self.run_api.side_effect = [limit(), *pages]
            with self.assertRaises(r.Failure):
                p.api(PATH + "/reviews?per_page=100", paginate=True)
            p._rest_reset = 0

    def test_recheck_before_mutation(self):
        for kwargs in [
            dict(isDraft=True),
            dict(headRefOid="d" * 40),
            dict(author=dict(login="else")),
            dict(headRepository=None),
            dict(state="CLOSED"),
        ]:
            self.run_api.side_effect = [limit(), pr(**kwargs)]
            with self.assertRaises(r.Failure):
                p.api(
                    PATH + "/reviews", dict(commit_id=SHA, event="COMMENT", body=MARK)
                )
            p._rest_reset = 0
        self.run_api.side_effect = [limit(), pr([claim()])]
        self.assertEqual(
            p.api(PATH + "/reviews", dict(commit_id=SHA, event="COMMENT", body=MARK))[
                "id"
            ],
            123,
        )

    def test_ambiguous_submit_not_repeated(self):
        self.run_api.side_effect = [r.CommandTimeout("unknown")]
        with self.assertRaises(r.CommandTimeout):
            p.api(PATH + "/reviews", dict(commit_id=SHA, event="COMMENT", body=MARK))
        self.assertEqual(self.run_api.call_count, 1)

    def test_rest_pages_and_recovery(self):
        link = 'Link: <https://api.github.com/unused>; rel="next"\r\n'
        self.run_api.side_effect = [response([1], extra=link), response([2])]
        self.assertEqual(
            p.api(PATH + "/reviews?per_page=100", paginate=True), [[1], [2]]
        )
        self.assertIn(
            PATH + "/reviews?per_page=100&page=2", self.run_api.call_args.args[0]
        )
        self.run_api.side_effect = [response([1], extra=link), limit(), pr([claim()])]
        pages = p.api(PATH + "/reviews?per_page=100", paginate=True)
        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0][0]["id"], 123)
        with patch.object(p.time, "time", return_value=p._rest_reset + 1):
            self.run_api.side_effect = [response({"login": "owner"})]
            self.assertEqual(p.api("user"), {"login": "owner"})
            self.assertNotIn("graphql", self.run_api.call_args.args[0])

    def test_check_runs_by_exact_commit(self):
        import planner

        def data(sha):
            check = dict(
                **{"__typename": "CheckRun"},
                name="build",
                title=None,
                summary=None,
                externalId=None,
                conclusion="FAILURE",
                checkSuite=None,
            )
            connection = dict(
                nodes=[{"__typename": "StatusContext"}, check],
                pageInfo=dict(hasNextPage=False),
            )
            return graph(
                repository=dict(
                    object=dict(oid=sha, statusCheckRollup=dict(contexts=connection))
                )
            )

        endpoint = "repos/demo/reef/commits/" + SHA + "/check-runs?per_page=100"
        self.run_api.side_effect = [limit(), data(SHA), data("d" * 40)]
        self.assertEqual(
            planner.summarize_checks(p.api(endpoint, paginate=True))["failed"], 1
        )
        with self.assertRaises(r.Failure):
            p.api(endpoint, paginate=True)

    def test_clear_receipt_and_unconfirmed_mutation(self):
        self.job.update(findings=[], review_result="clear")
        for result in (claim(), claim("c" * 40)):
            self.run_api.side_effect = [
                limit(),
                graph(),
                pr(),
                pr(),
                pr(),
                graph(addPullRequestReview=dict(pullRequestReview=result)),
            ]
            if result["commit"]["oid"] == SHA:
                self.assertEqual(p.post(self.job, "demo/reef"), claim()["url"])
            else:
                with self.assertRaises(r.Failure):
                    p.post(self.job, "demo/reef")
            self.assertNotIn(
                "threads",
                json.loads(self.run_api.call_args.kwargs["data"])["variables"]["input"],
            )
            p._rest_reset = 0
