import argparse
import io
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from boxctl import cli, core, machines


class MachineTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch("boxctl.core.repository_issue", return_value=None))
        self.enterContext(
            patch(
                "boxctl.core.git",
                side_effect=lambda _, *args: (
                    "abc123\trefs/heads/main" if args[0] == "ls-remote" else "abc123"
                ),
            )
        )
        self.args = argparse.Namespace(name="web-test", dry_run=False, snapshot=None)
        self.profile = core.profile("web")

    @patch("boxctl.machines.cloud")
    def test_snapshot_uses_a_new_machine_only(self, cloud):
        cloud.side_effect = [{"id": "m_onlymine", "setup": {"exitCode": 0}}, {}, {}]
        machines.build(self.args, self.profile)
        create, save, cleanup = cloud.call_args_list
        self.assertEqual(create.args[0], "create")
        self.assertIn("agent-browser", create.args)
        self.assertIn("--no-vault", create.args)
        self.assertIn("--delete-after", create.args)
        self.assertEqual(create.args[create.args.index("--secrets") + 1], "none")
        script = create.kwargs["script"]
        self.assertIn("set -- builder web abc123", script)
        self.assertNotIn("t3 up", script)
        self.assertEqual(
            save.args, ("snapshot", "save", "m_onlymine", "--name", "web-test", "--root-only")
        )
        self.assertEqual(cleanup.args, ("rm", "--yes", "m_onlymine"))

    @patch("boxctl.machines.cloud")
    def test_failed_setup_never_saves_or_deletes(self, cloud):
        for data in (
            {"id": "m_x", "setup": {"exitCode": 1}},
            {"id": "m_x"},
            {"id": "wrong", "setup": {"exitCode": 0}},
        ):
            cloud.reset_mock()
            cloud.return_value = data
            with self.assertRaises(core.Failure):
                machines.build(self.args, self.profile)
            cloud.assert_called_once()

    @patch("boxctl.machines.cloud")
    def test_unpublished_code_never_allocates(self, cloud):
        with patch("boxctl.core.git", return_value=None), self.assertRaises(core.Failure):
            machines.build(self.args, self.profile)
        cloud.assert_not_called()

    @patch("boxctl.machines.cloud")
    def test_clone_does_not_pair_or_expire(self, cloud):
        self.args.snapshot = "web-approved"
        cloud.return_value = {"id": "m_fresh", "setup": {"exitCode": 0}}
        machines.create(self.args, self.profile)
        cloud.assert_called_once()
        args = cloud.call_args.args
        self.assertIn("--snapshot", args)
        self.assertIn("web-approved", args)
        self.assertNotIn("--delete-after", args)
        self.assertIn("set -- machine web abc123", cloud.call_args.kwargs["script"])

    @patch("boxctl.machines.subprocess.run")
    def test_dry_run_has_no_cloud_side_effects(self, run):
        self.assertEqual(cli.main(["snapshot", "build", "--dry-run"]), 0)
        self.assertEqual(cli.main(["create", "dev", "--dry-run"]), 0)
        run.assert_not_called()

    @patch("boxctl.machines.subprocess.run")
    def test_no_unfiltered_cloud_errors(self, run):
        run.return_value = subprocess.CompletedProcess([], 1, "credentials", "credentials")
        with self.assertRaises(core.Failure) as caught:
            machines.cloud("create")
        self.assertNotIn("credentials", str(caught.exception))

    def test_fresh_machine_guard_precedes_git_and_setup(self):
        for artifact in (".t3/userdata", ".t3-instabox", ".codex/auth.json", ".config/gh/hosts.yml"):
            with tempfile.TemporaryDirectory() as directory:
                home = Path(directory)
                location = home / artifact
                location.parent.mkdir(parents=True, exist_ok=True)
                location.touch()
                # Even a broken guard cannot launch a real Git client or a real installer.
                result = subprocess.run(
                    ["/bin/bash", str(core.ROOT / "bootstrap.sh")],
                    cwd=home,
                    env={"HOME": directory, "PATH": directory},
                    text=True,
                    capture_output=True,
                )
                self.assertEqual(result.returncode, 1)
                self.assertIn("clean machine", result.stderr)
                self.assertFalse((home / "instabox-setup").exists())


class CommandSmokeTest(unittest.TestCase):
    def test_symlink_resolves_repo_and_help_works_outside_checkout(self):
        with tempfile.TemporaryDirectory() as home:
            link = Path(home) / "boxctl"
            link.symlink_to(core.ROOT / "bin/boxctl")
            result = subprocess.run(
                [link, "--help"],
                cwd=home,
                capture_output=True,
                env=dict(os.environ, HOME=home),
                text=True,
                check=True,
            )
            self.assertIn("doctor", result.stdout)
            self.assertEqual(list(Path(home).iterdir()), [link])
