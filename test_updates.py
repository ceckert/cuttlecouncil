"""Source update trust checks and rollback without a network or real app."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import updates as u


class Releases(unittest.TestCase):
    sha = "a" * 40

    def replies(self, tag="v0.3.0", verified=True, ancestor=True):
        return [
            dict(tag_name=tag, draft=False, prerelease=False),
            dict(object=dict(sha=self.sha, type="commit")),
            dict(sha=self.sha, commit=dict(verification=dict(verified=verified))),
            dict(merge_base_commit=dict(sha=self.sha if ancestor else "b" * 40)),
        ]

    def test_valid_release_and_downgrade(self):
        for tag, available in (
            ("v0.3.0", True),
            ("v0.2.0", False),
            ("v" + u.VERSION, False),
        ):
            with patch.object(u.publish, "api", side_effect=self.replies(tag)):
                self.assertEqual(u.latest()["available"], available)

    def test_release_verification(self):
        for inputs in (
            dict(verified=False),
            dict(ancestor=False),
            dict(tag="v0.3.0-rc"),
            dict(tag="v../branch"),
        ):
            with patch.object(u.publish, "api", side_effect=self.replies(**inputs)):
                with self.assertRaises(u.r.Failure):
                    u.latest()

    def test_moved_tag_never_checks_out(self):
        with patch.object(u, "run", side_effect=["", "", "b" * 40]) as run:
            with self.assertRaisesRegex(u.r.Failure, "tag moved"):
                u.build(Path("."), "v0.3.0", self.sha)
            self.assertEqual(run.call_count, 3)

    def test_changed_release_or_confirmation_stops_activation(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            u, "__file__", str(Path(tmp) / "updates.py")
        ), patch.object(u.sys, "platform", "darwin"), patch.object(
            u, "check_app"
        ), patch.object(
            u, "build"
        ) as build, patch.object(
            u, "activate"
        ) as activate:
            release = dict(tag="v0.3.0", sha=self.sha, available=True)
            with patch.object(u, "latest", return_value=release):
                with self.assertRaises(u.r.Failure):
                    u.install(Path(tmp), "v0.3.0", "b" * 40)
                build.assert_not_called()
            with patch.object(
                u, "latest", side_effect=[release, dict(release, sha="b" * 40)]
            ):
                with self.assertRaises(u.r.Failure):
                    u.install(Path(tmp), "v0.3.0", self.sha)
                build.assert_called_once()
                activate.assert_not_called()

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
            with patch.object(u, "run", side_effect=["{}", "wrong"]):
                with self.assertRaises(u.r.Failure):
                    u.activate(root, app, source, "v0.3.0")
            self.assertTrue((app / "old").exists())
            for name in u.RUNTIME:
                self.assertEqual((root / name).read_text(), "old")
            with patch.object(u, "run", side_effect=["{}", "0.3.0"]):
                backup = u.activate(root, app, source, "v0.3.0")
            self.assertTrue((app / "new").exists())
            self.assertTrue((backup / u.APP / "old").exists())
            self.assertEqual((root / "settings.json").read_text(), "preserve")
            for name in u.RUNTIME:
                self.assertEqual((backup / name).read_text(), "old")
                self.assertEqual((root / name).read_text(), "new")
