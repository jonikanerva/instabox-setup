import io
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from boxctl import cli, core, doctor, maintenance


class Isolated(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.enterContext(patch.object(tempfile, "tempdir", temp.name))
        for name, value in (
            ("HOME", self.home),
            ("AGENTS", self.home / "agent-setup"),
            ("LOCAL_BIN", self.home / ".local/bin"),
        ):
            self.enterContext(patch.object(core, name, value))
        self.enterContext(patch.object(core, "STATE", self.home))
        self.enterContext(
            patch.dict(
                os.environ,
                {"HOME": temp.name, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull},
            )
        )
        self.enterContext(redirect_stdout(io.StringIO()))
        self.run_steps = maintenance.Run(False)


class MaintenanceTests(Isolated):
    @patch.dict(os.environ, {"TERM": "xterm-256color", "BOXCTL_PROVISION": ""})
    def test_update_groups_progress_and_keeps_plain_details_in_log(self):
        os.environ.pop("NO_COLOR", None)
        output = io.StringIO()
        output.isatty = lambda: True
        run = self.run_steps
        with redirect_stdout(output):
            run.start("update")
            run.note("Install git, gh", short="Installing missing packages (2)")
            run.tool_progress("Checking", "node")
            run.tool_progress("Updating", "grok")
            run.step("grok", Mock(side_effect=core.Failure("grok exited 1")))
            run.tool_progress("Installing", "neon")
            run.note("Checking installation")
            run.finish(False)
        visible = output.getvalue()
        self.assertIn("Installing missing packages (2)", visible)
        self.assertNotIn("Install git, gh", visible)
        self.assertIn("node  grok\n", visible)
        self.assertIn("\033[1;31mFAILED grok (grok exited 1)", visible)
        self.assertIn("neon\n", visible)
        log = next(self.home.glob("*.log")).read_text()
        self.assertNotIn("\033", log)
        for line in ("Install git, gh", "Checking node", "Updating grok", "FAILED grok", "Installing neon"):
            self.assertIn(line, log)

    @patch.dict(os.environ, {"BOXCTL_PROVISION": "new"})
    def test_bootstrap_tool_progress_preserves_plain_stream_protocol(self):
        output = io.StringIO()
        output.isatty = lambda: True
        with redirect_stdout(output):
            run = self.run_steps
            run.start("update")
            run.step("grok", lambda r: r.tool_progress("Updating", "grok"))
            run.finish(True)
        self.assertEqual(output.getvalue(), "Updating grok\nOK grok\n")

    def test_exclusive_lock(self):
        with maintenance.lock(self.home):
            with self.assertRaises(core.Failure), maintenance.lock(self.home):
                self.fail("second lock acquired")
        with maintenance.lock(self.home):
            pass

    def test_link_idempotent_never_replaces_files(self):
        dest = core.LOCAL_BIN / "boxctl"
        maintenance.link_boxctl(self.run_steps)
        first = dest.lstat().st_ino
        maintenance.link_boxctl(self.run_steps)
        self.assertEqual(dest.lstat().st_ino, first)
        dest.unlink()
        dest.write_text("keep")
        with self.assertRaises(core.Failure):
            maintenance.link_boxctl(self.run_steps)
        self.assertEqual(dest.read_text(), "keep")

    @patch("boxctl.maintenance.update_checkout", return_value=False)
    def test_foreign_agent_link_is_preserved(self, _):
        (core.AGENTS / "global/skills/project").mkdir(parents=True)
        dest = self.home / ".agents/skills/project"
        dest.parent.mkdir(parents=True)
        dest.symlink_to(self.home / "missing")
        with self.assertRaises(core.Failure):
            maintenance.link_agents(self.run_steps)
        self.assertEqual(dest.readlink(), self.home / "missing")

    def test_log_excludes_process_output(self):
        self.run_steps.start("update")
        with patch("boxctl.maintenance.subprocess.run") as invoke:
            invoke.return_value = subprocess.CompletedProcess(
                [], 1, "do not record", "private permission denied"
            )
            self.run_steps.step("test", lambda r: r.command("test"))
        self.run_steps.finish(False)
        log = next(self.home.glob("boxctl-update-*.log")).read_text()
        self.assertIn("permission denied", log)
        self.assertIn("FAILED", log)
        self.assertNotIn("private", log)
        self.assertNotIn("do not record", log)

    @patch("boxctl.core.package_versions", return_value={"git": "1"})
    @patch("boxctl.maintenance.apt_candidates", return_value={})
    def test_apt_always_refreshes_and_upgrades_and_fills_gaps(self, *_):
        run = Mock(dry=False)
        profile = core.Profile("test", {"git": "", "curl": ""}, {})
        maintenance.apt(run, profile)
        refresh, install, upgrade = run.command.call_args_list
        self.assertEqual(refresh.args[-1], "update")
        self.assertEqual(install.args[-2:], ("install", "curl"))
        self.assertEqual(upgrade.args[-3:], ("--no-remove", "-y", "upgrade"))
        run.command.reset_mock()
        maintenance.apt(run, core.Profile("test", {"git": ""}, {}))
        self.assertEqual([c.args[-1] for c in run.command.call_args_list], ["update", "upgrade"])

    @patch("boxctl.core.package_versions", return_value={})
    @patch("boxctl.maintenance.apt_candidates", return_value={"docker-ce": "1"})
    @patch("boxctl.core.output", return_value="running-container")
    def test_docker_upgrade_defers_when_busy(self, *_):
        run = Mock(dry=False)
        with self.assertRaisesRegex(core.Failure, "downtime"):
            maintenance.apt(run, core.Profile("test", {}, {}))
        self.assertNotIn("upgrade", [call.args[-1] for call in run.command.call_args_list])

    def test_missing_and_stock_grok_use_unified_installer(self):
        for path in (None, "/usr/local/bin/grok"):
            with (
                self.subTest(path=path),
                patch("boxctl.core.binary", return_value=path),
                patch("boxctl.doctor.version_of", return_value="1.0.116"),
            ):
                run = Mock(dry=False)
                maintenance.tool(run, "grok", "vendor")
                download, install = run.command.call_args_list
                self.assertEqual(download.args[-1], "https://x.ai/cli/unified/install.sh")
                self.assertEqual(install.args, ("/bin/bash", download.args[-2]))

    @patch("boxctl.core.binary", return_value="/usr/local/bin/grok")
    def test_grok_updates_in_place_only_after_migration(self, _):
        run = Mock(dry=False)
        with patch("boxctl.doctor.version_of", return_value=None):
            with self.assertRaises(core.Failure):
                maintenance.tool(run, "grok", "vendor")
        run.command.assert_not_called()
        with patch("boxctl.doctor.version_of", return_value="2.0.25"):
            maintenance.tool(run, "grok", "vendor")
        run.command.assert_called_once_with("/usr/local/bin/grok", "update")

    @patch.dict(os.environ, BOXCTL_PROVISION="existing")
    @patch("boxctl.doctor.inspect")
    def test_retry_only_repairs_unhealthy_steps(self, inspect):
        run = Mock(dry=False)
        profile = core.profile("web")
        inspect.return_value = [doctor.Check("grok", "OUTDATED", "stock")]
        maintenance.apply(run, profile)
        run.step.assert_called_once_with("grok", maintenance.tool, "grok", "vendor")
        run.reset_mock()
        inspect.return_value = [doctor.Check("grok", "OK", "unified")]
        maintenance.apply(run, profile)
        run.step.assert_not_called()

    @patch.dict(os.environ, BOXCTL_PROVISION="manual")
    @patch("boxctl.doctor.inspect")
    def test_manual_box_checks_prerequisites_before_repairing_only_missing_tools(self, inspect):
        run = self.run_steps
        run.start("update")
        self.assertTrue(run.remote)
        profile = core.profile("web")
        with patch.object(run, "step") as step:
            inspect.return_value = [
                doctor.Check("node", "MISSING", "image runtime"),
                doctor.Check("git", "MISSING", "package"),
            ]
            with self.assertRaises(core.Failure):
                maintenance.apply(run, profile)
            step.assert_not_called()
            inspect.return_value = [
                doctor.Check("claude", "OK", "installed"),
                doctor.Check("link .local/bin/boxctl", "MISSING", "link"),
                doctor.Check("agy", "MISSING", "command"),
            ]
            maintenance.apply(run, profile)
            self.assertEqual([c.args[0] for c in step.call_args_list], ["Link boxctl", "agy"])
            step.reset_mock()
            inspect.return_value = []
            maintenance.apply(run, profile)
            step.assert_not_called()

    def test_success_removes_only_this_runs_log(self):
        old = self.home / "boxctl-update-previous.log"
        old.write_text("previous failure")
        self.run_steps.start("update")
        path = Path(self.run_steps.log.name)
        self.run_steps.trace("first phase")
        self.assertIn("first phase", path.read_text())
        self.run_steps.finish(True)
        self.assertFalse(path.exists())
        self.assertEqual(old.read_text(), "previous failure")

    def test_npm_wrapper_uses_system_node(self):
        run = Mock(dry=False)
        maintenance.npm_install(run, "neon", "neon", None)
        self.assertIn("--prefix", run.command.call_args.args)
        self.assertIn("neon@latest", run.command.call_args.args)
        target = core.LOCAL_BIN / "neon"
        self.assertIn("/usr/local/bin:", target.read_text())
        self.assertTrue(os.access(target, os.X_OK))
        with self.assertRaises(core.Failure):
            maintenance.npm_install(run, "neon", "neon", None)

    @patch("boxctl.core.supported", return_value=True)
    @patch("boxctl.core.package_versions", return_value={})
    @patch("boxctl.core.binary", return_value=None)
    @patch("boxctl.maintenance.subprocess.run", side_effect=AssertionError("unexpected command"))
    def test_dry_update_cannot_write(self, *_):
        self.assertEqual(cli.main(["update", "--dry-run"]), 1)  # absent image prerequisites
        self.assertEqual(list(self.home.iterdir()), [])

    @patch("boxctl.core.supported", return_value=True)
    @patch("boxctl.cli.os.getuid", return_value=1000)
    @patch("boxctl.maintenance.update_checkout", return_value=True)
    @patch("boxctl.cli.os.execv", side_effect=SystemExit(0))
    @patch("boxctl.machines.cloud", side_effect=AssertionError("cloud call before restart"))
    def test_updated_code_restarts_with_original_action(self, _cloud, restart, *_):
        for args in (["update"], ["create", "box-2"]):
            with self.assertRaises(SystemExit):
                cli.main(args)
            self.assertEqual(restart.call_args.args[1][2:], args)

    @patch("boxctl.core.supported", return_value=True)
    @patch("boxctl.cli.os.getuid", return_value=1000)
    @patch("boxctl.maintenance.update_checkout", return_value=False)
    @patch("boxctl.maintenance.apply")
    @patch("boxctl.doctor.inspect")
    @patch("boxctl.auth.checks", side_effect=AssertionError("sign-in probe during update"))
    def test_update_runs_health_checks_and_reports_failures(self, _auth, inspect, apply, checkout, *_):
        inspect.return_value = [doctor.Check("T3 service", "OK", "optional")]
        self.assertEqual(cli.main(["update"]), 0)
        self.assertEqual(checkout.call_args.args[1:], (core.ROOT, core.REPO))
        self.assertEqual(apply.call_args.args[1], core.profile("web"))
        inspect.return_value = [doctor.Check("Docker", "BROKEN", "unavailable")]
        self.assertEqual(cli.main(["update"]), 1)
        self.assertIn("BROKEN Docker", next(self.home.glob("boxctl-update-*.log")).read_text())


class RepositoryTests(Isolated):
    def setUp(self):
        super().setUp()
        self.remote = self.home / "origin"
        self.repo = self.home / "checkout"
        self.git(self.home, "init", "-b", "main", self.remote)
        self.write_commit(self.remote, "original")
        self.git(self.home, "clone", self.remote, self.repo)

    @staticmethod
    def git(path, *args):
        return subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
            cwd=path,
            capture_output=True,
            check=True,
            text=True,
        ).stdout.strip()

    def write_commit(self, path, text):
        (path / "file").write_text(text)
        self.git(path, "add", "file")
        self.git(path, "commit", "-m", text)

    def test_origin_branch_and_dirty_checks(self):
        def issue():
            return core.repository_issue(self.repo, core.REPO)

        self.assertEqual(issue(), "unexpected origin")
        self.git(
            self.repo,
            "remote",
            "set-url",
            "origin",
            "https://github.com/jonikanerva/instabox-setup.git",
        )
        self.assertIsNone(issue())
        (self.repo / "mine").write_text("work")
        self.assertIn("local changes", issue())
        with self.assertRaises(core.Failure):
            maintenance.update_checkout(self.run_steps, self.repo, core.REPO)
        self.assertEqual((self.repo / "mine").read_text(), "work")
        self.git(self.repo, "switch", "-c", "feat/wip")
        self.assertIn("not on main", issue())

    @patch("boxctl.core.repository_issue", return_value=None)
    def test_fast_forward_and_divergence(self, _):
        self.write_commit(self.remote, "second")
        self.assertTrue(maintenance.update_checkout(self.run_steps, self.repo, core.REPO))
        self.assertEqual((self.repo / "file").read_text(), "second")
        self.assertFalse(maintenance.update_checkout(self.run_steps, self.repo, core.REPO))
        self.write_commit(self.repo, "local")
        self.write_commit(self.remote, "different")
        with self.assertRaises(core.Failure):
            maintenance.update_checkout(self.run_steps, self.repo, core.REPO)
        self.assertEqual((self.repo / "file").read_text(), "local")
