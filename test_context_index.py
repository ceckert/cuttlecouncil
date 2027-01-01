"""Static indexing of synthetic commits and a fake signed-in CI transport."""

import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import context_index as ctx
import supervisor as s


class Context(unittest.TestCase):

    def test_only_exact_trusted_misses_outrank_unknown_behavior(self):
        lines = {
            ("x.go", 1): "retry()",
            ("x.go", 2): "state = ready",
            ("x.go", 3): "mutex.Lock()",
            ("x.go", 4): "if bad {",
            ("x_test.go", 5): "retry()",
        }
        hits = {("x.go", 1): True, ("x.go", 2): False, ("x_test.go", 5): False}
        plan = dict(classifier=dict(backend="jev", concurrency_failure_risk=0.9))
        text, result = ctx.target_tests(lines, hits, plan, {("x.go", 3)})
        self.assertEqual(
            result, dict(scenarios=["state", "concurrency"], measured=1, repeat=True)
        )
        self.assertNotIn("x.go", text)
        self.assertIn("+2 (zero recorded hits", text)
        self.assertIn("+3 (coverage unknown", text)
        self.assertNotIn("zero recorded", ctx.target_tests(lines, {}, plan, set())[0])
        self.assertEqual(
            ctx.target_tests({("x.go", 1): "retry()"}, hits, plan, set()), ("", {})
        )

    def git(self, *args):
        return subprocess.check_output(
            [
                "git",
                "-c",
                "commit.gpgsign=false",
                "-c",
                "user.name=Example",
                "-c",
                "user.email=example@example.org",
                *args,
            ],
            cwd=self.repo,
            text=True,
        ).strip()

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name)
        self.git("init", "-q")
        self.slug = "reef/kelp"
        self.git("remote", "add", "origin", "https://github.com/" + self.slug)
        self.workflow = ".github/workflows/unit.yml"
        (self.repo / self.workflow).parent.mkdir(parents=True)
        (self.repo / self.workflow).write_text("synthetic\n")
        self.files = {
            "worker.go": "func Update() {\n if ready { save() }\n}\n",
            "ui.ts": "export function total() {\n return x + 1\n}\n",
            "main.tf": 'resource "example_queue" "orders" {\n count = 1\n}\n',
        }
        for path, source in {
            **self.files,
            "caller.go": "func Start() { Update() }\n",
            "worker_test.go": "func TestWorker() { assert.Equal(Update(), true) }\n",
            "caller.ts": "total()\n",
            "ui.spec.ts": "expect(total()).toBe(1)\n",
            "ref.tf": "value = example_queue.orders.id\n",
            "orders.tftest.hcl": "assert { condition = example_queue.orders != null }\n",
        }.items():
            (self.repo / path).write_text(source)
        self.base = self.commit()
        for path, source in self.files.items():
            (self.repo / path).write_text(
                source.replace("1", "2").replace("ready", "ok")
            )
        self.head = self.commit()
        self.trust = dict(
            workflow=self.workflow,
            suite="unit",
            blob=self.git("rev-parse", "HEAD:" + self.workflow),
        )
        self.prepared = s.r.read_patch(self.base, self.head, repo=self.repo)
        self.report = "".join(
            f"SF:{name}\nDA:1,1\nDA:2,{int(name!='ui.ts')}\nend_of_record\n"
            for name in self.files
        )

    def build(self, trust=None):
        return ctx.build(
            self.repo, self.slug, self.head, self.prepared, self.repo, trust
        )

    def test_only_committed_neighborhood_and_no_raw_text(self):
        (self.repo / "worker_test.go").write_text("LOCAL EDIT\n")
        (self.repo / "untracked.ts").write_text("total()\n")
        with patch.object(s.r, "scan") as scan:
            result = self.build()
            self.assertNotIn("LOCAL EDIT", scan.call_args.args[0])
        self.assertEqual(result["status"], "indexed")
        self.assertEqual(
            {g["language"] for g in result["groups"]}, {"go", "typescript", "terraform"}
        )
        for g in result["groups"]:
            self.assertEqual((g["callers"], g["tests"], g["assertions"]), (1, 1, 1))
            self.assertEqual((g["hunks"], g["changed_lines"]), (1, 2))
            self.assertIsNone(g["coverage"]["percent"])
        self.assertNotIn("worker", json.dumps(result))
        self.assertNotIn("orders", json.dumps(result))

    def test_changed_file_can_use_spare_neighborhood_budget(self):
        (self.repo / "worker.go").write_text("// note\n" * 15000 + self.files["worker.go"])
        head = self.commit()
        with patch.object(s.r, "scan") as scan:
            sources, partial = ctx.neighbors(self.repo, head, {"worker.go"}, self.repo)
            self.assertTrue(partial)
            self.assertIn("worker_test.go", sources)
            self.assertNotIn("caller.go", sources)
            self.assertIn("worker.go", sources)
            self.assertGreater(len(sources["worker.go"]), s.r.LIMIT)
            self.assertIn(sources["worker.go"], scan.call_args.args[0])

    def test_unapproved_neighbors_are_never_scanned_or_exposed(self):
        (self.repo / "credentials.go").write_text("FORBIDDEN Update()")
        (self.repo / "outside.go").symlink_to(self.repo / "credentials.go")
        (self.repo / "huge.go").write_text("FORBIDDEN" * 12_000)
        self.base = self.commit()
        (self.repo / "worker.go").write_text(self.files["worker.go"])
        self.head = self.commit()
        self.prepared = s.r.read_patch(self.base, self.head, repo=self.repo)
        with patch.object(s.r, "scan") as scan:
            result = self.build()
            self.assertNotIn("FORBIDDEN", scan.call_args.args[0])
        self.assertEqual(result["status"], "partial")

    def test_scan_failure_does_not_taint_review_or_narrow_scope(self):
        job = dict(kind="review", repo="kelp", base=self.base, head=self.head, number=1)
        config = dict(
            slugs={"kelp": self.slug},
            repos={"kelp": str(self.repo)},
            providers=["codex"],
        )

        def scan(text, *a, **kw):
            if "TestWorker" in text:
                raise s.r.SecurityHold("optional source")

        with patch.object(
            s.planner, "ci", return_value=s.planner.summarize_checks([])
        ), patch.object(s.r, "scan", side_effect=scan), patch.object(
            s.routing, "dispatch", return_value=dict(provider="codex", findings=[])
        ) as dispatch:
            self.assertEqual(s.handle_pr("kelp", job, config), "clear")
        self.assertEqual(job["context"]["status"], "unknown")
        self.assertEqual(job["scope"]["mode"], "full")
        self.assertIsNone(job["plan"]["ci"]["patch_percent"])
        for call in dispatch.call_args_list:
            self.assertNotIn("TestWorker", call.args[2])
            self.assertIn("worker.go", call.args[2])
            self.assertIn("ui.ts", call.args[2])

    def test_unsupported_and_deletion_keep_groups(self):
        (self.repo / "ui.ts").unlink()
        (self.repo / "sample.py").write_text("print(1)\n")
        self.head = self.commit()
        self.prepared = s.r.read_patch(self.base, self.head, repo=self.repo)
        with patch.object(s.r, "scan"):
            result = self.build()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(sum(g["hunks"] for g in result["groups"]), 4)
        self.assertIn("other", [g["language"] for g in result["groups"]])

    def github(
        self,
        report=None,
        run_update=None,
        artifact_update=None,
        *,
        main=None,
        tree="c" * 40,
    ):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("lcov.info", self.report if report is None else report)
        raw = archive.getvalue()
        run = dict(
            id=51,
            path=self.workflow,
            head_sha=self.head,
            repository=dict(full_name=self.slug, id=2),
            head_repository=dict(full_name=self.slug),
            run_attempt=1,
            status="completed",
            conclusion="success",
            event="push",
        )
        item = dict(
            id=25,
            name="unit",
            expired=False,
            size_in_bytes=len(raw),
            digest="sha256:" + hashlib.sha256(raw).hexdigest(),
            workflow_run=dict(
                id=51, head_sha=self.head, repository_id=2, head_repository_id=2
            ),
        )
        run.update(run_update or {})
        item.update(artifact_update or {})
        real = s.r.run

        def fake(args, **kwargs):
            if args[0] == "git":
                return real(args, **kwargs)
            if args[-1] == "repos/reef/kelp/git/ref/heads/main":
                return (
                    json.dumps(
                        dict(
                            ref="refs/heads/main", object=dict(type="commit", sha=main)
                        )
                    ).encode(),
                    b"",
                )
            for pin, sha in [("a", "c" * 40), ("b", tree)]:
                if (
                    args[-1]
                    == "repos/ceckert/cuttlecouncil/contents/actions?ref=" + pin * 40
                ):
                    row = dict(type="dir", path="actions/coverage", sha=sha)
                    return json.dumps([row]).encode(), b""
            reply = {
                f"workflows/unit.yml/runs?head_sha={self.head}&event=push&per_page=1": json.dumps(
                    dict(workflow_runs=[run])
                ).encode(),
                "runs/51/artifacts?name=unit&per_page=2": json.dumps(
                    dict(total_count=1, artifacts=[item])
                ).encode(),
                "artifacts/25/zip": raw,
            }
            return reply[args[-1].removeprefix("repos/reef/kelp/actions/")], b""

        return patch.object(s.r, "run", side_effect=fake)

    def workflow_commit(self, node="24.1.0", pin="a", extra=""):
        setup = (
            (
                "      - uses: actions/setup-node@" + "e" * 40 + "\n"
                "        with:\n"
                f"          node-version: '{node}'\n"
                "          package-manager-cache: false\n"
            )
            if node
            else ""
        )
        content = (
            "jobs:\n  measure:\n    steps:\n"
            + setup
            + "      - uses: ceckert/cuttlecouncil/actions/coverage@"
            + pin * 40
            + "\n        with:\n          smoke-file: main.go\n"
            + extra
        )
        (self.repo / self.workflow).write_text(content)
        sha = self.commit()
        return sha, self.git("rev-parse", sha + ":" + self.workflow)

    def test_merged_version_changes_both_directions_bind_actual_blob(self):
        old, before = self.workflow_commit()
        new, after = self.workflow_commit("26.1.0", "b")
        (self.repo / "other").write_text("later")
        main = self.commit()
        for self.head, anchor, actual in [(new, before, after), (old, after, before)]:
            trust = self.trust | dict(blob=anchor)
            with self.github(main=main), patch.object(s.r, "scan"):
                self.assertIsNone(self.build(trust)["coverage"]["percent"])
                result = self.build(trust | dict(follow_main=True))
                self.assertEqual(result["coverage"]["percent"], 66.67)
                self.assertEqual(result["provenance"]["workflow_blob"], actual)
            for failure in [
                dict(tree="d" * 40),
                dict(tree="invalid"),
                dict(artifact_update=dict(digest="wrong")),
                dict(run_update=dict(head_sha=self.base)),
            ]:
                with self.github(main=main, **failure), patch.object(s.r, "scan"):
                    self.assertIsNone(
                        self.build(trust | dict(follow_main=True))["coverage"][
                            "percent"
                        ]
                    )

    def test_unmerged_or_substantive_workflow_changes_are_unknown(self):
        main, anchor = self.workflow_commit()
        trust = self.trust | dict(blob=anchor, follow_main=True)
        self.head, _ = self.workflow_commit("26.1.0")
        with self.github(main=main):
            with self.assertRaises(ValueError):
                ctx.artifact(self.repo, self.slug, self.head, trust)
        with self.github(main=self.head):
            ctx.artifact(self.repo, self.slug, self.head, trust)
        for change in [
            dict(node="latest"),
            dict(node="26.1.0", extra="      - run: echo changed\n"),
            dict(pin="b", extra="          vitest-workspaces: other\n"),
            dict(pin="x"),
            dict(node=None),
        ]:
            self.head, _ = self.workflow_commit(**change)
            with self.github(main=self.head), self.assertRaises(ValueError):
                ctx.artifact(self.repo, self.slug, self.head, trust)

    def test_side_branch_and_symlinks_do_not_establish_trust(self):
        base, anchor = self.workflow_commit()
        trust = self.trust | dict(blob=anchor, follow_main=True)
        self.head, candidate = self.workflow_commit("26.1.0")
        # Merge the branch without taking its workflow.
        self.git("checkout", "-qb", "integration", base)
        self.git(
            "-c",
            "commit.gpgsign=false",
            "merge",
            "-q",
            "-s",
            "ours",
            "--no-ff",
            "-m",
            "merge",
            self.head,
        )
        with self.github(main=self.git("rev-parse", "HEAD")), self.assertRaises(
            ValueError
        ):
            ctx.artifact(self.repo, self.slug, self.head, trust)
        main = self.head
        self.git("update-index", "--cacheinfo", "120000", candidate, self.workflow)
        self.git("commit", "-qm", "same bytes, symlink")
        self.head = self.git("rev-parse", "HEAD")
        with self.github(main=main), self.assertRaises(ValueError):
            ctx.artifact(self.repo, self.slug, self.head, trust)

    def test_collector_only_without_node_and_history_limit(self):
        self.head, old = self.workflow_commit(node=None)
        main, current = self.workflow_commit(node=None, pin="b")
        trust = self.trust | dict(blob=current, follow_main=True)
        with self.github(main=main):
            ctx.artifact(self.repo, self.slug, self.head, trust)
        for changes in range(3):
            main, _ = self.workflow_commit(node=f"26.1.{changes}")
        with self.github(main=main), self.assertRaises(ValueError):
            ctx.artifact(self.repo, self.slug, self.head, trust)

    def test_late_report_bound_to_review_and_settings_without_mutation(self):
        import late_coverage as late
        import time

        with tempfile.TemporaryDirectory() as tmp, patch.object(s.r, "scan"):
            root = Path(tmp)
            (root / "jobs").mkdir()
            cfg = dict(
                repos={"toy": str(self.repo)},
                slugs={"toy": self.slug},
                coverage={self.slug: self.trust},
            )
            job = dict(
                kind="review",
                status="clear",
                complete=True,
                skipped=[],
                repo="toy",
                number=1,
                base=self.base,
                merge_base=self.base,
                head=self.head,
                updated=int(time.time()) - 300,
                plan=dict(code_files=3),
                context=self.build(),
            )
            path = root / "jobs/test.json"
            s.save(path, job)
            original = path.read_bytes()
            with self.github(run_update=dict(status="in_progress")):
                late.refresh(root, cfg)
            self.assertIsNone(late.recovered(job, cfg, late.load(root)))
            with patch.object(
                time, "time", return_value=job["updated"] + 500
            ), self.github():
                late.refresh(root, cfg)
            cache = late.load(root)
            self.assertEqual(
                late.recovered(job, cfg, cache), dict(covered=2, total=3, percent=66.67)
            )
            self.assertEqual(path.read_bytes(), original)
            self.assertNotIn("worker.go", json.dumps(cache))
            with patch.object(ctx, "artifact") as again:
                late.refresh(root, cfg)
                again.assert_not_called()
            self.assertIsNone(late.recovered(dict(job, head="e" * 40), cfg, cache))
            self.assertIsNone(
                late.recovered(
                    job,
                    dict(cfg, coverage={self.slug: dict(self.trust, suite="other")}),
                    cache,
                )
            )
            self.assertFalse(late.candidate(dict(job, status="incomplete"), cfg))
            self.assertFalse(late.candidate(dict(job, head="e" * 40), cfg))

    def test_pinned_lcov_uses_only_changed_executable_lines(self):
        with self.github(), patch.object(s.r, "scan"):
            result = self.build(self.trust)
        self.assertEqual(result["coverage"], dict(covered=2, total=3, percent=66.67))
        self.assertEqual(result["provenance"]["run"], 51)
        group = next(g for g in result["groups"] if g["language"] == "typescript")
        self.assertEqual(group["coverage"]["percent"], 0)

    def test_wrong_provenance_or_incomplete_evidence_never_claims_coverage(self):
        for change in [
            dict(run_update=dict(head_sha=self.base)),
            dict(run_update=dict(run_attempt=2)),
            dict(run_update=dict(path=".github/workflows/other.yml")),
            dict(run_update=dict(head_repository=dict(full_name="fork/kelp"))),
            dict(run_update=dict(conclusion="failure")),
            dict(artifact_update=dict(digest="fake")),
            dict(artifact_update=dict(expired=True)),
            dict(artifact_update=dict(name="wrong")),
            dict(artifact_update=dict(size_in_bytes=ctx.MAX_ARCHIVE + 1)),
            dict(report=self.report + "SF:../outside\nend_of_record\n"),
            dict(report="SF:worker.go\nDA:2,1\nend_of_record\n"),
            dict(report=self.report.replace("DA:2,", "DA:1,")),
            dict(report=self.report.rstrip().removesuffix("end_of_record")),
            dict(report="x" * (ctx.MAX_REPORT + 1)),
        ]:
            with self.github(**change), patch.object(s.r, "scan"):
                self.assertIsNone(self.build(self.trust)["coverage"]["percent"])
        with self.github(), patch.object(s.r, "scan"):
            self.assertIsNone(
                self.build(self.trust | dict(blob="a" * 40))["coverage"]["percent"]
            )
