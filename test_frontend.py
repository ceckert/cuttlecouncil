"""Synthetic frontend settings, isolated owner pins and redacted scanner reports."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import review as r


class Frontend(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.repo = self.home / "widget"
        self.repo.mkdir()
        home = patch.object(Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)
        self.path = "example/frontend-settings.json"
        self.paths = [".gitleaks.toml", self.path]
        self.settings = {
            env: dict(
                firebaseApiKey="AI" + "za" + a * 35,
                posthogProjectToken="ph" + "c_" + b * 44,
                projectSiteDomain="example.org",
            )
            for env, a, b in [("test", "A", "B"), ("prod", "C", "D")]
        }
        self.values = [
            d[k]
            for d in self.settings.values()
            for k in ("firebaseApiKey", "posthogProjectToken")
        ]
        self.file = json.dumps(self.settings, indent=2) + "\n"
        self.tag = "e" * 40
        self.context = "regexes = ['''^example-api:" + self.tag + "\"$''']"
        self.rules = (
            "diff --git a/.gitleaks.toml b/.gitleaks.toml\nindex aaaaaaa..bbbbbbb 100644\n"
            "--- a/.gitleaks.toml\n+++ b/.gitleaks.toml\n@@ -1 +1,7 @@\n "
            + self.context
            + "\n+regexes = [\n"
            + "".join("+  '''^" + v + "$''',\n" for v in self.values)
            + "+]\n"
        )
        self.text = self.rules + (
            f"diff --git a/{self.path} b/{self.path}\nnew file mode 100644\n"
            f"index 0000000..bbbbbbb\n--- /dev/null\n+++ b/{self.path}\n"
            f"@@ -0,0 +1,{len(self.file.splitlines())} @@\n"
            + "".join("+" + l + "\n" for l in self.file.splitlines())
        )
        self.hits = []
        for n, line in enumerate(self.text.splitlines(), 1):
            if (
                self.tag in line
                or "firebaseApiKey" in line
                or "posthogProjectToken" in line
            ):
                self.hits.append(
                    dict(
                        StartLine=n,
                        EndLine=n,
                        RuleID=(
                            "gcp-api-key"
                            if "firebaseApiKey" in line
                            else "generic-api-key"
                        ),
                    )
                )

    def trust(self, path, content):
        pin = r.frontend_pin(self.repo, path, content)
        pin.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        pin.touch(mode=0o600)
        return pin

    def pin(self):
        self.trust(".gitleaks.toml", self.context)
        return self.trust(self.path, self.file)

    def prepare(self, text=None, hits=None, rescan=(0, b""), select=None):
        raw = (text or self.text).encode()
        report = self.hits if hits is None else hits
        self.scans = []

        def scanner(args, **kwargs):
            self.scans.append(kwargs["data"])
            self.assertIn("--redact", args)
            self.assertIn("--ignore-gitleaks-allow", args)
            if len(self.scans) == 1:
                return (
                    (42, json.dumps(report).encode())
                    if report is not None
                    else (0, b"")
                )
            return rescan

        with (
            patch.object(
                r, "git", side_effect=[("\0".join(self.paths) + "\0").encode(), raw]
            ),
            patch.object(r, "run", side_effect=scanner),
        ):
            return r.prepare("old", "new", self.home, repo=self.repo, select=select)

    def test_redacts_all_copies_before_selection_and_excludes_anchors(self):
        self.pin()
        selected = []

        def keep(paths, raw):
            selected.append(raw)
            return raw

        [(prompt, anchors)] = self.prepare(select=keep)
        self.assertEqual(self.scans[0], self.text.encode())
        self.assertGreaterEqual(len(self.scans), 3)
        self.assertEqual(selected, [self.scans[1]])
        for text in self.scans[1:] + [prompt.encode()]:
            for val in self.values + [self.tag]:
                self.assertNotIn(val.encode(), text)
        self.assertEqual(selected[0].count(r.FRONTEND_MASK.encode()), 9)
        self.assertEqual(anchors[(self.path, 5)], '    "projectSiteDomain": "example.org"')
        self.assertNotIn((self.path, 3), anchors)
        self.assertNotIn((".gitleaks.toml", 3), anchors)
        self.assertFalse(any(r.FRONTEND_MASK in v for v in anchors.values()))

    def test_pin_required_and_bound_to_contents_clone_and_context(self):
        with self.assertRaises(r.SecurityHold):
            self.prepare()
        pin = self.trust(self.path, self.file)
        with self.assertRaises(r.SecurityHold):
            self.prepare()
        self.trust(".gitleaks.toml", self.context)
        with self.assertRaises(r.SecurityHold):
            self.prepare(self.text.replace(self.values[0], "Z" * 39))
        with self.assertRaises(r.SecurityHold):
            self.prepare(self.text.replace(self.tag, "d" * 40))
        with (
            patch.object(self, "repo", self.home / "elsewhere"),
            self.assertRaises(r.SecurityHold),
        ):
            self.prepare()
        pin.write_text("untrusted")
        with self.assertRaises(r.SecurityHold):
            self.prepare()
        pin.unlink()
        other = self.home / "other"
        other.touch()
        pin.symlink_to(other)
        with self.assertRaises(r.SecurityHold):
            self.prepare()

    def test_malformed_and_unrelated_hits_never_reach_selection(self):
        self.pin()
        hit = self.hits[0]
        for hits in (
            [],
            self.hits + [hit],
            self.hits + [dict(hit, StartLine=7, EndLine=7)],
            [dict(hit, RuleID="unknown")],
            [dict(hit, EndLine=23)],
            [dict(hit, StartLine=True)],
            [dict(hit, StartLine=0, EndLine=0)],
        ):
            with self.subTest(hits=hits), self.assertRaises(r.SecurityHold):
                self.prepare(hits=hits, select=lambda *_: self.fail("selected"))
        for text in (
            self.text + "+" + self.values[2] + "\n",
            self.text.replace("new file mode 100644", "new file mode 120000"),
            self.text.replace("  '''^", "  '''.*"),
            self.text.replace(" regexes", "-regexes"),
            self.text.replace("+++ b/.gitleaks.toml", "+++ b/alternate.toml"),
            self.text.replace("+1,12", "+1,10"),
            self.text.replace("+    ", "-    ", 1),
        ):
            with self.assertRaises(r.SecurityHold):
                self.prepare(text)
        for result in ((42, json.dumps([hit]).encode()), (1, b"")):
            with self.assertRaises(r.SecurityHold):
                self.prepare(rescan=result, select=lambda *_: self.fail("selected"))

    def test_proactive_redaction_even_if_scanner_reports_clean(self):
        self.pin()
        with (
            patch.object(
                r,
                "git",
                side_effect=[
                    ("\0".join(self.paths) + "\0").encode(),
                    self.text.encode(),
                ],
            ),
            patch.object(r, "run", return_value=(0, b"")),
        ):
            [(prompt, lines)] = r.prepare("old", "new", self.home, repo=self.repo)
        for value in self.values:
            self.assertNotIn(value, prompt)

    def test_even_pinned_inputs_require_an_unambiguous_schema(self):
        self.pin()
        for before, after in [
            ('"test":', '"development":'),
            ('"projectSiteDomain":', '"privateSetting":'),
            ('"projectSiteDomain":', '"firebaseApiKey":'),
            (self.values[3], self.values[1]),
            (self.values[2], "bogus" + self.values[2][5:]),
        ]:
            with self.subTest(case=after[:5]), self.assertRaises(r.SecurityHold):
                self.trust(self.path, self.file.replace(before, after))
                self.prepare(self.text.replace(before, after))

    def test_only_exact_anchored_duplicates_in_scanner_file(self):
        self.pin()
        for text in (
            self.text.replace("+regexes = [", "+regexes = [\n+" + self.values[0]),
            self.text.replace(
                "+regexes = [", "+regexes = [\n+  '''^" + self.values[1] + "$''',"
            ),
            self.text.replace("diff --git a/.gitleaks.toml", "diff --git a/not.toml"),
            self.text.replace(" " + self.context, "+" + self.context),
            self.text.replace(
                " " + self.context, " " + self.context + "\n " + self.context
            ),
        ):
            with self.assertRaises(r.SecurityHold):
                self.prepare(text)

    def test_full_scan_even_when_selecting_a_subset(self):
        self.pin()
        extra = "diff --git a/demo.py b/demo.py\n--- a/demo.py\n+++ b/demo.py\n@@ -1 +1 @@\n-old\n+new\n"
        self.paths.append("demo.py")
        [(prompt, anchors)] = self.prepare(
            self.text + extra, select=lambda _, raw: raw[-len(extra) :]
        )
        self.assertEqual(list(anchors), [("demo.py", 1)])
        self.assertIn(r.FRONTEND_MASK.encode(), self.scans[1])
        self.assertNotIn(r.FRONTEND_MASK, prompt)
        self.assertEqual(self.scans[-1], prompt.encode())

    def test_no_scanner_config_required_for_verified_addition(self):
        self.trust(self.path, self.file)
        self.paths = [self.path]
        offset = self.rules.count("\n")
        hits = [
            dict(h, StartLine=h["StartLine"] - offset, EndLine=h["EndLine"] - offset)
            for h in self.hits[1:]
        ]
        [(prompt, anchors)] = self.prepare(self.text[len(self.rules) :], hits)
        for value in self.values:
            self.assertNotIn(value, prompt)
        self.assertNotIn((self.path, 3), anchors)

    def test_scan_errors_and_permissions_fail_closed(self):
        pin = self.pin()
        with (
            patch.object(
                r,
                "git",
                side_effect=[
                    ("\0".join(self.paths) + "\0").encode(),
                    self.text.encode(),
                ],
            ),
            patch.object(r, "run", return_value=(1, b"")),
        ):
            with self.assertRaises(r.SecurityHold):
                r.prepare("old", "new", self.home, repo=self.repo)
        pin.chmod(0o666)
        with self.assertRaises(r.SecurityHold):
            self.prepare()
        pin.chmod(0o600)
        pin.parent.chmod(0o755)
        with self.assertRaises(r.SecurityHold):
            self.prepare()
