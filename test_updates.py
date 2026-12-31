"""Source update trust checks and rollback without a network or real app."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import updates as u

# A release bump should never make the upgrade fixture equal today's version.
major, minor, patch_number = u.version(u.VERSION)
NEXT_TAG = f"v{major}.{minor}.{patch_number + 1}"


class Releases(unittest.TestCase):
    sha = "a" * 40

    def replies(self, tag=NEXT_TAG, verified=True, ancestor=True):
        return [
            dict(tag_name=tag, draft=False, prerelease=False),
            dict(object=dict(sha=self.sha, type="commit")),
            dict(sha=self.sha, commit=dict(verification=dict(verified=verified))),
            dict(merge_base_commit=dict(sha=self.sha if ancestor else "b" * 40)),
        ]

    def test_valid_release_and_downgrade(self):
        for tag, available in (
            (NEXT_TAG, True),
            ("v0.2.0", False),
            ("v" + u.VERSION, False),
        ):
            with patch.object(u.publish, "api", side_effect=self.replies(tag)):
                self.assertEqual(u.latest()["available"], available)

    def test_release_verification(self):
        for inputs in (
            dict(verified=False),
            dict(ancestor=False),
            dict(tag=NEXT_TAG + "-rc"),
            dict(tag="v../branch"),
        ):
            with patch.object(u.publish, "api", side_effect=self.replies(**inputs)):
                with self.assertRaises(u.r.Failure):
                    u.latest()

    def test_moved_tag_never_checks_out(self):
        with patch.object(u, "run", side_effect=["", "", "b" * 40]) as run:
            with self.assertRaisesRegex(u.r.Failure, "tag moved"):
                u.build(Path("."), NEXT_TAG, self.sha)
            self.assertEqual(run.call_count, 3)

    def test_changed_release_or_confirmation_stops_activation(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(u, "__file__", str(Path(tmp) / "updates.py")),
            patch.object(u.sys, "platform", "darwin"),
            patch.object(u, "check_app"),
            patch.object(u, "build") as build,
            patch.object(u, "activate") as activate,
        ):
            release = dict(tag=NEXT_TAG, sha=self.sha, available=True)
            with patch.object(u, "latest", return_value=release):
                with self.assertRaises(u.r.Failure):
                    u.install(Path(tmp), NEXT_TAG, "b" * 40)
                build.assert_not_called()
            with patch.object(
                u, "latest", side_effect=[release, dict(release, sha="b" * 40)]
            ):
                with self.assertRaises(u.r.Failure):
                    u.install(Path(tmp), NEXT_TAG, self.sha)
                build.assert_called_once()
                activate.assert_not_called()

    def test_paired_release_and_manifest(self):
        source = Path(u.__file__).parent
        self.assertEqual(u.target_runtime(source), u.RUNTIME)
        info = (source / "macos/build.sh").read_text().split("\n<?xml ", 1)[1]
        plist = u.plistlib.loads(("<?xml " + info.split("\nPLIST", 1)[0]).encode())
        self.assertEqual(plist["CFBundleShortVersionString"], u.VERSION)

    def test_manifest_requires_safe_literal_files_and_preserves_existing_modules(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)
            for name in u.RUNTIME:
                (source / name).touch()
            (source / "extra.py").touch()
            (source / "link.py").symlink_to("extra.py")
            (source / "directory.py").mkdir()
            manifest = source / "updates.py"
            literal = f"RUNTIME = {u.RUNTIME!r}"
            for invalid in (
                "RUNTIME = (",
                "RUNTIME = ['updates.py']",
                "RUNTIME = ('updates.py', dynamic)",
                literal + " + ('extra.py',)",
                literal + "\nRUNTIME += ('extra.py',)",
                literal + "\nRUNTIME.append('extra.py')",
                literal + "\n" + literal,
            ):
                manifest.write_text(invalid)
                with self.assertRaises(u.r.Failure):
                    u.target_runtime(source)
            for invalid in (
                "updates.py",
                "absent.py",
                "../extra.py",
                "/extra.py",
                "a/b.py",
                "link.py",
                "directory.py",
                "settings.json",
                "foo.py.new",
            ):
                manifest.write_text(f"RUNTIME = {u.RUNTIME + (invalid,)!r}")
                with self.assertRaises(u.r.Failure):
                    u.target_runtime(source)
            manifest.write_text("raise RuntimeError()\n" + literal)
            self.assertEqual(u.target_runtime(source), u.RUNTIME)

    def test_collision_or_partial_runtime_copy_preserves_previous_install(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(u, "check_app"):
            root = Path(tmp)
            source = root / "source"
            app = root / u.APP
            app.mkdir()
            (source / "build" / u.APP).mkdir(parents=True)
            (app / "old").touch()
            for name in u.RUNTIME:
                (root / name).write_text("old")
                (source / name).write_text("new")
            names = ("extra.py",) + u.RUNTIME
            (source / "updates.py").write_text(f"RUNTIME = {names!r}")
            (source / "extra.py").write_text("new")
            (root / "extra.py").write_text("unrelated")
            with self.assertRaisesRegex(u.r.Failure, "overwrite"):
                u.activate(root, app, source, NEXT_TAG)
            self.assertEqual((root / "extra.py").read_text(), "unrelated")
            (root / "extra.py").unlink()
            real_replace = Path.replace

            def fail_during_activation(path, dest):
                if path.name == "updates.py":
                    raise OSError("injected install failure")
                return real_replace(path, dest)

            with (
                patch.object(Path, "replace", fail_during_activation),
                self.assertRaises(OSError),
            ):
                u.activate(root, app, source, NEXT_TAG)
            self.assertFalse((root / "extra.py").exists())
            self.assertTrue((app / "old").is_file())
            for name in u.RUNTIME:
                self.assertEqual((root / name).read_text(), "old")

    def test_runtime_and_app_move_together_or_revert(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(u, "check_app"):
            root = Path(tmp)
            source = root / "source"
            app = root / u.APP
            app.mkdir()
            (source / "build" / u.APP).mkdir(parents=True)
            (app / "old").touch()
            (source / "build" / u.APP / "new").touch()
            (root / "settings.json").write_text("preserve")
            for name in u.RUNTIME:
                (root / name).write_text("old")
                (source / name).write_text("new")
            future = u.RUNTIME + ("new_module.py",)
            manifest = f"RUNTIME = {future!r}\n"
            (source / "updates.py").write_text(manifest)
            (source / "new_module.py").write_text("future")
            with patch.object(u, "run", side_effect=["{}", "wrong"]):
                with self.assertRaises(u.r.Failure):
                    u.activate(root, app, source, NEXT_TAG)
            self.assertTrue((app / "old").exists())
            self.assertFalse((root / "new_module.py").exists())
            self.assertEqual((root / "settings.json").read_text(), "preserve")
            for name in u.RUNTIME:
                self.assertEqual((root / name).read_text(), "old")
            with patch.object(u, "run", side_effect=["{}", NEXT_TAG[1:]]):
                backup = u.activate(root, app, source, NEXT_TAG)
            self.assertTrue((app / "new").exists())
            self.assertEqual((root / "new_module.py").read_text(), "future")
            self.assertFalse((backup / "new_module.py").exists())
            self.assertTrue((backup / u.APP / "old").exists())
            self.assertEqual((root / "settings.json").read_text(), "preserve")
            for name in u.RUNTIME:
                self.assertEqual((backup / name).read_text(), "old")
                expected = manifest if name == "updates.py" else "new"
                self.assertEqual((root / name).read_text(), expected)

    def test_upgrade_from_runtime_without_outcomes(self):
        source = Path(u.__file__).parent
        previous = tuple(name for name in u.RUNTIME if name != "outcomes.py")
        with patch.object(u, "RUNTIME", previous):
            self.assertIn("outcomes.py", u.target_runtime(source))

    def test_upgrade_from_runtime_without_forecasts(self):
        previous = tuple(name for name in u.RUNTIME if name != "forecasts.py")
        with patch.object(u, "RUNTIME", previous):
            self.assertIn("forecasts.py", u.target_runtime(Path(u.__file__).parent))

    def test_upgrade_from_runtime_without_replanning(self):
        source = Path(u.__file__).parent
        previous = tuple(name for name in u.RUNTIME if name != "replanning.py")
        with patch.object(u, "RUNTIME", previous):
            self.assertIn("replanning.py", u.target_runtime(source))

    def test_upgrade_from_runtime_without_automatic_audits(self):
        previous = tuple(name for name in u.RUNTIME if name != "autogrades.py")
        with patch.object(u, "RUNTIME", previous):
            self.assertIn("autogrades.py", u.target_runtime(Path(u.__file__).parent))

    def test_upgrade_from_runtime_without_coverage_worker(self):
        source = Path(u.__file__).parent
        previous = tuple(name for name in u.RUNTIME if name != "late_coverage.py")
        with patch.object(u, "RUNTIME", previous):
            self.assertIn("late_coverage.py", u.target_runtime(source))

    def test_upgrade_from_runtime_without_family_audits(self):
        source = Path(u.__file__).parent
        previous = tuple(name for name in u.RUNTIME if name != "families.py")
        with patch.object(u, "RUNTIME", previous):
            self.assertIn("families.py", u.target_runtime(source))
