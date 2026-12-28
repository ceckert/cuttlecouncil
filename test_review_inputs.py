"""Synthetic Git trees, local fixture pins and fake scanner results."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import planner
import review as r


class ReviewInputs(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.repo = Path(scratch.name).resolve()
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.org")
        self.git("config", "user.name", "Test")
        self.archive = self.repo / "bundle.tgz"
        self.text = self.repo / "main.py"
        self.text.write_text("before\n")
        self.archive.write_bytes(b"\0private archive")
        self.commit()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "test")

    def test_deleted_binary_retains_path_without_content_or_churn(self):
        self.archive.unlink()
        self.text.write_text("after\n")
        self.commit()
        stats, diff = planner.read_patch("HEAD^", "HEAD", repo=self.repo)
        self.assertIn("0\t0\tbundle.tgz\0", stats)
        self.assertNotIn("private archive", diff)
        with patch.object(r, "scan") as scanner:
            [(prompt, lines)] = r.prepare("HEAD^", "HEAD", self.repo, repo=self.repo)
        self.assertIn("Binary files a/bundle.tgz and /dev/null differ", prompt)
        self.assertNotIn("private archive", prompt)
        self.assertEqual(lines, {("main.py", 1): "after"})
        self.assertEqual(scanner.call_args.args[0], prompt)

    def test_unsupported_binaries(self):
        self.archive.unlink()
        self.commit()
        self.text.write_text("after\n")
        self.archive.write_bytes(b"\0added")
        self.commit()
        self.archive.write_bytes(b"\0modified")
        self.text.write_text("other\n")
        self.commit()
        for base, head in [("HEAD~3","HEAD~2"), ("HEAD~2","HEAD^"), ("HEAD^","HEAD")]:
            for read in (planner.read_patch, r.read_patch):
                with self.subTest(base=base, read=read), self.assertRaises(r.Failure):
                    read(base, head, repo=self.repo)

    def test_mixed_binary_change_still_fails(self):
        self.archive.unlink()
        (self.repo / "other.tgz").write_bytes(b"\0added")
        self.text.write_text("after\n")
        self.commit()
        for read in (planner.read_patch, r.read_patch):
            with self.assertRaises(r.Failure):
                read("HEAD^", "HEAD", repo=self.repo)


class FixtureChecks(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name).resolve()
        home = patch.object(Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)
        self.repo = self.home / "src"
        self.path = "app/retry_test.go"
        self.value = "testing123" * 2 + "abcdef"
        self.row = '+\treturn response(200, map[string]any{"mattermostChannelId": "' + self.value + '"}), nil'
        self.rule = "mattermost-access-token"

    def make(self, path, row):
        new = row.startswith("+")
        return (
            f"diff --git a/{path} b/{path}\n"
            + ("new file mode 100644\nindex 0000000..aaaaaaa\n"
               f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,2 @@\n" if new else
               "deleted file mode 100644\nindex aaaaaaa..0000000\n"
               f"--- a/{path}\n+++ /dev/null\n@@ -1,2 +0,0 @@\n")
            + row + "\n" + row[0] + "other\n"
        ).encode()

    def prepare(self, path, raw, rule, *, count=1, rescan=False):
        def scan(text, cwd, **kwargs):
            if text.encode() == raw or rescan or self.value in text or "Sec-WebSocket-Key" in text:
                raise r.SecurityHold("gitleaks detected sensitive content", count=count,
                                     rule=rule, input_line=7)

        with patch.object(r, "git", side_effect=[path.encode()+b"\0", raw]), \
             patch.object(r, "scan", side_effect=scan) as scanner:
            result = r.prepare("base", "head", self.home, repo=self.repo)
            self.assertEqual(scanner.call_count, 3)
            return result[0]

    def pin(self):
        pin = r.fixture_pin(self.repo, self.path, self.row)
        pin.parent.mkdir(parents=True)
        pin.touch(mode=0o600)

    def test_pinned_channel_is_masked_and_not_evidence(self):
        self.pin()
        prompt, lines = self.prepare(self.path, self.make(self.path, self.row), self.rule)
        self.assertNotIn(self.value, prompt)
        self.assertIn(r.FIXTURE_MASK, prompt)
        self.assertEqual(lines, {(self.path, 2): "other"})

    def test_unverified_channel_rejected(self):
        raw = self.make(self.path, self.row)
        with self.assertRaises(r.SecurityHold):
            self.prepare(self.path, raw, self.rule)
        self.pin()
        for changed, rule, options in [
            (raw.replace(b"testing", b"changed"), self.rule, {}),
            (raw.replace(b"100644", b"100755"), self.rule, {}),
            (raw.replace(b"+other", b"+" + self.value.encode()), self.rule, {}),
            (raw, "different", {}),
            (raw, self.rule, dict(count=2)),
            (raw, self.rule, dict(rescan=True)),
        ]:
            with self.subTest(rule=rule, options=options), self.assertRaises(r.SecurityHold):
                self.prepare(self.path, changed, rule, **options)
        self.repo = self.home / "other"
        with self.assertRaises(r.SecurityHold):
            self.prepare(self.path, raw, self.rule)

    def test_linked_pin_and_incomplete_scanner_metadata_stay_held(self):
        self.pin()
        pin = r.fixture_pin(self.repo, self.path, self.row)
        target = self.home / "other-pin"
        pin.rename(target)
        pin.symlink_to(target)
        raw = self.make(self.path, self.row)
        with self.assertRaises(r.SecurityHold):
            self.prepare(self.path, raw, self.rule)
        pin.unlink()
        target.rename(pin)
        report = b'[{"RuleID":"mattermost-access-token","StartLine":7}]'
        with patch.object(r, "run", side_effect=[(42, report), (0, b"")]):
            with self.assertRaises(r.SecurityHold):
                r.scan_test_fixture(raw, [self.path], self.repo, self.home)

    def test_only_deleted_public_websocket_example(self):
        import base64
        value = base64.b64encode(b"the sample nonce").decode()
        row = '-  "Sec-WebSocket-Key": "' + value + '",'
        path = "tests/ws.spec.ts"
        raw = self.make(path, row)
        prompt, lines = self.prepare(path, raw, "generic-api-key")
        self.assertNotIn(value, prompt)
        self.assertFalse(lines)
        for name, line in [(path, row.replace(value, "other")), ("main.ts", row),
                           (path, "+" + row[1:])]:
            with self.assertRaises(r.SecurityHold):
                self.prepare(name, self.make(name, line), "generic-api-key")
