import io
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from boxctl import cli, core, machines


def isolated_bootstrap(home):
    # A host integration under /etc must not affect the simulated box.
    script = home / "bootstrap.sh"
    source = (core.ROOT / "bootstrap.sh").read_text()
    script.write_text(source.replace("/etc/systemd/system/", '"$HOME"/etc/systemd/system/'))
    return script


class MachineTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(core, "STATE", home / "state"))
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.enterContext(patch("boxctl.core.git", return_value="abc123"))
        self.update = self.enterContext(patch("boxctl.maintenance.update_checkout", return_value=False))

    @patch("boxctl.machines.cloud")
    @patch("boxctl.core.supported", return_value=False)
    def test_controller_creates_only_a_clean_web_box(self, _, cloud):
        cloud.return_value = {"id": "m_fresh", "setup": {"exitCode": 0}}
        self.assertEqual(cli.main(["create", "box-2"]), 0)
        self.update.assert_called_once()
        cloud.assert_called_once()
        self.assertEqual(
            cloud.call_args.args,
            (
                "create",
                "--name",
                "box-2",
                "--template",
                "agent-browser",
                "--no-vault",
                "--secrets",
                "none",
                "--setup-file",
                "-",
            ),
        )
        script = cloud.call_args.kwargs["script"]
        self.assertLess(len(script.encode()), 64000)
        self.assertIn("set -- abc123", script)
        self.assertIn("bin/boxctl update", script)
        self.assertNotIn("t3 up", script)
        self.assertIn("boxctl link-t3 box-2", self.out.getvalue())

    @patch("boxctl.machines.cloud")
    def test_failed_setup_never_continues_or_deletes(self, cloud):
        for data in (
            {"id": "m_x", "setup": {"exitCode": 1}},
            {"id": "m_x"},
            {"id": "wrong", "setup": {"exitCode": 0}},
        ):
            cloud.reset_mock()
            cloud.return_value = data
            self.assertEqual(cli.main(["create", "box-2"]), 2)
            cloud.assert_called_once()
        self.assertNotIn("is ready", self.out.getvalue())

    @patch("boxctl.machines.cloud")
    def test_unpublished_code_never_allocates(self, cloud):
        with patch("boxctl.core.git", side_effect=["local", "remote"]):
            self.assertEqual(cli.main(["create", "box-2"]), 2)
        self.update.side_effect = core.Failure("dirty")
        self.assertEqual(cli.main(["create", "box-2"]), 2)
        cloud.assert_not_called()

    @patch("boxctl.machines.subprocess.run")
    def test_dry_run_has_no_side_effects(self, run):
        for action in ("create", "link-t3"):
            self.assertEqual(cli.main([action, "box-2", "--dry-run"]), 0)
        self.update.assert_not_called()
        run.assert_not_called()
        self.assertFalse(core.STATE.exists())

    @patch("boxctl.machines.cloud")
    def test_invalid_name_never_updates_or_reaches_cloud(self, cloud):
        for action in ("create", "link-t3"):
            self.assertEqual(cli.main([action, "box;command"]), 2)
        self.update.assert_not_called()
        cloud.assert_not_called()

    @patch("boxctl.machines.cloud")
    def test_link_requires_a_private_terminal(self, cloud):
        self.assertEqual(cli.main(["link-t3", "box-2"]), 2)
        self.update.assert_not_called()
        cloud.assert_not_called()

    @patch("boxctl.core.supported", return_value=False)
    @patch("boxctl.machines.require_terminal")
    @patch("boxctl.machines.cloud")
    @patch("boxctl.machines.subprocess.run")
    def test_link_uses_interactive_ssh_by_id(self, run, cloud, *_):
        cloud.return_value = {"id": "m_123", "name": "box-2", "state": "running"}
        run.return_value = subprocess.CompletedProcess([], 0)
        self.assertEqual(cli.main(["link-t3", "box-2"]), 0)
        cloud.assert_called_once_with("get", "box-2", dry=False)
        self.update.assert_called_once()
        run.assert_called_once()
        command = run.call_args.args[0]
        self.assertEqual(command[:-1], ["instabox", "ssh", "m_123", "--no-paste", "--", "-t"])
        self.assertIn("python3 -B -m boxctl.t3 box-2", command[-1])
        self.assertEqual(run.call_args.kwargs, {})
        self.assertFalse((core.STATE / "maintenance.log").exists())
        cloud.return_value.update(state="suspended", autoSuspendedAt="date")
        run.return_value = subprocess.CompletedProcess([], 1)
        self.assertEqual(cli.main(["link-t3", "box-2"]), 2)
        self.assertEqual(run.call_count, 2)

    @patch("boxctl.machines.require_terminal")
    @patch("boxctl.machines.cloud")
    @patch("boxctl.machines.subprocess.run")
    def test_link_rejects_wrong_machine_or_state(self, run, cloud, _):
        for override in (
            {"id": "bad"},
            {"name": "another"},
            {"state": "stopped"},
            {"state": "suspended"},
            {"metadata": {"setupStatus": "failed"}},
        ):
            cloud.return_value = {"id": "m_123", "name": "box-2", "state": "running"} | override
            self.assertEqual(cli.main(["link-t3", "box-2"]), 2)
        run.assert_not_called()

    def test_removed_commands_and_flags_are_not_accepted(self):
        for args in (
            "snapshot build",
            "install",
            "verify",
            "self-update",
            "doctor --online",
            "doctor --auth",
            "create x --snapshot old",
            "update --no-self",
            "update --tools",
            "link-t3 box --json",
            "update --profile base",
        ):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                cli.main(args.split())
        self.update.assert_not_called()

    @patch("boxctl.machines.subprocess.run")
    def test_no_unfiltered_cloud_errors(self, run):
        run.return_value = subprocess.CompletedProcess([], 1, "credentials", "credentials")
        with self.assertRaises(core.Failure) as caught:
            machines.cloud("create")
        self.assertNotIn("credentials", str(caught.exception))

    def test_bootstrap_only_updates_a_matching_checkout_and_rechecks_identity(self):
        for revision, seed_state, expected in (
            ("abc123", "", 0),
            ("wrong", "", 1),
            ("abc123", "yes", 1),
        ):
            with (
                self.subTest(revision=revision, seed_state=seed_state),
                tempfile.TemporaryDirectory() as directory,
            ):
                home = Path(directory)
                binary = home / ".local/bin"
                binary.mkdir(parents=True)
                git = binary / "git"
                git.write_text("""#!/bin/bash
set -eu
if [[ "$1" == clone ]]; then
    mkdir -p instabox-setup/bin
    cp "$HOME/stub" instabox-setup/bin/boxctl
else
    [[ "$*" == 'rev-parse HEAD' ]]
    echo abc123
fi
""")
                git.chmod(0o755)
                stub = home / "stub"
                stub.write_text("""#!/bin/bash
set -eu
[[ "$*" == update ]]
touch "$HOME/updated"
if [[ -n "$SEED_STATE" ]]; then mkdir -p "$HOME/.t3/userdata"; fi
""")
                stub.chmod(0o755)
                result = subprocess.run(
                    ["/bin/bash", isolated_bootstrap(home), revision],
                    cwd=home,
                    capture_output=True,
                    env={
                        "HOME": directory,
                        "PATH": str(binary),
                        "SEED_STATE": seed_state,
                        "GIT_ALLOW_PROTOCOL": "",
                    },
                )
                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertEqual((home / "updated").exists(), revision == "abc123")

    def test_fresh_machine_guard_precedes_git_and_setup(self):
        for artifact in (
            ".t3/userdata",
            ".t3-instabox",
            ".codex/auth.json",
            ".config/gh/hosts.yml",
            "etc/systemd/system/t3-instabox.service",
        ):
            with tempfile.TemporaryDirectory() as directory:
                home = Path(directory)
                location = home / artifact
                location.parent.mkdir(parents=True, exist_ok=True)
                location.touch()
                git = home / ".local/bin/git"
                git.parent.mkdir(parents=True)
                git.write_text("#!/bin/sh\nexit 77\n")
                git.chmod(0o755)
                result = subprocess.run(
                    ["/bin/bash", isolated_bootstrap(home)],
                    cwd=home,
                    env={"HOME": directory, "PATH": directory, "GIT_ALLOW_PROTOCOL": ""},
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
