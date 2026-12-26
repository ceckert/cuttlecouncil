"""Offline producer / installed consumer boundary."""

import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import context_index as ci

HERE = Path(__file__).resolve().parent / "actions/coverage"
spec = importlib.util.spec_from_file_location("collector", HERE / "collect.py")
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)


class CollectorTests(unittest.TestCase):
    def test_vitest_is_workspace_relative_and_scoped(self):
        data = "SF:src/a.ts\nDA:4,1\nDA:5,0\nend_of_record\nSF:../x.ts\nDA:1,1\nend_of_record"
        reports = collector.parse_lines(data, "web", {"web/src/a.ts"})
        parsed = ci.lcov(collector.encode(reports))
        self.assertEqual(parsed, {"web/src/a.ts": {4: True, 5: False}})
        files = {"web/src/a.ts": {"added": {3, 4, 5}}}
        self.assertEqual(ci.coverage(files, parsed)["percent"], 50)
        files["other.ts"] = {"added": {1}}
        self.assertIsNone(ci.coverage(files, parsed)["percent"])

    def test_no_unmeasured_or_ambiguous_report(self):
        self.assertFalse(collector.encode({"x.go": {}}))
        for rows in ("DA:1,1\nDA:1,0", "DA:0,2", "DA:1,-1"):
            with self.assertRaises(ValueError):
                collector.parse_lines(f"SF:a.ts\n{rows}\nend_of_record", ".", {"a.ts"})
        with self.assertRaises(ValueError):
            collector.encode({"x.go\nSF:other.go": {1: True}})
        with self.assertRaises(ValueError):
            collector.encode({"big.go": dict.fromkeys(range(1, 210000), True)})

    def test_source_mapping(self):
        self.assertEqual(
            collector.nearest(
                "server/code/a.go", {"server/go.mod", "go.mod"}, "go.mod"
            ),
            "server",
        )
        self.assertEqual(collector.nearest("a.go", {"go.mod"}, "go.mod"), ".")
        self.assertIsNone(collector.nearest("web/a.ts", set(), "package.json"))

    def test_tool_dirs_includes_node_for_go_only_runs_when_available(self):
        both = {"go": "/opt/go/bin/go", "node": "/opt/node/bin/node"}
        self.assertEqual(
            collector.tool_dirs({}, which=both.get),
            ["/opt/go/bin", "/opt/node/bin"],
        )
        same_dir = {"go": "/usr/local/bin/go", "node": "/usr/local/bin/node"}
        self.assertEqual(
            collector.tool_dirs({}, which=same_dir.get),
            ["/usr/local/bin"],
        )
        go_only = {"go": "/opt/go/bin/go"}
        self.assertEqual(collector.tool_dirs({}, which=go_only.get), ["/opt/go/bin"])
        with self.assertRaises(FileNotFoundError):
            collector.tool_dirs({"web": ["web/a.ts"]}, which=go_only.get)

    @unittest.skipUnless(shutil.which("go"), "requires Go")
    def test_real_go_profile_and_untaken_branch(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "go.mod").write_text("module example.com/m\n\ngo 1.22\n")
            (root / "a.go").write_text(
                "package m\nfunc F(b bool) int {\n if b {\n  return 1\n }\n // miss\n return 0\n}\n"
            )
            (root / "a_test.go").write_text(
                'package m\nimport "testing"\nfunc TestF(t *testing.T) { if F(true)!=1 { t.Fail() } }\n'
            )
            subprocess.run(["go", "test", "-coverprofile=p", "."], cwd=d, check=True)
            raw = subprocess.check_output(
                ["go", "run", HERE / "lines.go", "p", "example.com/m", "a.go"], cwd=d
            )
            self.assertEqual(ci.lcov(raw), {"a.go": {3: True, 4: True, 7: False}})
