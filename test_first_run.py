"""Offline startup checks and simulated user timer installations."""

import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s
import services


class Startup(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.tools = self.home / "bin with space"
        self.tools.mkdir()
        self.root = self.home / ".local/share/pr-supervisor"
        stack.enter_context(patch.object(s, "ROOT", self.root))
        stack.enter_context(patch.object(s, "CONFIG", self.root / "settings.json"))
        stack.enter_context(patch.object(s.os, "umask"))
        stack.enter_context(patch.dict(os.environ, PATH=str(self.tools)))
        self.auth = stack.enter_context(patch.object(s.r, "auth", return_value=True))

    def install(self, *names):
        for name in names:
            tool = self.tools / name
            tool.write_text("#!/bin/sh\nexit 42\n")
            tool.chmod(0o700)

    def cli(self, *args, code=0):
        out = io.StringIO()
        with (
            patch.object(sys, "argv", ["supervisor.py", *args]),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
        ):
            if code:
                with self.assertRaises(SystemExit) as exit:
                    s.main()
                self.assertEqual(exit.exception.code, code, out.getvalue())
            else:
                s.main()
        return out.getvalue()

    def test_before_setup_no_side_effects(self):
        self.install("git", "gh", "gitleaks", "claude")
        with patch.object(subprocess, "Popen", side_effect=AssertionError):
            self.assertIn("codex", self.cli("preflight", code=1))
            self.assertIn("claude", self.cli("preflight", "claude:opus"))
            self.cli("preflight", "illegal", code=2)
            self.cli("tick", "--strict", code=2)
        self.auth.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_installed_diagnostics_use_selected_providers(self):
        self.root.mkdir(parents=True)
        s.save(
            s.CONFIG, dict(repos={}, slugs={}, providers=["agy:custom"], reserve=0.10)
        )
        self.install("git", "gh", "agy")
        warning = self.cli("doctor", "--strict", code=1)
        self.assertIn("gitleaks", warning)
        self.assertIn("supervisor.py setup", warning)
        self.install("gitleaks")
        self.assertIn("agy", self.cli("preflight"))
        self.auth.reset_mock()
        self.cli("doctor", "--strict")
        self.assertEqual([c.args[0] for c in self.auth.call_args_list], ["agy"])
        self.auth.return_value = False
        self.assertIn("unconfirmed", self.cli("doctor", "--strict", code=1))
        self.assertIn("unconfirmed", self.cli("doctor"))

    def test_preflight_ignores_relative_path_entries(self):
        self.install("git", "gh", "gitleaks", "claude")
        with patch.dict(os.environ, PATH=os.path.relpath(self.tools)):
            self.assertIn("claude missing", self.cli("preflight", "claude", code=1))

    def test_setup_warns_and_rebuilds_filtered_path(self):
        self.install("git")
        launcher = self.home / ".local/bin/cuttlecouncil"
        with (
            patch.object(services, "LAUNCHER", launcher),
            patch.object(s, "origin", return_value="owner/project"),
        ):
            self.assertIn("preflight", self.cli("setup", str(self.home)))
            extra = self.home / "new tools"
            extra.mkdir()
            self.tools = extra
            self.install("codex", "gh", "gitleaks")
            os.environ["PATH"] += os.pathsep + str(extra)
            self.assertNotIn(str(extra), launcher.read_text())
            env = dict(HOME=str(self.home), PATH=os.environ["PATH"])

            def check_launcher():
                return subprocess.run(
                    [str(launcher), "preflight"],
                    env=env,
                    text=True,
                    capture_output=True,
                    timeout=10,
                )

            stale = check_launcher()
            self.assertEqual(stale.returncode, 1, stale.stderr)
            self.assertIn("codex missing", stale.stdout)
            self.cli("setup")
            self.assertIn(str(extra), launcher.read_text())
            fresh = check_launcher()
            self.assertEqual(fresh.returncode, 0, fresh.stderr)
            self.assertIn(str(extra / "codex"), fresh.stdout)
            self.assertIn("project", s.load(s.CONFIG)["repos"])
        self.auth.assert_not_called()


class Timer(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(services.sys, "platform", "linux"))
        stack.enter_context(patch.object(Path, "home", return_value=self.home))
        self.run = stack.enter_context(patch.object(services.subprocess, "run"))
        self.directory = self.home / ".config/systemd/user"
        self.timer = self.directory / "cuttlecouncil.timer"
        self.service = self.directory / "cuttlecouncil.service"

    def test_missing_manager_writes_nothing(self):
        for error in (
            FileNotFoundError(),
            subprocess.CalledProcessError(1, "systemctl"),
        ):
            self.run.side_effect = error
            with self.assertRaisesRegex(s.r.Failure, "cuttlecouncil tick"):
                services.install(self.home)
            self.assertFalse(self.directory.exists())

    def test_second_conflict_leaves_first_untouched(self):
        self.directory.mkdir(parents=True)
        self.timer.write_text("unrelated")
        with self.assertRaisesRegex(s.r.Failure, "conflict"):
            services.install(self.home)
        self.assertFalse(self.service.exists())
        self.assertEqual(self.timer.read_text(), "unrelated")

    def test_rejects_symlinked_timer_without_writing_other_unit(self):
        self.directory.mkdir(parents=True)
        self.timer.symlink_to(self.home / "unrelated")
        with self.assertRaisesRegex(s.r.Failure, "conflict"):
            services.install(self.home)
        self.assertFalse(self.service.exists())
        self.assertTrue(self.timer.is_symlink())

    def test_enable_failure_restores_files_and_previous_state(self):
        def systemctl(cmd, **kwargs):
            if "enable" in cmd:
                raise subprocess.CalledProcessError(1, cmd)
            return subprocess.CompletedProcess(
                cmd, int("is-enabled" in cmd or "is-active" in cmd)
            )

        self.directory.mkdir(parents=True)
        self.service.write_text("old CuttleCouncil")
        self.run.side_effect = systemctl
        with self.assertRaises(s.r.Failure):
            services.install(self.home)
        self.assertFalse(self.timer.exists())
        self.assertEqual(self.service.read_text(), "old CuttleCouncil")
        self.assertTrue(any("disable" in c.args[0] for c in self.run.call_args_list))
        self.assertIn("daemon-reload", self.run.call_args.args[0])

    def test_existing_timer_not_disabled_on_failed_upgrade(self):
        self.directory.mkdir(parents=True)
        self.timer.write_text("old CuttleCouncil")

        def systemctl(cmd, **kwargs):
            if "enable" in cmd:
                raise subprocess.CalledProcessError(1, cmd)
            return subprocess.CompletedProcess(cmd, 0)

        self.run.side_effect = systemctl
        with self.assertRaises(s.r.Failure):
            services.install(self.home)
        self.assertFalse(self.service.exists())
        self.assertEqual(self.timer.read_text(), "old CuttleCouncil")
        self.assertFalse(
            any(
                "disable" in c.args[0] or "stop" in c.args[0]
                for c in self.run.call_args_list
            )
        )
