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

    def github(self, report=None, run_update=None, artifact_update=None):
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
